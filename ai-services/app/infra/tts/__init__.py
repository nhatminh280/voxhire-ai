import dataclasses
import logging
import re
from functools import lru_cache
from urllib.parse import urlsplit

import httpx
import openai as _openai_sdk
from livekit.agents import (
    DEFAULT_API_CONNECT_OPTIONS,
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    tts as _lk_tts,
)
from livekit.plugins import openai
from livekit.plugins.openai import tts as _openai_tts

from app.config import Settings

logger = logging.getLogger(__name__)

# The self-hosted Kokoro/Vietnamese endpoints return raw audio, not OpenAI's
# SSE stream. The LiveKit plugin already routes tts-1/tts-1-hd through its raw
# audio path; keep kokoro registered as a backward-compatible model alias.
if hasattr(_openai_tts, "AUDIO_STREAM_MODELS"):
    _openai_tts.AUDIO_STREAM_MODELS.add("kokoro")
    _openai_tts.AUDIO_STREAM_MODELS.add("tts-1")

# sea_g2p wraps foreign (English) segments in <en>...</en> and, for acronyms,
# splits them into single lowercase letters: "RAG" -> "<en>r a g</en>". A
# self-hosted Vietnamese TTS voice reads those bare letters as Vietnamese
# phonemes ("rờ a gờ"), not as letter names. We re-spell each single letter
# with an English letter name written phonetically so the voice says the
# acronym the way people do: "a rờ ây gi".
_EN_SEGMENT_RE = re.compile(r"<en>(.*?)</en>", re.DOTALL)
# Defensive: drop any stray/unbalanced tag the segment pass didn't consume.
_STRAY_TAG_RE = re.compile(r"</?en>")

# English alphabet letter names, transcribed so a Vietnamese TTS voice sounds
# them out like spoken English. "R" is "a rờ", not a bare "a": measured with a
# Whisper round-trip, "RAG" spelled "a ây gi" was heard as "AI" (0/15 clips).
# Tune these against the actual hosted voice; quality depends on the model.
_EN_LETTER_NAMES = {
    "a": "ây", "b": "bi", "c": "xi", "d": "đi", "e": "i",
    "f": "ép", "g": "gi", "h": "ếch", "i": "ai", "j": "giây",
    "k": "kây", "l": "eo", "m": "em", "n": "en", "o": "ô",
    "p": "pi", "q": "kiu", "r": "a rờ", "s": "ét", "t": "ti",
    "u": "diu", "v": "vi", "w": "đáp-bồ-diu", "x": "ích",
    "y": "oai", "z": "dét",
}


def _spell_en_segment(match: "re.Match[str]") -> str:
    """Re-spell a single <en>...</en> segment with English letter names.

    Single-letter tokens are sea_g2p's "spell it out" signal and get mapped to
    their English letter name; multi-character tokens (e.g. "ram", "nasa") are
    pronounceable words sea_g2p chose to keep whole, so we leave them verbatim.
    """
    spelled = []
    for token in match.group(1).split():
        if len(token) == 1 and token in _EN_LETTER_NAMES:
            spelled.append(_EN_LETTER_NAMES[token])
        else:
            spelled.append(token)
    return " ".join(spelled)


# --- English-voice marking (tts_vi_en_voice) --------------------------------
# sea_g2p only tags acronyms and lowercases the rest, so "Docker" or "pipeline"
# reach the Vietnamese voice untagged and get Vietnamese phonology. Before
# sea_g2p runs we find English spans in the ORIGINAL text, hide them behind a
# placeholder it leaves alone, then put them back as <en>span</en> for tts-vi.

# A word-ish token: letters/digits plus the joiners found in tech terms. A
# leading "." is kept only at a word start (".NET"); trailing joiners are
# stripped so "Python." keeps its full stop.
_TOKEN_RE = re.compile(r"(?:(?<!\S)\.(?=[A-Za-z]))?\w[\w+#./\-]*")
_TOKEN_TAIL_RE = re.compile(r"[./\-]+$")
# Placeholders are letters only (sea_g2p spells digits out) and lowercase
# (it lowercases everything): "zxq" + index digits as a-j + "zxq".
_PLACEHOLDER_RE = re.compile(r"zxq([a-j]+)zxq")

