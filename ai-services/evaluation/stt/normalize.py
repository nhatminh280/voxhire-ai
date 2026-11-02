"""Scoring text normalisation: one function shared by every STT system.

Rules: NFC, lowercase, strip punctuation, KEEP Vietnamese tone marks, split on whitespace.
"""
import unicodedata

# Apostrophes are dropped without a space (API's -> apis), not split into two words.
_JOINERS = {"'", "’", "‘", "`"}


def normalize(text: str) -> str:
    """Return the normalised string; words are separated by single spaces."""
    text = unicodedata.normalize("NFC", text).lower()
    out = []
    for ch in text:
        if ch in _JOINERS:
            continue
        cat = unicodedata.category(ch)
        # Keep letters (L), digits (N) and combining marks (M, tone marks that NFC cannot fold).
        out.append(ch if cat[0] in ("L", "N", "M") else " ")
    return " ".join(unicodedata.normalize("NFC", "".join(out)).split())
