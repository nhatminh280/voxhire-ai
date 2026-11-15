import time
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.common.enums import InterviewStatus
from app.schemas.cv import CVFields
from app.schemas.plan import InterviewPlan


class GenerateLinkResponse(BaseModel):
    """Returned to the HR UI when the 'generate link' button is confirmed."""

    interview_id: UUID
    candidate_name: str | None = None
    position: str | None = None
    language: str = "en"
    status: InterviewStatus
    meeting_url: str = Field(description="Human-facing link the candidate opens")
    room_name: str
    scheduled_at: datetime
    # Whether the invite email went out (best-effort: False when the candidate
    # has no address or SMTP is not configured — the interview is still fine).
    invite_email_sent: bool = False
    # None: a SOW-13 phase session approved before (or without) the case plan.
    plan: InterviewPlan | None = None
    assignment: dict | None = None
    cv_fields: CVFields


class DraftResponse(BaseModel):
    """Returned when HR creates a draft (review-before-link).

    The plan and assignment are NOT in this response — the agents run in a
    background task right after the 201. The UI subscribes to
    ``/interviews/{id}/events`` (``plan_ready``) or polls ``GET
    /interviews/{id}``. No meeting link exists until the draft is approved,
    and no invite email is sent at draft time.
    """

    interview_id: UUID
    candidate_name: str | None = None
    position: str | None = None
    language: str = "en"
    status: InterviewStatus
    scheduled_at: datetime
    cv_fields: CVFields


class ResendInviteResponse(BaseModel):
    """Outcome of a manual invite resend (POST /{id}/resend-invite)."""

    sent: bool
    reason: str | None = Field(
        default=None,
        description="Why it was skipped or failed: no_candidate_email, "
        "smtp_not_configured, send_failed",
    )


class RefineChatRequest(BaseModel):
    """HR's refinement message for a draft plan (POST /{id}/plan/refine)."""

    message: str = Field(
        min_length=1,
        description="What HR wants changed in the draft's question set",
    )


class PlanRefineResponse(BaseModel):
    """Outcome of a refine call (review-before-link).

    Success: the updated plan (already persisted). Failure: the PREVIOUS
    plan plus a human-readable error — a draft is never left planless by a
    refine. ``restarted`` is True when there was no plan to refine and
    background planning was kicked again instead (recovery for a lost
    background task)."""

    interview_id: UUID
    plan: InterviewPlan | None = None
    error: str | None = None
    restarted: bool = False


# Hand edits are looser than the planner's repair clamp (6 per phase) but
# still bounded: must-ask questions come on top and do not count.
MAX_EDITED_QUESTIONS_PER_PHASE = 10


