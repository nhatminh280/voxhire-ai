"""Khoá âm cho lớp 2: đọc chữ (Việt hoặc Anh) bằng `sea_g2p`, gập IPA về một dạng thô để so độ gần âm.

Không LLM, không mạng; `G2P` khởi tạo lười một lần và dùng chung (có khoá, vì G2P không rõ có an toàn luồng).
"""
from __future__ import annotations

import threading
import unicodedata
from collections.abc import Sequence

_g2p = None
_lock = threading.Lock()

# Bảng gập IPA (Claude chọn, điểm xuất phát: chỉnh được, test là hợp đồng). Phụ âm cùng lớp âm về một chữ.
_CONSONANTS = {
    "p": "p", "b": "p", "ɓ": "p",
    "t": "t", "d": "t", "ɗ": "t", "θ": "t", "ð": "t",
    "k": "k", "ɡ": "k", "g": "k", "ɣ": "k", "c": "k", "q": "k", "x": "k",
    "s": "s", "z": "s", "ʃ": "s", "ʒ": "s", "ʂ": "s", "ʐ": "s",
    "f": "f", "v": "f",
    "r": "r", "ɹ": "r", "ɾ": "r", "ɻ": "r",
    "ŋ": "n", "ɲ": "n", "n": "n", "m": "m", "l": "l",
    "j": "i", "w": "u",  # lướt âm gập về nguyên âm gần nhất ("kwi" ~ "kui", "kju" ~ "kiu")
}
# Nguyên âm về a/e/i/o/u.
_VOWELS = {
    "a": "a", "æ": "a", "ɑ": "a", "ɐ": "a", "ʌ": "a", "ə": "a", "ɚ": "ar",
    "e": "e", "ɛ": "e", "ɜ": "e", "ɘ": "e",
    "i": "i", "ɪ": "i", "ᵻ": "i", "y": "i", "ɨ": "i",
    "o": "o", "ɔ": "o", "ɒ": "o", "ɤ": "o",
    "u": "u", "ʊ": "u", "ɯ": "u", "ʉ": "u",
}
_DROP = frozenset("ˈˌːˑ'.-ʔh")  # trọng âm, độ dài, dấu cách âm tiết, tiếng bật thanh, h
_TONE_AFTER = frozenset("aæɑɐʌəɚeɛɘiɪᵻyɨoɔɒɤuʊɯʉ")  # `ɜ` ngay sau nguyên âm là dấu sắc của sea_g2p, không phải nguyên âm


def _get_g2p():
    global _g2p
    if _g2p is None:
        from sea_g2p import G2P  # nạp lười: import app.asr_fix không kéo model

        _g2p = G2P()
    return _g2p


def _fold(ipa: str) -> str:
    """Gập một chuỗi IPA thành khoá: bỏ trọng âm/độ dài/số thanh/dấu kết hợp, gộp lớp âm, bỏ dấu cách, gộp chữ lặp."""
    ipa = "".join(ch for ch in unicodedata.normalize("NFD", ipa) if not unicodedata.combining(ch))
    out: list[str] = []
    prev = ""  # ký tự nguyên âm/phụ âm đứng trước (bỏ qua dấu độ dài) để nhận ra `ɜ` làm dấu thanh
    for ch in ipa:
        if ch in "ːˑ":
            continue
        if ch == "ɜ" and prev in _TONE_AFTER:
            continue
        if ch.isdigit() or ch in _DROP or ch.isspace():
            if ch.isspace():
                prev = ""
            continue
        mapped = _CONSONANTS.get(ch) or _VOWELS.get(ch)
        if mapped is None:
            mapped = ch if ch.isalpha() and ch.isascii() else ""
        for m in mapped:
            if not out or out[-1] != m:
                out.append(m)
        prev = ch
    return "".join(out)


def keys(texts: Sequence[str]) -> list[str]:
    """Khoá âm của từng chữ trong `texts` (cùng thứ tự); một lần `phonemize_batch` cho cả lô."""
    if not texts:
        return []
    with _lock:
        ipas = _get_g2p().phonemize_batch(list(texts))
    return [_fold(i) for i in ipas]


def _levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def similarity(a: str, b: str) -> float:
    """1 - Levenshtein / max(len); hai chuỗi rỗng thì 0 (không có gì để so)."""
    n = max(len(a), len(b))
    return 0.0 if n == 0 else 1.0 - _levenshtein(a, b) / n


# Tên chữ cái tiếng Việt (nguyên văn plan); L/M/N có thêm biến thể "lờ/mờ/nờ".
_LETTERS = {
    "A": "a", "B": "bê", "C": "xê", "D": "đê", "E": "e", "F": "ép", "G": "giê", "H": "hát", "I": "i", "J": "gi",
    "K": "ca", "L": "eo", "M": "em", "N": "en", "O": "o", "P": "pê", "Q": "quy", "R": "rờ", "S": "ét", "T": "tê",
    "U": "u", "V": "vê", "W": "đắp liu", "X": "ích", "Y": "i", "Z": "dét",
}
_LETTER_ALT = {"L": "lờ", "M": "mờ", "N": "nờ"}
MAX_SPELLED = 5


def letter_spellings(term: str) -> list[str]:
    """Cách đọc từng chữ cái của một sigla (toàn chữ hoa A-Z, ≤ 5 chữ cái); thuật ngữ khác thì []."""
    if not (1 <= len(term) <= MAX_SPELLED and all("A" <= c <= "Z" for c in term)):
        return []
    out = [" ".join(_LETTERS[c] for c in term)]
    if any(c in _LETTER_ALT for c in term):
        out.append(" ".join(_LETTER_ALT.get(c, _LETTERS[c]) for c in term))
    return out
