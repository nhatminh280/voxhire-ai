"""The refine entrypoint (P8b) — the deterministic pieces, no LLM.

``run_refine_agent``'s LLM call reuses the exact bounding of ``_gen_phases``
(semaphore, timeout, 2 attempts — the shape proven in production), so what is
NEW and pinned here is everything around it:

  - the assignment-type parse feeding the refine repair gates
    (``_assignment_type_of`` — directive line, phase inference, default);
  - the NO-fallback contract: an unrepairable/failed call RAISES instead of
    degrading to a deterministic set (a refine must never persist garbage —
    the backend keeps the previous plan and surfaces the error);
  - the carry-over: briefs, duration and source unchanged, ``phases``
    replaced by the repaired set, ids assigned positionally;
  - the refine context actually carries the HR message and the current set.
"""

from types import SimpleNamespace
from typing import Any

import pytest

from app.agents.planning import agent as planning_agent_module
from app.agents.planning.agent import _assignment_type_of, run_refine_agent
from app.schemas.plan import (
    InterviewPlan,
    PlanPhase,
    PlanQuestion,
    PlanRefineRequest,
)


def _plan(
    directive_type: str = "coding",
    *,
    with_directive: bool = True,
    quiz_phase: bool = False,
) -> InterviewPlan:
    brief = (
        f"ASSIGNMENT DIRECTIVE → type: {directive_type} · mode: dsa · "
        f"ai_assistant: disabled · difficulty: medium\n\nTask brief."
        if with_directive
        else "## Assignment Brief\nNo directive line at all."
    )
    phases = [
        PlanPhase(
            id="phase-1",
            kind="intro",
            title="Opening",
            questions=[
                PlanQuestion(
                    id="intro-1",
                    text="Open on your strongest real project.",
                )
            ],
        )
    ]
    if quiz_phase:
        phases.append(
            PlanPhase(
                id="phase-2",
                kind="quiz",
                title="Aptitude quiz",
                questions=[PlanQuestion(id="quiz-1", text="Quick reasoning check.")],
            )
        )
    return InterviewPlan(
        interview_brief="# Interview Brief",
        evaluation_brief="# Evaluation Brief",
        assignment_brief=brief,
        phases=phases,
        duration_minutes=45,
        source="mock",
    )


def _req(
    plan: InterviewPlan, message: str = "Probe system design harder."
) -> PlanRefineRequest:
    return PlanRefineRequest(
        message=message,
        plan=plan,
        position="Backend Engineer",
        jd_text="We are hiring a backend engineer.",
        special_requirements=None,
        cv_markdown="Python engineer, 5 years, FastAPI in production.",
    )


class _FakeAgent:
    """Stands in for the agent_framework Agent: returns canned text, records
    the context so the refine context itself is assertable."""

    text: str = ""
    contexts: list[str] = []

    def __init__(self, client: Any, system_prompt: str, name: str = ""):
        pass

    async def run(self, context: str, options: Any = None) -> Any:
        _FakeAgent.contexts.append(context)
        return SimpleNamespace(text=_FakeAgent.text)


@pytest.fixture
def fake_agent(monkeypatch):
    monkeypatch.setattr(planning_agent_module, "Agent", _FakeAgent)
    monkeypatch.setattr(
        planning_agent_module, "get_chat_client", lambda purpose: None
    )
    _FakeAgent.contexts = []
    return _FakeAgent


# ── _assignment_type_of: directive parse + inference fallback ───────────────


@pytest.mark.parametrize(
    "directive_type, expected",
    [("coding", "coding"), ("cognitive", "cognitive")],
)
def test_directive_type_parsed_from_the_first_line(directive_type, expected):
    assert _assignment_type_of(_plan(directive_type)) == expected


def test_directive_type_inferred_from_phases_without_directive():
    # no directive line, but a quiz phase → cognitive; plain phases → coding
    assert _assignment_type_of(_plan(with_directive=False, quiz_phase=True)) == (
        "cognitive"
    )
    assert _assignment_type_of(_plan(with_directive=False)) == "coding"


# ── run_refine_agent: carry-over, repair gates, no fallback ─────────────────


async def test_refine_replaces_phases_and_carries_the_rest_over(fake_agent):
    fake_agent.text = (
        '[{"kind": "qa", "title": "Core Q&A", "questions": '
        '[{"text": "Design a rate limiter and justify the trade-offs.", '
        '"competency": "System design"}]}]'
    )
    plan = _plan("coding")
    result = await run_refine_agent(_req(plan))

    # scope = the question set: briefs, duration and source carried as-is
    assert result.interview_brief == plan.interview_brief
    assert result.evaluation_brief == plan.evaluation_brief
    assert result.assignment_brief == plan.assignment_brief
    assert result.duration_minutes == plan.duration_minutes
    assert result.source == "mock"  # a mock plan stays mock

    # the replaced set went through the repair chain: ids assigned in code
    assert [p.kind for p in result.phases] == ["qa"]
    qa = result.phases[0]
    assert qa.id == "phase-1"
    assert qa.questions[0].id == "qa-1"
    assert qa.questions[0].text.startswith("Design a rate limiter")

    # the context the LLM saw: HR message + the current set + the original CV
    context = fake_agent.contexts[-1]
    assert "Probe system design harder." in context
    assert "Open on your strongest real project." in context
    assert "FastAPI in production" in context


async def test_refine_repair_gates_follow_the_plan_directive(fake_agent):
    # a cognitive plan (quiz) must NOT gain a coding phase, even if the LLM
    # returns one — the gates read the type from the plan's directive.
    fake_agent.text = (
        '[{"kind": "quiz", "title": "Quiz", "questions": '
        '[{"text": "Logic puzzle."}]}, '
        '{"kind": "coding", "title": "Code", "questions": '
        '[{"text": "Write a function."}]}]'
    )
    result = await run_refine_agent(_req(_plan("cognitive")))
    assert [p.kind for p in result.phases] == ["quiz"]


async def test_refine_raises_on_unrepairable_output(fake_agent):
    # NO deterministic fallback: garbage output → raise, so the backend keeps
    # the previous plan instead of persisting a replacement.
    fake_agent.text = "sorry, I cannot do that"
    with pytest.raises(ValueError):
        await run_refine_agent(_req(_plan()))
    assert len(fake_agent.contexts) == 2  # both attempts fired


async def test_refine_raises_when_no_llm_client(monkeypatch):
    def _no_client(purpose: str):
        raise RuntimeError("no LLM client for mock provider")

    monkeypatch.setattr(planning_agent_module, "get_chat_client", _no_client)
    with pytest.raises(RuntimeError):
        await run_refine_agent(_req(_plan()))
