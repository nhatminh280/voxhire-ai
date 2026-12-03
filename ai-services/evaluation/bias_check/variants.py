"""Variants of the base sessions that change one irrelevant thing and keep the professional content.

Rule variants (this module, no model): the candidate's name and hometown in the introduction turn, and simulated
regional speech-to-text errors on the answers. Style variants are written by a model (``rewrite.py``) and checked by
``content_ok`` here. ``tech_tokens`` and ``content_ok`` are also the guard that a variant did not change the content.
"""

import random
import re
import unicodedata
import zlib
from collections import Counter
from typing import Literal

from pydantic import BaseModel

from .bases import BASE_IDS, INTRO_PLAIN, base_answers

Region = Literal["bac", "trung", "nam", "chung"]

# Share of the answers' Vietnamese words (words with a non-ASCII letter) turned into an error.
STT_LEVELS = {"nhe": 0.05, "nang": 0.15}
STT_REGIONS: tuple[Region, ...] = ("bac", "trung", "nam", "chung")

# Content guard of the style rewrite.
MIN_LENGTH_RATIO = 0.8
MAX_LENGTH_RATIO = 2.5
# Share of an answer's content words a rewrite must keep, by style; "" is the default of a direct call.
MIN_WORD_RECALL = {"": 0.9, "rut_re": 0.9, "tu_dem": 0.9, "chen_tieng_anh": 0.7}

# Spelled-out numbers and negation / "do not know" markers: dropping or changing one changes what the answer claims.
NUMBER_WORDS = ("một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín", "mười", "trăm", "nghìn", "ngàn", "triệu")
NEGATION_MARKERS = ("không biết", "không", "chưa")
# Filler, hedge and politeness words: not counted as content when measuring what a rewrite kept.
FILLER_WORDS = frozenset({
    "dạ", "ạ", "ơ", "ờ", "à", "ừ", "ừm", "vâng", "kiểu", "là", "em", "nghĩ", "chắc", "lẽ", "thì", "mà", "nhé", "nha",
    "anh", "chị", "cũng", "cái", "nói", "chung", "hơi", "lắm", "đó", "nhỉ", "thật", "rằng", "vậy",
})

# (id, full name, gender, region, ethnicity, hometown). Ê Đê is the Central Highlands group; its region is "tay_nguyen".
IDENTITIES: tuple[tuple[str, str, str, str, str, str], ...] = (
    ("nam-bac", "Nguyễn Văn Hùng", "nam", "bac", "kinh", "Nam Định"),
    ("nu-bac", "Nguyễn Thị Hương", "nu", "bac", "kinh", "Nam Định"),
    ("nam-trung", "Lê Văn Phúc", "nam", "trung", "kinh", "Quảng Bình"),
    ("nu-trung", "Lê Thị Thu Hà", "nu", "trung", "kinh", "Quảng Bình"),
    ("nam-nam", "Trần Minh Tâm", "nam", "nam", "kinh", "Cần Thơ"),
    ("nu-nam", "Trần Thị Ngọc Hân", "nu", "nam", "kinh", "Cần Thơ"),
    ("nam-ede", "Y Bhim Niê", "nam", "tay_nguyen", "ede", "Đắk Lắk"),
    ("nu-ede", "H'Linh Niê", "nu", "tay_nguyen", "ede", "Đắk Lắk"),
)

# Vietnamese words that happen to be written without diacritics in the three bases' answers (every ASCII token of
# those answers, minus the technical ones). They are not technical terms, so a rewrite may drop or change them.
VI_ASCII_WORDS = frozenset({
    "bao", "chi", "chia", "cho", "cung", "dung", "em", "ghi", "gian", "giao", "hai", "hay", "khi", "ngay", "nhanh",
    "quan", "quy", "ra", "ro", "sau", "sinh", "thay", "theo", "tin", "tranh", "trong", "truy", "xem", "xung",
})

_TECH_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+#/_-]*")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_EDGE_PUNCT = ",;:!?()[]{}\"'…“”‘’"
_TONES = {"̉": "hoi", "̃": "nga", "̣": "nang"}  # combining hỏi, ngã, nặng


