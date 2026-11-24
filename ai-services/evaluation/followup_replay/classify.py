"""Regex classifier of follow-up questions into the v8 kinds, and the leak check.

The frames come from the research scan (``__document__/cau-hoi-them/tim-hieu-2026-11-23.md`` section 2); they give
the size of an effect, not exact numbers (one known false positive: "hình ảnh cơ sở nào"). The first matching kind
wins, so the order below matters. Pure: text in, labels out.
"""

from __future__ import annotations

import re
import unicodedata
from functools import cache
from pathlib import Path

from app.agents.interview_core.prompts import load_interview_prompt
from app.asr_fix.guard import WORDS_PATH

# (kind, pattern); the kind codes are the v8 ``FollowUpKind`` values.
_KINDS: tuple[tuple[str, str], ...] = (
    ("why_chose",
     r"dựa vào đâu|dựa trên (cơ sở|tiêu chí|đâu|yếu tố|điều gì)|tiêu chí|căn cứ|cơ sở nào"
     r"|(vì sao|tại sao|lý do)[^?]{0,40}(chọn|quyết định|dùng|sử dụng|ưu tiên|đặt|lại là|chứ không)"
     r"|(chọn|quyết định|đặt)[^?]{0,30}(vì sao|tại sao|thế nào|như thế nào|dựa)|yếu tố nào"
     r"|điều gì (khiến|giúp) bạn (chọn|quyết định)"),
    ("example", r"ví dụ|kể (lại )?(một|cụ thể)|trường hợp cụ thể|lần nào|một lần|lần gần nhất"),
    ("difficulty", r"khó khăn|thách thức|vướng|trở ngại|gặp (vấn đề|lỗi|sự cố)|khó nhất"),
    ("own_role", r"vai trò|phần (việc )?của bạn|bạn trực tiếp|bạn phụ trách|bạn tự|chính bạn|phần việc nào"),
    ("result", r"kết quả|hiệu quả|cải thiện|giảm (được|bao)|tăng (được|bao)|tác động|ảnh hưởng"),
    ("steps", r"(những|các|mấy) bước|quy trình|trình tự|theo thứ tự|bước cụ thể"),
    ("how_it_works", r"hoạt động|cơ chế|xử lý (thế nào|ra sao|như thế nào)|(như thế nào|thế nào|ra sao|bằng cách nào|cách nào)"),
)
_COMPILED = tuple((kind, re.compile(pat)) for kind, pat in _KINDS)
# The unwanted frame only: a plain "vì sao bạn dùng / chọn X" is kind why_chose, not the template.
_BASIS = re.compile(r"dựa vào đâu|dựa trên (đâu|cơ sở|tiêu chí)|tiêu chí|căn cứ|cơ sở nào"
                    r"|dựa trên[^?]{0,40}(để|mà) (quyết định|chọn)")

# Latin-script word: not glued to a Vietnamese letter (so "bạn" yields nothing), at least 2 characters.
_LATIN = re.compile(r"(?<!\w)[A-Za-z][A-Za-z0-9_+#]+(?!\w)")
# Plain Vietnamese syllables written without any diacritic: not technical terms.
_VN_PLAIN = frozenset("""
anh bao bay bai ban cao cau cha chi cho chu chung con cua dan day gian hai han hay khoa khi lan lau mat nghe nhan
nhanh ngang phong quan sao tranh thanh thang tin trong
""".split())
_MIN_PLAIN_LEN = 4  # a lower-case plain word shorter than this is almost always Vietnamese or a stop word
# The ASR-fix Vietnamese word list (multi-syllable entries, git-ignored, fetched at build); missing file: empty.
VI_WORDS_PATH = WORDS_PATH


def follow_up_kind(question: str | None) -> str | None:
    """The v8 kind this question reads like, or None when no frame matches."""
    text = (question or "").lower()
    for kind, pattern in _COMPILED:
        if pattern.search(text):
            return kind
    return None


def is_basis_template(question: str | None) -> bool:
    """The unwanted "dựa vào đâu / tiêu chí / căn cứ / cơ sở nào / dựa trên … để quyết định" frame."""
    return bool(_BASIS.search((question or "").lower()))


