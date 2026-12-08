"""v2 session body (Backend -> Orchestrator, POST /sessions).

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.
"""

from __future__ import annotations

import hashlib
import json
import logging
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from app.contracts.enums import GuardResult, QuestionSource, ScoreColumn, SessionPhase, Variant
from app.contracts.planning import PlanContract
from app.contracts.assignment import AssignmentContract
from app.contracts.transcript import TranscriptContract
from app.contracts.proctoring import ProctorEpisode

logger = logging.getLogger("app.contracts")


# ---------------------------------------------------------------------------
# v2 session body  (Backend -> Orchestrator, POST /sessions; spec hop-dong-api-v2.md 3.1 and 4.1)
# ---------------------------------------------------------------------------

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"
_Weight = Annotated[float, Field(gt=0, le=100)]


class SessionType(str, Enum):
    """What kind of session this is (3.1)."""

    oa = "oa"
    screening = "screening"
    human = "human"


class SessionMode(str, Enum):
    """Who runs the conversation: the AI, or an observing human interviewer."""

    ai = "ai"
    quan_sat = "quan_sat"


# The four combinations 3.1 allows; any other pair is a 422 at creation.
VALID_KINDS: frozenset[tuple[SessionType, SessionMode | None]] = frozenset(
    {
        (SessionType.oa, None),
        (SessionType.screening, SessionMode.ai),
        (SessionType.screening, SessionMode.quan_sat),
        (SessionType.human, SessionMode.quan_sat),
    }
)


class FollowUp(BaseModel):
    """How far the AI may probe one question (only meaningful in ``mode: ai``)."""

    enabled: bool = True
    max: int = Field(2, ge=0, le=3)


class SessionQuestion(BaseModel):
    """One question HR wrote for a screening / human session."""

    id: str = Field(..., min_length=1, max_length=64)
    text: str = Field(..., min_length=1, max_length=1000)
    competency: ScoreColumn
    probe: str = Field("", max_length=1000)
    required: bool = False
    follow_up: FollowUp = Field(default_factory=FollowUp)


class ClosingBlock(BaseModel):
    """The candidate's-questions part at the end of a screening/ai session."""

    minutes: int = Field(..., ge=1, le=30)
    facts: list[str] = Field(default_factory=list, max_length=20)


class ScreeningBlock(BaseModel):
    questions: list[SessionQuestion] = Field(..., max_length=40)
    weights: dict[ScoreColumn, _Weight] | None = None
    closing: ClosingBlock | None = None


class OaQuizItem(BaseModel):
    """A quiz item from the bank; ``options`` are in the order the candidate sees them."""

    id: str = Field(..., min_length=1, max_length=64)
    version: int = Field(..., ge=0)
    skill: str
    prompt: str
    options: list[str] = Field(..., min_length=4, max_length=4)
    answer: str = Field(..., pattern="^[ABCD]$")


class OaQuiz(BaseModel):
    minutes: int = Field(..., ge=1, le=30)
    items: list[OaQuizItem] = Field(..., min_length=1, max_length=20)


