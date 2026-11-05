"""Assignment Agent client: request payload, timeout, Vietnamese fallback bank.

No network: the request builder and the mock bank are pure, and the HTTP call
is replaced by a fake httpx client (issues #1, #5, #11).
"""

from uuid import uuid4

import pytest

from app.config import settings
from app.models.interview import Interview
from app.services import assignment_agent


def _interview(**overrides) -> Interview:
    base = dict(
        id=uuid4(),
        position="Backend Engineer",
        jd_text="Python, FastAPI",
        cv_text="CV",
        language="en",
    )
    base.update(overrides)
    return Interview(**base)


# ── _build_request (B1 / B9 / F7) ───────────────────────────────────────────


def test_build_request_sends_the_session_language():
    """Issue #1 acceptance: a vi session sends language='vi'."""
    payload = assignment_agent._build_request(
        _interview(language="vi"), track=None, coding_mode=None, level=None
    )
    assert payload["language"] == "vi"


def test_build_request_defaults_language_to_en_when_unset():
    # A transient carrier built without language must not send None.
    payload = assignment_agent._build_request(
        _interview(language=None), track=None, coding_mode=None, level=None
    )
    assert payload["language"] == "en"


def test_build_request_uses_the_stored_level_and_coding_mode():
    payload = assignment_agent._build_request(
        _interview(level="junior", coding_mode="project"),
        track=None,
        coding_mode=None,
        level=None,
    )
    assert payload["level"] == "junior"
    assert payload["coding_mode"] == "project"


def test_build_request_explicit_overrides_win():
    """The regenerate endpoint's overrides beat what HR stored at creation."""
    payload = assignment_agent._build_request(
        _interview(level="junior", coding_mode="dsa"),
        track="tech",
        coding_mode="project",
        level="senior",
    )
    assert payload["level"] == "senior"
    assert payload["coding_mode"] == "project"
    assert payload["track"] == "tech"


def test_build_request_without_level_sends_none():
    # Pre-B1 rows: no level → the agent infers (one problem, legacy shape).
    payload = assignment_agent._build_request(
        _interview(), track=None, coding_mode=None, level=None
    )
    assert payload["level"] is None
    assert payload["coding_mode"] is None


# ── /generate timeout (issue #5) ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_generate_uses_the_assignment_timeout(monkeypatch):
    seen = {}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "type": "coding",
                "summary": "s",
                "coding": None,
                "cognitive": None,
                "source": "assignment-agent",
            }

    class _Client:
        def __init__(self, *, timeout):
            seen["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json):
            seen["payload"] = json
            return _Resp()

    monkeypatch.setattr(assignment_agent.httpx, "AsyncClient", _Client)
    await assignment_agent.generate_assignment(_interview(language="vi", level="junior"))

    assert seen["timeout"] == settings.assignment_request_timeout
    assert settings.assignment_request_timeout >= 122  # D3: ≥ 2× the measured 60.6 s
    assert seen["payload"]["language"] == "vi"
    assert seen["payload"]["level"] == "junior"


# ── Vietnamese fallback bank (issue #11) ────────────────────────────────────


def test_vi_bank_translates_only_the_prose():
    en = assignment_agent._coding_bank("en")
    vi = assignment_agent._coding_bank("vi")
    assert len(vi) == len(en)
    for e, v in zip(en, vi):
        assert v.title != e.title
        assert v.statement != e.statement
        # Code, identifiers, starter code and tests stay verbatim.
        assert v.function_name == e.function_name
        assert v.starter_code == e.starter_code
        assert v.test_cases == e.test_cases
        assert v.mode == e.mode
        assert v.ai_assistant_enabled == e.ai_assistant_enabled


def test_bank_language_prefix_and_default():
    assert assignment_agent._coding_bank("vi-VN")[0].title == "Tổng hai số"
    assert assignment_agent._coding_bank()[0].title == "Two Sum"
    assert assignment_agent._coding_bank(None)[0].title == "Two Sum"


def test_mock_assignment_for_a_vi_session_is_vietnamese():
    """Issue #11 acceptance: a vi session that falls back to the mock still
    gets a Vietnamese statement."""
    a = assignment_agent._mock_assignment(_interview(language="vi"), track=None)
    assert a.source == "mock"
    vi_titles = {t for t, _ in assignment_agent._VI_TEXT.values()}
    assert a.coding.title in vi_titles
    assert "Bài code dự phòng" in a.summary


def test_mock_assignment_for_an_en_session_is_unchanged():
    a = assignment_agent._mock_assignment(_interview(language="en"), track=None)
    assert a.coding.title in {"Two Sum", "Valid Parentheses", "Most Frequent Word"}
    assert a.summary.startswith("Fallback coding challenge")
