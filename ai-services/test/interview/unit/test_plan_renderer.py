"""Behavior tests for render_plan_to_prompt.

The renderer feeds the interviewer's system prompt with the plan's interview
brief, verbatim (stripped). The evaluation and assignment briefs belong to the
Inspector and Assignment agents and must never reach the interviewer.
"""

from app.agents.interview.domain.plan_models import InterviewPlan
from app.agents.interview.domain.plan_renderer import render_plan_to_prompt


def _plan(interview_brief: str) -> InterviewPlan:
    return InterviewPlan(
        interview_brief=interview_brief,
        evaluation_brief="# Evaluation Brief\nEVAL-ONLY marker",
        assignment_brief="ASSIGNMENT DIRECTIVE\nASSIGN-ONLY marker",
    )


def test_renders_interview_brief_stripped():
    plan = _plan("  # Interview Brief\n- Probe concurrency.\n  ")

    prompt = render_plan_to_prompt(plan)

    assert prompt == plan.interview_brief.strip()


def test_only_interview_brief_reaches_the_prompt():
    # Brief separation: the interviewer must never receive the inspector's or
    # the assignment agent's brief.
    plan = _plan("# Interview Brief\n- Probe concurrency.")

    prompt = render_plan_to_prompt(plan)

    assert "Probe concurrency." in prompt
    assert "EVAL-ONLY" not in prompt
    assert "ASSIGN-ONLY" not in prompt


def test_empty_brief_renders_empty_string():
    plan = _plan("")

    assert render_plan_to_prompt(plan) == ""
