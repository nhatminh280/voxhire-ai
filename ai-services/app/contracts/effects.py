"""Effects out of the FSM (what the runner must do).

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field

from app.contracts.enums import EndReason, InterviewState, SessionPhase, Variant
from app.contracts.planning import AssignmentDirective, PlanContract
from app.contracts.assignment import AssignmentContract, HrLiveQuestion
from app.contracts.transcript import TranscriptContract
from app.contracts.proctoring import ProctorCheckpoint, ProctorContext, ProctorEpisode, ProctorSignal, RiskScore, SignalRecord
from app.contracts.evaluation import EvaluationContract, EvidenceFlag, FinalReport
from app.contracts.report_v2 import CheckpointDecisionValue, ReportV2
from app.contracts.orchestration import EvidenceGap, InterviewRequest
from app.contracts.session_v2 import AsrLogEntry, Attempt, ClosedPart, JudgeRecord, ProblemResult, QuestionLog, QuizResult, RunResult, SessionCreate, SlowJob
from app.contracts.events import RecordingReadyRecord, WorkerClosedRecord


# ---------------------------------------------------------------------------
# Effects  (out of the FSM: what the runner must do)
# ---------------------------------------------------------------------------


class CallPlanning(BaseModel):
    type: Literal["call_planning"] = "call_planning"


class CallAssignment(BaseModel):
    type: Literal["call_assignment"] = "call_assignment"


class CreateLink(BaseModel):
    type: Literal["create_link"] = "create_link"


class NotifyHr(BaseModel):
    type: Literal["notify_hr"] = "notify_hr"
    kind: str
    message: str


class HrReminder(BaseModel):
    """v2: a session has waited ``hours`` h for HR in ``awaiting_hr`` (24 / 48 / 72); the webhook is ``session.hr_reminder``."""

    type: Literal["hr_reminder"] = "hr_reminder"
    since: float  # when the session reached awaiting_hr
    hours: int


class PartIntro(BaseModel):
    """Told before each part: how many items and how long (#9)."""

    type: Literal["part_intro"] = "part_intro"
    phase: SessionPhase
    items: int
    minutes: int


class TimerWarning(BaseModel):
    """2' left: the on-screen clock changes colour; no sound, no popup (#9).

    quan_sat (spec 3.4): ``duration_reached`` and ``cap_in_5m`` are for HR / the interviewer only.
    """

    type: Literal["timer_warning"] = "timer_warning"
    phase: SessionPhase
    remaining_s: float
    kind: Literal["2m_left", "duration_reached", "cap_in_5m"] = "2m_left"


class Say(BaseModel):
    """A fixed system line the agent speaks (time-up, thanks)."""

    type: Literal["say"] = "say"
    text: str


class ReplyRetracted(BaseModel):
    """S4: a merged turn took back the agent line(s) that answered the turn before it (not yet played)."""

    type: Literal["reply_retracted"] = "reply_retracted"
    lines: int = Field(..., ge=1)


class RequestAgentTurn(BaseModel):
    type: Literal["request_agent_turn"] = "request_agent_turn"
    trigger: str


class ForwardSignal(BaseModel):
    type: Literal["forward_signal"] = "forward_signal"
    signal: ProctorSignal
    context: ProctorContext


class RunEvaluation(BaseModel):
    type: Literal["run_evaluation"] = "run_evaluation"


class ReportChanged(BaseModel):
    """v2: the session's report (``InterviewContext.report_v2``) came out or changed; the webhook is ``report.ready``
    (``cause == "ready"``, no report existed before) or ``report.updated`` with this ``cause`` (spec 5.3)."""

    type: Literal["report_changed"] = "report_changed"
    cause: Literal["ready", "review", "judge_late", "checkpoint_late", "rescore"]


Effect = Annotated[
    Union[
        CallPlanning, CallAssignment, CreateLink, NotifyHr, HrReminder, PartIntro,
        TimerWarning, Say, ReplyRetracted, RequestAgentTurn, ForwardSignal, RunEvaluation, ReportChanged,
    ],
    Field(discriminator="type"),
]


class InterviewContext(BaseModel):
    """The Orchestrator's live state for one interview (checkpointed after every event)."""

    interview_id: str
    state: InterviewState = InterviewState.created
    variant: Variant = Variant.V3
    request: InterviewRequest
    directive: AssignmentDirective
    spec: SessionCreate | None = None      # v2: the creation body (None = a v1 session)
    create_hash: str | None = None         # v2: session_body_hash(spec), compared on a repeated create
    applied_event_ids: list[str] = Field(default_factory=list)  # v2: ``event_id`` of every event the FSM took (even a rejected one)
    webhook_seq: int = 0                   # v2: ``seq`` of the newest webhook built (not a live field: survives a reschedule)
    pending_jobs: list[SlowJob] = Field(default_factory=list)  # v2: slow work waiting for its result event; not a live field
    job_seq: int = 0                       # v2: ``n`` of the newest ``job_id`` issued (not a live field)
    ended_at: float | None = None          # v2: when the session entered ``evaluating`` (not a live field)
    # v2: when the step that moved the session into ``evaluating`` ran (its event's server time). ``ended_at`` is the
    # logical end (a deadline that passed while nobody ticked); the evidence waits run from this one (not a live field)
    evaluating_since: float | None = None
    evidence_version: int = 0              # v2: newest evidence version packed for a grading job (not a live field)
    evaluated_version: int | None = None   # v2: the evidence version ``evaluation`` was graded from (not a live field)
    end_reason_before_failure: EndReason | None = None  # v2: the reason ``evaluation_failed`` hides; back on rescore
    plan: PlanContract | None = None
    assignment: AssignmentContract | None = None
    link: str | None = None

    # Live session; reset when HR reschedules (#19, #23, #27).
    deadline: float | None = None        # the single deadline of the current state
    saved_deadline: float | None = None  # part deadline kept while disconnected (#5)
    warned: bool = False                 # 2' warning already shown for this part (#9)
    duration_warned: bool = False        # v2 quan_sat: ``duration_reached`` was sent (once per session)
    cap_warned: bool = False             # v2 quan_sat: ``cap_in_5m`` was sent (once per session)
    joined_at: float | None = None
    t0: float | None = None              # v2: ``proctor_t0`` of the room (epoch s), from the first ``candidate_joined`` that has one
    late_join_s: float | None = None     # #19, #26
    precheck_started_at: float | None = None
    consent_at: float | None = None      # recording consent given (identity, rủi ro #17)
    data_use_consent: bool = False       # v2: the candidate's separate "use my data to improve the AI" tick (latest precheck_result)
    quiz_draft: dict[int, str] = Field(default_factory=dict)
    quiz_result: QuizResult | None = None
    qa_last_question: bool = False  # the agent says "câu cuối nhé" on its next turn (#9)
    qa_last_asked: bool = False     # that last question was asked: its answer ends Q&A (#9)
    qa_time_up: bool = False        # time ran out while the candidate was answering (#9)
    qa_end_due: float | None = None  # R5: the last answer is being heard; the first tick at/after this opens coding
    qa_answer_started_at: float | None = None  # R5: first fragment of that answer; its grace cap counts from here
    problem_index: int = 0
    problem_started_at: float | None = None
    latest_code: str = ""
    last_run: RunResult | None = None
    problem_results: list[ProblemResult] = Field(default_factory=list)
    closed_parts: list[ClosedPart] = Field(default_factory=list)  # v2: every quiz / problem that closed, with its reason
    judge_results: dict[str, JudgeRecord] = Field(default_factory=dict)  # v2: newest judge result per closed problem (key = index as str); not a live field
    proctor_checkpoints: list[ProctorCheckpoint] = Field(default_factory=list)  # v2: silent marks by ``checkpoint_id``, first-seen order; not a live field
    worker_closed: list[WorkerClosedRecord] = Field(default_factory=list)  # v2: jobs that closed, newest 50; not a live field
    report_texts: dict[str, str] = Field(default_factory=dict)  # v2: re-transcribed piece text by part ``ref`` (``transcript_revised``), at most REPORT_TEXTS_MAX; the post-session text only, not a live field
    report_v2: ReportV2 | None = None      # v2: the newest report HR reads (built when a grading is applied; not a live field)
    checkpoint_decisions: dict[str, CheckpointDecisionValue] = Field(default_factory=dict)  # v2: HR's call per ``checkpoint_id``; not a live field
    reviewed_by: str | None = None         # v2: ``"kind:id"`` of whoever decided a mark last (not a live field)
    reviewed_at: float | None = None       # v2: when (session clock) (not a live field)
    recording: RecordingReadyRecord | None = None  # v2: newest ``recording_ready`` (URLs, never logged or sent on); not a live field
    post_problem_open: bool = False  # waiting for the complexity answer (I14.6)
    silence_due: float | None = None        # when the next silence nudge is due (I21.4)
    last_candidate_at: float | None = None  # last time the candidate spoke
    latest_code_at: float | None = None     # last time the code snapshot changed
    turn_requested_at: float | None = None  # when the pending agent turn was requested
    mic_muted_at: float | None = None       # S2: when the candidate muted their own mic (None: not muted)
    mic_line_said: bool = False             # S2: the "mic is off" line was said for this mute
    resume_to: InterviewState | None = None
    disconnected_at: float | None = None
    rejoin_hold_until: float | None = None  # v2: BE said the candidate is joining again; the window stands still until here
    awaiting_hr_since: float | None = None
    hr_reminders_sent: int = 0            # v2: how many of the 24 / 48 / 72 h reminders this awaiting_hr episode has had
    failed_at: float | None = None        # v2: when the session went to ``failed`` (the ``since`` of its hr_decision)
    joined_early_at: float | None = None  # v2: the candidate joined before the link opened; the precheck starts at scheduled_at - 10'
    hr_reason: str | None = None          # v2: why the session waits for HR (no_show, precheck_failed, candidate_left, worker_lost)
    transcript: TranscriptContract | None = None
    question_log: list[QuestionLog] = Field(default_factory=list)
    episodes: list[ProctorEpisode] = Field(default_factory=list)
    signals: list[SignalRecord] = Field(default_factory=list)
    hr_questions: list[HrLiveQuestion] = Field(default_factory=list)  # added live by the HR observer
    asr_log: list[AsrLogEntry] = Field(default_factory=list)  # raw STT text + fixer replacements per candidate turn

    # Outcome.
    complete: bool = True
    hr_auto_decided: bool = False
    end_reason: EndReason | None = None
    risk: RiskScore | None = None
    evaluation: EvaluationContract | None = None
    evidence_flags: list[EvidenceFlag] = Field(default_factory=list)
    report: FinalReport | None = None
    evidence_gaps: list[EvidenceGap] = Field(default_factory=list)
    history: list[Attempt] = Field(default_factory=list)


class LlmCallLog(BaseModel):
    """One line of the LLM call log (one model call, successful or not)."""

    ts: float  # wall clock, for the log only (never used by the FSM)
    interview_id: str | None
    agent: str
    base_url: str
    model: str
    result_type: str
    ttft_s: float | None
    total_s: float
    input_tokens: int | None
    output_tokens: int | None
    # None only when the call was never charged (cost_source == "none":
    # missing API key, budget refused); any call that may have reached the
    # provider carries a cost.
    cost_usd: float | None
    cost_source: Literal["provider", "price_table", "worst_case", "none"]
    ok: bool
    error_type: str | None
    error: str | None
    request_messages: list[dict[str, Any]] | None
    response_text: str | None
    call_id: str = ""  # links a QuestionDraft to its calls (filled by the LLM layer)
    # Serving provider as OpenRouter names it ("Friendli"); None when the
    # server names none (other base_url) or no chunk arrived.
    provider: str | None = None
