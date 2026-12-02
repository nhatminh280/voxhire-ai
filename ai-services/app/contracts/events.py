"""Events into the Orchestrator.

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field, StringConstraints, TypeAdapter, ValidationError, field_validator, model_validator

from app.contracts.enums import HrChoice, SessionPhase
from app.contracts.planning import PlanContract
from app.contracts.assignment import AssignmentContract
from app.contracts.proctoring import ProctorCheckpoint, ProctorEpisode, ProctorSignal, RiskScore
from app.contracts.evaluation import EvaluationContract, IntegrityReview
from app.contracts.report_v2 import CheckpointDecisionValue
from app.contracts.transcript import PART_REF_PATTERN, TurnPart
from app.contracts.session_v2 import ASR_MAX_SEGMENTS, AsrSegment, QuestionDraft, TestFailure, _JudgeData, clean_asr


# ---------------------------------------------------------------------------
# Events  (into the Orchestrator: from the Backend, the candidate, or port results)
# ---------------------------------------------------------------------------


EVENT_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"


class _Event(BaseModel):
    ts: float = Field(..., ge=0, description="Seconds on the session clock.")
    # v2 (spec 2): the caller's id for this event; a resend with the same id is answered, not applied again
    event_id: str | None = Field(None, pattern=EVENT_ID_PATTERN)


class Start(_Event):
    type: Literal["start"] = "start"


class PlanReady(_Event):
    type: Literal["plan_ready"] = "plan_ready"
    plan: PlanContract


class AssignmentReady(_Event):
    type: Literal["assignment_ready"] = "assignment_ready"
    assignment: AssignmentContract


class LinkReady(_Event):
    type: Literal["link_ready"] = "link_ready"
    link: str


class CandidateJoined(_Event):
    type: Literal["candidate_joined"] = "candidate_joined"
    # v2 (spec 5.2, 6.3): ``proctor_t0`` of the room, epoch seconds; the one time origin of transcript and checkpoints
    t0: float | None = Field(None, ge=1e9, le=1e10)


class CandidateLeft(_Event):
    type: Literal["candidate_left"] = "candidate_left"


class CandidateRejoined(_Event):
    type: Literal["candidate_rejoined"] = "candidate_rejoined"


class JobLost(_Event):
    """v2, internal: the store found AI-turn job ``job_id`` pending past its timeout with no process running it
    (a restart, a cancelled job). Only the sweeper makes it (``STORE_EVENTS``); no HTTP caller may send it.

    The first loss issues the turn again as a new job (``attempt`` 2, same trigger); a second loss is an agent failure
    (``AgentFailed(error="job_lost")``, the v1 rule). A job that is no longer pending is refused as stale.
    """

    type: Literal["job_lost"] = "job_lost"
    job_id: str


class CvPlanReady(_Event):
    """v2, internal: the Planning Agent finished reading the CV against the JD (a background task of the store, spec
    4.3). Only the sweeper makes it (``STORE_EVENTS``); no HTTP caller may send it.

    The FSM keeps ``plan`` on the context while the session is v2, not ended, has no plan yet and ``body_hash`` is the
    body the analysis was made for (the session's ``create_hash``: a different body is a different CV, so its plan
    must not land here); any other case is ignored. No state change, no effect, no clock.
    """

    type: Literal["cv_plan_ready"] = "cv_plan_ready"
    plan: PlanContract
    body_hash: str


class CandidateRejoinStarted(_Event):
    """BE: the candidate asked for a join token again (v2, spec 3.5); holds the rejoin window, no field of its own."""

    type: Literal["candidate_rejoin_started"] = "candidate_rejoin_started"


class EndRequested(_Event):
    """BE: the interviewer / HR ends a ``quan_sat`` session (v2, spec 3.4). ``actor`` is checked at the door, not kept."""

    type: Literal["end_requested"] = "end_requested"


class SectionSwitched(_Event):
    """BE: the interviewer of a ``human`` session switches between Q&A and coding (v2, spec 5.1)."""

    type: Literal["section_switched"] = "section_switched"
    section: Literal["qa", "coding"]
    problem_index: int | None = Field(None, ge=0)  # the problem to open, when ``section`` is ``coding``


class PrecheckResult(_Event):
    type: Literal["precheck_result"] = "precheck_result"
    passed: bool
    consent: bool = False  # the candidate ticked "tôi đồng ý cho ghi hình" (identity, 2026-10-21)
    # v2: a separate tick, "use my data (personal details removed) to improve the AI". Never implied by ``consent``;
    # a missing field is False. The latest precheck_result wins. Goes to the report, never into the evidence pack.
    data_use_consent: bool = False
    detail: str = ""


class QuizAnswered(_Event):
    type: Literal["quiz_answered"] = "quiz_answered"
    index: int = Field(..., ge=0)
    choice: str = Field(..., pattern="^[ABCD]$")


class PartSubmitted(_Event):
    """The candidate submits the quiz or the current coding item early (#22)."""

    type: Literal["part_submitted"] = "part_submitted"
    # v2 names what is submitted (spec 5.1); a v1 session ignores both
    part: Literal["quiz", "coding"] | None = None
    problem_index: int | None = Field(None, ge=0)


MAX_TURN_PARTS = 20
SPEECH_S_MAX = 600  # ``CandidateSpoke.speech_s``: the longest answer start the Orchestrator believes (seconds)
_PARTS_ADAPTER: TypeAdapter[list[TurnPart]] = TypeAdapter(list[TurnPart])


class CandidateSpoke(_Event):
    type: Literal["candidate_spoke"] = "candidate_spoke"
    text: str
    # S4: this turn continues the previous candidate turn; the reply to that one was never played
    merge: bool = False
    # ASR fixer: the raw STT segments behind ``text`` and what was replaced; None when the worker sends none
    asr: list[AsrSegment] | None = Field(None, max_length=ASR_MAX_SEGMENTS)
    # The committed pieces of ``text`` (each with the ref a later ``transcript_revised`` names); None: the worker sends none
    parts: list[TurnPart] | None = Field(None, max_length=MAX_TURN_PARTS)
    # How long the candidate had been speaking when the worker sent this turn (seconds, 0..SPEECH_S_MAX): a duration, so
    # no clock skew between the worker's machine and the Orchestrator's. The turn starts at ``ts - speech_s``. None: unknown
    speech_s: float | None = None

    @field_validator("asr", mode="before")
    @classmethod
    def _clean_asr(cls, value: Any) -> Any:
        return clean_asr(value)  # oversize asr is trimmed, malformed asr dropped: never a reason to refuse the turn

    @field_validator("speech_s", mode="before")
    @classmethod
    def _clean_speech_s(cls, value: Any) -> Any:
        # like ``asr`` / ``parts``: a wrong type or an impossible duration (a bad VAD time) is dropped, never a reason to
        # refuse the candidate's turn
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value) if math.isfinite(value) and 0 <= value <= SPEECH_S_MAX else None

    @model_validator(mode="before")
    @classmethod
    def _clean_parts(cls, data: Any) -> Any:
        # like ``asr``: oversize or malformed pieces are never a reason to lose the candidate's live answer; the text
        # then stands as one piece nobody can revise
        if isinstance(data, dict) and data.get("parts") is not None:
            try:
                parts = _PARTS_ADAPTER.validate_python(data["parts"])
                ok = len(parts) <= MAX_TURN_PARTS
            except ValidationError:
                ok = False
            if not ok:
                data = {**data, "parts": [{"ref": None, "text": data.get("text")}]}
        return data

    @model_validator(mode="after")
    def _parts_match_text(self) -> "CandidateSpoke":
        # pieces that do not add up to ``text`` are not trusted: the text stands as one piece nobody can revise
        if self.parts is not None and " ".join(p.text for p in self.parts) != self.text:
            self.parts = [TurnPart(ref=None, text=self.text)]
        return self


