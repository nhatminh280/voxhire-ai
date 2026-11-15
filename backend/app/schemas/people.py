"""People & case API shapes (SOW-13 §5.1, §5.6).

The candidate lookup (B1), the candidate card, the three phases of a case,
the interviewers HR invites by email (P2), the interviewer link page, HR's
per-phase evaluation (B8), the final decision (B10) and the one-screen
overview of a case (B11).
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

HrDecision = Literal["pass", "fail", "hold"]
FinalDecision = Literal["hire", "reject", "hold"]


# ----- candidate lookup (B1, P11) ----------------------------------------------


class LookupIntegrity(BaseModel):
    """How often each integrity event kind was recorded over a whole case."""

    events: int = 0
    kinds: dict[str, int] = Field(default_factory=dict)


class LookupMatch(BaseModel):
    """An earlier case of the same person. Another HR user's case shows only
    its position, date, status and integrity counts (P11): the other fields
    are null."""

    interview_id: UUID
    candidate_name: str | None = None
    candidate_email: str | None = None
    candidate_phone: str | None = None
    position: str | None = None
    created_at: datetime
    status: str
    final_decision: str | None = None
    mine: bool
    integrity: LookupIntegrity


class LookupResponse(BaseModel):
    flagged: bool = False  # some match has at least one recorded integrity event
    matches: list[LookupMatch] = Field(default_factory=list)


# ----- the case ----------------------------------------------------------------


class CandidateUpdate(BaseModel):
    """Fields left out stay as they are; an empty email / phone clears it."""

    name: str | None = Field(None, max_length=255)
    email: str | None = Field(None, max_length=255)
    phone: str | None = Field(None, max_length=64)


class CaseOut(BaseModel):
    id: UUID
    candidate_name: str | None = None
    candidate_email: str | None = None
    candidate_phone: str | None = None
    position: str | None = None
    language: str = "en"
    created_at: datetime
    final_decision: str | None = None
    final_note: str | None = None
    decided_at: datetime | None = None
    rollup_report: dict | None = None


class DecisionRequest(BaseModel):
    decision: FinalDecision
    note: str | None = Field(None, max_length=20_000)


class DecisionOut(BaseModel):
    final_decision: str | None = None
    final_note: str | None = None
    decided_at: datetime | None = None


# ----- a session's people ------------------------------------------------------


class InterviewerOut(BaseModel):
    """An invited interviewer (email + invited_at) or one who joined through
    the interviewer link (display_name + joined_at)."""

    id: UUID
    email: str | None = None
    display_name: str | None = None
    invited_at: datetime | None = None
    joined_at: datetime | None = None


class AddInterviewers(BaseModel):
    emails: list[str] = Field(..., min_length=1, max_length=20)


class SessionLinks(BaseModel):
    candidate_url: str | None = None
    interviewer_url: str | None = None


class ModeChange(BaseModel):
    """A screening's interviewer: the AI or a human (until it is scheduled)."""

    mode: Literal["ai_led", "human_led"]


class EvaluationRequest(BaseModel):
    text: str = Field("", max_length=20_000)
    decision: HrDecision | None = None


class EvaluationOut(BaseModel):
    hr_evaluation: str | None = None
    hr_decision: str | None = None
    hr_evaluated_at: datetime | None = None


# ----- the interviewer link page -------------------------------------------------


class InterviewerViewSession(BaseModel):
    id: UUID
    type: str
    mode: str
    status: str
    scheduled_at: datetime | None = None
    language: str = "en"


class InterviewerViewCandidate(BaseModel):
    name: str | None = None
    position: str | None = None


class InterviewerQuestion(BaseModel):
    id: str  # "<phase id>:<index>", as the Orchestrator numbers them
    text: str


class InterviewerView(BaseModel):
    session: InterviewerViewSession
    candidate: InterviewerViewCandidate
    questions: list[InterviewerQuestion] = Field(default_factory=list)


class InterviewerJoinRequest(BaseModel):
    # Trimmed and checked (1-60 characters) by the route: required for a
    # link holder, optional for the HR owner (defaults to the login).
    name: str | None = Field(None, max_length=200)


class InterviewerJoinResponse(BaseModel):
    token: str
    url: str
    room: str
    identity: str
    name: str


# ----- the case overview (§5.6) --------------------------------------------------


class PhaseSession(BaseModel):
    id: UUID
    type: str
    mode: str
    status: str
    scheduled_at: datetime | None = None
    structure: dict | None = None


class ReportBrief(BaseModel):
    """``version`` 2 = the SOW-13 evaluator (score 0-100); 1 = an older report."""

    version: int
    score: float | None = None
    verdict_hint: str | None = None
    summary: str | None = None


class PhaseEvaluation(BaseModel):
    evaluation: str | None = None
    decision: str | None = None
    evaluated_at: datetime | None = None


class IntegritySummary(BaseModel):
    total: int = 0
    counts: dict[str, int] = Field(default_factory=dict)
    unsupported: list[str] = Field(default_factory=list)


class RecordingPart(BaseModel):
    id: str
    kind: str
    speaker: str | None = None
    display_name: str | None = None
    url: str | None = None
    started_at: float | None = None
    ended_at: float | None = None
    duration_s: float | None = None
    status: str


class PhaseOverview(BaseModel):
    phase: int  # 1 OA, 2 Screening, 3 Interview
    session: PhaseSession | None = None  # None: the phase has no session yet
    links: SessionLinks = Field(default_factory=SessionLinks)
    interviewers: list[InterviewerOut] = Field(default_factory=list)
    report: ReportBrief | None = None
    hr: PhaseEvaluation = Field(default_factory=PhaseEvaluation)
    integrity: IntegritySummary = Field(default_factory=IntegritySummary)
    recordings: list[RecordingPart] = Field(default_factory=list)


class CaseOverview(BaseModel):
    case: CaseOut
    phases: list[PhaseOverview]
