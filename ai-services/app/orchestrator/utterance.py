"""R1: pure input gate: STT hallucinations (blocklist) and filler-only turns."""

from __future__ import annotations

import re
import unicodedata

# (Claude chọn) khớp cụm viết lại tại đây, không import từ lõi phỏng vấn: một test giữ ranh giới orchestrator -> lõi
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
_MARKS = frozenset("̛̣̀́̉̃̂̆")  # dấu thanh và dấu mũ/móc/trăng của tiếng Việt


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text).lower()


def _fold(text: str) -> str:
    nfd = unicodedata.normalize("NFD", _nfc(text).replace("đ", "d"))
    return unicodedata.normalize("NFC", "".join(c for c in nfd if not unicodedata.combining(c)))


def _has(hay: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", hay) is not None


def is_hallucination(text: str) -> bool:
    """True when ``text`` contains a known STT-invented phrase."""
    nfd = unicodedata.normalize("NFD", _nfc(text))
    if "đ" in nfd or any(c in _MARKS for c in nfd):  # có dấu: khớp nguyên dấu
        hay = _nfc(text)
        return any(_has(hay, _nfc(p)) for p in HALLUCINATIONS)
    hay = _fold(text)  # gõ không dấu: khớp bỏ dấu
    return any(_has(hay, _fold(p)) for p in HALLUCINATIONS)


def is_unclear(text: str) -> bool:
    """True when ``text`` has no word left, or only filler words."""
    words = _PUNCT.sub(" ", unicodedata.normalize("NFC", text).lower()).split()
    return all(w in FILLERS for w in words)
