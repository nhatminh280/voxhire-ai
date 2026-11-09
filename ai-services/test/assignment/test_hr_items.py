"""HR's create-form test choices beat the level rule (structure v2)."""

from app.agents.assignment.agent import _with_hr_items
from app.contracts import CodingMode, Difficulty, SeniorityLevel
from app.orchestrator.config import coding_plan
from app.schemas.assignment import AssignmentRequest
from app.agents.assignment.domain.prompts import build_user_prompt


def _req(**kw) -> AssignmentRequest:
    return AssignmentRequest(interview_id="iv", **kw)


def test_problem_count_resizes_and_difficulty_applies_to_all():
    plan = coding_plan(SeniorityLevel.junior, "Backend", CodingMode.dsa)
    out = _with_hr_items(plan, _req(problem_count=3, difficulty="hard"))
    assert len(out.problems) == 3 and {p.difficulty for p in out.problems} == {Difficulty.hard}
    assert len(_with_hr_items(plan, _req(problem_count=1)).problems) == 1


def test_project_mode_keeps_at_most_two_items():
    plan = coding_plan(SeniorityLevel.senior, "Frontend", CodingMode.project)
    assert len(_with_hr_items(plan, _req(problem_count=5)).problems) == 2


def test_no_hr_choice_keeps_the_rule():
    plan = coding_plan(SeniorityLevel.mid, "Backend", CodingMode.dsa)
    assert _with_hr_items(plan, _req()).problems == plan.problems


def test_quiz_size_reaches_the_prompt_only_when_set():
    assert "QUIZ_QUESTIONS" not in build_user_prompt(_req())
    assert "exactly 12 multiple-choice" in build_user_prompt(_req(quiz_questions=12))
