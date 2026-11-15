"""Schemas for the Inspector (Judge) Agent — scores the interview, renders the report.

Same philosophy as Planning/Assignment: the LLM only does the *reasoning*
(scoring, justifying with evidence) and returns a structured ``ScoreCard``; the
quantitative *facts* behind the charts are exactly the numbers in that ScoreCard
— chart rendering is deterministic (no LLM). Integrity (anti-cheating) is
computed deterministically from proctor_events and is NEVER left to the LLM.
"""

from enum import Enum

from pydantic import BaseModel, Field

from app.contracts import ScoreColumn


class Track(str, Enum):
    """Role type → decides which charts the report contains."""

    tech = "tech"        # coding role → adds the coding chart
    nontech = "nontech"  # non-technical role → the competency radar leads


class Recommendation(str, Enum):
    """Hiring recommendation (5-level scale, mapped to badge colours in the report)."""

    strong_hire = "strong_hire"
    hire = "hire"
    lean_hire = "lean_hire"
    no_hire = "no_hire"
    strong_no_hire = "strong_no_hire"


class CompetencyScore(BaseModel):
    """One scored competency, with its priority weight and evidence."""

    name: str = Field(
        description="Competency name, SHORT (≤ ~22 chars) so it fits on charts"
    )
    score: float = Field(ge=0, le=5, description="Score 0..5")
    weight: float = Field(
        default=0.0, ge=0, le=1, description="Priority weight 0..1 (from evaluation_brief)"
    )
    rationale: str = Field(description="1-2 sentence justification grounded in observed evidence")
    evidence: str | None = Field(
        default=None, description="Exact short quote from the candidate's words or code"
    )


class CodingEval(BaseModel):
    """Coding evaluation — tech track ONLY. These axes feed the coding chart."""

    correctness: float = Field(ge=0, le=5, description="Correctness of the solution")
    code_quality: float = Field(ge=0, le=5, description="Code quality / cleanliness")
    problem_solving: float = Field(ge=0, le=5, description="Problem-solving approach")
    communication: float = Field(ge=0, le=5, description="Explaining their thinking while coding")
    tests_passed: int | None = Field(default=None, description="Tests passed (if any)")
    tests_total: int | None = Field(default=None, description="Total tests (if any)")
    notes: str = Field(default="", description="Short note on the coding part")


class ScoreCard(BaseModel):
    """Structured output of the Inspector/Judge Agent — the data source for the report.

    ``candidate_name``/``position``/``track`` are overwritten deterministically from
    the request after parsing (the LLM is not trusted with identity fields)."""

    candidate_name: str = Field(default="Candidate")
    position: str = Field(default="")
    track: Track = Field(default=Track.tech)
    overall_score: float = Field(
        ge=0, le=5, description="Overall score 0..5 (weighted by competency weights)"
    )
    recommendation: Recommendation = Field(description="Hiring recommendation")
    headline: str = Field(description="ONE concise verdict sentence about the candidate")
    summary: str = Field(description="3-5 sentence executive summary for HR")
    competencies: list[CompetencyScore] = Field(
        min_length=3, description="≥ 3 competencies, following evaluation_brief"
    )
    strengths: list[str] = Field(default_factory=list, description="Strengths (bullets)")
    concerns: list[str] = Field(default_factory=list, description="Concerns to watch")
    red_flags: list[str] = Field(
        default_factory=list, description="Serious red flags (if any)"
    )
    coding_eval: CodingEval | None = Field(
        default=None, description="Tech track only; null for nontech"
    )
    next_steps: str | None = Field(
        default=None, description="Suggested next steps for HR (next round, caveats...)"
    )


class IntegritySummary(BaseModel):
    """Session integrity summary — computed DETERMINISTICALLY from proctor_events."""

    total_violations: int = 0
    high_severity_count: int = 0
    counts_by_kind: dict[str, int] = Field(default_factory=dict)
    risk: str = Field(default="clean", description="clean | low | medium | high")
    note: str = ""


