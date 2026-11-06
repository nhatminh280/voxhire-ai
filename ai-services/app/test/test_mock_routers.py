"""The mock provider through its REST surface (P4).

Every test runs the three agent routers with the ACTIVE provider forced to
mock and network egress blocked at the socket layer — proving the canned
runners answer from fixtures alone: no LLM endpoint is reachable, and a
fall-through to a real agent would fail (the mock spec builds no clients).

The same fixtures back scripts/seed_db.py (single source of demo data), so
these tests also pin the fixture contract the seed depends on.
"""

import json
import socket
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.assignment_router import router as assignment_router
from app.api.inspector_router import router as inspector_router
from app.api.planning_router import router as planning_router
from app.config import Settings
from app.infra.llm import chat as llm_chat
from app.infra.llm.providers import mock as mock_provider_module
from app.schemas.assignment import Assignment
from app.schemas.evaluation import EvaluationResponse, ScoreCard
from app.schemas.plan import InterviewPlan

_app = FastAPI()
_app.include_router(planning_router)
_app.include_router(assignment_router)
_app.include_router(inspector_router)


@pytest.fixture
def mock_provider(monkeypatch):
    """Force the accessor's default settings to the mock provider."""
    monkeypatch.setattr(
        llm_chat,
        "_default_settings",
        Settings(_env_file=None, llm_provider="mock"),
    )
    # Belt and braces: any unexpected outbound call (a fall-through to a real
    # agent, a stray client) dies at the socket layer, not in CI's network.
    def _blocked(*_args, **_kwargs):
        raise RuntimeError("network egress blocked — mock must stay offline")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    return None


@pytest.fixture
async def client(mock_provider):
    transport = ASGITransport(app=_app)
    async with AsyncClient(
        transport=transport, base_url="http://test"
    ) as async_client:
        yield async_client


def _plan_req(position: str) -> dict:
    return {
        "jd_text": "We are hiring. Build LLM features end to end.",
        "cv_markdown": "Python engineer, 5 years, RAG in production.",
        "position": position,
    }


# ── planning ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "position, expect_heading",
    [
        ("AI Engineer", "# Interview Brief — AI Engineer"),
        ("Senior Backend Engineer", "# Interview Brief — Senior Backend Engineer"),
        ("Data Scientist", "# Interview Brief — Data Scientist"),
        (None, "# Interview Brief — AI Engineer"),  # default fixture
    ],
)
async def test_mock_planning_router_serves_fixture(
    client, position, expect_heading
):
    resp = await client.post("/api/v1/planning/plan", json=_plan_req(position))
    assert resp.status_code == 200, resp.text
    # response_model=InterviewPlan: the payload is schema-valid by construction
    plan = InterviewPlan.model_validate(resp.json())
    assert plan.source == "mock"
    assert plan.interview_brief.startswith(expect_heading)
    assert plan.evaluation_brief
    assert plan.assignment_brief
    assert plan.duration_minutes == 15
    # v2: the served fixture carries the question set through the response
    # model (a lagging mirror would strip it silently — extra="ignore").
    assert plan.phases
    assert all(phase.questions for phase in plan.phases)
    directive = plan.assignment_brief.split("\n", 1)[0]
    kinds = [phase.kind for phase in plan.phases]
    if "type: cognitive" in directive:
        assert "quiz" in kinds
        assert "coding" not in kinds
    else:
        assert "coding" in kinds
        assert "quiz" not in kinds


# ── planning refine (P8b) ───────────────────────────────────────────────────


