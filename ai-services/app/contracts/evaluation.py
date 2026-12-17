"""Evaluation contract (Orchestrator <- Inspector Agent).

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from app.contracts.enums import Recommendation, ScoreColumn, SessionValidity, Track
from app.contracts.proctoring import ProctorEpisode, RiskScore

logger = logging.getLogger("app.contracts.evaluation")


# ---------------------------------------------------------------------------
# Evaluation contract  (Orchestrator ← Inspector Agent)
# ---------------------------------------------------------------------------


class CompetencyScore(BaseModel):
    name: str = Field(..., max_length=48)
    score: float = Field(..., ge=0, le=5)
    weight: float = Field(0.0, ge=0, le=1)
    rationale: str = ""
    evidence: str | None = Field(None, description="Quote; must appear in transcript.")
    assessed: bool = True


class CodingEval(BaseModel):
    correctness: float = Field(..., ge=0, le=5)
    code_quality: float = Field(..., ge=0, le=5)
    problem_solving: float = Field(..., ge=0, le=5)
    communication: float = Field(..., ge=0, le=5)
    tests_passed: int | None = None  # Overridden from real run result, not LLM.
    tests_total: int | None = None
    notes: str = ""


class CodeRunSummary(BaseModel):
    """Tests passed/total from real run results, with where the number came from.

    Filled by code only, never by the LLM (B3). Not named ``Test*`` so pytest
    does not try to collect it.
    """

    passed: int = Field(..., ge=0)
    total: int = Field(..., ge=0)
    source: Literal["judge", "raw_run"]

    @model_validator(mode="after")
    def _passed_within_total(self) -> "CodeRunSummary":
        if self.passed > self.total:
            raise ValueError("passed cannot exceed total")
        return self


class SkillFinding(BaseModel):
    """Evidence for one JD skill, shown to HR under its score column (I3)."""

    skill: str
    column: ScoreColumn
    evidence: str | None = None
    note: str = ""


class ScoreCard(BaseModel):
    """The Inspector's structured verdict."""

    candidate_name: str = "Candidate"
    position: str = ""
    track: Track
    overall_score: float = Field(..., ge=0, le=5)
    recommendation: Recommendation
    headline: str = ""
    summary: str = ""
    competencies: list[CompetencyScore] = Field(..., min_length=3)
    strengths: list[str] = Field(default_factory=list)
    concerns: list[str] = Field(default_factory=list)
    red_flags: list[str] = Field(default_factory=list)
    coding_eval: CodingEval | None = None
    code_runs: CodeRunSummary | None = None  # Code-filled only (B3), never LLM.
    skill_findings: list[SkillFinding] = Field(default_factory=list)
    next_steps: str | None = None

    @model_validator(mode="after")
    def _fixed_columns(self) -> "ScoreCard":
        names = [c.name for c in self.competencies]
        unknown = sorted(set(names) - {c.value for c in ScoreColumn})
        if unknown:
            raise ValueError(f"competency names must be score columns (I3); got {unknown}")
        if len(names) != len(set(names)):
            raise ValueError("each score column may appear only once")
        return self


class QuestionScore(BaseModel):
    """The grader's score for one HR-written question the AI asked (screening + ai only)."""

    question_id: str
    score: float = Field(..., ge=0, le=5)
    rationale: str = ""
    evidence: str | None = Field(None, description="Quote; must appear in transcript.")


class CodeSnippet(BaseModel):
    """A piece of the candidate's own code the review points at, with a short note."""

    code: str = Field(..., min_length=1, description="Copied from the problem's final code; checked by the Inspector.")
    note: str = ""


class ProblemCodeReview(BaseModel):
    """The Inspector's grounded review of one OA coding problem (#78). Descriptive only: it carries no score and never
    changes one (the test runner's score is the number of record)."""

    problem_id: str
    approach: str = ""
    quality: str = ""
    failure_cause: str = ""  # the likely cause of failing tests; empty when every test passed or nothing ran
    snippets: list[CodeSnippet] = Field(default_factory=list)


def _valid_rows(model: type[BaseModel], value: Any, what: str) -> list[Any]:
    """Rows of ``value`` that validate as ``model``; a bad row is dropped alone and only the count is logged."""
    if not isinstance(value, (list, tuple)):
        if value is not None:
            logger.info("%s is not a list: dropped=all", what)
        return []
    rows: list[Any] = []
    for row in value:
        try:
            rows.append(model.model_validate(row))
        except ValidationError:
            pass
    if len(rows) != len(value):
        logger.info("%s rows dropped: dropped=%d kept=%d", what, len(value) - len(rows), len(rows))
    return rows