_ONSETS = (
    "ngh", "ch", "gh", "gi", "kh", "ng", "nh", "ph", "qu", "th", "tr",
    "b", "c", "d", "g", "h", "k", "l", "m", "n", "p", "r", "s", "t", "v", "x",
)
# Diacritic-free vowel nuclei, glides included (ai, uoi, uyen -> "uye" + n).
_NUCLEI = (
    "uoi", "uai", "uay", "oai", "oay", "oeo", "uya", "uye", "uyu", "ieu",
    "yeu", "ai", "ao", "au", "ay", "eo", "eu", "ia", "ie", "iu", "oa", "oe",
    "oi", "ua", "ue", "ui", "uo", "uy", "ya", "ye", "yu",
    "a", "e", "i", "o", "u", "y",
)
_CODAS = ("ch", "ng", "nh", "c", "m", "n", "p", "t")
_VI_SYLLABLE_RE = re.compile(
    "(?:%s)?(?:%s)(?:%s)?"
    % ("|".join(_ONSETS), "|".join(_NUCLEI), "|".join(_CODAS))
)

# ASCII-only words that are Vietnamese (unit prefixes sea_g2p/people read in
# Vietnamese: "mili giây", "ki lô"), so they are not mistaken for English.
_VI_LOANWORDS = frozenset(
    {"mili", "micro", "nano", "kilo", "mega", "giga", "tera"}
)

# Units and currency that follow a number; sea_g2p reads them in Vietnamese
# ("100 km/h" -> "một trăm ki lô mét trên giờ", "50 VND" -> "việt nam đồng").
_VI_UNITS = frozenset(
    {"km", "m", "m2", "m3", "cm", "mm", "kg", "g", "mb", "gb", "tb", "kb",
     "ms", "s", "h", "vnd", "usd", "eur", "đ", "c", "f", "%",
     "kbps", "mbps", "gbps"}
)
# Scale words a currency may follow instead of a bare number ("15 triệu VND").
_NUMBER_SCALES = frozenset({"trăm", "chục", "nghìn", "ngàn", "triệu", "tỷ", "tỉ", "vạn"})
_AFTER_NUMBER_RE = re.compile(r"\d[\d.,]*\s*°?\s*$")
_PREV_WORD_RE = re.compile(r"(\w+)\W*$")
# Common Vietnamese abbreviations written in capitals / with dots.
_VI_ABBREVIATIONS = frozenset(
    {"tp", "hcm", "hn", "vn", "q", "p", "thpt", "cntt", "khmt", "v.v"}
)

# Spoken forms for symbols a voice cannot say; anything else keeps its text.
_EN_SPOKEN = {
    "ci/cd": "CI CD",
    "c++": "C plus plus",
    "c#": "C sharp",
    "f#": "F sharp",
    ".net": "dot net",
}


def _placeholder(index: int) -> str:
    """Letters-only token for span ``index`` that sea_g2p leaves untouched."""
    return "zxq" + "".join(chr(ord("a") + int(d)) for d in str(index)) + "zxq"


def _placeholder_index(match: "re.Match[str]") -> int:
    """Span index encoded in a placeholder match."""
    return int("".join(str(ord(c) - ord("a")) for c in match.group(1)))


def _is_vi_syllable(word: str) -> bool:
    """True when ``word`` could be a Vietnamese syllable written without tones."""
    word = word.lower()
    return word in _VI_LOANWORDS or _VI_SYLLABLE_RE.fullmatch(word) is not None


def _is_vi_part(part: str) -> bool:
    """A piece of a joined token that is Vietnamese (syllable, abbrev, number)."""
    low = part.lower()
    return (
        low.isdigit()
        or low in _VI_ABBREVIATIONS
        or low in _VI_LOANWORDS
        or _is_vi_syllable(low)
    )


def _is_unit_token(token: str) -> bool:
    """A unit/currency token such as "km/h", "kg/m2", "VND"."""
    return all(part in _VI_UNITS for part in token.lower().split("/"))


