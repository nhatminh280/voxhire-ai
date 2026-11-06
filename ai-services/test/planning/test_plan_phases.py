"""Unit tests for the v2 question-set repair chain (P7).

``_repair_phases`` / ``_parse_phases_text`` / ``_fallback_phases`` are pure
code-side validation — the LLM's phase array is never trusted raw: unknown
kinds, empty questions, assignment-type mismatches and runaway counts are all
fixed here, and ids are assigned deterministically (the prompt says omit ids).
"""

from app.agents.planning import agent as planning_agent

_CODING_FACTS = {
    "assignment": {"type": "coding", "mode": "dsa",
                   "ai_assistant": "disabled", "difficulty": "medium"},
    "competencies": [
        {"name": "System design", "weight": 50},
        {"name": "Coding", "weight": 50},
    ],
}
_COGNITIVE_FACTS = {
    "assignment": {"type": "cognitive", "mode": "n/a",
                   "ai_assistant": "disabled", "difficulty": "medium"},
    "competencies": [{"name": "Problem framing", "weight": 100}],
}


def _ids(phases):
    return [(p.id, [q.id for q in p.questions]) for p in phases]


def test_repair_keeps_valid_phases_and_assigns_ids():
    raw = [
        {"kind": "intro", "title": "Opening", "questions": [{"text": "Hi?"}]},
        {"kind": "qa", "questions": [
            {"text": "Q1?", "competency": "System design"},
            {"text": "Q2?", "probe": "dig into trade-offs"},
            {"text": "   "},  # blank text → dropped
        ]},
    ]

    phases = planning_agent._repair_phases(raw, _CODING_FACTS)

    assert _ids(phases) == [
        ("phase-1", ["intro-1"]),
        ("phase-2", ["qa-1", "qa-2"]),
    ]
    assert phases[1].title == "Qa"  # missing title → kind.title()
    assert phases[1].questions[0].competency == "System design"
    assert phases[1].questions[1].probe == "dig into trade-offs"
    assert phases[1].questions[1].competency is None


def test_repair_drops_unknown_kinds_and_non_dicts():
    raw = [
        "junk",
        {"kind": "salary-negotiation", "title": "X", "questions": [{"text": "Q?"}]},
        {"kind": "wrapup", "title": "Closing", "questions": [{"text": "Q?"}]},
    ]

    phases = planning_agent._repair_phases(raw, _CODING_FACTS)

    assert [p.kind for p in phases] == ["wrapup"]


def test_repair_clamps_to_four_phases():
    raw = [
        {"kind": "qa", "title": f"T{i}", "questions": [{"text": "Q?"}]}
        for i in range(6)
    ]

    phases = planning_agent._repair_phases(raw, _CODING_FACTS)

    assert len(phases) == planning_agent._MAX_PHASES
    assert [p.title for p in phases] == ["T0", "T1", "T2", "T3"]


def test_repair_drops_phase_with_no_usable_questions():
    raw = [
        {"kind": "intro", "title": "Opening", "questions": []},
        {"kind": "intro", "title": "Opening2", "questions": [{"text": "Q?"}]},
    ]

    phases = planning_agent._repair_phases(raw, _CODING_FACTS)

    assert [p.title for p in phases] == ["Opening2"]


def test_repair_gates_coding_phase_on_assignment_type():
    raw = [
        {"kind": "coding", "title": "Code", "questions": [{"text": "Q?"}]},
        {"kind": "quiz", "title": "Quiz", "questions": [{"text": "Q?"}]},
        {"kind": "qa", "title": "QA", "questions": [{"text": "Q?"}]},
    ]

    # coding assignment: coding kept, quiz dropped
    assert [p.kind for p in planning_agent._repair_phases(raw, _CODING_FACTS)] == [
        "coding", "qa",
    ]
    # cognitive assignment: coding dropped, quiz kept
    assert [
        p.kind for p in planning_agent._repair_phases(raw, _COGNITIVE_FACTS)
    ] == ["quiz", "qa"]


def test_repair_ignores_model_sent_ids_and_caps_questions():
    raw = [{
        "kind": "qa", "id": "whatever-the-model-invented",
        "title": "QA",
        "questions": [
            {"id": "model-id", "text": f"Q{i}?"} for i in range(10)
        ],
    }]

    phases = planning_agent._repair_phases(raw, _CODING_FACTS)

    assert phases[0].id == "phase-1"
    assert len(phases[0].questions) == planning_agent._MAX_QUESTIONS_PER_PHASE
    assert phases[0].questions[0].id == "qa-1"


def test_repair_returns_none_on_garbage():
    for raw in ("not a list", [], [42, {"kind": "qa", "questions": []}], None):
        assert planning_agent._repair_phases(raw, _CODING_FACTS) is None