INTERVIEWER_ID_PATTERN = r"^(iv|hr)-[A-Za-z0-9_.-]{1,160}$"  # spec 6.2: the interviewer's LiveKit identity


class InterviewerJoined(_Event):
    """Worker (v2, spec 5.2): the interviewer (or an HR observer) joined the room. HR is told in ``quan_sat``, without the name."""

    type: Literal["interviewer_joined"] = "interviewer_joined"
    participant_id: str = Field(..., pattern=INTERVIEWER_ID_PATTERN)
    name: str = Field("", max_length=200)


class InterviewerLeft(_Event):
    type: Literal["interviewer_left"] = "interviewer_left"
    participant_id: str = Field(..., pattern=INTERVIEWER_ID_PATTERN)
    name: str = Field("", max_length=200)


class InterviewerSpoke(_Event):
    """Worker (v2, spec 5.2): one line the interviewer said in a ``quan_sat`` session; it goes to the transcript only."""

    type: Literal["interviewer_spoke"] = "interviewer_spoke"
    participant_id: str = Field(..., pattern=INTERVIEWER_ID_PATTERN)
    name: str = Field("", max_length=200)
    text: str = Field(..., min_length=1, max_length=4000)
    asr: list[AsrSegment] | None = Field(None, max_length=ASR_MAX_SEGMENTS)

    @field_validator("asr", mode="before")
    @classmethod
    def _clean_asr(cls, value: Any) -> Any:
        return clean_asr(value)