def _is_english_token(token: str, after_number: bool = False) -> bool:
    """Heuristic: is this word English (so it gets the English voice)?

    ``after_number`` is True when a number (or a scale word like "triệu")
    precedes the token, which makes units and currency Vietnamese.
    """
    if not any("a" <= ch.lower() <= "z" for ch in token):
        return False  # numbers and symbols stay with sea_g2p
    if any(ch.isalpha() and not ch.isascii() for ch in token):
        return False  # a Vietnamese-only letter or diacritic
    if token[0].isdigit():
        return False  # "9h30", "60kg", "1Gbps": number-led, sea_g2p reads these
    if after_number and _is_unit_token(token):
        return False  # "100 km/h", "50 VND", "25°C"
    if token.lower() in _VI_ABBREVIATIONS:
        return False  # "TP", "HCM", "VN"
    parts = re.split(r"[/.]", token)
    if len(parts) > 1 and all(parts) and all(_is_vi_part(p) for p in parts):
        return False  # "anh/em", "TP.HCM", "v.v" (not ".NET": empty first part)
    if any(ch.isupper() for ch in token[1:]):
        return True  # CamelCase, API, RAG, CI/CD
    if any(ch.isdigit() for ch in token) or any(ch in "+#./-" for ch in token):
        return True  # C++, C#, Node.js, scikit-learn, GPT-4
    return not _is_vi_syllable(token)


def _spoken_form(span: str) -> str:
    """Rewrite symbols in an English span the way they are said aloud."""
    words = []
    for word in span.split(" "):
        spoken = _EN_SPOKEN.get(word.lower())
        if spoken is None:
            spoken = word.replace("++", " plus plus").replace("#", " sharp")
            spoken = spoken.replace("/", " ")
        words.append(spoken)
    return " ".join(words)


def _follows_number(text: str, start: int) -> bool:
    """True when a number or number-scale word directly precedes ``start``."""
    before = text[:start]
    if _AFTER_NUMBER_RE.search(before):
        return True
    prev = _PREV_WORD_RE.search(before)
    return prev is not None and prev.group(1).lower() in _NUMBER_SCALES


def _mark_english(text: str) -> tuple[str, list[str]]:
    """Replace English runs in ``text`` with placeholders; return both parts."""
    pieces: list[str] = []
    spans: list[str] = []
    last = 0  # end of the previous token in `text`
    run_start = run_end = None  # current English run [start, end)

    def flush() -> None:
        nonlocal run_start, run_end
        if run_start is not None:
            spans.append(text[run_start:run_end])
            pieces.append(_placeholder(len(spans) - 1))
        run_start = run_end = None

    for match in _TOKEN_RE.finditer(text):
        token = _TOKEN_TAIL_RE.sub("", match.group())
        start, end = match.start(), match.start() + len(token)
        if not token or not _is_english_token(token, _follows_number(text, start)):
            flush()
            pieces.append(text[last:match.end()])
            last = match.end()
            continue
        # Runs continue only over a single space between English tokens.
        if run_start is not None and text[run_end:start] == " ":
            run_end = end
        else:
            flush()
            pieces.append(text[last:start])
            run_start, run_end = start, end
        last = end
        tail = match.end() - end
        if tail:  # the stripped joiners ("." in "Python.") stay as text
            flush()
            pieces.append(text[end:match.end()])
            last = match.end()
    flush()
    pieces.append(text[last:])
    return "".join(pieces), spans


def _normalize_with_english(text: str) -> str:
    """The en_voice path; raises when anything looks wrong (caller falls back)."""
    if _PLACEHOLDER_RE.search(text):
        raise ValueError("input already contains a placeholder-like token")
    masked, spans = _mark_english(_apply_it_lexicon(text))
    if not spans:
        raise ValueError("no english spans")
    normalized = _vietnamese_normalizer().normalize(masked)
    if not isinstance(normalized, str):
        raise TypeError("normalizer returned a non-string")
    # sea_g2p's own acronym tags are re-spelled as before; ours come after.
    spelled = _EN_SEGMENT_RE.sub(_spell_en_segment, normalized)
    spelled = _STRAY_TAG_RE.sub("", spelled)
    found = [_placeholder_index(m) for m in _PLACEHOLDER_RE.finditer(spelled)]
    if sorted(found) != list(range(len(spans))):
        raise ValueError("placeholder lost during normalization")
    return _PLACEHOLDER_RE.sub(
        lambda m: "<en>%s</en>" % _spoken_form(spans[_placeholder_index(m)]),
        spelled,
    )


# --- Acronym protection and IT lexicon (both paths) -------------------------
# IT-style readings, applied to whole upper-case tokens BEFORE sea_g2p in the
# plain and the en_voice path. Add an entry only after a listen test (round-trip
# or by ear); this is the place for readings the letter-by-letter rule gets wrong.
# "RAG": spelled "a rờ ây gi" it was heard as "AI" (0/15 clips); user decision
# 06/11: say it the way IT people do, "rắc".
_IT_SPOKEN = {"RAG": "rắc"}

