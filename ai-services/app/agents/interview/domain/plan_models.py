"""Interview plan contract.

Standalone mirror of ``backend/app/schemas/plan.py``. The interview-agent is an
independently deployable service, so it does not import from ``backend/``; it
keeps its own copy of the contract it consumes. Keep these field definitions in
sync with the backend schema (single source to be unified later).

The plan is narrative-centric: the planning agent did the heavy CV reading and
produced ``interview_brief`` (a golden markdown block) that this service injects
straight into the interviewer's system prompt. Schema v2 (P7) adds the optional
``phases`` question set on top; v1 plans without it keep validating and render
exactly as before.
"""

from typing import Literal

from pydantic import BaseModel, Field


class PlanQuestion(BaseModel):
    id: str
    text: str
    competency: str | None = None
    probe: str | None = None
    # HR must-ask (InterviewConfig.must_ask): ask verbatim, never skip.
    required: bool = False


class PlanPhase(BaseModel):
    """One ordered interview phase (plan schema v2)."""

    id: str
    kind: Literal["intro", "quiz", "qa", "coding", "wrapup"]
    title: str
    section: Literal["technical", "behavioral"] | None = None  # structure v2
    questions: list[PlanQuestion] = Field(default_factory=list)


class InterviewPlan(BaseModel):
    interview_brief: str
    evaluation_brief: str
    assignment_brief: str
    phases: list[PlanPhase] | None = None
    duration_minutes: int = Field(default=45, ge=5)
    source: str = Field(
        default="planning-agent",
        description="Origin of the plan: 'planning-agent' or 'mock'",
    )
