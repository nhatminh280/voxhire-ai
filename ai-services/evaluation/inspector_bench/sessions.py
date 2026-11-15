"""Load benchmark sessions and turn one into an ``InspectorInput``."""

from pathlib import Path

from app.contracts import (
    AssignmentContract,
    CodingProblem,
    Difficulty,
    InspectorInput,
    QaQuestion,
    QuizQuestion,
)

from .schema import BenchSession

FAKE_CANDIDATE = "Ứng viên giả"
_FALLBACK_QUESTION = "Hãy giới thiệu ngắn gọn về bản thân."
NO_PROBLEM = "Buổi này không có bài lập trình."


def load_sessions(root: Path) -> list[BenchSession]:
    """Read every ``session.json`` under ``root``, sorted by path.

    Raises ``ValueError`` when two sessions share an id.
    """
    sessions: list[BenchSession] = []
    seen: dict[str, Path] = {}
    for path in sorted(Path(root).rglob("session.json")):
        s = BenchSession.model_validate_json(path.read_text(encoding="utf-8"))
        if s.id in seen:
            raise ValueError(
                f"duplicate session id {s.id!r}: {seen[s.id]} and {path}"
            )
        seen[s.id] = path
        sessions.append(s)
    return sessions


def _minimal_assignment(s: BenchSession) -> AssignmentContract:
    skill = s.plan.jd_skills[0].name
    qa = [
        QaQuestion(skill=skill, text=t.content)
        for t in s.transcript.turns
        if t.role == "agent"
    ] or [QaQuestion(skill=skill, text=_FALLBACK_QUESTION)]
    return AssignmentContract(
        quiz=[
            QuizQuestion(
                prompt="q0", options=["a", "b", "c", "d"], answer="A", skill=skill
            )
        ],
        qa_questions=qa,
        problems=[
            s.problem
            or CodingProblem(
                title="p0", difficulty=Difficulty.easy, statement=NO_PROBLEM
            )
        ],
    )


def to_inspector_input(s: BenchSession) -> InspectorInput:
    """Build the Inspector's input; content only, no proctoring data."""
    return InspectorInput(
        interview_id=s.id,
        candidate_name=FAKE_CANDIDATE,
        position=s.position,
        plan=s.plan,
        assignment=_minimal_assignment(s),
        transcript=s.transcript,
        quiz_result=None,
        problem_results=s.problem_results,
        complete=True,
    )
