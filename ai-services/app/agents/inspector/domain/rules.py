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
_MAX_BRACKET_WORDS = 10
_MAX_BRACKET_RATIO = 0.25


def _contains_whole_words(needle: str, haystacks: list[str]) -> bool:
    """True if normalised ``needle`` is a whole-word span of any haystack."""
    pattern = re.compile(r"(?<!\w)" + re.escape(needle) + r"(?!\w)")
    return any(pattern.search(text) for text in haystacks)


def _bracket_words(quote: str) -> int:
    """Number of words inside all ``[...]`` notes of ``quote``."""
    return sum(len(_norm(m).split()) for m in _BRACKETS.findall(quote))


def verify_quote(quote: str, texts: Iterable[str]) -> bool:
    """True if ``quote`` is backed by ``texts`` as whole-word spans.

    Matching ignores case, repeated whitespace and punctuation, but keeps
    Vietnamese diacritics (NFC and NFD spellings compare equal). Spans must
    be bounded by non-word characters, so "java" does not match inside
    "javascript". An empty quote never matches.

    Tried in order, the first success wins:

    1. The whole quote as one span (the original rule; separators such as
       "..." or " / " are punctuation and are ignored by the normalisation).
    2. The same after dropping bracketed editorial notes ``[...]``.
    3. Several fragments, split on " / ", "..." or an ellipsis character:
       each fragment must be at least three words and match some text
       (possibly different texts); order is not checked.

    Steps 2 and 3 only apply when the bracketed notes total at most
    ``min(10, 25% of the words outside the brackets)``, so a note cannot
    smuggle in unchecked claims.
    """
    quote = unicodedata.normalize("NFC", quote)
    normalised = [_norm(unicodedata.normalize("NFC", t)) for t in texts]
    whole = _norm(quote)
    if not whole:
        return False
    if _contains_whole_words(whole, normalised):
        return True
    cleaned = _BRACKETS.sub(" ", quote)
    verified_words = len(_norm(cleaned).split())
    cap = min(_MAX_BRACKET_WORDS, _MAX_BRACKET_RATIO * verified_words)
    if _bracket_words(quote) > cap:
        return False
    stripped = _norm(cleaned)
    if stripped and _contains_whole_words(stripped, normalised):
        return True
    fragments = [_norm(part) for part in _FRAGMENT_SPLIT.split(cleaned)]
    fragments = [part for part in fragments if part]
    if len(fragments) < 2:
        return False
    return all(
        len(part.split()) >= _MIN_FRAGMENT_WORDS
        and _contains_whole_words(part, normalised)
        for part in fragments
    )
