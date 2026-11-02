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
    # A v1 response (no phases key) validates and reads back as None — the
    # backend mirror must never reject a lagging producer.
    assert plan.phases is None


async def test_agent_response_phases_ride_through(monkeypatch):
    # v2: the question set from ai-services survives the backend mirror's
    # validate → model_dump() storage round-trip (what lands in JSONB).
    plan_payload = {
        "interview_brief": "Interview brief from agent",
        "evaluation_brief": "Evaluation brief from agent",
        "assignment_brief": "ASSIGNMENT DIRECTIVE → type: coding · mode: dsa",
        "phases": [
            {
                "id": "phase-1",
                "kind": "qa",
                "title": "Core competency Q&A",
                "questions": [
                    {
                        "id": "qa-1",
                        "text": "Question one?",
                        "competency": "System design",
                        "probe": "dig deeper",
                    }
                ],
            }
        ],
        "duration_minutes": 60,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=plan_payload)

    _patch_transport(monkeypatch, handler)

    req, cv = _req()
    plan = await planning_agent.generate_plan(req, cv)
    assert plan.phases is not None
    assert plan.phases[0].questions[0].competency == "System design"
    # The storage round-trip keeps the question set.
    dumped = plan.model_dump()
    assert dumped["phases"][0]["questions"][0]["probe"] == "dig deeper"
    assert InterviewPlan.model_validate(dumped).phases[0].id == "phase-1"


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


def test_mock_plan_carries_a_v2_question_set():
    # The local mock fallback produces the same shape as the real agent:
    # 4 phases (intro → qa → coding → wrapup — its directive says coding),
    # code-assigned ids, every qa question tagged with a competency.
    req, cv = _req()
    plan = planning_agent._mock_plan(req, cv)

    assert plan.phases
    assert [p.kind for p in plan.phases] == ["intro", "qa", "coding", "wrapup"]
    for n, phase in enumerate(plan.phases, 1):
        assert phase.id == f"phase-{n}"
        assert phase.questions
        for m, question in enumerate(phase.questions, 1):
            assert question.id == f"{phase.kind}-{m}"
    qa = plan.phases[1]
    assert all(q.competency for q in qa.questions)