# Only two things are protected from sea_g2p on the plain path; every other
# all-caps token (BHXH, TNHH, SCRUM, COVID, brands, RAM, ...) is left to it:
#   1. slash-joined ASCII all-caps groups ("CI/CD", "I/O", "A/B"), which it reads
#      as a ratio of numbers ("một trăm lẻ một trên bốn trăm");
#   2. all-caps tokens of the letters I V X L C D M only that are valid Roman
#      numerals ("CI", "CD", "MD"), which it reads as numbers, unless the
#      context says they really are numbers (see _is_roman_context).
# Both are spelled with the English letter names, "/" becoming a space.
_ACRONYM_PAIR_RE = re.compile(
    r"(?<![\w/])[A-Z]+(?: ?/ ?[A-Z]+)+(?![\w/])"
)
_ROMAN_LETTERS_RE = re.compile(r"[IVXLCDM]{2,}")
_ROMAN_NUMERAL_RE = re.compile(
    r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})"
)
# A Roman numeral right after one of these words is a number ("học kỳ II",
# "thế kỷ XX", "mục IV") and stays with sea_g2p; elsewhere it is an acronym.
_ROMAN_CONTEXT_WORDS = frozenset(
    {"mục", "chương", "phần", "kỷ", "kỳ", "kì", "lần", "quý", "đoạn", "tập",
     "điều", "khoản", "bài", "loại", "hạng", "cấp", "bậc", "lớp", "đệ", "thứ",
     "vòng", "bước", "đợt", "hiệp", "level", "part", "phase", "step", "khoá",
     "khóa", "số", "chapter", "section", "stage"}
)
_SENTENCE_END_RE = re.compile(r"(?:^|[.!?:;\n])\s*$")
_PREV_TOKEN_RE = re.compile(r"(\w+)\W*$")
_TITLE_CASE_RE = re.compile(r"[A-ZÀ-Ỹ][a-zà-ỹ]+")


def _spell_letters(token: str) -> str:
    """English letter names for each letter of ``token``; "/" is a space."""
    return " ".join(
        _EN_LETTER_NAMES[ch] for ch in token.lower() if ch in _EN_LETTER_NAMES
    )


def _is_roman_context(text: str, start: int, words_only: bool = False) -> bool:
    """True when the token at ``start`` follows a heading/ordinal word or name.

    No previous word at all ("VII", "IV. Kết luận") counts as a number, and so
    does a title-case name that is not the first word of its sentence ("Vua
    Henry VIII"). A sentence-initial capitalised word ("Dùng CI") does not:
    that is just a capitalised verb, and CI there is the acronym.
    ``words_only`` (slash groups) accepts only the heading/ordinal words.
    """
    before = text[:start]
    prev = _PREV_TOKEN_RE.search(before)
    if prev is None:
        return not words_only
    word = prev.group(1)
    if word.lower() in _ROMAN_CONTEXT_WORDS:
        return True
    if words_only:
        return False
    if _TITLE_CASE_RE.fullmatch(word):
        return _SENTENCE_END_RE.search(before[:prev.start(1)]) is None
    return False


def _pair_spelling(group: str) -> str | None:
    """Spelling of a slash-joined acronym group, or None to leave it alone."""
    parts = [p.strip() for p in group.split("/")]
    lowered = [p.lower() for p in parts]
    if sum(len(p) for p in parts) < 2:
        return None
    if all(p in _VI_UNITS or p in _VI_ABBREVIATIONS for p in lowered):
        return None  # "KM/H", "TP/HCM"
    return " ".join(_IT_SPOKEN.get(p) or _spell_letters(p) for p in parts)


