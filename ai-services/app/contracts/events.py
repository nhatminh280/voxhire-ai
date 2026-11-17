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

import hashlib
import json
import logging
from enum import Enum
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field, StringConstraints, TypeAdapter, field_validator, model_validator

logger = logging.getLogger("app.contracts")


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
    continue_ = "continue"  # v2: back to the part the candidate left (spec 3.5); ``continue`` is a keyword
    rescore = "rescore"     # v2: score again what exists, after ``failed`` (spec 5.1)


class EndReason(str, Enum):
    completed = "completed"
    no_show = "no_show"                  # #19
    precheck_failed = "precheck_failed"  # #23
    hr_canceled = "hr_canceled"
    agent_failed = "agent_failed"
    time_cap = "time_cap"                # v2: the quan_sat ceiling (duration + 15') ended the session
    end_requested = "end_requested"      # v2: the interviewer / HR pressed the end button of a quan_sat session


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
    # v2 sessions may leave a part out (0 = none); v1 stays strict through ``directive_for`` and ``_assignment_ready``.
    quiz_count: int = Field(..., ge=0, le=20)
    quiz_minutes: int = Field(..., ge=0, le=30)
    qa_minutes: int = Field(..., ge=0, le=30)
    problems: list[ProblemSpec] = Field(..., min_length=0, max_length=5)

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
    competency: str = ""  # plan questions only (R1)
    probe: str = ""  # the plan's hint for the follow-up, shown to the LLM only
    # B11: an HR must-ask question. The clock never cuts it: the 2' warning does not announce the
    # last question while two or more are unasked, and Q&A time is extended until all are asked.
    required: bool = False
    # v2: the BE's question id (quoted in session.answer_recorded) and the per-question follow-up cap
    # (None = the global limit).
    question_id: str | None = None
    follow_up_max: int | None = Field(None, ge=0, le=3)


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

    quiz: list[QuizQuestion] = Field(..., min_length=0)
    qa_questions: list[QaQuestion] = Field(..., min_length=0)
    problems: list[CodingProblem] = Field(..., min_length=0)
    summary: str = ""
    source: str = "assignment-agent"


# ---------------------------------------------------------------------------
# Transcript contract  (Orchestrator ← Interview Agent, streamed)
# ---------------------------------------------------------------------------


class TranscriptTurn(BaseModel):
    role: str = Field(..., pattern="^(agent|candidate|interviewer)$")  # interviewer: v2 quan_sat (spec 8.1)
    content: str
    name: str | None = None  # who spoke, only for an interviewer turn (the name they typed at the door)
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
    realtime notification to HR; the candidate is never told (silent proctoring).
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


class ProctorCheckpoint(BaseModel):
    """A silent proctoring checkpoint for HR: one episode of high-severity signals.

    ``start_s``/``end_s`` are seconds from the interview start (the recording
    offset HR seeks to). Counts, kind and times only; never candidate speech.
    """

    checkpoint_id: str
    kind: str
    start_ts: float
    end_ts: float
    start_s: float
    end_s: float
    n_signals: int = Field(1, ge=1)
    note: str = ""
    # v2 (spec 6.3), optional so the v1 shape and the Inspector side keep working
    session_id: str | None = None      # the session the mark belongs to; ``checkpoint_id`` starts with ``f"{session_id}:"``
    superseded_by: str | None = None   # id of the mark this one was merged into; the BE and the report skip such a mark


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


class EvaluationContract(BaseModel):
    """Output of the Inspector: a content-only scorecard.

    The Inspector never sees the proctoring risk (decision 2026-10-09), so
    cheating cannot silently alter the score or recommendation.
    """

    interview_id: str
    scorecard: ScoreCard
    source: str = "inspector-agent"
    report_markdown: dict[str, str] = Field(default_factory=dict)  # {"vi": ..., "en": ...}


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


class OrchestratorDecision(BaseModel):
    """A decision emitted by the Orchestrator's agentic layer.

    The deterministic FSM constrains ``action`` to the currently-legal set
    (guardrail); the agentic layer only chooses among them.
    """

    action: str = Field(
        ...,
        description=(
            "e.g. 'probe_followup', 'adjust_difficulty', 'wrap_up', "
            "'end', 'proceed'."
        ),
    )
    target_competency: str | None = None
    rationale: str = ""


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
    screening: ScreeningBlock | None = None
    oa: OaBlock | None = None
    human: HumanBlock | None = None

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


class CandidateSpoke(_Event):
    type: Literal["candidate_spoke"] = "candidate_spoke"
    text: str
    # S4: this turn continues the previous candidate turn; the reply to that one was never played
    merge: bool = False
    # ASR fixer: the raw STT segments behind ``text`` and what was replaced; None when the worker sends none
    asr: list[AsrSegment] | None = Field(None, max_length=ASR_MAX_SEGMENTS)

    @field_validator("asr", mode="before")
    @classmethod
    def _clean_asr(cls, value: Any) -> Any:
        return clean_asr(value)  # oversize asr is trimmed, malformed asr dropped: never a reason to refuse the turn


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
        ReviewSubmitted, EvaluationDone, AgentFailed, Tick, AgentSpoke, CandidateMic,
        HrQuestionAdded, WorkerDegraded, WorkerLost, CandidateRejoinStarted, JudgeResult,
        EndRequested, SectionSwitched, InterviewerJoined, InterviewerLeft, InterviewerSpoke,
        ProctorCheckpoints, WorkerClosed, RecordingReady,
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
    "proctor_checkpoints", "worker_closed", "recording_ready",
})
# Events only the SessionStore makes (the sweeper); never from HTTP, a scenario file or the manual prompt.
STORE_EVENTS = frozenset({"worker_lost"})

# Q&A lines that are not the question being waited on (Task 5 skips them when re-asking).
QA_SIDE_MOVES = frozenset({"nudge", "unclear", "move_on_check", "audio_check", "wait", "skip_refused",
                           "answer_reask"})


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


Effect = Annotated[
    Union[
        CallPlanning, CallAssignment, CreateLink, NotifyHr, HrReminder, PartIntro,
        TimerWarning, Say, ReplyRetracted, RequestAgentTurn, ForwardSignal, RunEvaluation,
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
