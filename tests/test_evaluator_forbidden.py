"""#19: the follow-up filter blocks personal topics as whole words only.

Plain pytest, no database and no network. Run from the repo root:
    python -m pytest -q tests/test_evaluator_forbidden.py
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import config, evaluator  # noqa: E402

ALLOWED = [
    "How do you manage database migrations?",
    "Which page of the app loads slowest, and why?",
    "What language would you pick for this service?",
    "How do you store images uploaded by users?",
    "How does your team handle message queues and storage?",
    "How do you design health checks for a service?",
    "Bạn đảm bảo chất lượng code bằng cách nào?",
]
BLOCKED = [
    "What is your age?",
    "How old are you?",
    "Are you married?",
    "Do you plan a family soon?",
    "How is your health these days?",
    "What salary do you expect?",
    "Are you pregnant?",
    "Bạn bao nhiêu tuổi?",
    "Mức lương mong muốn của bạn là bao nhiêu?",
    "Bạn theo tôn giáo nào?",
    "Gia đình bạn có mấy người?",
]


@pytest.mark.parametrize("text", ALLOWED)
def test_tech_follow_ups_pass(text):
    assert not evaluator.forbidden(text)


@pytest.mark.parametrize("text", BLOCKED)
def test_personal_topics_blocked(text):
    assert evaluator.forbidden(text)


def test_llm_follow_up_with_manage_reaches_the_candidate(monkeypatch):
    """The exact case of #19: the LLM's follow-up mentions "manage" and must not be dropped."""
    monkeypatch.setattr(config, "AI_SERVICES_URL", "")
    monkeypatch.setattr(evaluator, "llm", lambda *a, **k: "How do you manage database migrations?")
    q = {"id": "q1", "text": "Tell me about your last project.", "expected": "migrations"}
    assert evaluator.followup(q, "I built the API and the database layer for an internal tool.", "en") == \
        "How do you manage database migrations?"


def test_llm_follow_up_on_age_is_dropped(monkeypatch):
    monkeypatch.setattr(config, "AI_SERVICES_URL", "")
    monkeypatch.setattr(evaluator, "llm", lambda *a, **k: "What is your age?")
    q = {"id": "q1", "text": "Tell me about your last project.", "expected": ""}
    assert evaluator.followup(q, "I built the API and the database layer for an internal tool.", "en") is None