def _protected_spans(text: str) -> list[tuple[int, int, str]]:
    """Non-overlapping ``(start, end, replacement)`` spans hidden from sea_g2p."""
    spans: list[tuple[int, int, str]] = []
    # Input that already looks like a placeholder is hidden as itself, so it
    # can neither collide with ours nor stop the protection below.
    for m in _PLACEHOLDER_RE.finditer(text):
        spans.append((m.start(), m.end(), m.group()))
    for m in _ACRONYM_PAIR_RE.finditer(text):
        group = m.group()
        parts = [p.strip() for p in group.split("/")]
        all_roman = all(
            re.fullmatch(r"[IVXLCDM]+", p) and _ROMAN_NUMERAL_RE.fullmatch(p)
            for p in parts
        )
        if all_roman and _is_roman_context(text, m.start(), words_only=True):
            continue  # "mục IV/V"
        spelled = _pair_spelling(group)
        if spelled is not None:
            spans.append((m.start(), m.end(), spelled))
    for m in _TOKEN_RE.finditer(text):
        token = _TOKEN_TAIL_RE.sub("", m.group())
        if not (
            _ROMAN_LETTERS_RE.fullmatch(token)
            and _ROMAN_NUMERAL_RE.fullmatch(token)
        ):
            continue
        low = token.lower()
        if low in _VI_UNITS or low in _VI_ABBREVIATIONS:
            continue  # "CM", "MM" as units
        if _follows_number(text, m.start()) and _is_unit_token(token):
            continue
        if _is_roman_context(text, m.start()):
            continue
        spans.append((m.start(), m.start() + len(token), _spell_letters(token)))
    spans.sort(key=lambda sp: (sp[0], -sp[1]))  # longest first on a tie
    kept: list[tuple[int, int, str]] = []
    for span in spans:
        if not kept or span[0] >= kept[-1][1]:
            kept.append(span)
    return kept


def _protect_acronyms(text: str) -> tuple[str, list[str]]:
    """Swap protected spans for placeholders; return text and replacements."""
    pieces: list[str] = []
    replacements: list[str] = []
    last = 0
    for start, end, replacement in _protected_spans(text):
        pieces.append(text[last:start])
        pieces.append(_placeholder(len(replacements)))
        replacements.append(replacement)
        last = end
    pieces.append(text[last:])
    return "".join(pieces), replacements


def _apply_it_lexicon(text: str) -> str:
    """Replace whole tokens listed in ``_IT_SPOKEN`` (case-sensitive)."""
    pieces: list[str] = []
    last = 0
    for m in _TOKEN_RE.finditer(text):
        token = _TOKEN_TAIL_RE.sub("", m.group())
        spoken = _IT_SPOKEN.get(token)
        if spoken is None:
            continue
        pieces.append(text[last:m.start()])
        pieces.append(spoken)
        last = m.start() + len(token)
    pieces.append(text[last:])
    return "".join(pieces)


def _normalize_plain(text: str, mask: bool = True) -> str:
    """sea_g2p normalization plus acronym spelling; may raise.

    ``mask=False`` skips the protection step (the fallback when it fails).
    """
    text = _apply_it_lexicon(text)
    replacements: list[str] = []
    if mask:
        text, replacements = _protect_acronyms(text)
    normalized = _vietnamese_normalizer().normalize(text)
    if not isinstance(normalized, str):
        raise TypeError("normalizer returned a non-string")
    out = _STRAY_TAG_RE.sub("", _EN_SEGMENT_RE.sub(_spell_en_segment, normalized))
    if not replacements:
        return out
    found = [_placeholder_index(m) for m in _PLACEHOLDER_RE.finditer(out)]
    if sorted(found) != list(range(len(replacements))):
        raise ValueError("placeholder lost during normalization")
    return _PLACEHOLDER_RE.sub(lambda m: replacements[_placeholder_index(m)], out)


@lru_cache(maxsize=1)
def _vietnamese_normalizer():
    from sea_g2p import Normalizer

    return Normalizer(lang="vi")


def normalize_vietnamese_tts_text(text: str, en_voice: bool = False) -> str:
    """Normalize Vietnamese text before sending it to the TTS server.

    Runs sea_g2p's Vietnamese normalizer (numbers, dates, units, ...) and spells
    English acronyms with English letter names, so the voice reads "RAG" as
    "a rờ ây gi" and "CI/CD" as "xi ai xi đi" (never as Roman numerals). All-caps
    ASCII tokens of 2+ letters are spelled by us before sea_g2p runs; the ones
    sea_g2p tags itself are re-spelled afterwards. On any failure the original
    text is returned unchanged.

    With ``en_voice`` English words are wrapped as ``<en>word</en>`` (original
    casing) for the tts-vi English voice instead of being left untagged; any
    failure there falls back to the plain path above.
    """
    if en_voice:
        try:
            return _normalize_with_english(text)
        except Exception as exc:
            # Never log the text itself, only why the English path was skipped.
            logger.debug("English-voice marking skipped (%s)", type(exc).__name__)
    try:
        return _normalize_plain(text)
    except Exception as exc:
        # Masking failed (e.g. a placeholder lost): retry without it.
        logger.debug("Acronym protection skipped (%s)", type(exc).__name__)
    try:
        return _normalize_plain(text, mask=False)
    except Exception:
        logger.warning("failed to normalize Vietnamese TTS text", exc_info=True)
        return text