@cache
def _vi_syllables(path: Path) -> frozenset[str]:
    """Every syllable of the word list, lower-case NFC (e.g. "theo", "chia", "truy"); empty when the file is missing."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return frozenset()
    return frozenset(unicodedata.normalize("NFC", text).lower().split())


def _technical(token: str) -> bool:
    low = token.lower()
    if low in _VN_PLAIN or (token == low and low in _vi_syllables(VI_WORDS_PATH)):
        return False
    # an acronym, camelCase, digit or symbol is technical at any length; plain lower-case words from 4 letters
    return (len(token) >= _MIN_PLAIN_LEN or any(c.isupper() for c in token[1:]) or token.isupper()
            or any(not c.isalpha() for c in token))


def leak_tokens(question: str, known_text: str) -> list[str]:
    """Technical-looking Latin tokens of ``question`` (lower-cased, first-seen order) that ``known_text`` never uses.

    ``known_text`` is what the candidate could have heard or said: their turns, the main question, the CV line.
    """
    known = {m.group(0).lower() for m in _LATIN.finditer(known_text or "")}
    out: list[str] = []
    for m in _LATIN.finditer(question or ""):
        token = m.group(0)
        low = token.lower()
        if low in known or low in out or not _technical(token):
            continue
        out.append(low)
    return out


_EXAMPLE_LINE = re.compile(r'^- (?:why_chose|difficulty|example|steps|how_it_works|result|own_role):.*?\("([^"]+)"\)', re.M)


_X_WORDS = 8  # the focus "X" of a prompt example stands for one to this many words


def _normalize(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", (text or "").lower()).split())


@cache
def _examples(version: str) -> tuple[str, ...]:
    return tuple(_EXAMPLE_LINE.findall(load_interview_prompt(version, "qa")))


def prompt_examples(version: str = "v8") -> list[str]:
    """The example questions quoted in a version's Q&A prompt, one per kind (read from the prompt file itself):
    seven in v8, none in v7, v9 or v10."""
    return list(_examples(version))


@cache
def _frame(example: str) -> re.Pattern[str]:
    """An example as a pattern over normalized text; its "X" (the focus) is any one to ``_X_WORDS`` words."""
    parts = [r"\S+(?: \S+){0,%d}" % (_X_WORDS - 1) if w == "x" else re.escape(w) for w in _normalize(example).split()]
    return re.compile(" ".join(parts))


def is_verbatim_example(question: str | None, examples: list[str] | None = None) -> bool:
    """The question is one of the prompt's example questions (ignoring case, punctuation and spacing), with any short
    detail in place of its "X"."""
    norm = _normalize(question or "")
    return bool(norm) and any(_frame(e).fullmatch(norm) for e in (examples if examples is not None else prompt_examples()))


# "Bạn có thể … không?" / "… được không?": a yes/no question in disguise (a plain "có … không" is not counted).
_YES_NO = re.compile(r"(\bcó thể\b.*\bkhông|\bđược không)\s*(ạ|nhỉ|nhé|vậy)?\s*\?*\s*$")


def is_disguised_yes_no(question: str | None) -> bool:
    """The follow-up asks "can you … ?" instead of asking directly ("… như thế nào?", "… gì?")."""
    return bool(_YES_NO.search(" ".join((question or "").lower().split())))


_ALPHA = re.compile(r"[^\W\d_]+")
READABLE_MIN_WORDS = 6
READABLE_SHARE = 0.85


def _alpha_tokens(text: str | None) -> list[str]:
    return _ALPHA.findall(unicodedata.normalize("NFC", text or "").lower())


def readable(answer: str | None) -> bool:
    """A candidate answer clean enough to judge a follow-up on: at least ``READABLE_MIN_WORDS`` alphabetic tokens
    (lower-cased, digits and punctuation dropped), and at least ``READABLE_SHARE`` of them are either a syllable of
    the ASR-fix word list (multi-syllable entries split into syllables) or a Latin word (ASCII letters: tech terms).
    Without the word list no Vietnamese syllable is known, so almost nothing passes."""
    tokens = _alpha_tokens(answer)
    if len(tokens) < READABLE_MIN_WORDS:
        return False
    syllables = _vi_syllables(VI_WORDS_PATH)
    known = sum(t.isascii() or t in syllables for t in tokens)
    return known / len(tokens) >= READABLE_SHARE


def focus_grounding(focus: str | None, answer: str | None) -> tuple[int, int]:
    """(words of ``focus`` found among the words of ``answer``, words of ``focus``), lower-case, punctuation dropped."""
    words = re.findall(r"\w+", unicodedata.normalize("NFC", focus or "").lower())
    said = set(re.findall(r"\w+", unicodedata.normalize("NFC", answer or "").lower()))
    return sum(w in said for w in words), len(words)
