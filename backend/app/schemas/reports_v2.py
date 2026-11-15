"""Reports v2 (SOW-13 P10, §5.5): what ai-services answers and what the backend stores.

``session.report`` (version 2) is written by ``services/post_session.run``;
``interviews.rollup_report`` by ``POST /interviews/{id}/rollup``. Scores are
0-100. Integrity is evidence for a human ("N moments flagged for review"),
never a verdict (SOW-04).
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Verdict = Literal["pass", "borderline", "fail"]
Recommendation = Literal["hire", "hold", "reject"]


class ReportItem(BaseModel):
    """One scored aspect of a session (a question, an OA part, a competency)."""

    model_config = ConfigDict(extra="ignore")

    label: str
    score: int | None = Field(None, ge=0, le=100)
    comment: str = ""


class SessionEvaluation(BaseModel):
    """ai-services ``POST /api/v1/reports/session`` answer (validated before it is stored)."""

    model_config = ConfigDict(extra="ignore")

    score: int | None = Field(None, ge=0, le=100)
    verdict_hint: Verdict = "borderline"
    summary: str = ""
    strengths: list[str] = Field(default_factory=list)
    concerns: list[str] = Field(default_factory=list)
    items: list[ReportItem] = Field(default_factory=list)
    integrity_note: str = ""
    source: str = "ai"  # ai | fallback | mock


class RollupEvaluation(BaseModel):
    """ai-services ``POST /api/v1/reports/rollup`` answer."""

    model_config = ConfigDict(extra="ignore")

    summary: str = ""
    recommendation: Recommendation = "hold"
    risks: list[str] = Field(default_factory=list)
    integrity_overview: str = ""
    source: str = "ai"


class RollupReport(RollupEvaluation):
    """``interviews.rollup_report`` as stored and returned by ``POST /interviews/{id}/rollup``."""

    generated_at: str