class AgentTurn(_Event):
    """The Interview port's reply to a ``RequestAgentTurn`` effect."""

    type: Literal["agent_turn"] = "agent_turn"
    trigger: str
    text: str | None = None  # None: nothing to say (in Q&A: no questions left)
    log: QuestionDraft | None = None  # set when ``text`` is a question
    end_qa: bool = False  # no main questions left: end the Q&A part
    job_id: str | None = None  # v2: the job this reply answers; applied only while that job is pending


def flatten_files(files: dict[str, str]) -> str:
    """PROJECT files -> one string (sorted by path, each under a "// file:" label),
    so everything downstream keeps reading ``latest_code`` as text."""
    return "\n\n".join(f"// file: {path}\n{files[path]}" for path in sorted(files))


class CodeSnapshot(_Event):
    type: Literal["code_snapshot"] = "code_snapshot"
    code: str | None = None                 # DSA: one source text ("" = cleared everything)
    files: dict[str, str] | None = None     # PROJECT: {path: content}

    @model_validator(mode="after")
    def _one_of(self) -> "CodeSnapshot":
        if (self.code is None) == (self.files is None):
            raise ValueError("code_snapshot needs exactly one of code or files")
        return self


class CodeRun(_Event):
    type: Literal["code_run"] = "code_run"
    problem_index: int | None = Field(None, ge=0)  # v2 names the problem that was run; a v1 session ignores it
    passed: int = Field(..., ge=0)
    total: int = Field(..., ge=0)
    failures: list[TestFailure] = Field(default_factory=list)

    @model_validator(mode="after")
    def _counts(self) -> "CodeRun":
        if self.passed > self.total:
            raise ValueError("passed must be <= total")
        return self


class JudgeResult(_Event, _JudgeData):
    """v2 (spec 5.1): the BE sends the judge's result of a closed coding problem; the newest one per problem is kept."""

    type: Literal["judge_result"] = "judge_result"


class SignalReceived(_Event):
    type: Literal["signal_received"] = "signal_received"
    signal: ProctorSignal


class EpisodesDetected(_Event):
    """Proctor port output: episodes opened by the last signal (P1)."""

    type: Literal["episodes_detected"] = "episodes_detected"
    episodes: list[ProctorEpisode]


class HrDecision(_Event):
    type: Literal["hr_decision"] = "hr_decision"
    choice: HrChoice
    actor: str = Field(..., min_length=1)  # who decided, kept in the session log (identity)
    new_scheduled_at: float | None = None  # required for ``reschedule``


class CheckpointDecision(BaseModel):
    """v2: HR's call on one proctoring mark. It only records the call: no score and no verdict changes."""

    checkpoint_id: str = Field(..., min_length=1, max_length=256)
    decision: CheckpointDecisionValue


