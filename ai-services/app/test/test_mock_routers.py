"""The mock provider through the inspector runner (P4).

Every test runs with the ACTIVE provider forced to
mock and network egress blocked at the socket layer — proving the canned
runners answer from fixtures alone: no LLM endpoint is reachable, and a
fall-through to a real agent would fail (the mock spec builds no clients).

The same fixtures back scripts/seed_db.py (single source of demo data), so
these tests also pin the fixture contract the seed depends on.
"""

import socket

import pytest

from app.config import Settings
from app.infra.llm import chat as llm_chat
from app.infra.llm import get_agent_runner
from app.infra.llm.providers import mock as mock_provider_module
from app.schemas.evaluation import EvaluationRequest, EvaluationResponse, ScoreCard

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


# ── inspector ───────────────────────────────────────────────────────────────


async def _inspect(body: dict) -> EvaluationResponse:
    """The ACTIVE (mock) provider's inspector runner, as /bridge/evaluate reaches it."""
    runner = get_agent_runner("inspector")
    assert runner is not None, "mock provider must serve a canned inspector runner"
    return await runner(EvaluationRequest.model_validate(body))


async def test_mock_inspector_runner_tech_track(mock_provider):
    assignment = mock_provider_module._load_fixture("assignment_dsa.json")
    out = await _inspect({
        "interview_id": "22222222-2222-2222-2222-222222222222",
        "candidate_name": "Nguyen Minh Tuan",
        "position": "AI Engineer",
        "assignment": assignment,
        "proctor_events": [],
    })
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


async def test_mock_inspector_runner_nontech_track_rolls_up_proctor_events(mock_provider):
    assignment = mock_provider_module._load_fixture("assignment_cognitive.json")
    out = await _inspect({
        "interview_id": "33333333-3333-3333-3333-333333333333",
        "candidate_name": "Le Thi Hong",
        "position": "Data Analyst",
        "assignment": assignment,
        "proctor_events": [
            {"kind": "tab_switch", "severity": "low"},
            {"kind": "tab_switch", "severity": "low"},
            {"kind": "look_away", "severity": "low"},
        ],
    })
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


async def test_mock_inspector_runner_with_phases_attaches_coverage(mock_provider):
    """P13: a request carrying plan.phases + tagged transcript gets the
    deterministic coverage summary in the report — the mock runner mirrors
    the real agent's report shape (same rollup code, lazy-imported)."""
    assignment = mock_provider_module._load_fixture("assignment_dsa.json")
    out = await _inspect({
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
    })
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


async def test_mock_inspector_runner_without_phases_has_no_coverage(mock_provider):
    """The old payload shape (no phases — the two tests above) keeps the
    exact old report keys: no coverage anywhere."""
    assignment = mock_provider_module._load_fixture("assignment_cognitive.json")
    out = await _inspect({
        "interview_id": "55555555-5555-5555-5555-555555555555",
        "candidate_name": "Old Payload",
        "position": "Data Analyst",
        "assignment": assignment,
        "transcript": [{"role": "agent", "content": "Tell me about yourself."}],
        "proctor_events": [],
    })
    assert "coverage" not in out.report
