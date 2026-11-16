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
_FRAGMENT_SPLIT = re.compile(r"\s/\s|\.{3,}|\u2026")
_MIN_FRAGMENT_WORDS = 3


def _contains_whole_words(needle: str, haystacks: list[str]) -> bool:
    """True if normalised ``needle`` is a whole-word span of any haystack."""
    pattern = re.compile(r"(?<!\w)" + re.escape(needle) + r"(?!\w)")
    return any(pattern.search(text) for text in haystacks)


def verify_quote(quote: str, texts: Iterable[str]) -> bool:
    """True if ``quote`` is backed by ``texts`` as whole-word spans.

    Matching ignores case, repeated whitespace and punctuation, but keeps
    Vietnamese diacritics (NFC and NFD spellings compare equal). Spans must
    be bounded by non-word characters, so "java" does not match inside
    "javascript". An empty quote never matches.

    The quote may be several fragments, joined by " / ", "..." or an
    ellipsis character, and may carry bracketed editorial notes ``[...]``,
    which are dropped. A single fragment must match as a whole. With several
    fragments, each one of at least three words must match some text
    (possibly different texts); shorter ones are ignored, and at least one
    long fragment is required.
    """
    cleaned = _BRACKETS.sub(" ", unicodedata.normalize("NFC", quote))
    fragments = [_norm(part) for part in _FRAGMENT_SPLIT.split(cleaned)]
    fragments = [part for part in fragments if part]
    if not fragments:
        return False
    normalised = [_norm(unicodedata.normalize("NFC", t)) for t in texts]
    if len(fragments) == 1:
        return _contains_whole_words(fragments[0], normalised)
    long_fragments = [
        part for part in fragments if len(part.split()) >= _MIN_FRAGMENT_WORDS
    ]
    return bool(long_fragments) and all(
        _contains_whole_words(part, normalised) for part in long_fragments
    )