# A dead primary must hand over to the fallback quickly. Refused/unreachable:
# no retries and a short connect timeout (a stopped container fails at once, so
# ~0.6 s to the first gTTS audio). Hung (accepts, then no bytes): the plugin
# hardcodes a 30 s read timeout, so the primary uses its own stream class with a
# short one. tts-vieneu sends response headers only once the first audio exists,
# so this read timeout is a time-to-first-audio guard and also bounds a stall
# between chunks. Keep it above the service's FIRST_AUDIO_TIMEOUT_S (3 s).
PRIMARY_CONNECT_TIMEOUT_S = 1.5
PRIMARY_READ_TIMEOUT_S = 4.0


class _ShortReadAudioStream(_openai_tts.AudioChunkedStream):
    """The plugin's raw-audio stream with a caller-chosen read timeout.

    ``_run`` is a copy of ``AudioChunkedStream._run`` of livekit-plugins-openai
    1.6.9 with ONLY the request ``timeout`` changed (read instead of 30 s). A
    unit test pins the timeout value actually sent, so a plugin upgrade that
    changes the method is noticed.
    """

    def __init__(self, *, read_timeout: float, **kwargs):
        super().__init__(**kwargs)
        self._read_timeout = read_timeout

    async def _run(self, output_emitter) -> None:
        oai_stream = self._tts._client.audio.speech.with_streaming_response.create(
            input=self.input_text,
            model=self._opts.model,
            voice=self._opts.voice,
            response_format=self._opts.response_format,  # type: ignore
            speed=self._opts.speed,
            instructions=self._opts.instructions or _openai_sdk.omit,
            stream_format="audio",
            timeout=httpx.Timeout(
                self._read_timeout, connect=self._conn_options.timeout
            ),
        )
        try:
            async with oai_stream as stream:
                output_emitter.initialize(
                    request_id=stream.request_id or "",
                    sample_rate=_openai_tts.SAMPLE_RATE,
                    num_channels=_openai_tts.NUM_CHANNELS,
                    mime_type=f"audio/{self._opts.response_format}",
                )
                async for data in stream.iter_bytes():
                    output_emitter.push(data)
            output_emitter.flush()
        except _openai_sdk.APITimeoutError:
            raise APITimeoutError() from None
        except _openai_sdk.APIStatusError as e:
            raise APIStatusError(
                e.message, status_code=e.status_code, request_id=e.request_id, body=e.body
            ) from None
        except Exception as e:
            raise APIConnectionError() from e


