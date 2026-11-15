"""Files are rendered exactly once, after scoring; the LLM has no render tool."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.inspector import agent as agent_mod
from app.agents.inspector.domain import report as report_module
from app.agents.inspector.domain.prompts import build_instructions
from app.agents.inspector.domain.tools import make_inspector_tools
from app.api import inspector_router
from app.contracts import ScoreColumn
from app.schemas.evaluation import EvaluationRequest

_EVENTS = [
    {"kind": "tab_switch", "severity": "high", "ts": 1},
    {"kind": "face_missing", "severity": "low", "ts": 2},
    {"kind": "tab_switch", "severity": "high", "ts": 3},
]


class _FakeAgent:
    """Drives the REAL tools like a well-behaved model; never renders."""

    def __init__(self, tools):
        self.tools = {t.name: t.func for t in tools}

    async def run(self, prompt, options=None):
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


@pytest.fixture
def req() -> EvaluationRequest:
    return EvaluationRequest(
        interview_id="iv-1", candidate_name="An", proctor_events=list(_EVENTS)
    )


@pytest.fixture
def req_with_events_json(req) -> dict:
    return req.model_dump(mode="json")


@pytest.fixture
def fake_agent(monkeypatch):
    monkeypatch.setattr(
        agent_mod, "_build_agent", lambda tools, *a, **k: _FakeAgent(tools)
    )
    monkeypatch.setattr(inspector_router, "get_agent_runner", lambda _n: None)


@pytest.fixture
def pdf_counter(monkeypatch):
    class _Counter:
        calls = 0

    real = report_module.build_pdf

    def _counting(*a, **k):
        _Counter.calls += 1
        return real(*a, **k)

    monkeypatch.setattr(report_module, "build_pdf", _counting)
    return _Counter


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(inspector_router.router)
    return TestClient(app)


def test_router_renders_pdf_once_with_real_integrity(
    client, req_with_events_json, fake_agent, pdf_counter
):
    body = client.post(
        "/api/v1/inspector/evaluate", json=req_with_events_json
    ).json()
    assert pdf_counter.calls == 1
    md = body["report_markdown"]
    assert "Interview Integrity" in md  # en request
    # Only the REAL summary prints these (the neutral one has no kinds).
    assert "tab_switch: 2" in md and "face_missing: 1" in md
    assert body["report"]["integrity"]["total_violations"] == len(_EVENTS)
    assert body["pdf_base64"]


def test_vi_request_renders_vi_integrity_heading(
    client, req_with_events_json, fake_agent
):
    req_with_events_json["language"] = "vi"
    body = client.post(
        "/api/v1/inspector/evaluate", json=req_with_events_json
    ).json()
    assert "Liêm chính buổi thi" in body["report_markdown"]


async def test_render_false_returns_no_files(req, fake_agent, pdf_counter):
    resp = await agent_mod.run_inspector_agent(req, render=False)
    assert resp.pdf_base64 == "" and resp.report_markdown == ""
    assert pdf_counter.calls == 0
    assert resp.report["overall_score"] == 3.0


async def test_render_true_uses_given_integrity(req, fake_agent):
    integrity = agent_mod._summarize_integrity(req.proctor_events)
    resp = await agent_mod.run_inspector_agent(req, integrity=integrity)
    assert "Interview Integrity" in resp.report_markdown
    assert "tab_switch: 2" in resp.report_markdown  # from the given summary
    assert resp.pdf_base64.startswith("JVBER")  # base64 of "%PDF"


async def test_render_true_without_integrity_uses_neutral_summary(
    req, fake_agent
):
    resp = await agent_mod.run_inspector_agent(req)
    assert resp.pdf_base64 and resp.report_markdown
    assert "tab_switch" not in resp.report_markdown


async def test_injected_chat_client_is_used(req, monkeypatch):
    seen = {}
    sentinel_client, sentinel_options = object(), {"opt": 1}

    class _SpyAgent(_FakeAgent):
        def __init__(self, client, instructions, *, name, tools):
            seen["client"] = client
            super().__init__(tools)

        async def run(self, prompt, options=None):
            seen["options"] = options
            return await super().run(prompt, options)

    monkeypatch.setattr(agent_mod, "Agent", _SpyAgent)

    def _no_default(_profile):
        raise AssertionError("default client/options must not be resolved")

    monkeypatch.setattr(agent_mod, "get_chat_client", _no_default)
    monkeypatch.setattr(agent_mod, "get_chat_options", _no_default)
    await agent_mod.run_inspector_agent(
        req,
        render=False,
        chat_client=sentinel_client,
        chat_options=sentinel_options,
    )
    assert seen["client"] is sentinel_client
    assert seen["options"] is sentinel_options


async def test_default_chat_client_when_not_injected(req, monkeypatch):
    seen = {}
    default_client, default_options = object(), {"d": 1}

    class _SpyAgent(_FakeAgent):
        def __init__(self, client, instructions, *, name, tools):
            seen["client"] = client
            super().__init__(tools)

        async def run(self, prompt, options=None):
            seen["options"] = options
            return await super().run(prompt, options)

    monkeypatch.setattr(agent_mod, "Agent", _SpyAgent)
    monkeypatch.setattr(agent_mod, "get_chat_client", lambda _p: default_client)
    monkeypatch.setattr(agent_mod, "get_chat_options", lambda _p: default_options)
    await agent_mod.run_inspector_agent(req, render=False)
    assert seen["client"] is default_client
    assert seen["options"] is default_options


def test_no_generate_report_tool(req):
    tools, result = make_inspector_tools(req, None, None)
    assert "generate_report" not in {t.name for t in tools}
    assert "pdf_bytes" not in result and "markdown" not in result


def test_prompt_never_mentions_generate_report():
    assert "generate_report" not in build_instructions("en")
    assert "generate_report" not in build_instructions("vi", list(ScoreColumn))


def test_tools_never_expose_integrity_data(req):
    tools, _ = make_inspector_tools(req, agent_mod._summarize_integrity(_EVENTS), None)
    for t in tools:
        blob = f"{t.name} {t.description}".lower()
        assert "integrity" not in blob and "proctor" not in blob
