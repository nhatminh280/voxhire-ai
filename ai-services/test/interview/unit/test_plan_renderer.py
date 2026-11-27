"""Behavior tests for render_plan_to_prompt.

The renderer feeds the interviewer's system prompt with the plan's interview
brief, verbatim (stripped). The evaluation and assignment briefs belong to the
Inspector and Assignment agents and must never reach the interviewer. Schema
v2 (P7) appends the ordered question set (``phases``) when the plan carries
one; v1 plans without it render exactly as before.
"""

from app.agents.interview.domain.plan_models import (
    InterviewPlan,
    PlanPhase,
    PlanQuestion,
)
from app.agents.interview.domain.plan_renderer import render_plan_to_prompt


def _plan(interview_brief: str, phases=None) -> InterviewPlan:
    return InterviewPlan(
        interview_brief=interview_brief,
        evaluation_brief="# Evaluation Brief\nEVAL-ONLY marker",
        assignment_brief="ASSIGNMENT DIRECTIVE\nASSIGN-ONLY marker",
        phases=phases,
    )


_PHASES = [
    PlanPhase(
        id="phase-1",
        kind="intro",
        title="Opening",
        questions=[PlanQuestion(id="intro-1", text="Warm opener?")],
    ),
    PlanPhase(
        id="phase-2",
        kind="qa",
        title="Core competency Q&A",
        questions=[
            PlanQuestion(
                id="qa-1",
                text="First question?",
                competency="System design",
                probe="dig into trade-offs",
            ),
            PlanQuestion(id="qa-2", text="Second question?"),
        ],
    ),
]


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


def test_v1_plan_without_phases_renders_brief_only():
    # v1 compat: phases absent (None) and phases empty render identically to
    # a plan that never knew about the question set.
    for plan in (_plan("# Brief"), _plan("# Brief", phases=[]),
                 _plan("# Brief", phases=None)):
        assert render_plan_to_prompt(plan) == "# Brief"


def test_phases_append_question_set_after_the_brief():
    plan = _plan("# Interview Brief\n- Probe concurrency.", phases=_PHASES)

    prompt = render_plan_to_prompt(plan)

    assert prompt.startswith("# Interview Brief\n- Probe concurrency.")
    assert "## Question set (ask in order)" in prompt
    assert "### Opening (intro)" in prompt
    assert "### Core competency Q&A (qa)" in prompt


def test_every_question_id_appears_in_order():
    plan = _plan("# Brief", phases=_PHASES)

    prompt = render_plan_to_prompt(plan)

    # Every question id is present, in phase order — the ids are the stable
    # references the future pacing engine (P10) keys off.
    ids = [q.id for p in _PHASES for q in p.questions]
    positions = [prompt.index(i) for i in ids]
    assert positions == sorted(positions)
    assert all(f"[{i}]" in prompt for i in ids)


def test_competency_tag_and_probe_render():
    plan = _plan("# Brief", phases=_PHASES)

    prompt = render_plan_to_prompt(plan)

    assert "- [qa-1] First question? *(System design)*" in prompt
    assert "  - probe: dig into trade-offs" in prompt
    # A question without them stays clean.
    assert "- [qa-2] Second question?" in prompt


def test_empty_brief_with_phases_renders_question_set_only():
    plan = _plan("", phases=_PHASES)

    prompt = render_plan_to_prompt(plan)

    assert prompt.startswith("## Question set (ask in order)")
    assert prompt.endswith("?")
