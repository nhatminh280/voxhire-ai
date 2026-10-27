"""Verify the mock plan fixtures match the real InterviewPlan contract.

These JSON files stand in for the planning agent's output. They must validate
against the 3-brief schema and render to a non-empty prompt — catching contract
drift early.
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
    assert prompt == plan.interview_brief.strip()
