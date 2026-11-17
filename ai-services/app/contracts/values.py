"""Shared value objects.

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.contracts.enums import ScoreColumn, SkillKind


# ---------------------------------------------------------------------------
# Shared value objects
# ---------------------------------------------------------------------------


class Competency(BaseModel):
    """One of the 5 fixed score columns with its weight for this JD (I3).

    The same list is shared by Planning → Interview (what to probe) and
    Planning → Inspector (what to score).
    """

    name: ScoreColumn
    weight: int = Field(..., ge=0, le=100, description="Weights sum to ~100.")


class JdSkill(BaseModel):
    """A skill named by the JD, mapped to the score column its evidence feeds (I3)."""

    name: str = Field(..., max_length=48)
    column: ScoreColumn
    kind: SkillKind = SkillKind.core


class SkillEvidence(BaseModel):
    """A skill the CV genuinely backs, with a near-verbatim proof quote."""

    name: str
    years: float | None = None
    evidence: str = Field(..., max_length=160)
