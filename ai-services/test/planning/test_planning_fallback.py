"""The Planning Agent degrades gracefully when an LLM brief fails.

A brief that times out or errors must NOT take down the whole request (the old
version raised → 500). Instead the failed brief falls back to a deterministic one
built from the grounding facts.

These tests ISOLATE the network: ``_ground_semantic`` is mocked to return the
keyword base directly (no real gateway) → deterministic, environment-independent.
"""

import pytest

from app.agents.planning import agent as planning_agent
from app.schemas.plan import PlanRequest

_REQ = PlanRequest(
    jd_text="Senior Backend Engineer. 5+ years Python, PostgreSQL, Kubernetes.",
    cv_markdown="## Experience\nBuilt Python services on Postgres and k8s.",
    position="Senior Backend Engineer",
    special_requirements="Focus on system design.",
)


@pytest.fixture(autouse=True)
def _no_network_grounding(monkeypatch):
    """Skip the semantic layer (network) — keep the deterministic keyword base.

    Also pin the endpoint and a model id via env: the planning agent builds
    its chat client through the factory before the mocked briefs run, and
    both are branch-specific (main's yml carries the defaults; glm-api
    empties the yml to env-required and the factory fails fast on a blank
    endpoint). The env vars satisfy both branches.
    """
    monkeypatch.setenv("OPENAI_BASE_URL", "http://test:8100/v1")
    monkeypatch.setenv("LLM_MODEL", "test-model")

    async def passthrough(client, req, base):
        return base

    monkeypatch.setattr(planning_agent, "_ground_semantic", passthrough)


async def test_one_failed_brief_falls_back_others_use_llm(monkeypatch):
    async def fake_gen(client, system_prompt, context, label):
        if label == "assignment_brief":
            raise TimeoutError("gateway stuck")
        return f"LLM {label}"

    monkeypatch.setattr(planning_agent, "_gen_brief", fake_gen)

    plan = await planning_agent.run_planning_agent(_REQ)

    assert plan.interview_brief == "LLM interview_brief"
    assert plan.evaluation_brief == "LLM evaluation_brief"
    # Failed brief → fallback, which MUST open with the machine-readable directive.
    assert plan.assignment_brief.startswith("ASSIGNMENT DIRECTIVE → type: coding")
    assert plan.source == "planning-agent+fallback"


async def test_all_briefs_fail_still_returns_usable_plan(monkeypatch):
    async def boom(client, system_prompt, context, label):
        raise RuntimeError("provider down")

    monkeypatch.setattr(planning_agent, "_gen_brief", boom)

    plan = await planning_agent.run_planning_agent(_REQ)

    assert plan.source == "planning-agent+fallback"
    assert plan.interview_brief and plan.evaluation_brief and plan.assignment_brief
    assert "ASSIGNMENT DIRECTIVE" in plan.assignment_brief
    # Senior → project mode + AI assistant enabled trong directive fallback.
    assert "mode: project" in plan.assignment_brief
    assert "ai_assistant: enabled" in plan.assignment_brief
    assert plan.duration_minutes == 60  # senior


async def test_happy_path_source_is_clean(monkeypatch):
    async def ok(client, system_prompt, context, label):
        return f"LLM {label}"

    monkeypatch.setattr(planning_agent, "_gen_brief", ok)

    plan = await planning_agent.run_planning_agent(_REQ)

    assert plan.source == "planning-agent"


def test_verify_briefs_flags_drifted_brief():
    facts = {"competencies": [
        {"name": "System design", "weight": 50},
        {"name": "Coding", "weight": 50},
    ]}
    briefs = {
        "interview_brief": "We probe System design and Coding in depth.",
        "evaluation_brief": "Score on something unrelated entirely.",
    }
    # evaluation_brief misses both competencies (> half) → flagged; interview_brief is not.
    assert planning_agent._verify_briefs(briefs, facts) == ["evaluation_brief"]


def test_verify_briefs_clean_when_competencies_present():
    facts = {"competencies": [{"name": "Coding", "weight": 100}]}
    briefs = {"interview_brief": "coding deep dive", "evaluation_brief": "coding rubric"}
    assert planning_agent._verify_briefs(briefs, facts) == []