async def test_mock_planning_refine_router_appends_hr_question(client):
    """The deterministic refine runner through the REST seam: briefs,
    duration and source carried over AS-IS, one appended question carrying
    the HR message verbatim, ids re-assigned positionally like the repair
    step, and every original question survives untouched."""
    plan = InterviewPlan.model_validate(
        mock_provider_module._load_fixture("plan_backend_engineer.json")
    )
    resp = await client.post(
        "/api/v1/planning/refine",
        json={
            "message": "Add a system-design deep dive.",
            "plan": plan.model_dump(),
            "jd_text": "We are hiring. Build LLM features end to end.",
            "cv_markdown": "Python engineer, 5 years, RAG in production.",
            "position": "Backend Engineer",
        },
    )
    assert resp.status_code == 200, resp.text
    refined = InterviewPlan.model_validate(resp.json())

    assert refined.source == plan.source  # carried over, mock stays mock
    assert refined.interview_brief == plan.interview_brief
    assert refined.evaluation_brief == plan.evaluation_brief
    assert refined.assignment_brief == plan.assignment_brief
    assert refined.duration_minutes == plan.duration_minutes

    old_texts = [q.text for p in plan.phases for q in p.questions]
    new_texts = [q.text for p in refined.phases for q in p.questions]
    assert "HR refinement: Add a system-design deep dive." in new_texts
    assert all(t in new_texts for t in old_texts)  # nothing dropped

    for n, phase in enumerate(refined.phases, 1):  # ids stay code-assigned
        assert phase.id == f"phase-{n}"
        for m, question in enumerate(phase.questions, 1):
            assert question.id == f"{phase.kind}-{m}"


async def test_mock_planning_router_enforces_the_hr_checklist(client):
    """Issue 4A: the checklist binds whatever runner answered — here the
    canned mock fixture (intro / qa x3 / coding / wrapup, 15 min)."""
    resp = await client.post(
        "/api/v1/planning/plan",
        json={
            **_plan_req("Backend Engineer"),
            "config": {
                "include_wrapup": False,
                "qa_questions": 2,
                "duration_minutes": 40,
                "must_ask": ["Why are you leaving your current role?"],
            },
        },
    )
    assert resp.status_code == 200, resp.text
    plan = InterviewPlan.model_validate(resp.json())

    assert plan.duration_minutes == 40
    assert [p.kind for p in plan.phases] == ["intro", "qa", "coding"]
    qa = plan.phases[1]
    assert qa.questions[0].text == "Why are you leaving your current role?"
    assert qa.questions[0].required
    assert len(qa.questions) == 3  # the must-ask + 2 planner questions
    assert "## HR checklist" in plan.interview_brief


async def test_mock_planning_refine_router_keeps_must_ask_questions(client):
    planned = await client.post(
        "/api/v1/planning/plan",
        json={
            **_plan_req("Backend Engineer"),
            "config": {"qa_questions": 2, "must_ask": ["Why us?"]},
        },
    )
    plan = InterviewPlan.model_validate(planned.json())

    resp = await client.post(
        "/api/v1/planning/refine",
        json={
            "message": "Add a system-design deep dive.",
            "plan": plan.model_dump(),
            **_plan_req("Backend Engineer"),
            "config": {"qa_questions": 2, "must_ask": ["Why us?"]},
        },
    )
    assert resp.status_code == 200, resp.text
    refined = InterviewPlan.model_validate(resp.json())

    texts = [q.text for p in refined.phases for q in p.questions]
    assert texts.count("Why us?") == 1
    # Not re-trimmed to 2: the refine message is newer HR intent.
    assert "HR refinement: Add a system-design deep dive." in texts
    assert refined.interview_brief.count("## HR checklist") == 1


async def test_mock_planning_refine_router_rejects_empty_message(client):
    plan = InterviewPlan.model_validate(
        mock_provider_module._load_fixture("plan_ai_engineer.json")
    )
    resp = await client.post(
        "/api/v1/planning/refine",
        json={
            "message": "",
            "plan": plan.model_dump(),
            "jd_text": "We are hiring.",
            "cv_markdown": "Python engineer.",
        },
    )
    assert resp.status_code == 422  # message: min_length=1