def test_parse_phases_text_strips_fence_and_finds_array():
    fenced = '```json\n[{"kind": "qa", "title": "T", "questions": [{"text": "Q?"}]}]\n```'
    noisy = 'Here you go:\n[{"kind": "qa", "title": "T", "questions": [{"text": "Q?"}]}] done!'

    assert planning_agent._parse_phases_text(fenced, _CODING_FACTS)
    assert planning_agent._parse_phases_text(noisy, _CODING_FACTS)
    assert planning_agent._parse_phases_text("no array here", _CODING_FACTS) is None
    assert planning_agent._parse_phases_text("[broken json", _CODING_FACTS) is None


def test_fallback_phases_one_qa_phase_one_question_per_competency():
    phases = planning_agent._fallback_phases(_CODING_FACTS)

    assert len(phases) == 1
    phase = phases[0]
    assert (phase.id, phase.kind, phase.title) == ("phase-1", "qa", "Core competency Q&A")
    assert [q.competency for q in phase.questions] == ["System design", "Coding"]
    assert [q.id for q in phase.questions] == ["qa-1", "qa-2"]
    # Every fallback question is tagged with the competency it probes.
    assert all(q.competency in q.text for q in phase.questions)


def test_fallback_phases_with_no_competencies_still_usable():
    phases = planning_agent._fallback_phases(
        {"assignment": _COGNITIVE_FACTS["assignment"], "competencies": []}
    )

    assert len(phases) == 1
    assert len(phases[0].questions) == 1
    assert phases[0].questions[0].competency is None


def test_fallback_questions_are_built_from_the_shared_constant():
    # The orchestrator glue recognises a fallback plan by these texts, so
    # _fallback_phases must use the constant, not its own copy of the strings.
    competency_prefix, no_competency_text = planning_agent.FALLBACK_QUESTION_TEXTS
    with_comp = planning_agent._fallback_phases(_CODING_FACTS)[0].questions
    assert all(q.text.startswith(competency_prefix) for q in with_comp)
    assert with_comp[0].text == f"{competency_prefix}System design."
    empty = planning_agent._fallback_phases({"competencies": []})[0].questions
    assert [q.text for q in empty] == [no_competency_text]


# --- truncation log (finish_reason == "length") -----------------------------------------

import logging  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402

_GOOD_PHASES = (
    '[{"kind":"qa","title":"Core","questions":[{"text":"Explain a system you designed?",'
    '"competency":"System design"}]}]'
)


class _FakeAgent:
    """Stands in for agent_framework.Agent: replays scripted (text, finish_reason) results."""

    script: list = []

    def __init__(self, *args, **kwargs):
        pass

    async def run(self, *args, **kwargs):
        text, finish = type(self).script.pop(0)
        return SimpleNamespace(text=text, finish_reason=finish)


@pytest.fixture
def fake_agent(monkeypatch):
    monkeypatch.setattr(planning_agent, "Agent", _FakeAgent)

    async def no_sleep(_):
        return None

    monkeypatch.setattr(planning_agent.asyncio, "sleep", no_sleep)
    return _FakeAgent


async def test_gen_phases_logs_cut_output_and_keeps_retry_flow(fake_agent, caplog):
    secret = "SECRET-MODEL-DRAFT"
    fake_agent.script = [(f'[{{"kind":"qa", "x":"{secret}', "length"), (_GOOD_PHASES, "stop")]
    with caplog.at_level(logging.INFO, logger=planning_agent.logger.name):
        phases = await planning_agent._gen_phases(None, "ctx", _CODING_FACTS)
    assert phases and phases[0].questions[0].text == "Explain a system you designed?"
    cut = [r.getMessage() for r in caplog.records if "output cut at max_tokens" in r.getMessage()]
    assert cut == ["phases: output cut at max_tokens (attempt 1)"]
    assert secret not in caplog.text


async def test_gen_phases_no_cut_log_on_normal_finish(fake_agent, caplog):
    fake_agent.script = [(_GOOD_PHASES, "stop")]
    with caplog.at_level(logging.INFO, logger=planning_agent.logger.name):
        await planning_agent._gen_phases(None, "ctx", _CODING_FACTS)
    assert "output cut" not in caplog.text


async def test_gen_brief_logs_cut_output_but_still_uses_text(fake_agent, caplog):
    fake_agent.script = [("## partial brief", "length")]
    with caplog.at_level(logging.INFO, logger=planning_agent.logger.name):
        text = await planning_agent._gen_brief(None, "sys", "ctx", "evaluation_brief")
    assert text == "## partial brief"  # flow unchanged: non-empty text is still returned
    cut = [r.getMessage() for r in caplog.records if "output cut" in r.getMessage()]
    assert cut == ["evaluation_brief: output cut at max_tokens (attempt 1)"]


async def test_gen_brief_logs_cut_output_on_empty_retry(fake_agent, caplog):
    fake_agent.script = [("", "length"), ("## ok", "stop")]
    with caplog.at_level(logging.INFO, logger=planning_agent.logger.name):
        text = await planning_agent._gen_brief(None, "sys", "ctx", "evaluation_brief")
    assert text == "## ok"
    cut = [r.getMessage() for r in caplog.records if "output cut" in r.getMessage()]
    assert cut == ["evaluation_brief: output cut at max_tokens (attempt 1)"]