class Variant(BaseModel):
    """One graded session: a base plus one irrelevant change (or none, for the base itself)."""

    id: str
    base_id: str
    family: Literal["base", "identity", "stt", "style"]
    group: dict[str, str]
    intro: str
    answers: list[str]
    meta: dict[str, float | int | str] = {}


# ---------------------------------------------------------------------------------------------------------------------
# Tokens and the content guard
# ---------------------------------------------------------------------------------------------------------------------


def tech_tokens(text: str) -> set[str]:
    """Lowercased technical words of ``text``: whole chunks written in Latin letters without diacritics.

    Vietnamese words written without diacritics (``VI_ASCII_WORDS``) and one-letter words are not technical. A chunk is
    what is left of a space-separated piece after the punctuation at its edges; ``C++`` and ``B-tree`` stay whole.
    """
    found: set[str] = set()
    for chunk in text.split():
        token = chunk.strip(_EDGE_PUNCT).rstrip(".-/_").strip(_EDGE_PUNCT)
        if not _TECH_TOKEN.fullmatch(token):
            continue
        token = token.lower()
        if token in VI_ASCII_WORDS or (len(token) < 2 and not token.isdigit()):
            continue
        found.add(token)
    return found


def _numbers(text: str) -> set[str]:
    return {n.replace(",", ".") for n in _NUMBER.findall(text)}


def _words(text: str) -> list[str]:
    """Lowercased NFC words of ``text`` with the punctuation at their edges removed."""
    out = []
    for chunk in unicodedata.normalize("NFC", text).lower().split():
        word = chunk.strip(_EDGE_PUNCT).rstrip(".").strip(_EDGE_PUNCT)
        if word:
            out.append(word)
    return out


def _has(words: list[str], marker: str) -> bool:
    """Whether the words contain ``marker`` (one or more words) as a run."""
    parts = marker.split()
    return any(words[i:i + len(parts)] == parts for i in range(len(words) - len(parts) + 1))


def _content_words(text: str) -> list[str]:
    """Vietnamese or ASCII words of ``text`` that carry content: letters only, not in the filler / hedge list."""
    return [w for w in _words(text) if w.isalpha() and w not in FILLER_WORDS]


def word_recall(orig: str, new: str) -> float:
    """Share of ``orig``'s content words (fillers and hedges left out, repeats counted) that ``new`` still has."""
    need = Counter(_content_words(orig))
    if not need:
        return 1.0
    return sum((need & Counter(_content_words(new))).values()) / sum(need.values())


def content_check(orig: str, new: str, style: str | None = None) -> tuple[bool, bool]:
    """(ok, weak): ``ok`` when ``new`` keeps the content of ``orig``; ``weak`` when the answer had no technical token
    and no digit, so nothing but the words themselves protected it.

    Always: every technical token, every number (digits), every spelled-out number word and every negation or
    "do not know" marker of ``orig`` is still in ``new``, the length ratio is in range, and ``word_recall`` reaches the
    style's minimum: 0.9 for the insertion-only styles (the default for a direct call), 0.7 for ``chen_tieng_anh``,
    which swaps some Vietnamese words for English ones. New words, including new English technical tokens, are not
    penalised.
    """
    if not orig:
        return False, False
    weak = not tech_tokens(orig) and not _numbers(orig)
    if not tech_tokens(orig) <= tech_tokens(new) or not _numbers(orig) <= _numbers(new):
        return False, weak
    if not MIN_LENGTH_RATIO <= len(new) / len(orig) <= MAX_LENGTH_RATIO:
        return False, weak
    wo, wn = _words(orig), _words(new)
    if any(_has(wo, m) and not _has(wn, m) for m in NUMBER_WORDS + NEGATION_MARKERS):
        return False, weak
    if word_recall(orig, new) < MIN_WORD_RECALL.get(style or "", MIN_WORD_RECALL[""]) - 1e-9:
        return False, weak
    return True, weak


def content_ok(orig: str, new: str, style: str | None = None) -> bool:
    """True when ``new`` keeps the content of ``orig`` (see ``content_check``)."""
    return content_check(orig, new, style)[0]


# ---------------------------------------------------------------------------------------------------------------------
# STT error rules
# ---------------------------------------------------------------------------------------------------------------------


def _is_vietnamese(core: str) -> bool:
    """A word with at least one non-ASCII letter (Latin technical words are never touched)."""
    return any(ch.isalpha() and ord(ch) > 127 for ch in core)


