"""Bridge suggest-questions route: key check, the stored question shape, 503 on any failure (fake LLM, no network)."""

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.bridge import suggest as bridge_suggest
from app.api import bridge_router
from app.config import settings
from test.planning.test_suggest_questions import _Fake

URL = "/api/v1/bridge/suggest-questions"
KEY = {"X-Service-Key": "k"}
BODY = {
    "session_id": "s-123", "position": "AI Engineer", "jd": "AI engineer: RAG, Python, Kubernetes",
    "cv": "Xây dựng pipeline RAG cho 2 triệu tài liệu.", "language": "vi", "level": "mid",
    "existing": ["Giới thiệu về bản thân?"], "candidate_name": "ignored extra key",
}
QUESTION_KEYS = {"text", "tag", "expected", "competency", "must_ask", "followup", "est_minutes"}


@pytest.fixture
def http(monkeypatch):
    app = FastAPI()
    app.include_router(bridge_router.router)
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    return TestClient(app, raise_server_exceptions=False)


def test_route_key(http, monkeypatch):
    monkeypatch.setattr(bridge_suggest, "_client", lambda: pytest.fail("the LLM client was built"))
    assert http.post(URL, json=BODY).status_code == 401
    assert http.post(URL, json=BODY, headers={"X-Service-Key": "wrong"}).status_code == 401
    monkeypatch.setattr(settings, "ai_bridge_key", "")
    assert http.post(URL, json=BODY, headers=KEY).status_code == 503


def test_good_key_returns_the_questions_in_the_stored_shape(http, monkeypatch):
    fake = _Fake()
    monkeypatch.setattr(bridge_suggest, "_client", lambda: fake)
    r = http.post(URL, json=BODY, headers=KEY)
    assert r.status_code == 200
    got = r.json()
    assert set(got) == {"questions"} and len(got["questions"]) == 5
    assert all(set(q) == QUESTION_KEYS for q in got["questions"])
    assert [q["tag"] for q in got["questions"]] == ["qa"] * 3 + ["behavioral"] * 2
    first = got["questions"][0]
    assert first["must_ask"] is False and first["followup"] == "auto" and first["est_minutes"] == 3
    assert first["competency"] == "technical_depth" and first["expected"] == "ý một; ý hai"
    assert all(c[2] == "suggest-s-123" for c in fake.calls)  # the call log is keyed by the session
    assert "- Giới thiệu về bản thân?" in fake.calls[-1][1][1]["content"]  # `existing` reached the prompt


def test_language_level_and_cv_are_optional(http, monkeypatch):
    monkeypatch.setattr(bridge_suggest, "_client", lambda: _Fake())
    body = {"session_id": "s", "position": "Dev", "jd": "Python"}
    assert http.post(URL, json=body, headers=KEY).status_code == 200


@pytest.mark.parametrize("missing", ["session_id", "position", "jd"])
def test_a_missing_required_field_is_422(http, missing):
    body = {k: v for k, v in BODY.items() if k != missing}
    assert http.post(URL, json=body, headers=KEY).status_code == 422


def test_model_failure_is_503_and_the_log_has_no_candidate_text(http, monkeypatch, caplog):
    monkeypatch.setattr(bridge_suggest, "_client", lambda: _Fake(suggest_error=RuntimeError("secret candidate words")))
    r = http.post(URL, json=BODY, headers=KEY)
    assert r.status_code == 503 and r.json() == {"detail": "suggest_unavailable"}
    assert "secret candidate words" not in caplog.text and BODY["cv"] not in caplog.text


def test_no_question_left_is_503(http, monkeypatch):
    monkeypatch.setattr(bridge_suggest, "_client", lambda: _Fake(questions=[]))
    assert http.post(URL, json=BODY, headers=KEY).status_code == 503


def test_client_that_cannot_be_built_is_503(http, monkeypatch):
    def boom():
        raise RuntimeError("no settings")

    monkeypatch.setattr(bridge_suggest, "_client", boom)
    assert http.post(URL, json=BODY, headers=KEY).status_code == 503


def test_route_timeout_is_503(http, monkeypatch):
    monkeypatch.setattr(bridge_router, "SUGGEST_TIMEOUT_S", 0.05)
    monkeypatch.setattr(bridge_router, "suggest_for_session", lambda sid, req: time.sleep(0.4))
    r = http.post(URL, json=BODY, headers=KEY)
    assert r.status_code == 503 and r.json() == {"detail": "suggest_unavailable"}


def test_suggest_runs_on_its_own_pool_not_the_default_one(http, monkeypatch):
    seen = []
    monkeypatch.setattr(bridge_router, "suggest_for_session",
                        lambda sid, req: seen.append(__import__("threading").current_thread().name))
    http.post(URL, json=BODY, headers=KEY)
    assert seen and seen[0].startswith("bridge-suggest")