class VietnameseNormalizingTTS(openai.TTS):
    """TTS that normalizes Vietnamese text (acronym spelling) before synthesis."""

    def __init__(
        self,
        *args,
        en_voice: bool = False,
        connect_timeout: float | None = None,
        read_timeout: float | None = None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._en_voice = en_voice
        self._connect_timeout = connect_timeout
        self._read_timeout = read_timeout

    def synthesize(
        self,
        text: str,
        *,
        conn_options=DEFAULT_API_CONNECT_OPTIONS,
    ):
        if self._connect_timeout is not None:
            conn_options = dataclasses.replace(
                conn_options,
                timeout=min(conn_options.timeout, self._connect_timeout),
            )
        normalized = normalize_vietnamese_tts_text(text, en_voice=self._en_voice)
        if self._read_timeout is None or self._opts.model not in _openai_tts.AUDIO_STREAM_MODELS:
            return super().synthesize(normalized, conn_options=conn_options)
        return _ShortReadAudioStream(
            tts=self,
            input_text=normalized,
            conn_options=conn_options,
            read_timeout=self._read_timeout,
        )


def build_tts(settings: Settings, language: str | None = None) -> _lk_tts.TTS:
    """Build the TTS plugin for the session language (falls back to settings).

    Vietnamese with ``tts_vi_fallback_base_url`` set returns a FallbackAdapter:
    VieNeu (``tts_vi_base_url``) first, gTTS (the fallback URL) when it fails.
    """
    lang = (language or settings.language or "en").lower()
    tts_cls = openai.TTS
    extra = {}
    _log_tts_choice(settings, lang)
    if lang == "vi":
        base_url = settings.tts_vi_base_url
        api_key = settings.tts_vi_api_key or "local"
        model = settings.tts_vi_model
        voice = settings.tts_vi_voice
        tts_cls = VietnameseNormalizingTTS
        extra["en_voice"] = settings.tts_vi_en_voice
        if settings.tts_vi_fallback_base_url:
            return _build_vi_with_fallback(settings, api_key)
    else:
        base_url = settings.tts_base_url
        # The openai plugin rejects an empty key at construction; fall back to a
        # placeholder so the worker still builds when KOKORO_API_KEY is unset.
        api_key = settings.kokoro_api_key or "local"
        model = settings.tts_model
        voice = settings.tts_voice
    return tts_cls(
        model=model,
        voice=voice,
        base_url=base_url,
        api_key=api_key,
        response_format=settings.tts_response_format,
        **extra,
    )


def _build_vi_with_fallback(settings: Settings, api_key: str) -> _lk_tts.FallbackAdapter:
    """VieNeu (plain text, own voice) first, gTTS (``<en>`` tags) second.

    Both speak 24 kHz mono WAV, so the adapter never resamples. The WAV the
    plugin decodes arrives incrementally (VieNeu streams), so the shared
    ``tts_response_format`` stays.
    """
    primary = VietnameseNormalizingTTS(
        model=settings.tts_vi_model,
        voice=settings.tts_vi_voice,
        base_url=settings.tts_vi_base_url,
        api_key=api_key,
        response_format=settings.tts_response_format,
        en_voice=settings.tts_vi_primary_en_voice,
        connect_timeout=PRIMARY_CONNECT_TIMEOUT_S,
        read_timeout=PRIMARY_READ_TIMEOUT_S,
    )
    fallback = VietnameseNormalizingTTS(
        model=settings.tts_vi_fallback_model,
        voice=settings.tts_vi_fallback_voice or settings.tts_vi_voice,
        base_url=settings.tts_vi_fallback_base_url,
        api_key=api_key,
        response_format=settings.tts_response_format,
        en_voice=settings.tts_vi_en_voice,
    )
    adapter = _lk_tts.FallbackAdapter([primary, fallback], max_retry_per_tts=0)
    names = {id(primary): _engine_label(settings.tts_vi_base_url, settings.tts_vi_model),
             id(fallback): _engine_label(settings.tts_vi_fallback_base_url, settings.tts_vi_fallback_model)}

    def _on_availability(event) -> None:
        # issue #81: say which engine speaks from now on, so a different voice can be traced in the logs
        name = names.get(id(event.tts), "?")
        if event.available:
            logger.info("Vietnamese TTS: %s is available again (primary voice back)", name)
        else:
            logger.warning("Vietnamese TTS: %s failed, the session now speaks with the fallback voice", name)

    adapter.on("tts_availability_changed", _on_availability)
    return adapter


def _engine_label(base_url: str, model: str) -> str:
    """``host/model`` of a TTS engine for logs and /health (never a key)."""
    return f"{urlsplit(base_url).netloc or base_url}/{model}"


def describe_tts(settings: Settings) -> dict[str, dict[str, str | None]]:
    """The configured TTS engines and voices per language (worker /health, issue #81)."""
    vi_fallback = settings.tts_vi_fallback_base_url
    return {
        "en": {"primary": _engine_label(settings.tts_base_url, settings.tts_model), "voice": settings.tts_voice,
               "fallback": None},
        "vi": {"primary": _engine_label(settings.tts_vi_base_url, settings.tts_vi_model), "voice": settings.tts_vi_voice,
               "fallback": _engine_label(vi_fallback, settings.tts_vi_fallback_model) if vi_fallback else None},
    }


def _log_tts_choice(settings: Settings, lang: str) -> None:
    """One line per built session TTS (issue #81): engine, voice and fallback of the session language."""
    d = describe_tts(settings)["vi" if lang == "vi" else "en"]
    logger.info("TTS (%s session): %s voice=%s, fallback %s", lang, d["primary"], d["voice"], d["fallback"] or "none")
