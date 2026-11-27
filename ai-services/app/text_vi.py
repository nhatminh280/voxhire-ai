"""Shared Vietnamese text helpers (no app dependencies).

NFC lowercase, diacritic folding, phrase matching on word boundaries.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

# Combining marks that are Vietnamese tone marks (grave, acute, hook above, tilde, dot below)
# or vowel modifiers (circumflex, breve, horn). Their presence means the input is typed with marks.
_VN_MARKS = frozenset("̛̣̀́̉̃̂̆")


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).lower()


def has_vietnamese_marks(text: str) -> bool:
    """True when ``text`` carries at least one Vietnamese diacritic (or đ)."""
    nfd = unicodedata.normalize("NFD", _norm(text))
    return "đ" in nfd or any(ch in _VN_MARKS for ch in nfd)


def fold(text: str) -> str:
    """Lowercase, strip all diacritics, đ -> d."""
    nfd = unicodedata.normalize("NFD", _norm(text).replace("đ", "d"))
    return unicodedata.normalize("NFC", "".join(ch for ch in nfd if not unicodedata.combining(ch)))


def _has(haystack: str, phrase: str) -> bool:
    """Phrase on word boundaries (letters/digits on either side disqualify the match)."""
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", haystack) is not None


def contains_phrase(text: str, phrases_with_marks: Iterable[str]) -> bool:
    """Whether any phrase occurs in ``text`` on word boundaries.

    Matching is on lowercase NFC text keeping marks; only when ``text`` has no
    Vietnamese mark at all is it matched folded against folded phrases.
    """
    if has_vietnamese_marks(text):
        hay = _norm(text)
        return any(_has(hay, _norm(p)) for p in phrases_with_marks)
    hay = fold(text)
    return any(_has(hay, fold(p)) for p in phrases_with_marks)
