"""Reports v2 (SOW-13 P10, §5.5): one evaluator for every session kind, one roll-up.

``POST /api/v1/reports/session`` scores one phase of a case (OA, AI-led or
human-led screening, technical interview); ``POST /api/v1/reports/rollup``
summarises all phases for HR's final decision. Scores are 0-100. Integrity
data is evidence for a human ("N moments flagged for review"), never a
verdict (SOW-04 rule).
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Verdict = Literal["pass", "borderline", "fail"]
Recommendation = Literal["hire", "hold", "reject"]
# "fallback": the LLM failed and a deterministic report stands in (never a 5xx);
# "mock": LLM_PROVIDER=mock served a canned, deterministic report.
ReportSource = Literal["ai", "fallback", "mock"]


class QaFollowup(BaseModel):
    """The one follow-up the AI asked about a question (SOW-13 P5) and its answer."""

    question: str
    answer: str = ""


class QaItem(BaseModel):
    """One HR question of an AI-led screening, its answer and its follow-ups."""

    question: str
    answer: str = ""
    followups: list[QaFollowup] = Field(default_factory=list)


class TranscriptLine(BaseModel):
    """One speaker-labelled segment of a human-led session's transcript."""

    model_config = ConfigDict(extra="ignore")

    speaker: str = ""  # candidate | interviewer
    name: str | None = None
    text: str = ""
    start_s: float | None = None  # seconds from the start of the session, when known


class IntegrityInput(BaseModel):
    """What the proctoring flagged in a session (counts first; a few events for context)."""

    model_config = ConfigDict(extra="ignore")

    total: int = Field(0, ge=0)
    counts: dict[str, int] = Field(default_factory=dict)
    unsupported: list[str] = Field(default_factory=list)  # detectors the browser could not run
    events: list[dict] = Field(default_factory=list)


class SessionReportRequest(BaseModel):
    """Everything the evaluator sees about one session (built by the backend)."""

    session_type: Literal["oa", "screening", "technical"]
    mode: str = ""  # proctored | ai_led | human_led
    language: str = "en"  # the report's language (the session's)
    position: str = ""
    candidate_name: str = "Candidate"
    # OA: {result: {quiz: {correct, total}, coding: [{task_id, title, passed, total}], score},
    #      quiz: [{question, topic?, correct?}], tasks: [{task_id, title, statement?, code?}]}
    oa: dict | None = None
    qa: list[QaItem] | None = None  # AI-led screening
    transcript: list[TranscriptLine] | None = None  # human-led
    notepad: dict | None = None  # technical: {text, problem: {title, statement}}
    notes: str | None = None  # the interviewer's notes (human-led)
    questions: list[str] | None = None  # human-led screening: HR's question script
    integrity: IntegrityInput = Field(default_factory=IntegrityInput)


class ReportItem(BaseModel):
    """One scored aspect (a question, a test part, a competency)."""

    label: str
    score: int | None = Field(None, ge=0, le=100)
    comment: str = ""


class SessionReportResponse(BaseModel):
    """The evaluation of one session; ``score`` is None when nothing could score it."""

    score: int | None = Field(None, ge=0, le=100)
    verdict_hint: Verdict = "borderline"
    summary: str = ""
    strengths: list[str] = Field(default_factory=list)
    concerns: list[str] = Field(default_factory=list)
    items: list[ReportItem] = Field(default_factory=list)
    integrity_note: str = ""
    source: ReportSource = "ai"


class RollupPhase(BaseModel):
    """One phase (session) of the case as the roll-up sees it."""

    model_config = ConfigDict(extra="ignore")

    type: str  # oa | screening | technical
    mode: str = ""
    status: str | None = None
    score: float | None = None  # 0-100 (a v1 report's score is rescaled by the backend)
    summary: str = ""
    hr_evaluation: str | None = None
    hr_decision: str | None = None  # pass | fail | hold
    integrity: IntegrityInput = Field(default_factory=IntegrityInput)


class RollupRequest(BaseModel):
    """All phases of one candidate's case, in order."""

    candidate: str = "Candidate"
    position: str = ""
    language: str = "en"
    phases: list[RollupPhase] = Field(default_factory=list)


class RollupResponse(BaseModel):
    """The AI's summary over every phase, for HR's final decision (HR decides)."""

    summary: str = ""
    recommendation: Recommendation = "hold"
    risks: list[str] = Field(default_factory=list)
    integrity_overview: str = ""
    source: ReportSource = "ai"
