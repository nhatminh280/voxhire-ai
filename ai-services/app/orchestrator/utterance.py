"""R1: pure input gate: STT hallucinations (blocklist) and filler-only turns."""

from __future__ import annotations

import re
import unicodedata

from app.text_vi import fold, has_vietnamese_marks  # khớp cụm dùng chung, xem app/text_vi.py

# (Claude chọn) 5 cụm của benchmark STT + họ subscribe/theo dõi; chỉ cụm nhiều chữ, để "cảm ơn" thật không bị chặn
HALLUCINATIONS: tuple[str, ...] = (
    "hãy subscribe cho kênh",
    "hãy đăng ký kênh",
    "nhớ đăng ký kênh",
    "đăng ký kênh để",
    "like và subscribe",
    "ghiền mì gõ",
    "để không bỏ lỡ những video",
    "cảm ơn các bạn đã theo dõi",
    "cảm ơn các bạn đã xem video",
    "hẹn gặp lại các bạn trong video",
)

# (Claude chọn) tiếng đệm; "có/dạ/không/đâu" là câu trả lời thật nên không nằm đây
FILLERS: frozenset[str] = frozenset(
    {"à", "á", "ạ", "ơ", "ờ", "ờm", "ừ", "ừm", "hừm", "hm", "hmm", "um", "uhm", "uh", "ah", "eh", "k"}
)

_PUNCT = re.compile(r"[^\w\s]|_")


# (Claude chọn) cụm khớp phải phủ ít nhất 60% số chữ, để câu thật có chứa cụm không bị chặn
MIN_COVERAGE = 0.6


def words(text: str) -> list[str]:
    """Lower-case words of ``text``, punctuation dropped."""
    return _PUNCT.sub(" ", unicodedata.normalize("NFC", text).lower()).split()


def is_hallucination(text: str) -> bool:
    """True when known STT-invented phrases match and cover >= MIN_COVERAGE of the words."""
    # Có dấu tiếng Việt thì khớp có dấu; không thì khớp bỏ dấu (như text_vi.contains_phrase)
    prep = (lambda t: t) if has_vietnamese_marks(text) else fold
    tokens = words(prep(text))
    covered: set[int] = set()
    for phrase in HALLUCINATIONS:
        ptoks = words(prep(phrase))
        for i in range(len(tokens) - len(ptoks) + 1):
            if tokens[i:i + len(ptoks)] == ptoks:
                covered.update(range(i, i + len(ptoks)))  # hợp các vị trí, cụm chồng nhau không đếm đôi
    return bool(covered) and len(covered) >= MIN_COVERAGE * len(tokens)


def is_unclear(text: str) -> bool:
    """True when ``text`` has no word left, or only filler words."""
    return all(w in FILLERS for w in words(text))