class QuestionEdit(BaseModel):
    """One HR-written or HR-kept question. There is no ``required`` field:
    must-ask questions come from the stored plan, never from the client."""

    text: str = Field(min_length=1, max_length=500)
    competency: str | None = Field(default=None, max_length=120)
    probe: str | None = Field(default=None, max_length=300)

    @field_validator("text", "competency", "probe", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class PhaseEdit(BaseModel):
    """The editable questions of one existing phase, in the order HR wants."""

    id: str
    questions: list[QuestionEdit] = Field(
        default_factory=list, max_length=MAX_EDITED_QUESTIONS_PER_PHASE
    )


class PlanEditRequest(BaseModel):
    """HR's hand edit of a draft's question set (PUT /{id}/plan/questions).

    Every phase of the current plan, in order, each with its editable
    questions — the must-ask ones are kept from the stored plan and must not
    be sent. Phases themselves cannot be added, removed or reordered."""

    phases: list[PhaseEdit] = Field(min_length=1, max_length=8)


class PlanEditResponse(BaseModel):
    """The edited plan, already persisted."""

    interview_id: UUID
    plan: InterviewPlan


class BriefsEdit(BaseModel):
    """HR hand edit of a draft's interview script: the three briefs."""

    interview_brief: str = Field(..., min_length=1, max_length=20000)
    evaluation_brief: str = Field(..., min_length=1, max_length=20000)
    assignment_brief: str = Field(..., min_length=1, max_length=20000)

    @field_validator("interview_brief", "evaluation_brief", "assignment_brief", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


REVIEW_ITEMS = ("questions", "assignment", "script")


class ApproveRequest(BaseModel):
    """Approve body: HR's review confirmation, plus an optional explicit slot
    (ISO-8601 UTC). Without a slot, the draft's held slot is re-validated and
    auto re-picked when taken.

    ``reviewed`` must name every item of ``REVIEW_ITEMS`` — the question set,
    the test (assignment) and the interview script (briefs): the human
    decision that nothing AI-drafted reaches the candidate unread."""

    scheduled_at: str | None = None
    reviewed: list[Literal["questions", "assignment", "script"]] = Field(
        default_factory=list
    )


class JoinTokenResponse(BaseModel):
    """Everything a client needs to join the LiveKit room."""

    interview_id: UUID
    room_name: str
    livekit_url: str
    token: str
    identity: str
    expires_in: int


class EndInterviewResponse(BaseModel):
    """Returned after ending the session. Report is None while EVALUATING."""

    interview_id: UUID
    status: InterviewStatus
    report: dict | None = None


class ReportResponse(BaseModel):
    """HR-only: full report with scores. Never sent to the candidate."""

    interview_id: UUID
    status: InterviewStatus
    report: dict
    report_path: str | None = None


class InterviewDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: InterviewStatus
    candidate_name: str | None
    candidate_email: str | None
    position: str | None
    # Session language ("en" / "vi") — the Orchestrator reads it here (B9).
    language: str = "en"
    # Seniority (intern / junior / mid / senior) and the HR coding-type
    # override ("dsa" / "project"); None when not chosen (B1, F7).
    level: str | None = None
    coding_mode: str | None = None
    # HR's interview checklist (issue 4A, InterviewConfig dump); None = none.
    config: dict | None = None
    cv_filename: str | None
    cv_fields: dict | None
    plan: dict | None
    assignment: dict | None = None
    assignment_result: dict | None = None
    current_code: str | None = None
    sandbox_files: dict | None = None
    cognitive_answers: list | None = None
    assignment_finished: bool = False
    coding_assistant_enabled: bool = False
    # Multi-problem coding part (B5): the problem being worked on and its
    # server deadline (epoch seconds); per-problem results live in
    # assignment_result.problems. None = legacy single-problem session.
    current_problem_index: int | None = None
    problem_deadline: float | None = None
    # Server clock at response time (epoch seconds) — a reloaded page counts
    # the problem_deadline down against the server clock, not its own (F5).
    server_now: float = Field(default_factory=time.time)
    # Runtime flag (P12): whether the question engine drives this interview.
    # Not a DB column — the API injects it from backend settings so the HR
    # observer UI knows whether Skip is offered.
    question_engine_enabled: bool = False
    # Runtime flag (P14 tier 2): whether the HR observer can speak in the
    # room (mic toggle + mic-publishing join token). Not a DB column —
    # injected from backend settings, mirroring the worker-side sidecar flag.
    hr_voice_enabled: bool = False
    # The session this detail is bound to (the first one unless a session id
    # was asked for) — the voice worker builds the Orchestrator request from it.
    session_id: UUID | None = None
    session_type: str | None = None
    session_mode: str | None = None
    snapshot: dict | None = None
    room_name: str | None
    meeting_url: str | None
    scheduled_at: datetime | None
    report: dict | None
    assistant_enabled: bool = True
    created_at: datetime
    updated_at: datetime


class CandidatePhaseOutline(BaseModel):
    """One plan phase as the candidate sees it: no question text."""

    id: str
    kind: str
    title: str
    question_ids: list[str] = Field(default_factory=list)


class CandidateInterviewView(BaseModel):
    """GET /{id}/candidate-view — what the candidate room needs, nothing more.

    No plan text, briefs, report, CV, special requirements or HR notes. The
    MCQ answer key is withheld until the candidate has submitted. The plan
    survives only as an outline (phase titles + question ids) so the room's
    progress rail can tick questions off without revealing them.
    """

    id: UUID
    status: InterviewStatus
    candidate_name: str | None = None
    position: str | None = None
    language: str = "en"
    scheduled_at: datetime | None = None
    plan_outline: list[CandidatePhaseOutline] = Field(default_factory=list)
    assignment: dict | None = None
    assignment_result: dict | None = None
    current_code: str | None = None
    sandbox_files: dict | None = None
    cognitive_answers: list | None = None
    assignment_finished: bool = False
    coding_assistant_enabled: bool = False
    assistant_enabled: bool = True
    current_problem_index: int | None = None
    problem_deadline: float | None = None
    # The round this link opens (SOW-10): the room shows an OA (proctored, on
    # screen) or an AI-led screening (Done button) accordingly (task 3.17b).
    session_type: str | None = None
    session_mode: str | None = None
    server_now: float = Field(default_factory=time.time)


class SessionBrief(BaseModel):
    """One round in the case list's pipeline column (SOW-10 F3.1)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    order: int
    type: str
    mode: str
    status: InterviewStatus


class InterviewSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: InterviewStatus
    candidate_name: str | None
    position: str | None
    scheduled_at: datetime | None
    meeting_url: str | None
    report: dict | None
    has_recording: bool = False
    created_at: datetime
    sessions: list[SessionBrief] = []


class ChatRequest(BaseModel):
    message: str = Field(
        default="",
        description="The line the interviewer should speak (send-agent-message)",
    )


class ProctorEventRequest(BaseModel):
    """A single anti-cheat signal reported by the candidate's browser.

    SOW-13 P7: a condition that lasts (a tab switch, a look away) is reported
    twice under one ``event_id`` — when it starts and again with ``ended_ts``
    when it clears. Browser times are epoch milliseconds; ``client_now`` (the
    browser clock when the report was sent) lets the server move them onto
    its own clock. Older clients send ``ts`` in epoch seconds, still accepted.
    """

    kind: Literal[
        "secondary_monitor",
        "tab_switch",
        "gaze_away",
        "multiple_faces",
        "phone_detected",
        "device_change",
        "key_shortcut",
        "detection_unsupported",
    ] = Field(description="Which proctoring signal fired")
    severity: Literal["info", "low", "medium", "high"] = Field(
        default="low", description="How serious the signal is"
    )
    detail: str | None = Field(
        default=None, description="Human-readable context for the event"
    )
    ts: float | None = Field(
        default=None,
        description="When the event happened in the browser (epoch ms; epoch s from older clients)",
    )
    event_id: UUID | None = Field(
        default=None,
        description="Browser-chosen id: the start and the end update of one event share it",
    )
    started_ts: float | None = Field(
        default=None, ge=0, description="When the condition started (browser clock, epoch ms)"
    )
    ended_ts: float | None = Field(
        default=None, ge=0, description="When the condition cleared (browser clock, epoch ms)"
    )
    client_now: float | None = Field(
        default=None, ge=0, description="Browser clock when the report was sent (epoch ms)"
    )


# Multi-problem mode (D2, issue #2): the problem the frontend is editing.
# Optional — missing = the current problem; ignored in a single-problem session.
def _problem_index_field():
    # A fresh FieldInfo per model (sharing one instance across models is unsafe).
    return Field(default=None, ge=0, description="Problem being edited (0-based)")


class SyncCodeRequest(BaseModel):
    code: str
    problem_index: int | None = _problem_index_field()


class SyncSandboxRequest(BaseModel):
    files: dict[str, str]
    problem_index: int | None = _problem_index_field()


class SyncAnswersRequest(BaseModel):
    answers: list[str | None]


class TranscriptAppendRequest(BaseModel):
    # "hr" (P14 tier 2): the HR observer's spoken remark, transcribed by the
    # worker's sidecar STT — same append path, never tagged with engine ids.
    role: Literal["agent", "candidate", "hr"]
    content: str
    ts: float | None = None
    # Question-engine tags (P10b, additive): which side of a paced question
    # this turn belongs to. Absent → legacy untagged turn.
    phase_id: str | None = None
    question_id: str | None = None
    kind: Literal["ask", "reprompt", "skip", "answer", "followup"] | None = None
    # Who skipped a question (P12, additive): "engine" (silence auto-skip)
    # or "hr" (HR observer pressed Skip). Absent → the turn isn't a skip or
    # the side wasn't recorded (pre-P12 turns).
    by: Literal["engine", "hr"] | None = None


class HrQuestionDraft(BaseModel):
    """An HR live question for one part of the session (polish or queue)."""

    phase_id: str = Field(..., min_length=1, max_length=64)
    text: str = Field(..., min_length=1, max_length=500)

    @field_validator("text", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return " ".join(value.split()) if isinstance(value, str) else value


class HrQuestionPolishRequest(HrQuestionDraft):
    """A raw draft to polish (a speech transcript may run longer)."""

    text: str = Field(..., min_length=1, max_length=1000)


class HRControlRequest(BaseModel):
    """An HR observer control action (POST /{id}/hr/control, P12 tier 1)."""

    action: Literal["skip_question", "mute_candidate", "unmute_candidate", "end"] = (
        Field(description="Which control the HR observer pressed")
    )


class RunCodeRequest(BaseModel):
    code: str
    language: str = Field(default="python", description="Only 'python' supported in MVP")
    problem_index: int | None = _problem_index_field()


class AssistantMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class CodeAssistRequest(BaseModel):
    messages: list[AssistantMessage] = Field(
        default_factory=list, description="Full chat history so far, oldest first"
    )
    code: str | None = Field(
        default=None, description="Candidate's current editor code, as context"
    )
    language: str = Field(default="python")


class CodeAssistResponse(BaseModel):
    reply: str


class SetAssistantRequest(BaseModel):
    enabled: bool


class SlotInfo(BaseModel):
    start: datetime
    end: datetime
    active_count: int
    available: bool
    max_sessions: int


class SlotsResponse(BaseModel):
    slots: list[SlotInfo]
    session_window_minutes: int
    max_concurrent_sessions: int
    instant_available: bool


class TestResult(BaseModel):
    label: str
    passed: bool
    expected: str
    got: str
    # The call's arguments (repr) — code_run failures carry {input, expected, got}.
    input: str = ""


class RunCodeResponse(BaseModel):
    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool = False
    test_results: list[TestResult] = Field(default_factory=list)
    tests_passed: int = 0
    tests_total: int = 0


class UiCommandRequest(BaseModel):
    """Screen command relayed into the room (B4, issue #4).

    The voice worker turns an Orchestrator ``{"ui": {...}}`` action into this
    call. ``ui:problem`` payload ``{index, total, deadline}`` also moves the
    session to that problem; ``ui:timer_warning`` payload ``{phase}``.
    """

    # ui:phase {phase_id, kind, deadline, problem_refs} — a snapshot phase is on
    # screen (SOW-11); ui:show_text {text} — a line shown when TTS failed
    # (SOW-08); ui:paused {reason} / ui:resumed — the session paused / resumed.
    type: Literal["ui:problem", "ui:timer_warning", "ui:phase", "ui:show_text", "ui:paused",
                  "ui:resumed"]
    payload: dict = Field(default_factory=dict)
