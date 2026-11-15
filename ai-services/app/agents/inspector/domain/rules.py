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


def verify_quote(quote: str, texts: Iterable[str]) -> bool:
    """True if ``quote`` appears in any of ``texts`` as whole words.

    Matching ignores case, repeated whitespace and punctuation, but keeps
    Vietnamese diacritics (NFC and NFD spellings compare equal). The quote
    must be bounded by non-word characters, so "java" does not match inside
    "javascript". An empty quote never matches.
    """
    needle = _norm(unicodedata.normalize("NFC", quote))
    if not needle:
        return False
    pattern = re.compile(r"(?<!\w)" + re.escape(needle) + r"(?!\w)")
    return any(
        pattern.search(_norm(unicodedata.normalize("NFC", text)))
        for text in texts
    )
