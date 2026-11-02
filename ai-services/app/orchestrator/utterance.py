"""R1: pure input gate: STT hallucinations (blocklist) and filler-only turns."""

from __future__ import annotations

import re
import unicodedata

from app.text_vi import contains_phrase  # khớp cụm dùng chung, xem app/text_vi.py

# (Claude chọn) 5 cụm của benchmark STT + họ subscribe/theo dõi; chỉ cụm nhiều chữ, để "cảm ơn" thật không bị chặn
HALLUCINATIONS: tuple[str, ...] = (
    "hãy subscribe cho kênh",
    "đăng ký kênh",
    "like và subscribe",
    "ghiền mì gõ",
    "để không bỏ lỡ những video",
    "cảm ơn các bạn đã theo dõi",
    "cảm ơn các bạn đã xem",
    "hẹn gặp lại các bạn trong video",
)

# (Claude chọn) tiếng đệm; "có/dạ/không/đâu" là câu trả lời thật nên không nằm đây
FILLERS: frozenset[str] = frozenset(
    {"à", "á", "ạ", "ơ", "ờ", "ờm", "ừ", "ừm", "hừm", "hm", "hmm", "um", "uhm", "uh", "ah", "eh", "k"}
)

_PUNCT = re.compile(r"[^\w\s]|_")


def is_hallucination(text: str) -> bool:
    """True when ``text`` contains a known STT-invented phrase."""
    return contains_phrase(text, HALLUCINATIONS)


def words(text: str) -> list[str]:
    """Lower-case words of ``text``, punctuation dropped."""
    return _PUNCT.sub(" ", unicodedata.normalize("NFC", text).lower()).split()


def is_unclear(text: str) -> bool:
    """True when ``text`` has no word left, or only filler words."""
    return all(w in FILLERS for w in words(text))
