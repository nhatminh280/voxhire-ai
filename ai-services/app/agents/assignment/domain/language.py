"""Session language for the Assignment agent (R7/B7).

The BE does not send ``language`` yet, so it is inferred from the JD text.
"""

from __future__ import annotations

import re

from app.schemas.assignment import AssignmentRequest
from app.text_vi import has_vietnamese_marks

_WORD = re.compile(r"[^\W\d_]+")  # runs of letters (digits and underscores are not words)
_VI_RATIO = 0.2  # (Claude chọn) share of words with Vietnamese marks; an EN JD with a name stays ~0.1


def infer_language(*texts: str | None) -> str:
    """'vi' when >= 20% of the letter-words carry Vietnamese marks, else 'en'."""
    words = [w for t in texts if t for w in _WORD.findall(t)]
    if not words:
        return "en"
    marked = sum(1 for w in words if has_vietnamese_marks(w))
    return "vi" if marked / len(words) >= _VI_RATIO else "en"


def resolve_language(req: AssignmentRequest) -> str:
    """The request's own 'vi'/'en' (any case, region suffix ok) wins; otherwise infer from the JD."""
    explicit = (req.language or "").strip().lower()[:2]
    if explicit in ("vi", "en"):
        return explicit
    return infer_language(req.jd_text, req.special_requirements, req.position)