class SkippedQuestion(BaseModel):
    """One planned question the session skipped (feeds the UI skip markers)."""

    question_id: str
    text: str = Field(default="", description="Planned question text (looked up from phases)")
    by: str = Field(
        default="engine",
        description="'engine' (silence auto-skip) | 'hr' (HR observer pressed Skip)",
    )


class CoverageSummary(BaseModel):
    """Planned-vs-delivered question coverage — computed DETERMINISTICALLY.

    ``planned`` counts the questions the engine can pace (quiz/qa phases);
    ``asked``/``skipped_*`` come from the P10 ``kind`` tags and the P12 ``by``
    tag on transcript turns. ``unaccounted`` is the set-difference view: a
    silence/HR skip always FOLLOWS an ask turn for the same question, so
    ``asked`` and the skipped list overlap — ``planned - asked - skips``
    would double-subtract, which is why the rollup computes the union here.
    A session without ``phases`` (v1 plans, old payloads) has NO coverage
    summary — the report omits the section."""

    planned: int = Field(default=0, description="Planned paced questions (quiz/qa phases)")
    asked: int = Field(default=0, description="Distinct planned questions actually asked")
    skipped_silence: int = Field(default=0, description="Skipped by the engine (candidate silence)")
    skipped_hr: int = Field(default=0, description="Skipped by the HR observer")
    skipped_questions: list[SkippedQuestion] = Field(
        default_factory=list, description="The skipped questions, for UI skip markers"
    )
    unaccounted: int = Field(
        default=0,
        description="Planned questions with NO ask/skip tag (session ended before them)",
    )


class EvaluationRequest(BaseModel):
    """Payload the backend sends to the Inspector Agent when an interview ends."""

    interview_id: str
    candidate_name: str = "Candidate"
    position: str = ""
    language: str = Field(
        default="en",
        description="Report language ('en' | 'vi') — chosen by HR when creating the interview",
    )
    track: str | None = Field(
        default=None,
        description="'tech' | 'nontech'. Empty → inferred from assignment.type",
    )
    evaluation_brief: str = Field(
        default="", description="Scoring criteria produced by the Planning Agent"
    )
    interview_brief: str = Field(
        default="", description="Candidate context (optional, improves scoring accuracy)"
    )
    # Loose dicts on purpose (mirrors transcript/assignment): the backend sends
    # plan.phases verbatim; the coverage rollup reads keys defensively so a
    # v1 row (no phases) and a junk phase both degrade instead of 422-ing.
    phases: list[dict] | None = Field(
        default=None,
        description="Planned question set (plan schema v2) — drives the coverage summary",
    )
    transcript: list[dict] = Field(
        default_factory=list, description="conversation_history: [{role, content}]"
    )
    assignment: dict | None = Field(default=None, description="The generated assignment")
    assignment_result: dict | None = Field(
        default=None, description="The candidate's answers + results"
    )
    last_run_result: dict | None = Field(
        default=None, description="Latest code run result"
    )
    proctor_events: list[dict] = Field(
        default_factory=list, description="Anti-cheating signals from the session"
    )
    score_columns: list[ScoreColumn] | None = Field(
        default=None,
        description=(
            "Orchestrator path only: the fixed scoring columns. When set, "
            "score_competency accepts only these names; None (HTTP path) "
            "keeps free competency names."
        ),
    )


class EvaluationResponse(BaseModel):
    """What the Inspector returns to the backend.

    ai-services keeps NO database/disk: the PDF comes back base64-encoded for the
    backend to store. ``report`` is a structured dict (scorecard + integrity +
    meta) to persist/display; ``report_markdown`` is the markdown copy;
    ``pdf_base64`` is the rendered PDF."""

    interview_id: str
    report: dict
    report_markdown: str = ""
    pdf_base64: str = ""
    source: str = Field(default="inspector-agent", description="'inspector-agent' | 'mock'")
