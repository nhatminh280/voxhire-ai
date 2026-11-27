"""Chống đổi nghĩa của lớp sửa lỗi ASR: mã vi phạm, định vị chữ gốc, và danh sách từ tiếng Việt.

Danh sách từ (CC BY-SA 4.0) không nằm trong git: `scripts/fetch_vi_words.py` tải lúc build image. Thiếu file thì
`is_vi_word` luôn False, tức lớp 2 chỉ chạy với chữ Latin (không bao giờ thay chữ Việt).
"""
import logging
import os
import re
import unicodedata
from functools import cache
from pathlib import Path

from app.asr_fix import rules
from app.orchestrator.utterance import words
from app.text_vi import contains_phrase, fold, has_vietnamese_marks

logger = logging.getLogger(__name__)

# Image Docker đặt file ngoài app/ (để lớp tải được cache): ASR_FIX_VI_WORDS (Claude chọn); máy dev dùng đường mặc định.
WORDS_PATH = Path(os.environ.get("ASR_FIX_VI_WORDS") or Path(__file__).parent / "data" / "vi_words.txt")


def _nfc_lower(text: str) -> str:
    return unicodedata.normalize("NFC", text).lower()


@cache
def _load() -> frozenset[str] | None:
    """Nạp danh sách một lần; None khi file thiếu (cảnh báo đúng một lần)."""
    try:
        lines = WORDS_PATH.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):  # file thiếu hoặc hỏng (UnicodeDecodeError là ValueError): như thiếu
        logger.warning("asr fix: vi word list missing, layer 2 Latin-only")
        return None
    return frozenset(w for w in (_nfc_lower(line).strip() for line in lines) if w)


def vi_words_available() -> bool:
    """Có danh sách từ tiếng Việt để kiểm hay không."""
    return _load() is not None


def is_vi_word(span: str) -> bool:
    """`span` (NFC, chữ thường) là một từ/cụm có trong danh sách; thiếu file thì False."""
    vocab = _load()
    return vocab is not None and _nfc_lower(span).strip() in vocab


def _has_number(text: str) -> bool:
    """Có chữ số hoặc chữ chỉ số; text không dấu thì so bỏ dấu (như contains_phrase)."""
    if any(ch.isdigit() for ch in text):
        return True
    toks = words(text) if has_vietnamese_marks(text) else words(fold(text))
    numbers = rules.NUMBER_WORDS if has_vietnamese_marks(text) else {fold(w) for w in rules.NUMBER_WORDS}
    return any(t in numbers for t in toks)


def violation(original: str, replacement: str) -> str | None:
    """Mã vi phạm đầu tiên của thay thế `original` -> `replacement`, hoặc None nếu hợp lệ."""
    if not original.strip() or not replacement.strip():
        return "empty"
    if unicodedata.normalize("NFC", original) == unicodedata.normalize("NFC", replacement):
        return "same"
    if max(len(words(original)), len(words(replacement))) > rules.MAX_WORDS:
        return "too_many_words"
    if any(contains_phrase(t, rules.NEGATIONS) for t in (original, replacement)):
        return "negation"
    if any(_has_number(t) for t in (original, replacement)):
        return "number"
    return None


def locate(text: str, original: str) -> tuple[int, int] | None:
    """Vị trí ký tự của `original` khi nó xuất hiện đúng một lần, trọn chữ, không phân biệt hoa thường."""
    original = unicodedata.normalize("NFC", original).strip()
    if not original:
        return None
    # Lookahead để đếm cả các lần khớp chồng nhau ("a a" trong "a a a" là hai lần, nên không đủ chắc).
    pattern = re.compile(rf"(?<!\w)(?=({re.escape(original)})(?!\w))", re.IGNORECASE)
    found = [m.span(1) for m in pattern.finditer(text)]
    return found[0] if len(found) == 1 else None