class EvaluationContract(BaseModel):
    """Output of the Inspector: a content-only scorecard.

    The Inspector never sees the proctoring risk (decision 2026-10-09), so
    cheating cannot silently alter the score or recommendation.
    """

    interview_id: str
    scorecard: ScoreCard
    source: str = "inspector-agent"
    # v2: which grader produced this (the report and the BE's data pool record it). The defaults keep an older
    # grader (``LiveInspector``) working until it fills them in.
    model: str = "unknown"
    prompt_version: str = "unknown"
    report_markdown: dict[str, str] = Field(default_factory=dict)  # {"vi": ..., "en": ...}
    # v2 screening + ai: a score per asked HR question (does not enter the overall score). Empty for an older result.
    question_scores: list[QuestionScore] = Field(default_factory=list)
    # v2 oa: the Inspector's code review, one per problem that had code (#78). Never enters a score. Empty when the
    # review is off, failed, or for an older result.
    code_reviews: list[ProblemCodeReview] = Field(default_factory=list)

    @field_validator("code_reviews", mode="before")
    @classmethod
    def _drop_bad_code_reviews(cls, value: Any) -> list[ProblemCodeReview]:
        """A review is auxiliary: one that does not validate is dropped alone, never the whole result."""
        return _valid_rows(ProblemCodeReview, value, "code_reviews")

    @field_validator("question_scores", mode="before")
    @classmethod
    def _drop_bad_question_scores(cls, value: Any) -> list[QuestionScore]:
        """A per-question row is auxiliary: one that does not validate (a score outside 0-5, NaN, a missing or non-string
        id, a row that is not an object) is dropped alone, so it cannot cost the whole result (the five criteria, the
        verdict). Only the count is logged; a value that is not a list gives no rows."""
        if not isinstance(value, (list, tuple)):
            if value is not None:
                logger.info("question_scores is not a list: dropped=all")
            return []
        rows: list[QuestionScore] = []
        for row in value:
            try:
                rows.append(QuestionScore.model_validate(row))
            except ValidationError:
                pass
        if len(rows) != len(value):
            logger.info("question_scores rows dropped: dropped=%d kept=%d", len(value) - len(rows), len(rows))
        return rows


class EvidenceFlag(BaseModel):
    """A competency whose evidence was given while a cheating episode overlapped.

    Computed deterministically by the Orchestrator AFTER the Inspector has
    scored (decision #13, option 2): the evidence quote is matched to a
    candidate turn, and the window [preceding agent question start, end of the
    answer] (#14) is compared with the Proctor's episodes. The Inspector never sees
    proctoring data, and the score itself is not changed.
    """

    competency: str
    turn_index: int = Field(..., ge=0)
    episode_kind: str
    overlap_s: float = Field(..., ge=0)


class IntegrityReview(BaseModel):
    """Tier 2 (decision #14): a human reviews the flagged episodes on the recording."""

    reviewer: str
    confirmed: list[ProctorEpisode] = Field(default_factory=list)
    dismissed: list[ProctorEpisode] = Field(default_factory=list)
    note: str = ""


class FinalReport(BaseModel):
    """What HR receives: assembled by the Orchestrator, not by any agent.

    Keeps the Inspector's content scorecard and the Proctor's risk side by
    side. Confirmed cheating invalidates the session (option 1) instead of
    lowering the content score.
    """

    interview_id: str
    scorecard: ScoreCard
    risk: RiskScore
    evidence_flags: list[EvidenceFlag] = Field(default_factory=list)
    integrity_review: IntegrityReview | None = None
    validity: SessionValidity = SessionValidity.pending_review
    complete: bool = True  # False when the session ended early (e.g. rejoin window expired)
    late_join_s: float | None = None  # joined this many seconds after the scheduled time (#19)
    hr_auto_decided: bool = False     # the system chose "score what exists" after 24 h (#20)
    agent_notes: list[str] = Field(default_factory=list)  # I21.6 "ghi chú cho HR" from the Interview Agent
    report_markdown: dict[str, str] = Field(default_factory=dict)  # Inspector's {"vi": ..., "en": ...}, kept as is

    @model_validator(mode="after")
    def _validity_consistent(self) -> "FinalReport":
        if self.integrity_review is not None:
            expected = (
                SessionValidity.invalidated
                if self.integrity_review.confirmed
                else SessionValidity.valid
            )
        elif self.risk.episodes:
            expected = SessionValidity.pending_review
        else:
            expected = SessionValidity.valid
        if self.validity != expected:
            raise ValueError(f"validity must be {expected.value!r} given the review/episodes")
        return self
