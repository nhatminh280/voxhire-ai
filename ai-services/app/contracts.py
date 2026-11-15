"""Typed contracts for the multi-agent interview system (treatment).

These Pydantic models are the *machine-readable* interface between the
Orchestrator and every agent (Planning, Assignment, Interview, Inspector,
Proctor), and between the Orchestrator and the Backend. They replace the
reference system's free-text markdown "briefs", which coupled agents through
prose and broke silently.

Design rules:
- Every cross-agent message is a typed contract defined here. Human-facing
  prose lives only in dedicated ``*_narrative`` fields and is never
  load-bearing (no downstream logic parses it).
- Enums are closed sets; validation happens at the service boundary.
- These contracts are ALSO the schema of the evaluation corpus, so the eval
  harness imports the exact models the system runs on — no schema drift.

Pydantic v2.
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field, TypeAdapter, model_validator


# ---------------------------------------------------------------------------
# Enums (closed sets)
# ---------------------------------------------------------------------------


class SeniorityLevel(str, Enum):
    """Session level, chosen by HR when creating the interview (I4: intern → senior)."""

    intern = "intern"
    junior = "junior"
    mid = "mid"
    senior = "senior"
    manager = "manager"  # kept for old data; has no level defaults (orchestrator/config.py)


class Track(str, Enum):
    """Assessment track. Decides chart set + which assignment is built."""

    tech = "tech"
    nontech = "nontech"


class CodingMode(str, Enum):
    """Two flavours of a coding challenge with opposite AI-assist policy."""

    dsa = "dsa"          # self-contained algorithm — AI assistant disabled
    project = "project"  # applied build — AI assistant enabled


class AssignmentType(str, Enum):
    coding = "coding"
    cognitive = "cognitive"


class Recommendation(str, Enum):
    strong_hire = "strong_hire"
    hire = "hire"
    lean_hire = "lean_hire"
    no_hire = "no_hire"
    strong_no_hire = "strong_no_hire"


class Severity(str, Enum):
    info = "info"
    low = "low"
    medium = "medium"
    high = "high"


class RiskLevel(str, Enum):
    clean = "clean"
    low = "low"
    medium = "medium"
    high = "high"


class SessionValidity(str, Enum):
    """Outcome of the tier-2 integrity review (decision #14, option 1)."""

    pending_review = "pending_review"  # episodes exist, no human review yet
    valid = "valid"
    invalidated = "invalidated"        # confirmed cheating → re-interview; score untouched


class SessionPhase(str, Enum):
    """Which part of the live session the candidate is in (I5)."""

    quiz = "quiz"        # multiple choice on screen, agent silent (I6)
    qa = "qa"            # spoken questions
    coding = "coding"    # coding interview (intern/junior), AI assistant off
    project = "project"  # short project (mid/senior), in-page AI assistant on (I8)
    closing = "closing"  # the candidate asks, the agent answers from HR's facts (structure v2)


class InterviewState(str, Enum):
    """Explicit FSM state owned by the Orchestrator (docs/thiet-ke-bo-xuong.md §4)."""

    created = "created"
    planned = "planned"
    assigned = "assigned"
    scheduled = "scheduled"
    precheck = "precheck"          # device check, max 15' (#23)
    in_quiz = "in_quiz"
    in_qa = "in_qa"
    in_coding = "in_coding"        # coding interview or project, one clock per item (I11)
    in_closing = "in_closing"      # the candidate's questions (structure v2), after coding
    disconnected = "disconnected"  # 5' to rejoin, clock keeps running (#5)
    # SOW-11: one generic in-session state walking snapshot.phases, and a
    # pause that keeps the exact place on any failure (SOW-08). Added beside
    # the per-part states, which stay until the FSM moves over (M3).
    in_phase = "in_phase"
    paused = "paused"
    awaiting_hr = "awaiting_hr"    # HR decides, system decides after 24 h (#6, #20)
    evaluating = "evaluating"
    awaiting_review = "awaiting_review"  # a human reviews flagged episodes on video (#21)
    completed = "completed"
    failed = "failed"
    canceled = "canceled"


class Variant(str, Enum):
    """Internal baselines (I15). Same code, different switches (orchestrator/config.py)."""

    V1 = "V1"  # structured protocol: pre-written questions only, no adaptation
    V2 = "V2"  # V3 without the question guard
    V3 = "V3"  # the real system: adaptive + guard


class Difficulty(str, Enum):
    easy = "easy"
    medium = "medium"
    hard = "hard"


class ScoreColumn(str, Enum):
    """The 5 fixed scoring columns shared by every IT area (I3, rubric.md §4)."""

    technical_depth = "technical_depth"
    domain_knowledge = "domain_knowledge"
    problem_solving = "problem_solving"
    communication = "communication"
    collaboration = "collaboration"


class SkillKind(str, Enum):
    """Why a JD skill is asked about (I2, I2b)."""

    core = "core"            # the JD asks for it
    verify_cv = "verify_cv"  # the CV claims it: check it is real
    jd_gap = "jd_gap"        # the JD requires it, the CV is silent


class QaPurpose(str, Enum):
    main = "main"
    check = "check"                  # verification question (I2b)


class QuestionSource(str, Enum):
    prewritten = "prewritten"  # written before the session, guard-checked offline
    generated = "generated"    # generated live from the answer or the code
    fixed = "fixed"            # fixed refusal / nudge sentence, no LLM (I29.3)


class GuardResult(str, Enum):
    passed = "passed"
    blocked = "blocked"
    off = "off"                        # guard switched off (V2)
    not_applicable = "not_applicable"  # pre-written question
    regenerated = "regenerated"        # blocked once, regenerated and passed (I29.5)
    fallback = "fallback"              # guard/LLM budget spent: safe fallback sentence (I29.4)


class HrChoice(str, Enum):
    """HR buttons at 'Chờ HR quyết' (#6) and after a no-show / failed device check."""

    score_partial = "score_partial"
    cancel = "cancel"
    reschedule = "reschedule"


class Drive(str, Enum):
    """Who moves the session forward (SOW-02 §3)."""

    auto = "auto"      # the FSM (proctored OA, AI-led screening)
    manual = "manual"  # the human interviewer (human-led)


class AnswerEndReason(str, Enum):
    """How an AI-led answer was closed (SOW-03 §3.3)."""

    button = "button"                        # the candidate pressed "Done"
    said_done = "said_done"                  # "xong" / "I'm done" after a prompt or unprompted
    silence_confirmed = "silence_confirmed"  # silent after the confirm prompts
    skipped = "skipped"                      # an HR-skippable question the candidate skipped
    disconnected = "disconnected"            # closed by a drop, re-asked on rejoin


class EndReason(str, Enum):
    completed = "completed"
    no_show = "no_show"                  # #19
    precheck_failed = "precheck_failed"  # #23
    hr_canceled = "hr_canceled"
    agent_failed = "agent_failed"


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


# ---------------------------------------------------------------------------
# Planning contract  (Orchestrator ← Planning Agent)
# ---------------------------------------------------------------------------


class PlanContract(BaseModel):
    """Output of the Planning Agent: the CV/JD analysis (kept on reschedule, #27).

    Timing and the coding format are not here: they come from the per-level
    defaults + HR overrides (``AssignmentDirective``, I10).
    """

    seniority_level: SeniorityLevel
    seniority_reason: str = Field("", max_length=160)
    domain: str = ""
    competencies: list[Competency] = Field(..., min_length=3)
    jd_skills: list[JdSkill] = Field(..., min_length=1)
    skill_evidence: list[SkillEvidence] = Field(default_factory=list)

    # Human-facing prose (optional, non-load-bearing).
    interview_narrative: str = ""
    evaluation_narrative: str = ""

    source: str = "planning-agent"

    @model_validator(mode="after")
    def _columns_consistent(self) -> "PlanContract":
        names = [c.name for c in self.competencies]
        if len(names) != len(set(names)):
            raise ValueError("each score column may appear only once")
        missing = {s.column for s in self.jd_skills} - set(names)
        if missing:
            raise ValueError(
                f"jd_skills point at columns with no weight: {sorted(m.value for m in missing)}"
            )
        return self


class ProblemSpec(BaseModel):
    """One coding item to build: difficulty + its own clock (I9, I11)."""

    difficulty: Difficulty
    minutes: int = Field(..., ge=1, le=60)


class AssignmentDirective(BaseModel):
    """What the Assignment Agent must build.

    Computed by the Orchestrator from per-level defaults + HR overrides
    (orchestrator/config.py, I10); no LLM decides it.
    """

    coding_mode: CodingMode  # dsa = coding interview (intern/junior), project = mid/senior (I7)
    ai_assistant_enabled: bool
    quiz_count: int = Field(..., ge=1, le=20)
    quiz_minutes: int = Field(..., ge=1, le=30)
    qa_minutes: int = Field(..., ge=1, le=30)
    problems: list[ProblemSpec] = Field(..., min_length=1, max_length=5)

    @model_validator(mode="after")
    def _consistent(self) -> "AssignmentDirective":
        if self.ai_assistant_enabled != (self.coding_mode == CodingMode.project):
            raise ValueError("the AI assistant is on exactly in project mode (I8)")
        if self.coding_mode == CodingMode.project and len(self.problems) > 2:
            raise ValueError("project mode has 1-2 projects (I9)")
        return self


class HrOverrides(BaseModel):
    """Per-session changes HR makes when creating the interview (I10)."""

    quiz_count: int | None = Field(None, ge=1, le=20)
    quiz_minutes: int | None = Field(None, ge=1, le=30)
    qa_minutes: int | None = Field(None, ge=1, le=30)
    problems: list[ProblemSpec] | None = Field(None, min_length=1, max_length=5)
    coding_mode: CodingMode | None = None  # HR forces DSA or project; None = the level/position rule
    # B11: the Q&A questions HR approved on plan review, in asking order (must-ask first, ``required``).
    # Asked verbatim before the generated ones; a generated question with the same text is dropped.
    qa_questions: list["QaQuestion"] | None = Field(None, max_length=40)
    # Structure v2 (create form): no test part at all -> the session goes from Q&A to the closing.
    skip_coding: bool = False
    # Structure v2: the candidate's questions after coding (None = no such part) and the facts the
    # agent may answer from (anything else: HR follows up).
    closing_minutes: int | None = Field(None, ge=1, le=30)
    closing_facts: list[str] = Field(default_factory=list, max_length=20)


# ---------------------------------------------------------------------------
# Assignment contract  (Orchestrator ← Assignment Agent)
# ---------------------------------------------------------------------------


class TestCase(BaseModel):
    label: str
    inputs: list = Field(default_factory=list)
    expected: object | None = None


class QuizQuestion(BaseModel):
    """One on-screen multiple-choice question, tagged with the JD skill it tests (missed skills go in the report)."""

    prompt: str
    options: list[str] = Field(..., min_length=4, max_length=4)
    answer: str = Field(..., pattern="^[ABCD]$")
    skill: str


class QaQuestion(BaseModel):
    """A pre-written spoken question (I2, I2b), guard-checked before the session."""

    skill: str
    text: str
    purpose: QaPurpose = QaPurpose.main
    # B11: an HR must-ask question. The clock never cuts it: the 2' warning does not announce the
    # last question while two or more are unasked, and Q&A time is extended until all are asked.
    required: bool = False


class HrLiveQuestion(BaseModel):
    """A question the HR observer added during the live session (queued at the end of its part)."""

    id: str = Field(..., min_length=1, max_length=64)
    text: str = Field(..., min_length=1, max_length=500)
    phase: SessionPhase
    added_at: float


class CodingProblem(BaseModel):
    """One coding-interview problem or one short project (I9). Timing is in the directive."""

    title: str
    difficulty: Difficulty
    statement: str
    function_name: str = "solution"
    starter_code: str = "def solution():\n    pass\n"
    starter_files: dict[str, str] = Field(default_factory=dict)  # project mode
    test_cases: list[TestCase] = Field(default_factory=list)


class AssignmentContract(BaseModel):
    """Output of the Assignment Agent: all test material for one attempt.

    Q&A questions live here (not in the plan) so a reschedule after a partial
    session regenerates quiz, questions and problems while keeping the CV/JD
    analysis (#27).
    """

    quiz: list[QuizQuestion] = Field(..., min_length=1)
    qa_questions: list[QaQuestion] = Field(..., min_length=1)
    problems: list[CodingProblem] = Field(..., min_length=1)
    summary: str = ""
    source: str = "assignment-agent"


# ---------------------------------------------------------------------------
# Transcript contract  (Orchestrator ← Interview Agent, streamed)
# ---------------------------------------------------------------------------


class TranscriptTurn(BaseModel):
    role: str = Field(..., pattern="^(agent|candidate)$")
    content: str
    ts: float | None = None
    # Which competency this turn was probing (set by the adaptive orchestrator).
    competency: str | None = None
    phase: SessionPhase | None = None  # which part of the session this turn belongs to


class TranscriptContract(BaseModel):
    interview_id: str
    turns: list[TranscriptTurn] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Proctoring contracts  (Orchestrator/Proctor Agent ← browser signals)
# ---------------------------------------------------------------------------


class ProctorSignal(BaseModel):
    """One raw anti-cheat signal emitted by the candidate's browser.

    Input to the Proctor Agent's fusion layer. ``kind`` is open on purpose so
    new detectors (audio, keystroke, ...) can be added without a schema change.
    """

    kind: str
    severity: Severity
    ts: float
    detail: str = ""


class ProctorContext(BaseModel):
    """Orchestrator → Proctor: what the candidate is allowed to do right now.

    The reference browser hook has no notion of phase or policy. Passing it
    lets the Proctor discount behaviour that is legitimate in the current
    phase (e.g. looking down at the keyboard while coding).
    """

    phase: SessionPhase
    ai_assistant_enabled: bool = False
    coding_mode: CodingMode | None = None


class ProctorEpisode(BaseModel):
    """One violation episode: consecutive signals of one kind, merged server-side.

    The browser re-reports a persisting violation every 0.25–8 s, so counting
    raw signals conflates duration with frequency. Episodes are also the unit
    the ground-truth labels use (``CheatLabel`` segments). One episode = one
    realtime notification to HR and one on-screen warning to the candidate.
    """

    kind: str
    start_ts: float
    end_ts: float
    n_signals: int = Field(1, ge=1)
    phase: SessionPhase | None = None

    @model_validator(mode="after")
    def _ordered(self) -> "ProctorEpisode":
        if self.end_ts < self.start_ts:
            raise ValueError("end_ts must be >= start_ts")
        return self


class SignalRecord(BaseModel):
    """A raw signal as stored by the Orchestrator, with the session part it arrived in.

    The Orchestrator keeps every signal, so the Proctor stays stateless and a
    resumed session loses nothing (durable state).
    """

    signal: ProctorSignal
    phase: SessionPhase | None = None


class RiskScore(BaseModel):
    """Proctor Agent output: a fused, calibrated risk assessment.

    Replaces the reference's fixed-threshold integrity summary. ``score`` is a
    continuous calibrated probability; ``level`` is the bucketed label.
    """

    score: float = Field(..., ge=0.0, le=1.0, description="Calibrated P(cheat).")
    level: RiskLevel
    counts_by_kind: dict[str, int] = Field(default_factory=dict)
    total_signals: int = 0
    high_severity_count: int = 0
    episodes: list[ProctorEpisode] = Field(default_factory=list)
    # Per-kind evidence for the noisy-OR score: sum of -ln(1 - P(real)) over that
    # kind's episodes, so score == 1 - exp(-sum(contributions.values())).
    contributions: dict[str, float] = Field(default_factory=dict)
    note: str = ""


# ---------------------------------------------------------------------------
# Evaluation contract  (Orchestrator ← Inspector Agent)
# ---------------------------------------------------------------------------


class CompetencyScore(BaseModel):
    name: str = Field(..., max_length=48)
    score: float = Field(..., ge=0, le=5)
    weight: float = Field(0.0, ge=0, le=1)
    rationale: str = ""
    evidence: str | None = Field(None, description="Quote; must appear in transcript.")


class CodingEval(BaseModel):
    correctness: float = Field(..., ge=0, le=5)
    code_quality: float = Field(..., ge=0, le=5)
    problem_solving: float = Field(..., ge=0, le=5)
    communication: float = Field(..., ge=0, le=5)
    tests_passed: int | None = None  # Overridden from real run result, not LLM.
    tests_total: int | None = None
    notes: str = ""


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


class EvaluationContract(BaseModel):
    """Output of the Inspector: a content-only scorecard.

    The Inspector never sees the proctoring risk (decision 2026-10-09), so
    cheating cannot silently alter the score or recommendation.
    """

    interview_id: str
    scorecard: ScoreCard
    source: str = "inspector-agent"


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


# ---------------------------------------------------------------------------
# Orchestrator contracts  (the adaptive / cooperative layer — the novelty)
# ---------------------------------------------------------------------------


class EvidenceGap(BaseModel):
    """Inspector → Orchestrator feedback: a competency lacking evidence."""

    competency: str
    reason: str = ""
    confidence: float = Field(0.0, ge=0.0, le=1.0)


class InterviewRequest(BaseModel):
    """What HR submits to create an interview (Backend → Orchestrator).

    ``level`` is chosen by HR. Inferring it from CV vs JD is still an open
    question for the real Planning Agent.
    """

    candidate_name: str = "Candidate"
    position: str
    jd: str
    cv: str = ""
    level: SeniorityLevel
    scheduled_at: float = Field(..., ge=0, description="Seconds on the session clock.")
    overrides: HrOverrides | None = None
    # One session of a case (SOW-01/11). Absent on the single-session flow.
    session_id: str | None = None
    session_type: Literal["oa", "screening", "technical"] | None = None
    mode: Literal["proctored", "ai_led", "human_led"] | None = None
    drive: Drive = Drive.auto
    snapshot: dict | None = None  # frozen phases + bank items (backend task 2.7)
    language: Literal["vi", "en"] = "vi"  # the scripted lines' language


class QuestionDraft(BaseModel):
    """How the Interview port labels a question it asks (I15, claim B)."""

    source: QuestionSource
    move: str = ""  # follow-up move name; empty for a pre-written question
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


class Attempt(BaseModel):
    """A previous attempt kept when HR reschedules a partial session (#27)."""

    ended_at: float
    transcript: TranscriptContract
    quiz_result: QuizResult | None = None
    problem_results: list[ProblemResult] = Field(default_factory=list)
    episodes: list[ProctorEpisode] = Field(default_factory=list)
    question_log: list[QuestionLog] = Field(default_factory=list)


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


# ---------------------------------------------------------------------------
# Events  (into the Orchestrator: from the Backend, the candidate, or port results)
# ---------------------------------------------------------------------------


class _Event(BaseModel):
    ts: float = Field(..., ge=0, description="Seconds on the session clock.")
    # Set by a client that may resend (SOW-08): a repeat is dropped, not applied twice.
    event_id: str | None = Field(default=None, max_length=64)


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


class CandidateLeft(_Event):
    type: Literal["candidate_left"] = "candidate_left"


class CandidateRejoined(_Event):
    type: Literal["candidate_rejoined"] = "candidate_rejoined"


class PrecheckResult(_Event):
    type: Literal["precheck_result"] = "precheck_result"
    passed: bool
    consent: bool = False  # the candidate ticked "tôi đồng ý cho ghi hình" (identity, 2026-10-21)
    detail: str = ""


class QuizAnswered(_Event):
    type: Literal["quiz_answered"] = "quiz_answered"
    index: int = Field(..., ge=0)
    choice: str = Field(..., pattern="^[ABCD]$")


class PartSubmitted(_Event):
    """The candidate submits the quiz or the current coding item early (#22)."""

    type: Literal["part_submitted"] = "part_submitted"


class CandidateSpoke(_Event):
    type: Literal["candidate_spoke"] = "candidate_spoke"
    text: str


class AgentTurn(_Event):
    """The Interview port's reply to a ``RequestAgentTurn`` effect."""

    type: Literal["agent_turn"] = "agent_turn"
    trigger: str
    text: str | None = None  # None: nothing to say (in Q&A: no questions left)
    log: QuestionDraft | None = None  # set when ``text`` is a question
    end_qa: bool = False  # no main questions left: end the Q&A part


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
    passed: int = Field(..., ge=0)
    total: int = Field(..., ge=0)
    failures: list[TestFailure] = Field(default_factory=list)

    @model_validator(mode="after")
    def _counts(self) -> "CodeRun":
        if self.passed > self.total:
            raise ValueError("passed must be <= total")
        return self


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


class ReviewSubmitted(_Event):
    type: Literal["review_submitted"] = "review_submitted"
    review: IntegrityReview


class EvaluationDone(_Event):
    """Inspector + Proctor outputs, collected in parallel during ``evaluating``."""

    type: Literal["evaluation_done"] = "evaluation_done"
    evaluation: EvaluationContract
    risk: RiskScore


class AgentFailed(_Event):
    type: Literal["agent_failed"] = "agent_failed"
    agent: str
    error: str


class Tick(_Event):
    """Time passes; every deadline reached by ``ts`` fires."""

    type: Literal["tick"] = "tick"


class AgentSpoke(_Event):
    """The worker finished playing the agent's lines (or a proctor reminder): the silence clock
    restarts from now. Optional: without it the clock counts from the agent turn request (R6)."""

    type: Literal["agent_spoke"] = "agent_spoke"


class HrQuestionAdded(_Event):
    """The HR observer queues a question for a part that is still running or still to come.

    Refused (``rejected``) when the part is over, on its last question, or not a spoken part.
    """

    type: Literal["hr_question_added"] = "hr_question_added"
    id: str = Field(..., min_length=1, max_length=64)
    text: str = Field(..., min_length=1, max_length=500)
    phase: SessionPhase


class SpeechStarted(_Event):
    """VAD heard the candidate start speaking (SOW-03 §3.2)."""

    type: Literal["speech_started"] = "speech_started"


class SpeechFragment(_Event):
    """One final STT segment; an answer is many fragments (SOW-03)."""

    type: Literal["speech_fragment"] = "speech_fragment"
    text: str
    ts_start: float = Field(..., ge=0)
    ts_end: float = Field(..., ge=0)


class AnswerDone(_Event):
    """The candidate pressed "Done" (or the hotkey)."""

    type: Literal["answer_done"] = "answer_done"
    by: Literal["button", "hotkey"] = "button"


class MicSilent(_Event):
    """No audio at all from the candidate's mic since ``since`` (SOW-03 §3.1)."""

    type: Literal["mic_silent"] = "mic_silent"
    since: float = Field(..., ge=0)


class TicketRaised(_Event):
    """A support ticket (SOW-05); ``blocking`` ones pause the session."""

    type: Literal["ticket_raised"] = "ticket_raised"
    ticket_id: str = Field(..., min_length=1, max_length=64)
    category: Literal["audio", "video", "editor", "ai_not_responding", "connection", "other"]
    blocking: bool = False


class Resume(_Event):
    """Leave ``paused``: the failure recovered, the candidate clicked continue, or HR resumed."""

    type: Literal["resume"] = "resume"
    by: Literal["system", "candidate", "hr"] = "system"


class TtsFailed(_Event):
    """Every TTS fallback failed for a line; it was shown as text instead (SOW-08 §3)."""

    type: Literal["tts_failed"] = "tts_failed"
    line_id: str


class PhaseAdvance(_Event):
    """Human-led: the interviewer moves on (to ``phase_id``, or the next phase)."""

    type: Literal["phase_advance"] = "phase_advance"
    phase_id: str | None = None


class ProblemPush(_Event):
    """Human-led: the interviewer shows a problem from the snapshot / bank."""

    type: Literal["problem_push"] = "problem_push"
    problem_ref: str = Field(..., min_length=1)


class InterviewerSpoke(_Event):
    """Human-led: a final STT segment from the interviewer's track."""

    type: Literal["interviewer_spoke"] = "interviewer_spoke"
    text: str


class FollowupReady(_Event):
    """The follow-up LLM's answer to an ``ask_followup`` (SOW-13 P5; runner-produced).

    ``text`` is the ONE follow-up question to read, or None: no follow-up (the
    model said NONE, timed out or failed) and the session goes on.
    """

    type: Literal["followup_ready"] = "followup_ready"
    question_id: str  # the base question the follow-up is about
    text: str | None = None


Event = Annotated[
    Union[
        Start, PlanReady, AssignmentReady, LinkReady, CandidateJoined, CandidateLeft,
        CandidateRejoined, PrecheckResult, QuizAnswered, PartSubmitted, CandidateSpoke,
        AgentTurn, CodeSnapshot, CodeRun, SignalReceived, EpisodesDetected, HrDecision,
        ReviewSubmitted, EvaluationDone, AgentFailed, Tick, AgentSpoke, HrQuestionAdded,
        SpeechStarted, SpeechFragment, AnswerDone, MicSilent, TicketRaised, Resume, TtsFailed,
        PhaseAdvance, ProblemPush, InterviewerSpoke, FollowupReady,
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
    "hr_question_added",
    # SOW-03/05/08/11 (task 3.1)
    "speech_started", "speech_fragment", "answer_done", "mic_silent", "ticket_raised", "resume",
    "tts_failed", "phase_advance", "problem_push", "interviewer_spoke",
})

# Q&A lines that are not the question being waited on (Task 5 skips them when re-asking).
QA_SIDE_MOVES = frozenset({"nudge", "unclear", "move_on_check", "audio_check", "wait"})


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


class WarnCandidate(BaseModel):
    """On-screen warning only, never voice (P4)."""

    type: Literal["warn_candidate"] = "warn_candidate"
    episode_kind: str


class PartIntro(BaseModel):
    """Told before each part: how many items and how long (#9)."""

    type: Literal["part_intro"] = "part_intro"
    phase: SessionPhase
    items: int
    minutes: int


class TimerWarning(BaseModel):
    """2' left: the on-screen clock changes colour; no sound, no popup (#9)."""

    type: Literal["timer_warning"] = "timer_warning"
    phase: SessionPhase
    remaining_s: float


class Say(BaseModel):
    """A fixed system line the agent speaks (time-up, thanks)."""

    type: Literal["say"] = "say"
    text: str


class RequestAgentTurn(BaseModel):
    type: Literal["request_agent_turn"] = "request_agent_turn"
    trigger: str


class ForwardSignal(BaseModel):
    type: Literal["forward_signal"] = "forward_signal"
    signal: ProctorSignal
    context: ProctorContext


class RunEvaluation(BaseModel):
    type: Literal["run_evaluation"] = "run_evaluation"


class PlayQuestion(BaseModel):
    """Read a snapshot question: cached audio when ready, live TTS otherwise (SOW-09 D17)."""

    type: Literal["play_question"] = "play_question"
    question_id: str
    text: str
    audio_key: str | None = None


class SayLine(BaseModel):
    """A scripted line by id (are_you_done, reread_offer, closing, …), cached when possible."""

    type: Literal["say_line"] = "say_line"
    line_id: str
    text: str
    audio_key: str | None = None


class ShowText(BaseModel):
    """Show a line on screen (the TTS fallback, SOW-08 §3)."""

    type: Literal["show_text"] = "show_text"
    text: str


class PhaseStarted(BaseModel):
    """A snapshot phase is on screen; ``deadline`` is the server's clock for it (D13)."""

    type: Literal["phase_started"] = "phase_started"
    phase_id: str
    kind: str
    deadline: float | None = None
    problem_refs: list[str] = Field(default_factory=list)


class PhaseResult(BaseModel):
    """One OA phase as submitted (by the candidate or automatically at its deadline)."""

    phase_id: str
    kind: str
    started_at: float
    submitted_at: float
    auto_submitted: bool
    quiz_answers: dict[int, str] = Field(default_factory=dict)
    code: str = ""
    last_run: RunResult | None = None


class SaveAnswer(BaseModel):
    """Persist one closed answer with its exact boundaries (SOW-03 §3.3)."""

    type: Literal["save_answer"] = "save_answer"
    question_id: str
    question_text: str
    t_question_start: float
    t_question_end: float | None = None
    t_answer_start: float | None = None
    t_answer_end: float
    transcript: str
    end_reason: AnswerEndReason


class AskFollowup(BaseModel):
    """Ask the follow-up LLM whether ONE short question would clarify or deepen an answer.

    SOW-13 P5 (overrides D3 for AI-led screening): the runner answers with
    ``followup_ready``; the session waits for it and never fails over it.
    """

    type: Literal["ask_followup"] = "ask_followup"
    question_id: str
    question: str
    answer_text: str
    language: Literal["vi", "en"] = "vi"


Effect = Annotated[
    Union[
        CallPlanning, CallAssignment, CreateLink, NotifyHr, WarnCandidate, PartIntro,
        TimerWarning, Say, RequestAgentTurn, ForwardSignal, RunEvaluation,
        PlayQuestion, SayLine, ShowText, SaveAnswer, PhaseStarted, AskFollowup,
    ],
    Field(discriminator="type"),
]


class QuestionCursor(BaseModel):
    """The AI-led question being asked and its answer (SOW-03 §3)."""

    phase_index: int
    question_index: int
    question_id: str
    question_text: str
    t_question_start: float
    t_question_end: float | None = None   # playout ended (agent_spoke)
    answer_open: bool = False
    t_answer_start: float | None = None
    t_last_speech: float | None = None
    fragments: list[str] = Field(default_factory=list)
    stage: int = 0                # 0 listening · 1 "are you done?" said · 2 move-on check said
    due: float | None = None      # next silence check (tick)
    reread_offered: bool = False
    still_there_asked: bool = False
    prompts_said: int = 0         # rotates the prompt wording
    # SOW-13 P5: this cursor is the one follow-up of base question ``followup_of`` (its id is
    # "<base id>#f1"); ``followup_pending`` while the LLM's decision is awaited (nothing is open).
    followup_of: str | None = None
    followup_pending: bool = False


class InterviewContext(BaseModel):
    """The Orchestrator's live state for one interview (checkpointed after every event)."""

    interview_id: str
    state: InterviewState = InterviewState.created
    variant: Variant = Variant.V3
    request: InterviewRequest
    directive: AssignmentDirective
    plan: PlanContract | None = None
    assignment: AssignmentContract | None = None
    link: str | None = None

    # Live session; reset when HR reschedules (#19, #23, #27).
    deadline: float | None = None        # the single deadline of the current state
    saved_deadline: float | None = None  # part deadline kept while disconnected (#5)
    warned: bool = False                 # 2' warning already shown for this part (#9)
    joined_at: float | None = None
    late_join_s: float | None = None     # #19, #26
    precheck_started_at: float | None = None
    consent_at: float | None = None      # recording consent given (identity, rủi ro #17)
    quiz_draft: dict[int, str] = Field(default_factory=dict)
    quiz_result: QuizResult | None = None
    qa_last_question: bool = False  # the agent says "câu cuối nhé" on its next turn (#9)
    qa_last_asked: bool = False     # that last question was asked: its answer ends Q&A (#9)
    qa_time_up: bool = False        # time ran out while the candidate was answering (#9)
    problem_index: int = 0
    problem_started_at: float | None = None
    latest_code: str = ""
    last_run: RunResult | None = None
    problem_results: list[ProblemResult] = Field(default_factory=list)
    post_problem_open: bool = False  # waiting for the complexity answer (I14.6)
    silence_due: float | None = None        # when the next silence nudge is due (I21.4)
    last_candidate_at: float | None = None  # last time the candidate spoke
    latest_code_at: float | None = None     # last time the code snapshot changed
    turn_requested_at: float | None = None  # when the pending agent turn was requested
    resume_to: InterviewState | None = None
    disconnected_at: float | None = None
    # SOW-08: why and since when the session is paused; where it resumes.
    paused_reason: str | None = None
    paused_since: float | None = None
    paused_resume_to: InterviewState | None = None
    paused_deadline: float | None = None  # the running deadline, frozen while paused (D13)
    # SOW-08: ids of events already applied (newest last, capped) — a resend is dropped.
    seen_event_ids: list[str] = Field(default_factory=list)
    # SOW-11: generic phases + the AI-led answer being captured (filled from task 3.2).
    phase_index: int = 0
    cursor: QuestionCursor | None = None
    phase_started_at: float | None = None
    phase_results: list[PhaseResult] = Field(default_factory=list)
    # SOW-08: HR moved a stopped snapshot session to a new time — after the device check it
    # continues in its phase (the current question read again, an OA phase with the time left).
    resume_phase: bool = False
    phase_remaining_s: float | None = None
    awaiting_hr_since: float | None = None
    transcript: TranscriptContract | None = None
    question_log: list[QuestionLog] = Field(default_factory=list)
    episodes: list[ProctorEpisode] = Field(default_factory=list)
    signals: list[SignalRecord] = Field(default_factory=list)
    hr_questions: list[HrLiveQuestion] = Field(default_factory=list)  # added live by the HR observer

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
