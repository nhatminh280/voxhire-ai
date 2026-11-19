"""The v2 report HR reads (spec hop-dong-api-v2.md 8.2).

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.

Built by code from the grader's ``EvaluationContract`` and the session's evidence (``orchestrator/report_v2.py``). The
``integrity`` part is built from the proctoring marks only: it never changes a score or the verdict.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

CheckpointDecisionValue = Literal["confirmed", "dismissed"]


class ReportCitation(BaseModel):
    """A quote of the candidate that backs a score; ``turn`` indexes the transcript of the report's evidence version."""

    quote: str
    turn: int = Field(..., ge=0)
    start_s: float | None = None


class ReportCriterion(BaseModel):
    key: str
    score: float = Field(..., ge=0, le=5)
    max: int = 5
    weight: float = Field(..., ge=0, le=1)
    assessed: bool = True
    rationale: str = ""
    citations: list[ReportCitation] = Field(default_factory=list)


class ReportOverall(BaseModel):
    score: float = Field(..., ge=0, le=5)
    max: int = 5


class ReportCheckpoint(BaseModel):
    checkpoint_id: str
    kind: str
    start_s: float
    end_s: float
    note: str = ""
    decision: CheckpointDecisionValue | None = None  # HR's call; ``None`` until HR decides


class ReportIntegrity(BaseModel):
    """What the silent proctoring saw, for HR. ``affects_score`` is always false: a review changes no score."""

    review: Literal["pending", "done"]
    reviewed_by: str | None = None
    reviewed_at: float | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    checkpoints: list[ReportCheckpoint] = Field(default_factory=list)
    affects_score: Literal[False] = False


class ReportMarkdown(BaseModel):
    vi: str = ""
    en: str = ""


class ReportGrader(BaseModel):
    """Which grader produced the scores, so data graded by different ones is never mixed (Decision 9)."""

    model: str
    prompt_version: str
    source: str


class ReportV2(BaseModel):
    report_version: str = "2"
    session_id: str
    report_type: Literal["oa", "screening", "human"]
    evidence_version: int = Field(..., ge=1)
    transcript_source: Literal["live", "recording"] = "live"
    complete: bool = True
    criteria: list[ReportCriterion]
    overall: ReportOverall
    # ``pass`` when ``overall.score`` is at or above ``pass_threshold`` (HR's bar for the session, 0-5), else ``fail``.
    verdict: Literal["pass", "fail"]
    pass_threshold: float = Field(..., ge=0, le=5)
    sections: dict[str, Any] = Field(default_factory=dict)
    integrity: ReportIntegrity
    markdown: ReportMarkdown
    # The candidate's own ``data_use_consent`` (a tick apart from the recording consent); the BE keeps the data in its
    # pool only when it is true.
    data_use_consent: bool = False
    grader: ReportGrader

    @model_validator(mode="before")
    @classmethod
    def _from_the_recommendation_dump(cls, data: Any) -> Any:
        """A đợt-3 dump (a ``recommendation``, no ``verdict`` / ``pass_threshold``) still loads: the bar was 3.0, so
        the verdict follows from ``overall.score``; the old label is dropped."""
        if not isinstance(data, dict) or "recommendation" not in data:
            return data
        data = {k: v for k, v in data.items() if k != "recommendation"}
        if "verdict" not in data and "pass_threshold" not in data:
            score = (data.get("overall") or {}).get("score")
            if isinstance(score, (int, float)):
                data["pass_threshold"] = 3.0
                data["verdict"] = "pass" if score >= 3.0 else "fail"
        return data
