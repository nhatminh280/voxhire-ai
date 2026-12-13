"""The Inspector LLM never sees proctor data; the integrity summary is computed in code."""

import asyncio

import pytest

from app.agents.inspector import agent as agent_mod
from app.agents.inspector.domain.prompts import (
    _FREE_BRIEF_RULE,
    _FREE_COUNT_RULE,
    build_instructions,
    build_user_prompt,
)
from app.agents.inspector.domain.tools import make_inspector_tools
from app.contracts import ScoreColumn
from app.schemas.evaluation import EvaluationRequest

_EVENTS = [
    {"kind": "tab_switch", "severity": "high", "ts": 1},
    {"kind": "face_missing", "severity": "low", "ts": 2},
    {"kind": "tab_switch", "severity": "high", "ts": 3},
]
_BANNED = ("proctor", "integrity")


@pytest.fixture
def req_with_events() -> EvaluationRequest:
    return EvaluationRequest(
        interview_id="iv-1",
        candidate_name="An",
        proctor_events=list(_EVENTS),
    )


def test_prompt_never_mentions_proctoring(req_with_events):
    prompt = build_user_prompt(req_with_events, "tech")
    assert not any(w in prompt.lower() for w in _BANNED)


@pytest.mark.parametrize("columns", [None, list(ScoreColumn)])
def test_instructions_never_mention_proctoring(columns):
    text = build_instructions("en", score_columns=columns).lower()
    assert not any(w in text for w in _BANNED)


def test_agent_tools_do_not_expose_integrity(req_with_events):
    tools, _ = make_inspector_tools(req_with_events, None, None)
    names = {t.name for t in tools}
    assert "get_integrity_report" not in names
    for t in tools:
        blob = f"{t.name} {t.description}".lower()
        assert not any(w in blob for w in _BANNED)


def test_free_competency_rules_kept_on_http_path():
    text = build_instructions("en")
    assert "Minimum 3 competencies, maximum 6" in text
    assert "Derive competencies from it, not generic templates" in text
    assert _FREE_COUNT_RULE in text
    assert _FREE_BRIEF_RULE in text


def test_fixed_columns_rules_replace_free_competency_rules():
    text = build_instructions("en", score_columns=list(ScoreColumn))
    assert "Minimum 3 competencies" not in text
    assert "not generic templates" not in text
    for col in ScoreColumn:
        assert col.value in text
    assert "exactly" in text.lower()


def test_run_inspector_agent_does_not_read_proctor_events(
    monkeypatch, req_with_events
):
    def _boom(*_a, **_k):
        raise AssertionError("agent touched proctor data")

    monkeypatch.setattr(agent_mod, "_summarize_integrity", _boom)

    class _FakeAgent:
        def __init__(self, tools):
            self.tools = {t.name: t.func for t in tools}

        async def run(self, prompt, options=None):
            assert not any(w in prompt.lower() for w in _BANNED)
            for name in ("A", "B", "C"):
                self.tools["score_competency"](
                    name=name, score=3, weight=0.3, rationale="r", evidence=""
                )
            self.tools["finalize_scorecard"](
                headline="h",
                summary="s",
                recommendation="hire",
                strengths=[],
                concerns=[],
            )
            return object()

    monkeypatch.setattr(
        agent_mod,
        "_build_agent",
        lambda tools, lang, cols=None, client=None: _FakeAgent(tools),
    )
    resp = asyncio.run(agent_mod.run_inspector_agent(req_with_events))
    assert "integrity" not in resp.report
    assert resp.pdf_base64 and resp.report_markdown


def test_integrity_summary_is_the_deterministic_rollup(req_with_events):
    """What a report's integrity section is built from (never the LLM's output)."""
    integ = agent_mod._summarize_integrity(req_with_events.proctor_events)
    assert integ.total_violations == len(_EVENTS)
    assert integ.high_severity_count == 2
    assert integ.risk == "high"  # 2 high-severity events
    assert integ.counts_by_kind == {"tab_switch": 2, "face_missing": 1}


def test_orchestrator_prompt_says_system_computes_overall_and_verdict():
    text = build_instructions("en", score_columns=list(ScoreColumn))
    assert "computed by the system" in text
    assert "overall number" in text and "hire/no-hire" in text
    assert not any(w in text.lower() for w in _BANNED)
    assert "computed by the system" not in build_instructions("en")
