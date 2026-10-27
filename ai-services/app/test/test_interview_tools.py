"""Tests for the interview MCP tools.

We mock the HTTP layer (``_post`` / ``_get``) so these run without a live
backend, and assert each tool reads the agreed backend paths and derives its
payload from the live interview data.
"""

import pytest

from app.mcp import interview_tools


@pytest.fixture
def captured_post(monkeypatch):
    """Replace interview_tools._post with a capturing async stub."""
    calls: list[tuple[str, dict]] = []

    async def fake_post(path: str, body: dict) -> dict:
        calls.append((path, body))
        return {"ok": True}

    monkeypatch.setattr(interview_tools, "_post", fake_post)
    return calls


def _detail_payload() -> dict:
    """A GET /interviews/{id} payload in the current plan/assignment shapes."""
    return {
        "candidate_name": "Test Candidate",
        "position": "AI Engineer",
        "status": "in_progress",
        "current_code": "print('hi')",
        "plan": {
            "interview_brief": "# Interview Brief — AI Engineer",
            "evaluation_brief": "# Evaluation Brief",
            "assignment_brief": "ASSIGNMENT DIRECTIVE → coding screen.",
            "duration_minutes": 15,
            "source": "planning-agent",
            # Legacy pre-migration key still carried by old DB rows — every
            # tool must ignore it (the plan.coding_assignment fallbacks were
            # removed; the no-coding test below pins that).
            "coding_assignment": {
                "title": "LEGACY: two-sum",
                "statement": "LEGACY: return indices of the two numbers.",
            },
        },
        "assignment": {
            "type": "coding",
            "summary": "LRU cache",
            "coding": {
                "mode": "dsa",
                "title": "LRU Cache",
                "difficulty": "medium",
                "statement": "Implement get/put in O(1).",
                "function_name": "lru",
                "starter_code": "def lru(): pass",
            },
            "cognitive": None,
            "source": "assignment-agent",
        },
    }


def _stub_get(monkeypatch, detail: dict) -> list[str]:
    """Replace interview_tools._get with a stub serving detail + transcript.

    Returns the requested paths so each test can pin the exact backend
    endpoint its tool must call — a wrong path must fail the test, not
    silently serve the stub payload.
    """
    requested: list[str] = []

    async def fake_get(path: str) -> dict:
        requested.append(path)
        if path.endswith("/transcript"):
            return {"conversation_history": []}
        return detail

    monkeypatch.setattr(interview_tools, "_get", fake_get)
    return requested


async def test_append_transcript_turn_posts_to_backend(captured_post):
    result = await interview_tools.append_transcript_turn(
        "iv-1", "candidate", "My answer", ts=12.5
    )

    assert result == {"ok": True}
    assert captured_post == [
        ("iv-1/transcript/append", {"role": "candidate", "content": "My answer", "ts": 12.5})
    ]


async def test_append_transcript_turn_omits_ts_when_absent(captured_post):
    await interview_tools.append_transcript_turn("iv-1", "agent", "Welcome")

    path, body = captured_post[0]
    assert path == "iv-1/transcript/append"
    assert body == {"role": "agent", "content": "Welcome"}


async def test_append_transcript_turn_rejects_unknown_role(captured_post):
    with pytest.raises(ValueError):
        await interview_tools.append_transcript_turn("iv-1", "system", "nope")

    assert captured_post == []


async def test_get_live_snapshot_summary_derives_from_assignment(monkeypatch):
    requested = _stub_get(monkeypatch, _detail_payload())

    snapshot = await interview_tools.get_live_snapshot("iv-1")

    assert requested == ["iv-1", "iv-1/transcript"]
    summary = snapshot["plan_summary"]
    assert summary["assignment_brief"] == "ASSIGNMENT DIRECTIVE → coding screen."
    assert summary["assignment_type"] == "coding"
    assert summary["assignment_summary"] == "LRU cache"
    assert summary["coding_title"] == "LRU Cache"
    assert summary["coding_mode"] == "dsa"
    assert summary["difficulty"] == "medium"
    assert summary["cognitive_topic"] is None
    # The removed plan fields (interview_topics / coding_assignment) never
    # leak into the summary.
    assert "topics" not in summary
    assert "coding_assignment" not in summary
    assert snapshot["conversation_history"] == []


async def test_get_live_snapshot_truncates_long_brief(monkeypatch):
    detail = _detail_payload()
    detail["plan"]["assignment_brief"] = "x" * 2000
    requested = _stub_get(monkeypatch, detail)

    snapshot = await interview_tools.get_live_snapshot("iv-1")

    assert requested == ["iv-1", "iv-1/transcript"]
    assert len(snapshot["plan_summary"]["assignment_brief"]) == 800


async def test_get_problem_statement_reads_assignment_coding(monkeypatch):
    requested = _stub_get(monkeypatch, _detail_payload())

    result = await interview_tools.get_problem_statement("iv-1")

    assert requested == ["iv-1"]
    assert result["title"] == "LRU Cache"
    assert result["difficulty"] == "medium"
    assert result["mode"] == "dsa"
    assert result["statement"] == "Implement get/put in O(1)."
    assert result["function_name"] == "lru"
    assert result["starter_code"] == "def lru(): pass"


async def test_get_problem_statement_without_coding_returns_empty_fields(monkeypatch):
    detail = _detail_payload()
    detail["assignment"]["coding"] = None
    requested = _stub_get(monkeypatch, detail)

    result = await interview_tools.get_problem_statement("iv-1")

    assert requested == ["iv-1"]
    # The payload's plan still carries the legacy coding_assignment key (old
    # DB rows do too) — it must NOT come back as a fallback: with coding
    # absent every field stays empty, pinning the fallback's removal.
    assert result["title"] == ""
    assert result["statement"] == ""
    assert result["mode"] == "dsa"


async def test_get_candidate_code_reads_assignment_coding(monkeypatch):
    requested = _stub_get(monkeypatch, _detail_payload())

    result = await interview_tools.get_candidate_code("iv-1")

    assert requested == ["iv-1"]
    assert result["current_code"] == "print('hi')"
    assert result["coding_problem"]["title"] == "LRU Cache"
    assert result["coding_problem"]["statement"] == "Implement get/put in O(1)."