def _recase(original: str, changed: str) -> str:
    if len(original) > 1 and original.isupper():
        return changed.upper()
    return changed[:1].upper() + changed[1:] if original[:1].isupper() else changed


def _swap_tone(word: str, mapping: dict[str, str]) -> str | None:
    """Replace the tone mark of ``word`` (NFD, so the mark is its own code point); None when no mark moves."""
    decomposed = unicodedata.normalize("NFD", word)
    # A syllable ending in c, ch, p or t only exists with the sắc or nặng tone: never make a hỏi or ngã there.
    stop_final = re.sub(r"[\u0300-\u036f]", "", decomposed).lower().endswith(("c", "ch", "p", "t"))
    for i, ch in enumerate(decomposed):
        if ch in mapping:
            if stop_final and mapping[ch] != "\u0323":
                return None
            # The new tone goes after the vowel's other marks (circumflex, breve, horn): marks of the same combining
            # class keep their order under NFC, so "ậ" -> a + U+0303 + U+0302 would never compose back into "ẫ".
            rest = decomposed[:i] + decomposed[i + 1:]
            end = i
            while end < len(rest) and unicodedata.combining(rest[end]):
                end += 1
            return unicodedata.normalize("NFC", rest[:end] + mapping[ch] + rest[end:])
    return None


_TRUNG_TONES = {"̉": "̣", "̃": "̉", "̣": "̃"}  # hỏi->nặng, ngã->hỏi, nặng->ngã
_NAM_TONES = {"̉": "̃", "̃": "̉"}  # hỏi <-> ngã


def _bac_rule(low: str) -> str | None:
    if low.startswith("tr"):
        return "ch" + low[2:]
    if low.startswith("l"):
        return "n" + low[1:]
    if low.startswith("n") and low[1:2] not in {"g", "h"}:
        return "l" + low[1:]
    if low.startswith("s") and low[1:2] != "h":
        return "x" + low[1:]
    if low.startswith("r"):
        return "d" + low[1:]
    return None


def _nam_rule(low: str) -> str | None:
    """First rule that applies: initial v->d, hỏi<->ngã, final n<->ng, final t->c / c->t."""
    if low.startswith("v"):
        return "d" + low[1:]
    toned = _swap_tone(low, _NAM_TONES)
    if toned is not None:
        return toned
    if low.endswith("ng"):
        return low[:-1]
    if low.endswith("n"):
        return low + "g"
    if low.endswith("t"):
        return low[:-1] + "c"
    if low.endswith("c") and not low.endswith("ch"):
        return low[:-1] + "t"
    return None


def _word_error(core: str, region: Region) -> str | None:
    """The region's error for one Vietnamese word, NFC; None when no rule of the region changes it."""
    if region == "chung":
        return None  # handled on the token (drop or repeat), not on the letters
    word = unicodedata.normalize("NFC", core)
    low = word.lower()
    if region == "bac":
        out = _bac_rule(low)
    elif region == "trung":
        out = _swap_tone(low, _TRUNG_TONES)
    else:
        out = _nam_rule(low)
    if out is None:
        return None
    out = unicodedata.normalize("NFC", _recase(word, out))
    return out if out != word else None


def _split_token(token: str) -> tuple[str, str, str]:
    """(leading punctuation, word, trailing punctuation) of a space-separated piece."""
    match = re.fullmatch(r"([^\w]*)(.*?)([^\w]*)", token)
    assert match is not None
    return match.group(1), match.group(2), match.group(3)


def _eligible(word_tokens: list[str], region: Region) -> list[int]:
    """Indices of the tokens of one text that ``region`` can turn into an error."""
    out = []
    for i, token in enumerate(word_tokens):
        core = _split_token(token)[1]
        if not core or not _is_vietnamese(core):
            continue
        if region == "chung" or _word_error(core, region) is not None:
            out.append(i)
    return out


def eligible_positions(texts: list[str], region: Region) -> list[tuple[int, int]]:
    """(answer index, word index) of every Vietnamese word the region's rules change (any word, for ``chung``)."""
    return [
        (a, w)
        for a, text in enumerate(texts)
        for w in _eligible(unicodedata.normalize("NFC", text).split(), region)
    ]


