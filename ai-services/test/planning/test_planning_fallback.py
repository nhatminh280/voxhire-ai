"""The Planning Agent degrades gracefully when an LLM brief fails.

A brief that times out or errors must NOT take down the whole request (the old
version raised → 500). Instead the failed brief falls back to a deterministic one
built from the grounding facts.

These tests ISOLATE the network: ``_ground_semantic`` is mocked to return the
keyword base directly (no real gateway) → deterministic, environment-independent.
"""

import pytest

from app.agents.planning import agent as planning_agent
from app.schemas.plan import PlanPhase, PlanQuestion, PlanRequest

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
    endpoint). The env vars satisfy both branches. The API key too: the
    chat client passes ``settings.openai_api_key or None`` and the SDK then
    requires OPENAI_API_KEY in the env — a machine without a .env (CI)
    raised SettingNotFoundError before any mocked call ran.

    The v2 phases call is stubbed the same way as the briefs (a real call
    would hit the network); each test overrides it to shape the outcome.
    """
    monkeypatch.setenv("OPENAI_BASE_URL", "http://test:8100/v1")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    async def passthrough(client, req, base):
        return base

    monkeypatch.setattr(planning_agent, "_ground_semantic", passthrough)

    async def fake_phases(client, context, facts):
        return [
            PlanPhase(
                id="phase-1",
                kind="qa",
                title="Core competency Q&A",
                questions=[
                    PlanQuestion(id="qa-1", text="LLM phases question?"),
                ],
            )
        ]

    monkeypatch.setattr(planning_agent, "_gen_phases", fake_phases)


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


async def test_happy_path_carries_llm_phases(monkeypatch):
    # The stubbed _gen_phases result rides through untouched: the plan carries
    # a non-empty v2 question set on the happy path.
    async def ok(client, system_prompt, context, label):
        return f"LLM {label}"

    monkeypatch.setattr(planning_agent, "_gen_brief", ok)

    plan = await planning_agent.run_planning_agent(_REQ)

    assert plan.phases is not None
    assert plan.phases[0].kind == "qa"
    assert plan.phases[0].questions[0].text == "LLM phases question?"
    assert plan.source == "planning-agent"


async def test_failed_phases_fall_back_to_competency_questions(monkeypatch):
    # Phases LLM call fails → deterministic fallback: ONE qa phase, one
    # question per grounding competency, and the degraded marker rides the
    # plan's source exactly like a failed brief.
    async def ok(client, system_prompt, context, label):
        return f"LLM {label}"

    async def boom(client, context, facts):
        raise RuntimeError("phases call stuck")

    monkeypatch.setattr(planning_agent, "_gen_brief", ok)
    monkeypatch.setattr(planning_agent, "_gen_phases", boom)

    plan = await planning_agent.run_planning_agent(_REQ)

    assert plan.phases is not None
    assert len(plan.phases) == 1
    fallback = plan.phases[0]
    assert fallback.id == "phase-1"
    assert fallback.kind == "qa"
    # The keyword grounding for this JD produces >= 1 competency; every
    # question is tagged with one, ids are positional.
    assert fallback.questions
    for i, question in enumerate(fallback.questions, 1):
        assert question.id == f"qa-{i}"
        assert question.competency
    assert plan.source == "planning-agent+fallback"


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


# --- Session language (issue 4C): a vi session gets a Vietnamese question set.


async def test_vi_session_asks_for_a_vietnamese_question_set(monkeypatch):
    seen: dict[str, str] = {}

    async def ok(client, system_prompt, context, label):
        seen[label] = context
        return f"LLM {label}"

    async def capture(client, context, facts):
        seen["phases"] = context
        return [
            PlanPhase(
                id="phase-1",
                kind="qa",
                title="Hỏi đáp",
                questions=[PlanQuestion(id="qa-1", text="Câu hỏi?")],
            )
        ]

    monkeypatch.setattr(planning_agent, "_gen_brief", ok)
    monkeypatch.setattr(planning_agent, "_gen_phases", capture)

    await planning_agent.run_planning_agent(_REQ.model_copy(update={"language": "vi"}))

    assert "VIETNAMESE" in seen["phases"]
    # The briefs stay English: the Inspector and Assignment Agent read them.
    assert all("VIETNAMESE" not in seen[k] for k in seen if k != "phases")


async def test_en_session_has_no_language_instruction(monkeypatch):
    seen: list[str] = []

    async def ok(client, system_prompt, context, label):
        return f"LLM {label}"

    async def capture(client, context, facts):
        seen.append(context)
        return [
            PlanPhase(
                id="phase-1",
                kind="qa",
                title="Q&A",
                questions=[PlanQuestion(id="qa-1", text="Why?")],
            )
        ]

    monkeypatch.setattr(planning_agent, "_gen_brief", ok)
    monkeypatch.setattr(planning_agent, "_gen_phases", capture)

    await planning_agent.run_planning_agent(_REQ)

    assert "SESSION LANGUAGE" not in seen[0]


async def test_vi_fallback_question_set_is_vietnamese(monkeypatch):
    async def ok(client, system_prompt, context, label):
        return f"LLM {label}"

    async def boom(client, context, facts):
        raise RuntimeError("phases call stuck")

    monkeypatch.setattr(planning_agent, "_gen_brief", ok)
    monkeypatch.setattr(planning_agent, "_gen_phases", boom)

    plan = await planning_agent.run_planning_agent(_REQ.model_copy(update={"language": "VI"}))

    fallback = plan.phases[0]
    assert fallback.title == "Hỏi đáp năng lực chính"
    assert all(q.text.startswith("Bạn hãy kể") for q in fallback.questions)
    # Competency names stay exactly as grounded (the Inspector scores them).
    assert all(q.competency and q.competency in q.text for q in fallback.questions)