class OaProblem(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    version: int = Field(..., ge=0)
    title: str
    statement: str
    minutes: int = Field(..., ge=1, le=60)
    languages: list[Literal["python", "javascript"]] = Field(..., min_length=1)


class OaCoding(BaseModel):
    problems: list[OaProblem] = Field(..., min_length=1, max_length=5)


class OaBlock(BaseModel):
    bank_version: str
    quiz: OaQuiz | None = None
    coding: OaCoding | None = None

    @model_validator(mode="after")
    def _needs_a_part(self) -> "OaBlock":
        if self.quiz is None and self.coding is None:
            raise ValueError("an oa session needs a quiz, a coding part, or both")
        return self


class HumanProblem(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    version: int = Field(..., ge=0)
    title: str
    statement: str


class HumanBlock(BaseModel):
    start_section: Literal["qa", "coding"] = "qa"
    questions: list[SessionQuestion] = Field(default_factory=list, max_length=40)
    weights: dict[ScoreColumn, _Weight] | None = None
    problems: list[HumanProblem] = Field(default_factory=list, max_length=5)


class CandidateInfo(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    cv_text: str = ""


class JobInfo(BaseModel):
    position: str = Field(..., min_length=1, max_length=200)
    # Narrower than SeniorityLevel on purpose: v2 has no ``manager`` (spec 4.1).
    level: Literal["intern", "junior", "mid", "senior"]
    jd_text: str = Field(..., min_length=1)


class SessionCreate(BaseModel):
    """Body of ``POST /sessions`` in v2 (4.1): one session, one block that matches its type."""

    session_id: str = Field(..., pattern=_SAFE_ID)
    application_id: str = Field(..., pattern=_SAFE_ID)
    session_type: SessionType
    mode: SessionMode | None
    language: Literal["vi", "en"]
    # Epoch seconds; the bounds reject a milliseconds value.
    scheduled_at: float = Field(..., ge=1e9, le=1e10)
    duration_minutes: int | None = None
    candidate: CandidateInfo
    job: JobInfo
    hr_notes: str = Field("", max_length=2000)
    # HR's bar for this session (0-5): the report says pass when the overall score is at or above it.
    pass_threshold: float = Field(3.0, ge=0, le=5)
    screening: ScreeningBlock | None = None
    oa: OaBlock | None = None
    human: HumanBlock | None = None

    @field_validator("pass_threshold")
    @classmethod
    def _two_decimals(cls, value: float) -> float:
        """The report shows the threshold with two decimals, so the one compared is the one HR reads."""
        return round(value, 2)

    @model_validator(mode="after")
    def _consistent(self) -> "SessionCreate":
        if (self.session_type, self.mode) not in VALID_KINDS:
            raise ValueError(f"invalid session_type/mode: {self.session_type.value}/{self.mode}")
        blocks = {"screening": self.screening, "oa": self.oa, "human": self.human}
        present = sorted(name for name, block in blocks.items() if block is not None)
        if present != [self.session_type.value]:
            raise ValueError(f"exactly the {self.session_type.value!r} block is required, got {present}")
        if self.session_type != SessionType.oa:
            limit = 30 if self.mode == SessionMode.ai else 120
            if self.duration_minutes is None or not 1 <= self.duration_minutes <= limit:
                raise ValueError(f"duration_minutes must be 1-{limit} for {self.session_type.value}/{self.mode.value}")
        if self.screening is not None:
            if self.mode != SessionMode.ai and self.screening.closing is not None:
                raise ValueError("closing is only valid in mode 'ai'")
            if self.mode == SessionMode.ai and not self.screening.questions:
                raise ValueError("a screening/ai session needs at least one question")
        block = self.screening or self.human
        if block is not None:
            ids = [q.id for q in block.questions]
            if len(ids) != len(set(ids)):
                raise ValueError("question ids must be unique")
        if self.human is not None and self.human.start_section == "coding" and not self.human.problems:
            raise ValueError("a human session that starts in coding needs at least one problem")
        return self


def session_body_hash(spec: SessionCreate) -> str:
    """sha256 of the canonical body: independent of key order, equal for written-out defaults."""
    canonical = json.dumps(spec.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# Follow-up kinds the model picks for a dig/clarify line (prompt v8+); None for every other line.
FollowUpKind = Literal["why_chose", "difficulty", "example", "steps", "how_it_works", "result", "own_role"]


class QuestionDraft(BaseModel):
    """How the Interview port labels a question it asks (I15, claim B)."""

    source: QuestionSource
    move: str = ""  # follow-up move name; empty for a pre-written question
    kind: FollowUpKind | None = None  # follow-up kind (v8+ dig/clarify), None otherwise and in older logs
    guard: GuardResult
    main_index: int | None = None  # 0-based main question number when the spoken line is a main question (also "câu cuối")
    draft_text: str = ""           # first LLM draft, kept when the guard replaced it
    guard_reasons: list[str] = Field(default_factory=list)
    guard_error: str = ""
    final_source: str = ""  # prewritten | fixed | fixed_fallback | reask | llm | llm_regenerated | safe_fallback | silent_fallback | next_prewritten
    prompt_version: str = ""
    model: str = ""
    gen_latency_s: float | None = None
    guard_latency_s: float | None = None
    llm_error: str = ""
    note: str = ""
    context_text: str = ""
    llm_call_ids: list[str] = Field(default_factory=list)  # LlmCallLog.call_id of each call behind this turn


class AgentReply(BaseModel):
    """Interview port → Orchestrator: what the agent says next (``text=None``: nothing)."""

    text: str | None = None
    log: QuestionDraft | None = None  # set when ``text`` is a question
    end_qa: bool = False  # no main questions left: end the Q&A part


class QuestionLog(BaseModel):
    """One question the agent asked: the unit the human labels blind for claim B."""

    interview_id: str
    variant: Variant
    phase: SessionPhase
    turn_index: int | None = Field(None, ge=0)  # index in transcript.turns; None: nothing was said
    ts: float
    trigger: str
    text: str
    source: QuestionSource
    move: str = ""
    kind: FollowUpKind | None = None  # follow-up kind (v8+ dig/clarify), None otherwise and in older logs
    guard: GuardResult
    main_index: int | None = None  # 0-based main question number when the spoken line is a main question (also "câu cuối")
    draft_text: str = ""           # first LLM draft, kept when the guard replaced it
    guard_reasons: list[str] = Field(default_factory=list)
    guard_error: str = ""
    final_source: str = ""  # prewritten | fixed | fixed_fallback | reask | llm | llm_regenerated | safe_fallback | silent_fallback | next_prewritten
    prompt_version: str = ""
    model: str = ""
    gen_latency_s: float | None = None
    guard_latency_s: float | None = None
    llm_error: str = ""
    note: str = ""
    context_text: str = ""
    llm_call_ids: list[str] = Field(default_factory=list)  # LlmCallLog.call_id of each call behind this turn


class QuizResult(BaseModel):
    correct: int = Field(..., ge=0)
    total: int = Field(..., ge=1)
    wrong_skills: list[str] = Field(default_factory=list)  # missed or unanswered, first-miss order
    submitted_at: float
    early: bool  # submitted before the deadline (#22)

    @model_validator(mode="after")
    def _counts(self) -> "QuizResult":
        if self.correct > self.total:
            raise ValueError("correct must be <= total")
        return self


class TestFailure(BaseModel):
    """One failing test case of a code run (input, expected output, actual output)."""

    __test__ = False  # not a pytest class

    input: str
    expected: str
    got: str


class RunResult(BaseModel):
    passed: int = Field(..., ge=0)
    total: int = Field(..., ge=0)
    ts: float
    failures: list[TestFailure] = Field(default_factory=list)

    @model_validator(mode="after")
    def _counts(self) -> "RunResult":
        if self.passed > self.total:
            raise ValueError("passed must be <= total")
        return self


class ProblemResult(BaseModel):
    index: int = Field(..., ge=0)
    started_at: float
    submitted_at: float
    early: bool
    auto_submitted: bool  # time ran out: the latest saved code was submitted (#18)
    code: str
    last_run: RunResult | None = None


class ClosedPart(BaseModel):
    """v2: a quiz or one coding problem that has closed, and why (the ``session.part_closed`` webhook, spec 5.3)."""

    part: Literal["quiz", "coding"]
    problem_index: int | None = Field(None, ge=0)  # None for the quiz
    reason: Literal["submitted", "time_up", "section_end", "ended"]
    closed_at: float


class JudgeGroup(BaseModel):
    """v2: passed / total of one test group (``sample`` / ``basic`` / ``edge`` / ``large``) in a judge result (spec 7.1)."""

    passed: int = Field(..., ge=0)
    total: int = Field(..., ge=0)

    @model_validator(mode="after")
    def _counts(self) -> "JudgeGroup":
        if self.passed > self.total:
            raise ValueError("passed must be <= total")
        return self


class _JudgeData(BaseModel):
    """What the judge said about one closed coding problem (spec 5.1 ``judge_result``). Bounds are Claude chọn."""

    problem_index: int = Field(..., ge=0)
    problem_id: str = Field(..., min_length=1, max_length=64)
    version: int = Field(..., ge=0)
    language: Literal["python", "javascript"]
    trigger: Literal["submit", "time_up", "section_end", "ended"]
    status: Literal["ok", "judge_error", "timeout"]
    code: str = Field(..., max_length=100_000)  # the code the judge ran: the BE is the source of code (spec 5.1)
    code_sha256: str = Field(..., pattern="^[0-9a-f]{64}$")
    groups: dict[Annotated[str, StringConstraints(min_length=1, max_length=32)], JudgeGroup] = Field(
        default_factory=dict, max_length=10)
    score: int | None = Field(None, ge=0, le=100)  # computed at the judge; None when it failed or nothing hidden ran
    judge_version: str = Field(..., min_length=1, max_length=32)


class JudgeRecord(_JudgeData):
    """v2: the newest judge result kept for a problem (``InterviewContext.judge_results``; Wave 3's Inspector reads it)."""

    received_at: float


class AsrReplacement(BaseModel):
    """One change the ASR fixer made to the raw STT text (counts toward the audit trail, never scored)."""

    original: str = Field(..., max_length=80)
    replacement: str = Field(..., max_length=80)
    layer: Literal["match", "llm"]
    score: float | None = None


class AsrSegment(BaseModel):
    """One STT segment as heard (``raw``) and what the fixer replaced in it. Caps keep a bad body from bloating
    the checkpoint (Claude chọn)."""

    raw: str = Field(..., max_length=4000)
    replacements: list[AsrReplacement] = Field(default_factory=list, max_length=20)


ASR_MAX_SEGMENTS = 30  # per event
ASR_MAX_RAW = 4000
ASR_MAX_REPLACEMENTS = 20  # per segment
ASR_MAX_TERM = 80


def trim_asr(value: Any) -> Any:
    """Cut an ``asr`` payload down to the caps instead of refusing it (the server never refuses a turn over
    audit data): first 30 segments, ``raw`` cut to 4000 chars, first 20 replacements per segment, replacements
    whose ``original``/``replacement`` exceed 80 chars dropped. Returns plain dicts; anything not shaped like a
    list of segments is returned untouched for the normal validation. Logs one line, counts only (Claude chọn)."""
    if not isinstance(value, list):
        return value
    items = [x.model_dump() if isinstance(x, AsrSegment) else x for x in value]
    if not all(isinstance(x, dict) and isinstance(x.get("raw"), str)
               and isinstance(x.get("replacements", []), list) for x in items):
        return value
    out: list[dict] = []
    raw_cut = repl_dropped = 0
    for seg in items[:ASR_MAX_SEGMENTS]:
        raw = seg["raw"]
        if len(raw) > ASR_MAX_RAW:
            raw, raw_cut = raw[:ASR_MAX_RAW], raw_cut + 1
        repls = [r.model_dump() if isinstance(r, AsrReplacement) else r for r in seg.get("replacements", [])]
        kept = [r for r in repls if not (isinstance(r, dict) and (
            len(str(r.get("original", ""))) > ASR_MAX_TERM or len(str(r.get("replacement", ""))) > ASR_MAX_TERM))]
        kept = kept[:ASR_MAX_REPLACEMENTS]
        repl_dropped += len(repls) - len(kept)
        out.append({**seg, "raw": raw, "replacements": kept})
    for seg in items[ASR_MAX_SEGMENTS:]:  # replacements of the cut segments count as dropped too
        repl_dropped += len(seg.get("replacements", []))
    cut = len(items) - len(out)
    if cut or repl_dropped or raw_cut:
        logger.info("asr trimmed: %d segments, %d replacements dropped, %d raw cut", cut, repl_dropped, raw_cut)
    return out


def clean_asr(value: Any) -> list[AsrSegment] | None:
    """``trim_asr`` then validate: a malformed ``asr`` (wrong type, segment without ``raw``, bad replacement) is
    dropped whole (None), never a reason to refuse the turn. Logs one counts-only line (Claude chọn)."""
    if value is None:
        return None
    try:
        return [AsrSegment.model_validate(x) for x in trim_asr(value)]
    except (ValueError, TypeError):  # pydantic's ValidationError is a ValueError
        logger.info("asr dropped: malformed")
        return None


class AsrLogEntry(BaseModel):
    """Raw segments of one ``candidate_spoke``, filed under the transcript turn it ended up in."""

    turn_index: int = Field(..., ge=0)
    ts: float
    segments: list[AsrSegment] = Field(..., min_length=1)


class SlowJob(BaseModel):
    """v2: slow work the runner recorded instead of doing it inside the step (an AI turn, a scoring).

    Its result comes back as an event with this ``job_id`` and applies only while the job is still pending."""

    job_id: str  # ``{interview_id}:j{n}``, ``n`` counted per session (``InterviewContext.job_seq``)
    kind: Literal["agent_turn", "evaluation"]
    trigger: str | None  # agent_turn: the trigger of the requested turn
    evidence_version: int | None  # evaluation: the evidence the scoring reads
    issued_at: float  # session clock of the step that issued it
    attempt: int = 1


class Attempt(BaseModel):
    """A previous attempt kept when HR reschedules a partial session (#27)."""

    ended_at: float
    transcript: TranscriptContract
    quiz_result: QuizResult | None = None
    problem_results: list[ProblemResult] = Field(default_factory=list)
    episodes: list[ProctorEpisode] = Field(default_factory=list)
    question_log: list[QuestionLog] = Field(default_factory=list)
    asr_log: list[AsrLogEntry] = Field(default_factory=list)


class InspectorInput(BaseModel):
    """Everything the Inspector may see: content only, never proctoring data (#12)."""

    interview_id: str
    candidate_name: str
    position: str
    plan: PlanContract
    assignment: AssignmentContract
    transcript: TranscriptContract
    quiz_result: QuizResult | None = None
    problem_results: list[ProblemResult] = Field(default_factory=list)
    complete: bool = True
    # The session language (R2): ``inspector_input`` fills it from the session; a v1 session is Vietnamese.
    language: Literal["vi", "en"] = "vi"