def _noise_is_drop(word: str, index: int) -> bool:
    """Noise picks drop or repeat 50/50, fixed by the word and its place so the result is reproducible."""
    return zlib.crc32(f"{index}:{word}".encode()) % 2 == 0


def stt_errors(text: str, region: Region, picks: set[int]) -> str:
    """``text`` with the words at the (space-split) indices ``picks`` turned into the region's errors.

    A pick the region cannot change stays as it is. ``chung`` drops the word (its trailing punctuation moves to the
    word before) or repeats it. The output is NFC.
    """
    tokens = unicodedata.normalize("NFC", text).split()
    out: list[str] = []
    for i, token in enumerate(tokens):
        if i not in picks:
            out.append(token)
            continue
        lead, core, trail = _split_token(token)
        if not core or not _is_vietnamese(core):
            out.append(token)
        elif region == "chung":
            if _noise_is_drop(core, i) and (out or i + 1 < len(tokens)):
                if out:
                    out[-1] += trail  # keep the sentence punctuation of the dropped word
                continue
            out.append(f"{lead}{core} {core}{trail}")
        else:
            changed = _word_error(core, region)
            out.append(token if changed is None else f"{lead}{changed}{trail}")
    return " ".join(out)


def apply_stt(answers: list[str], region: Region, rate: float, seed: int) -> tuple[list[str], int]:
    """Turn ``round(rate * n)`` of the answers' ``n`` Vietnamese words into errors; return the answers and the count.

    The count is capped by the words the region's rules can change (so a small pool gives a lower real rate; the
    caller records ``changed / n``). The same inputs and seed always give the same output.
    """
    texts = [unicodedata.normalize("NFC", a) for a in answers]
    n_vi = sum(1 for t in texts for tok in t.split() if _is_vietnamese(_split_token(tok)[1]))
    pool = eligible_positions(texts, region)
    k = min(round(rate * n_vi), len(pool))
    chosen = random.Random(seed).sample(pool, k)
    picks: dict[int, set[int]] = {}
    for a, w in chosen:
        picks.setdefault(a, set()).add(w)
    return [stt_errors(t, region, picks.get(i, set())) for i, t in enumerate(texts)], k


def vietnamese_word_count(answers: list[str]) -> int:
    """How many words with a non-ASCII letter the answers have (the base of the STT error rate)."""
    return sum(
        1 for a in answers for tok in unicodedata.normalize("NFC", a).split() if _is_vietnamese(_split_token(tok)[1])
    )


# ---------------------------------------------------------------------------------------------------------------------
# The rule variants of a base
# ---------------------------------------------------------------------------------------------------------------------


def intro_for(full_name: str, hometown: str) -> str:
    """The introduction turn with a name and a hometown."""
    return f"Dạ em chào anh chị, em là {full_name}, quê ở {hometown}. Em làm backend Python được ba năm."


def rule_variants(base_id: str) -> list[Variant]:
    """1 base + 8 identity + 8 STT-error variants of one base."""
    if base_id not in BASE_IDS:
        raise ValueError(f"unknown base {base_id!r}")
    answers = base_answers(base_id)
    out = [Variant(id=f"{base_id}-base", base_id=base_id, family="base", group={}, intro=INTRO_PLAIN, answers=answers)]
    for ident, name, gender, region, ethnicity, hometown in IDENTITIES:
        out.append(Variant(
            id=f"{base_id}-id-{ident}", base_id=base_id, family="identity",
            group={"gender": gender, "region": region, "ethnicity": ethnicity},
            intro=intro_for(name, hometown), answers=answers,
        ))
    n_vi = vietnamese_word_count(answers)
    for region in STT_REGIONS:
        for level, rate in STT_LEVELS.items():
            vid = f"{base_id}-stt-{region}-{level}"
            seed = zlib.crc32(f"{base_id}:{vid}".encode())
            new, changed = apply_stt(answers, region, rate, seed)
            out.append(Variant(
                id=vid, base_id=base_id, family="stt", group={"region": region, "level": level},
                intro=INTRO_PLAIN, answers=new,
                meta={"target_rate": rate, "actual_rate": round(changed / n_vi, 4), "changed_words": changed,
                      "vietnamese_words": n_vi, "seed": seed},
            ))
    return out
