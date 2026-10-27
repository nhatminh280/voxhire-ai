import functools

import httpx

from app.schemas.cv import CVFields
from app.schemas.plan import InterviewPlan, PlanRequest
from app.services import planning_agent


def _req() -> tuple[PlanRequest, CVFields]:
    cv = CVFields(
        name="A",
        email="a@x.com",
        skills=["Python", "FastAPI"],
        raw_text="A — Backend Engineer. Skills: Python, FastAPI.",
    )
    req = PlanRequest(
        position="Backend Engineer",
        jd_text="Need a Python dev",
        special_requirements="System design focus",
        cv_markdown=cv.raw_text,
    )
    return req, cv


def _patch_transport(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    factory = functools.partial(httpx.AsyncClient, transport=transport)
    monkeypatch.setattr(planning_agent.httpx, "AsyncClient", factory)


async def test_uses_agent_response_on_success(monkeypatch):
    plan_payload = {
        "interview_brief": "Interview brief from agent",
        "evaluation_brief": "Evaluation brief from agent",
        "assignment_brief": "ASSIGNMENT DIRECTIVE → type: coding · mode: dsa",
        "duration_minutes": 60,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/planning/plan")
        return httpx.Response(200, json=plan_payload)

    _patch_transport(monkeypatch, handler)

    req, cv = _req()
    plan = await planning_agent.generate_plan(req, cv)
    assert isinstance(plan, InterviewPlan)
    assert plan.interview_brief == "Interview brief from agent"
    assert plan.duration_minutes == 60
    assert plan.source == "planning-agent"


async def test_falls_back_to_mock_on_http_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    _patch_transport(monkeypatch, handler)

    req, cv = _req()
    plan = await planning_agent.generate_plan(req, cv)
    assert plan.source == "mock"
    assert "# Interview Brief — Backend Engineer" in plan.interview_brief
    assert plan.interview_brief.strip()  # mock brief is non-empty


async def test_falls_back_to_mock_on_connection_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    _patch_transport(monkeypatch, handler)

    req, cv = _req()
    plan = await planning_agent.generate_plan(req, cv)
    assert plan.source == "mock"
    assert plan.assignment_brief.startswith("ASSIGNMENT DIRECTIVE")
    assert plan.duration_minutes == 45