# ── assignment ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "overrides, expect_type, expect_mode, expect_title",
    [
        # explicit track wins
        ({"track": "nontech"}, "cognitive", None, None),
        # explicit coding_mode wins
        ({"coding_mode": "project"}, "coding", "project", None),
        # the plan's ASSIGNMENT DIRECTIVE first line decides
        (
            {
                "assignment_brief": (
                    "ASSIGNMENT DIRECTIVE → type: coding · mode: project · "
                    "ai_assistant: enabled · difficulty: medium\n\nBuild a thing."
                )
            },
            "coding",
            "project",
            None,
        ),
        (
            {
                "assignment_brief": (
                    "ASSIGNMENT DIRECTIVE → type: cognitive · mode: dsa · "
                    "ai_assistant: disabled · difficulty: easy\n\nAptitude screen."
                )
            },
            "cognitive",
            None,
            None,
        ),
        # no hints at all -> the dsa default
        ({}, "coding", "dsa", "Two Sum"),
    ],
)
async def test_mock_assignment_router_selects_variant(
    client, overrides, expect_type, expect_mode, expect_title
):
    payload = {
        "interview_id": "11111111-1111-1111-1111-111111111111",
        "position": "AI Engineer",
        "assignment_brief": (
            "ASSIGNMENT DIRECTIVE → type: coding · mode: dsa · "
            "ai_assistant: disabled · difficulty: medium\n\nLRU cache."
        ),
        **overrides,
    }
    resp = await client.post("/api/v1/assignment/generate", json=payload)
    assert resp.status_code == 200, resp.text
    assignment = Assignment.model_validate(resp.json())
    assert assignment.source == "mock"
    assert assignment.type == expect_type
    if expect_type == "cognitive":
        assert assignment.cognitive is not None
        assert len(assignment.cognitive.questions) == 10
    else:
        assert assignment.coding.mode == expect_mode
        if expect_title:
            assert assignment.coding.title == expect_title


async def test_mock_assignment_router_honors_real_fixture_directives(client):
    """Every mock plan's directive must parse in the real agent's format.

    The data-scientist cognitive directive once lacked ``mode:`` — the
    provider regex requires it, so the plan (quiz phases, no coding) was
    silently paired with the DSA coding assignment (P7 review)."""
    mock_dir = Path(__file__).resolve().parents[2] / "mock"
    for path in sorted(mock_dir.glob("plan_*.json")):
        payload = json.loads(path.read_text())
        directive = payload["assignment_brief"].split("\n", 1)[0]
        resp = await client.post(
            "/api/v1/assignment/generate",
            json={
                "interview_id": "44444444-4444-4444-4444-444444444444",
                "position": "Data Scientist",
                "assignment_brief": directive,
            },
        )
        assert resp.status_code == 200, resp.text
        assignment = Assignment.model_validate(resp.json())
        if "type: cognitive" in directive:
            assert assignment.type == "cognitive", path.stem
        else:
            assert assignment.type == "coding", path.stem


# ── inspector ───────────────────────────────────────────────────────────────


async def test_mock_inspector_router_tech_track(client):
    assignment = mock_provider_module._load_fixture("assignment_dsa.json")
    resp = await client.post(
        "/api/v1/inspector/evaluate",
        json={
            "interview_id": "22222222-2222-2222-2222-222222222222",
            "candidate_name": "Nguyen Minh Tuan",
            "position": "AI Engineer",
            "assignment": assignment,
            "proctor_events": [],
        },
    )
    assert resp.status_code == 200, resp.text
    out = EvaluationResponse.model_validate(resp.json())
    assert out.source == "mock"
    assert out.pdf_base64 == ""  # PDF-less read path is the backend's contract
    assert out.report_markdown == ""
    # the report dict = real-agent shape: ScoreCard fields + integrity + is_mock
    scorecard = {
        k: v for k, v in out.report.items() if k not in ("integrity", "is_mock")
    }
    sc = ScoreCard.model_validate(scorecard)
    assert sc.track == "tech"
    assert sc.candidate_name == "Nguyen Minh Tuan"  # stamped from the request
    assert sc.position == "AI Engineer"
    assert sc.coding_eval is not None
    integrity = out.report["integrity"]
    assert integrity["risk"] == "clean"
    assert integrity["total_violations"] == 0
    assert out.report["is_mock"] is True


