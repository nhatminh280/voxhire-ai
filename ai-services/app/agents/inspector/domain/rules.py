"""Fixed Inspector rules: overall score, recommendation, quote matching.

Pure functions only: no LLM, no I/O.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from app.contracts import CompetencyScore, Recommendation
from app.orchestrator.evidence import _norm

# (minimum overall score, recommendation), highest first.
_THRESHOLDS: tuple[tuple[float, Recommendation], ...] = (
    (4.3, Recommendation.strong_hire),
    (3.5, Recommendation.hire),
    (2.8, Recommendation.lean_hire),
    (1.8, Recommendation.no_hire),
)


def overall_from(competencies: Iterable[CompetencyScore]) -> float:
    """Weighted mean over assessed competencies, weights renormalised.

    Unassessed competencies are ignored. If no weight is positive among the
    assessed ones, falls back to a plain mean. Returns 0.0 when nothing was
    assessed.
    """
    assessed = [c for c in competencies if c.assessed]
    if not assessed:
        return 0.0
    total_weight = sum(c.weight for c in assessed)
    if total_weight <= 0:
        return round(sum(c.score for c in assessed) / len(assessed), 2)
    return round(sum(c.score * c.weight for c in assessed) / total_weight, 2)


def recommendation_for(overall: float) -> Recommendation:
    """Map an overall score to a recommendation using the fixed thresholds."""
    for minimum, recommendation in _THRESHOLDS:
        if overall >= minimum:
            return recommendation
    return Recommendation.strong_no_hire


_BRACKETS = re.compile(r"\[[^\]]*\]")
_BRACKET_ELLIPSIS = re.compile(r"\[\s*(?:\.{3,}|\u2026)\s*\]")
_FRAGMENT_SPLIT = re.compile(r"\s/\s|\.{3,}|\u2026")
_MIN_FRAGMENT_WORDS = 3
_MAX_BRACKET_WORDS = 10
_MAX_BRACKET_RATIO = 0.25


def _contains_whole_words(needle: str, haystacks: list[str]) -> bool:
    """True if normalised ``needle`` is a whole-word span of any haystack."""
    pattern = re.compile(r"(?<!\w)" + re.escape(needle) + r"(?!\w)")
    return any(pattern.search(text) for text in haystacks)


def _bracket_words(quote: str) -> int:
    """Number of words inside all ``[...]`` notes of ``quote``."""
    return sum(len(_norm(m).split()) for m in _BRACKETS.findall(quote))


def _clean_fragment(text: str) -> str:
    """Collapse whitespace, close gaps left by notes, strip quote marks."""
    text = re.sub(r"\s+([.,;:!?])", r"\1", " ".join(text.split()))
    return text.strip(" \t\"'\u201c\u201d\u2018\u2019")


def verified_quote(quote: str, texts: Iterable[str]) -> str | None:
    """The text of ``quote`` that ``texts`` back, or None if not verified.

    Matching ignores case, repeated whitespace and punctuation, but keeps
    Vietnamese diacritics (NFC and NFD spellings compare equal). Spans must
    be bounded by non-word characters, so "java" does not match inside
    "javascript". An empty quote never matches.

    Tried in order, the first success wins; the return value is what may be
    stored as evidence:

    1. The whole quote as one span (the original rule; separators such as
       "..." or " / " are punctuation and are ignored by the normalisation).
       Returns the quote unchanged.
    2. The same after dropping bracketed editorial notes ``[...]``. Returns
       the quote without the bracketed text.
    3. Several fragments, split on " / ", "..." or an ellipsis character:
       each fragment must be at least three words and match some text
       (possibly different texts); order is not checked. A shorter fragment
       is accepted only when it equals an entire text (a whole turn).
       Returns the fragments joined with " ... " (an ellipsis character).

    A bracketed ellipsis ``[...]`` counts as a separator. Steps 2 and 3 only
    apply when the bracketed notes total at most
    ``min(10, 25% of the words outside the brackets)``, so a note cannot
    smuggle in unchecked claims, and bracket text is never returned.
    """
    quote = unicodedata.normalize("NFC", quote)
    normalised = [_norm(unicodedata.normalize("NFC", t)) for t in texts]
    whole = _norm(quote)
    if not whole:
        return None
    if _contains_whole_words(whole, normalised):
        return quote
    spaced = _BRACKET_ELLIPSIS.sub(" ... ", quote)
    cleaned = _BRACKETS.sub(" ", spaced)
    verified_words = len(_norm(cleaned).split())
    cap = min(_MAX_BRACKET_WORDS, _MAX_BRACKET_RATIO * verified_words)
    if _bracket_words(spaced) > cap:
        return None
    stripped = _norm(cleaned)
    if stripped and _contains_whole_words(stripped, normalised):
        return _clean_fragment(cleaned)
    parts = [_clean_fragment(p) for p in _FRAGMENT_SPLIT.split(cleaned)]
    parts = [p for p in parts if _norm(p)]
    if len(parts) < 2:
        return None
    for part in parts:
        norm_part = _norm(part)
        if not _contains_whole_words(norm_part, normalised):
            return None
        if len(norm_part.split()) < _MIN_FRAGMENT_WORDS and (
            norm_part not in normalised
        ):
            return None
    return " \u2026 ".join(parts)


def verify_quote(quote: str, texts: Iterable[str]) -> bool:
    """True if ``quote`` is backed by ``texts`` (see ``verified_quote``)."""
    return verified_quote(quote, texts) is not None
