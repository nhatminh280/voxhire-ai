"""Assignment contract (Orchestrator <- Assignment Agent).

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.contracts.enums import Difficulty, QaPurpose, SessionPhase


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