async def test_mock_inspector_router_nontech_track_rolls_up_proctor_events(
    client,
):
    assignment = mock_provider_module._load_fixture("assignment_cognitive.json")
    resp = await client.post(
        "/api/v1/inspector/evaluate",
        json={
            "interview_id": "33333333-3333-3333-3333-333333333333",
            "candidate_name": "Le Thi Hong",
            "position": "Data Analyst",
            "assignment": assignment,
            "proctor_events": [
                {"kind": "tab_switch", "severity": "low"},
                {"kind": "tab_switch", "severity": "low"},
                {"kind": "look_away", "severity": "low"},
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    out = EvaluationResponse.model_validate(resp.json())
    assert out.source == "mock"
    sc = {
        k: v for k, v in out.report.items() if k not in ("integrity", "is_mock")
    }
    assert ScoreCard.model_validate(sc).track == "nontech"
    # integrity comes from the REAL deterministic rollup, not the fixture
    integrity = out.report["integrity"]
    assert integrity["total_violations"] == 3
    assert integrity["counts_by_kind"] == {
        "tab_switch": 2,
        "look_away": 1,
    }
    assert integrity["risk"] == "medium"  # 3 events, none high-severity
    assert out.report["is_mock"] is True


async def test_mock_inspector_router_with_phases_attaches_coverage(client):
    """P13: a request carrying plan.phases + tagged transcript gets the
    deterministic coverage summary in the report — the mock runner mirrors
    the real agent's report shape (same rollup code, lazy-imported)."""
    assignment = mock_provider_module._load_fixture("assignment_dsa.json")
    resp = await client.post(
        "/api/v1/inspector/evaluate",
        json={
            "interview_id": "44444444-4444-4444-4444-444444444444",
            "candidate_name": "Pham Van Test",
            "position": "AI Engineer",
            "assignment": assignment,
            "phases": [
                {"id": "phase-1", "kind": "qa", "title": "Q&A",
                 "questions": [
                     {"id": "qa-1", "text": "How do you find duplicates?"},
                     {"id": "qa-2", "text": "Explain CAP theorem."},
                     {"id": "qa-3", "text": "Design a rate limiter."},
                 ]},
            ],
            "transcript": [
                {"role": "agent", "content": "How do you find duplicates?",
                 "kind": "ask", "question_id": "qa-1"},
                {"role": "candidate", "content": "A hash map.",
                 "kind": "answer", "question_id": "qa-1"},
                {"role": "agent", "content": "Let's move on.",
                 "kind": "skip", "question_id": "qa-2", "by": "engine"},
                {"role": "agent", "content": "Per HR.",
                 "kind": "skip", "question_id": "qa-3", "by": "hr"},
            ],
            "proctor_events": [],
        },
    )
    assert resp.status_code == 200, resp.text
    out = EvaluationResponse.model_validate(resp.json())
    assert out.report["coverage"] == {
        "planned": 3,
        "asked": 1,
        "skipped_silence": 1,
        "skipped_hr": 1,
        "skipped_questions": [
            {"question_id": "qa-2", "text": "Explain CAP theorem.", "by": "engine"},
            {"question_id": "qa-3", "text": "Design a rate limiter.", "by": "hr"},
        ],
        "unaccounted": 0,  # union: every planned id is tagged ask-or-skip
    }


async def test_mock_inspector_router_without_phases_has_no_coverage(client):
    """The old payload shape (no phases — the two tests above) keeps the
    exact old report keys: no coverage anywhere."""
    assignment = mock_provider_module._load_fixture("assignment_cognitive.json")
    resp = await client.post(
        "/api/v1/inspector/evaluate",
        json={
            "interview_id": "55555555-5555-5555-5555-555555555555",
            "candidate_name": "Old Payload",
            "position": "Data Analyst",
            "assignment": assignment,
            "transcript": [{"role": "agent", "content": "Tell me about yourself."}],
            "proctor_events": [],
        },
    )
    assert resp.status_code == 200, resp.text
    out = EvaluationResponse.model_validate(resp.json())
    assert "coverage" not in out.report