class ReviewSubmitted(_Event):
    """HR reviewed proctoring marks. v1: ``review`` (a batch of episodes, settles ``awaiting_review``). v2 (spec 5.1):
    ``decisions`` by ``checkpoint_id`` in ``completed``; ``actor`` is ``"kind:id"`` (the HTTP door fills it from the
    authenticated user). The HR's free-text ``note`` is kept by the BE, so it is not part of this event."""

    type: Literal["review_submitted"] = "review_submitted"
    review: IntegrityReview | None = None
    decisions: list[CheckpointDecision] = Field(default_factory=list, max_length=1000)
    actor: str | None = Field(None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _one_shape(self) -> "ReviewSubmitted":
        if (self.review is None) == (not self.decisions):
            raise ValueError("a review_submitted carries either a v1 review or v2 decisions")
        return self


class EvaluationDone(_Event):
    """Inspector + Proctor outputs, collected in parallel during ``evaluating``.

    v2: the result of grading job ``job_id`` over the evidence at ``evidence_version``; no Proctor ``risk`` (the
    integrity part of the report is built by code from the marks)."""

    type: Literal["evaluation_done"] = "evaluation_done"
    evaluation: EvaluationContract
    risk: RiskScore | None = None  # v1: always set
    job_id: str | None = None  # v2: the grading job this result answers; applied only while that job is pending
    evidence_version: int | None = Field(None, ge=1)  # v2: the evidence the grading read


class EvaluationFailed(_Event):
    """v2, internal: grading job ``job_id`` failed every attempt (spec 8.1). ``error`` is a short code, never a text
    the model wrote."""

    type: Literal["evaluation_failed"] = "evaluation_failed"
    job_id: str
    evidence_version: int = Field(..., ge=1)
    error: str = Field(..., pattern=r"^[a-z0-9_.-]{1,64}$")


class AgentFailed(_Event):
    type: Literal["agent_failed"] = "agent_failed"
    agent: str
    error: str
    job_id: str | None = None  # v2: the job that failed; applied only while that job is pending


class Tick(_Event):
    """Time passes; every deadline reached by ``ts`` fires."""

    type: Literal["tick"] = "tick"


class AgentSpoke(_Event):
    """The worker finished playing the agent's lines: the silence clock
    restarts from now. Optional: without it the clock counts from the agent turn request (R6)."""

    type: Literal["agent_spoke"] = "agent_spoke"


class CandidateMic(_Event):
    """S2: the candidate muted / unmuted their OWN microphone (the proctoring mute never counts).
    Raw state from the worker; every timing rule lives in the FSM."""

    type: Literal["candidate_mic"] = "candidate_mic"
    muted: bool


class HrQuestionAdded(_Event):
    """The HR observer queues a question for a part that is still running or still to come.

    Refused (``rejected``) when the part is over, on its last question, or not a spoken part.
    """

    type: Literal["hr_question_added"] = "hr_question_added"
    id: str = Field(..., min_length=1, max_length=64)
    text: str = Field(..., min_length=1, max_length=500)
    phase: SessionPhase


class WorkerDegraded(_Event):
    """v2: the voice worker lost a part of its pipeline (STT, TTS or the LLM) but the session goes on.

    The Orchestrator only tells HR (``ai_degraded``); it never changes state for it.
    """

    type: Literal["worker_degraded"] = "worker_degraded"
    component: Literal["stt", "tts", "llm"]
    error_code: str = Field(..., pattern=r"^[a-z0-9_.-]{1,64}$")


class WorkerLost(_Event):
    """v2, internal: the store saw no worker event for ``silent_s`` seconds in a room session (spec 3.6).

    Only the sweeper makes it (``STORE_EVENTS``); no HTTP caller may send it. Two steps, told apart by ``silent_s``:
    below ``worker_lost_hr_s`` it is the notice (``NotifyHr worker_lost``, nothing else changes); from there a
    screening/ai session in a part (``in_*``) goes to ``awaiting_hr``. In ``precheck`` that second step does not
    escalate: HR hears once (the notice) and the 15' limit ends the session as ``precheck_failed``. The store sends
    the notice step with ``silent_s`` capped at ``worker_lost_hr_s - 1``, so a late sweeper still tells HR first and
    escalates one round later.
    """

    type: Literal["worker_lost"] = "worker_lost"
    silent_s: float = Field(..., ge=0)


class ProctorCheckpoints(_Event):
    """Worker (v2, spec 5.2, 6.3): silent proctoring marks, new or grown. Upserted by ``checkpoint_id``; never changes
    the state and never makes the AI speak (the AI never stops a session for cheating; only HR sees marks)."""

    type: Literal["proctor_checkpoints"] = "proctor_checkpoints"
    checkpoints: list[ProctorCheckpoint] = Field(..., min_length=1, max_length=100)


class WorkerClosed(_Event):
    """Worker (v2, spec 5.2): this job pushed its marks for the last time (wave 3 waits for it before packing evidence)."""

    type: Literal["worker_closed"] = "worker_closed"
    job_id: str = Field(..., pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class TranscriptRevised(_Event):
    """Worker (v2): the re-transcribed text of one committed piece (``ref`` of a ``candidate_spoke`` part), for the
    post-session text only (the evidence, the report, ``session.transcript_ready``). Kept until the first grading job is
    issued; the live conversation never sees it. Never changes the state and makes nobody speak."""

    type: Literal["transcript_revised"] = "transcript_revised"
    ref: str = Field(..., pattern=PART_REF_PATTERN)
    text: str = Field(..., max_length=4000)


RecordingUrl = Annotated[str, StringConstraints(pattern=r"^https?://", max_length=2048)]


class RecordingComposite(BaseModel):
    """The one watchable recording of the room. The URL is a secret (expiring link): never logged, never in a webhook."""

    url: RecordingUrl = Field(..., repr=False)
    started_at: float


class RecordingTrack(BaseModel):
    """One audio track of the recording (the candidate, or one interviewer)."""

    role: Literal["candidate", "interviewer"]
    identity: str = Field(..., max_length=200)
    name: str = Field("", max_length=200)
    url: RecordingUrl = Field(..., repr=False)
    started_at: float


class RecordingReady(_Event):
    """BE (v2, spec 5.1): the egress finished. Stored for wave 3 (transcribe each track, delete the files)."""

    type: Literal["recording_ready"] = "recording_ready"
    composite: RecordingComposite
    tracks: list[RecordingTrack] = Field(default_factory=list, max_length=20)


class WorkerClosedRecord(BaseModel):
    """v2: a job that said it is done (``InterviewContext.worker_closed``)."""

    job_id: str
    at: float


class RecordingReadyRecord(BaseModel):
    """v2: the newest ``recording_ready`` kept on the context (``InterviewContext.recording``); not a live field."""

    composite: RecordingComposite
    tracks: list[RecordingTrack] = Field(default_factory=list)
    received_at: float


Event = Annotated[
    Union[
        Start, PlanReady, AssignmentReady, LinkReady, CandidateJoined, CandidateLeft,
        CandidateRejoined, PrecheckResult, QuizAnswered, PartSubmitted, CandidateSpoke,
        AgentTurn, CodeSnapshot, CodeRun, SignalReceived, EpisodesDetected, HrDecision,
        ReviewSubmitted, EvaluationDone, EvaluationFailed, AgentFailed, Tick, AgentSpoke, CandidateMic,
        HrQuestionAdded, WorkerDegraded, WorkerLost, JobLost, CvPlanReady, CandidateRejoinStarted, JudgeResult,
        EndRequested, SectionSwitched, InterviewerJoined, InterviewerLeft, InterviewerSpoke,
        ProctorCheckpoints, WorkerClosed, RecordingReady, TranscriptRevised,
    ],
    Field(discriminator="type"),
]
EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(Event)

# Events a scenario file or a person at the manual prompt may send; the others
# are produced by the runner from port results.
EXTERNAL_EVENTS = frozenset({
    "candidate_joined", "candidate_left", "candidate_rejoined", "precheck_result",
    "quiz_answered", "part_submitted", "candidate_spoke", "code_snapshot", "code_run",
    "signal_received", "hr_decision", "review_submitted", "agent_failed", "tick", "agent_spoke",
    "candidate_mic", "hr_question_added", "worker_degraded", "candidate_rejoin_started", "judge_result",
    "end_requested", "section_switched", "interviewer_joined", "interviewer_left", "interviewer_spoke",
    "proctor_checkpoints", "worker_closed", "recording_ready", "transcript_revised",
})
# Events only the SessionStore makes (the sweeper); never from HTTP, a scenario file or the manual prompt.
STORE_EVENTS = frozenset({"worker_lost", "job_lost", "cv_plan_ready"})
# v2: results of a slow job (they carry its ``job_id``). Only the store's JobRunner sends them, in process
# (``SessionStore.send(caller="job")``); never HTTP. The grading results: ``evaluation_done`` / ``evaluation_failed``.
JOB_EVENTS = frozenset({"agent_turn", "agent_failed", "evaluation_done", "evaluation_failed"})

# Q&A lines that are not the question being waited on (Task 5 skips them when re-asking).
# ``answer_reask`` is also a side line for counting but holds the pending question; ``encourage_unknown`` (KL) and
# ``keep_going`` (a too-short last answer: "bạn cứ nói tiếp nhé") are not.
QA_SIDE_MOVES = frozenset({"nudge", "unclear", "move_on_check", "audio_check", "wait", "skip_refused",
                           "answer_reask", "encourage_unknown", "keep_going"})
