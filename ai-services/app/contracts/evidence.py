"""Evidence of one finished v2 session, as the grader reads it (spec hop-dong-api-v2.md 8.1).

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.

Two halves on purpose: the *content* (what was said, answered and run) goes to the Inspector's LLM; ``integrity``
(silent proctoring marks) never does (rule #12). The evidence carries no candidate name, email or phone; the names
of interviewers stay. Every ``*_s`` is seconds from ``t0``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class EvidenceJob(BaseModel):
    position: str
    level: str
    jd_text: str


class EvidenceTurn(BaseModel):
    turn: int = Field(..., ge=0)  # index in the live transcript; a citation points here
    speaker: Literal["agent", "candidate", "interviewer"]
    name: str | None = None  # an interviewer's own name; never the candidate's
    text: str
    start_s: float | None = None
    end_s: float | None = None
    section: str | None = None  # the part of the session the turn belongs to: quiz | qa | coding | closing


class EvidenceFollowUp(BaseModel):
    text: str
    asked_at_s: float


class EvidenceQuestion(BaseModel):
    id: str | None = None
    text: str
    competency: str | None = None
    probe: str = ""
    source: Literal["hr", "hr_live"]
    # True / False in a session where the AI asks; None where a human interviewer asks (nothing says which
    # planned question they put): the transcript is then the only record.
    asked: bool | None = None
    asked_at_s: float | None = None
    answer_start_s: float | None = None
    answer_end_s: float | None = None
    follow_ups: list[EvidenceFollowUp] = Field(default_factory=list)


class EvidenceQuizItem(BaseModel):
    id: str
    version: int
    skill: str
    choice: str | None = None  # None: not answered
    correct: bool


class EvidenceQuiz(BaseModel):
    correct: int = Field(..., ge=0)
    total: int = Field(..., ge=1)
    items: list[EvidenceQuizItem] = Field(default_factory=list)


class EvidenceJudgeGroup(BaseModel):
    passed: int = Field(..., ge=0)
    total: int = Field(..., ge=0)


class EvidenceJudge(BaseModel):
    status: Literal["ok", "judge_error", "timeout"]
    groups: dict[str, EvidenceJudgeGroup] = Field(default_factory=dict)
    score: int | None = None
    judge_version: str


class EvidenceRun(BaseModel):
    """The last run of the candidate's own tests the session saw (counts only)."""

    passed: int = Field(..., ge=0)
    total: int = Field(..., ge=0)


class EvidenceCoding(BaseModel):
    problem_id: str
    version: int
    title: str
    language: str | None = None
    final_code: str | None = None
    closed_reason: str
    # How many times the candidate ran their code: the session does not count runs yet, so None.
    runs: int | None = None
    last_run: EvidenceRun | None = None
    judge: EvidenceJudge | None = None  # None: no judge result (yet); never a guessed one


class EvidenceCheckpoint(BaseModel):
    """A proctoring mark without ``superseded_by``: a merged-away mark is not in the evidence."""

    checkpoint_id: str
    kind: str
    start_s: float
    end_s: float
    n_signals: int = Field(1, ge=1)
    note: str = ""


class EvidenceIntegrity(BaseModel):
    checkpoints: list[EvidenceCheckpoint] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)


class SessionEvidence(BaseModel):
    """Everything the grader may see about one session (no candidate identity)."""

    evidence_version: int = Field(..., ge=1)
    session_id: str
    application_id: str
    session_type: str
    mode: str | None = None
    language: str
    job: EvidenceJob
    hr_notes: str = ""
    weights: dict[str, float] = Field(default_factory=dict)  # normalised to sum 1; empty for an oa session
    t0: float
    # When the session ended, epoch seconds: when it entered ``evaluating`` (``ctx.ended_at``); a session that got
    # there before that time was kept falls back to the newest time it recorded; None when it recorded none.
    ended_at: float | None = None
    complete: bool = True
    end_reason: str | None = None
    transcript_source: Literal["live", "recording"] = "live"
    transcript: list[EvidenceTurn] = Field(default_factory=list)
    questions: list[EvidenceQuestion] = Field(default_factory=list)
    quiz: EvidenceQuiz | None = None
    coding: list[EvidenceCoding] = Field(default_factory=list)
    # Never goes into a prompt (rule #12): ``inspector_content`` leaves it out.
    integrity: EvidenceIntegrity = Field(default_factory=EvidenceIntegrity)
