"""Verify the mock plan fixtures match the real InterviewPlan contract.

These JSON files stand in for the planning agent's output. They must validate
against the v2 schema (3 briefs + the phases question set) and render to a
non-empty prompt — catching contract drift early.
"""

import json
from pathlib import Path

import pytest

from app.agents.interview.domain.plan_models import InterviewPlan
from app.agents.interview.domain.plan_renderer import render_plan_to_prompt

MOCK_DIR = Path(__file__).resolve().parents[3] / "mock"
PLAN_FILES = sorted(MOCK_DIR.glob("plan_*.json"))


def test_mock_plans_exist():
    assert PLAN_FILES, f"no mock plan_*.json found in {MOCK_DIR}"


@pytest.mark.parametrize("path", PLAN_FILES, ids=lambda p: p.stem)
def test_mock_plan_validates_and_renders(path):
    payload = json.loads(path.read_text())
    # pydantic silently drops unknown keys (extra="ignore"), so check the raw
    # key set too — the mocks must carry exactly the schema's fields.
    assert set(payload) == set(InterviewPlan.model_fields)

    plan = InterviewPlan(**payload)

    # All three briefs are present and non-empty.
    assert plan.interview_brief.strip()
    assert plan.evaluation_brief.strip()
    assert plan.assignment_brief.strip()
    # Design constraint: mock screens are 15-minute conversations.
    assert plan.duration_minutes == 15
    assert plan.source == "mock"

    # The brief carries the topics as markdown, so the rendered prompt keeps
    # the "every topic is embedded" guarantee of the old topic-list contract.
    assert "## Topics" in plan.interview_brief
    prompt = render_plan_to_prompt(plan)
    assert prompt.startswith(plan.interview_brief.strip())
    # Pin the prompt's full shape, not just the prefix: the question set is
    # the ONLY content after the brief — it starts immediately, appears
    # exactly once, and the prompt ends on the last question (the fixtures'
    # final questions carry no probe). The evaluation and assignment briefs
    # still never reach the interviewer.
    rest = prompt[len(plan.interview_brief.strip()):]
    assert rest.startswith("\n\n## Question set (ask in order)\n### ")
    assert prompt.count("## Question set (ask in order)") == 1
    assert "# Evaluation Brief" not in prompt
    assert "ASSIGNMENT DIRECTIVE" not in prompt
    last = plan.phases[-1].questions[-1]
    assert prompt.endswith(f"- [{last.id}] {last.text}")

    # v2 question set: non-empty, ordered phases with code-assigned ids.
    assert plan.phases, f"{path.stem} carries no phases"
    assert len(plan.phases) <= 4
    for n, phase in enumerate(plan.phases, 1):
        assert phase.id == f"phase-{n}"
        assert phase.questions
        for m, question in enumerate(phase.questions, 1):
            assert question.id == f"{phase.kind}-{m}"
    # The rendered prompt carries every question id (the renderer's contract).
    ids = [q.id for p in plan.phases for q in p.questions]
    assert all(f"[{i}]" in prompt for i in ids)


@pytest.mark.parametrize("path", PLAN_FILES, ids=lambda p: p.stem)
def test_mock_plan_phase_kinds_match_assignment_type(path):
    # The repair gates, frozen into the fixtures: a coding-phase only for a
    # coding assignment, a quiz-phase only for a cognitive one.
    payload = json.loads(path.read_text())
    plan = InterviewPlan(**payload)
    kinds = [p.kind for p in plan.phases]
    directive = plan.assignment_brief.split("\n", 1)[0]

    if "type: cognitive" in directive:
        assert "coding" not in kinds
        assert "quiz" in kinds
    else:
        assert "type: coding" in directive
        assert "coding" in kinds
        assert "quiz" not in kinds
