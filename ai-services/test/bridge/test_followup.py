"""Bridge follow-up: one answer in, one decision out, through interview_core with a scripted fake LLM."""

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.bridge.followup import FollowupDecision, decide_followup
from app.agents.interview_core.lines import ENCOURAGE_UNKNOWN
from app.agents.interview_core.scripted_llm import scripted_client, scripted_settings
from app.api import bridge_router
from app.config import settings

QUESTION = {"id": "q1", "text": "Bạn đã dùng Docker trong dự án nào chưa?", "expected": "image, container", "tag": "docker"}
RICH = ("mình dùng Docker để đóng gói dịch vụ backend và chạy cùng cơ sở dữ liệu trong môi trường phát triển "
        "của nhóm, có viết cả tệp compose")
DIG = "Khi một container bị dừng đột ngột thì bạn kiểm tra điều gì đầu tiên?"


def fake_llm(*turns):
    return scripted_client(scripted_settings(), list(turns), [])


class Exploding:
    """A client that must not be called."""

    def call_with_record(self, *a, **k):
        raise AssertionError("the LLM was called")

    call = call_with_record


def test_no_experience_moves_on():
    got = decide_followup(QUESTION, "Em chưa dùng ạ", "vi", client=Exploding())
    assert got == FollowupDecision(text=None, kind="none")


def test_unknown_gets_one_encouragement():
    got = decide_followup(QUESTION, "Dạ em không biết ạ", "vi", client=Exploding())
    assert got.kind == "encourage" and got.text in ENCOURAGE_UNKNOWN


def test_rich_answer_follow_up():
    got = decide_followup(QUESTION, RICH, "vi", client=fake_llm({"move": "dig", "question": DIG}))
    assert got.kind == "follow_up" and got.text == DIG and got.text.endswith("?")


def test_thin_answer_the_model_moves_on_is_reasked_as_a_follow_up():
    got = decide_followup(QUESTION, "dạ có dùng", "vi", client=fake_llm({"move": "next", "question": "Sang câu khác."}))
    assert got.kind == "follow_up" and QUESTION["text"] in got.text


def test_llm_failure_is_none():
    got = decide_followup(QUESTION, RICH, "vi", client=fake_llm(*[{"error": 500}] * 3))
    assert got == FollowupDecision(text=None, kind="none")


def test_llm_failure_on_a_thin_answer_is_none_not_a_reask():
    got = decide_followup(QUESTION, "dạ có dùng", "vi", client=fake_llm(*[{"error": 500}] * 3))
    assert got == FollowupDecision(text=None, kind="none")


@pytest.mark.parametrize("answer", ["  ", "", "\n"])
def test_empty_answer_is_none(answer):
    assert decide_followup(QUESTION, answer, "vi", client=Exploding()).kind == "none"


def test_english_session_is_none_and_never_calls_the_llm():
    # interview_core has no English path (Vietnamese prompts, lines, detectors): the backend falls back
    got = decide_followup(QUESTION, "I used Docker to ship a backend service to staging.", "en", client=Exploding())
    assert got == FollowupDecision(text=None, kind="none")
    assert decide_followup(QUESTION, "Em không biết ạ", "en", client=Exploding()).text is None


def test_never_returns_next_main():
    got = decide_followup(QUESTION, RICH, "vi", client=fake_llm({"move": "next", "question": "Sang câu khác nhé?"}))
    assert got == FollowupDecision(text=None, kind="none")


def test_question_without_text_is_none():
    assert decide_followup({"id": "q1", "text": " "}, RICH, "vi", client=Exploding()).kind == "none"


def test_missing_optional_question_keys_are_fine():
    got = decide_followup({"id": "q1", "text": QUESTION["text"]}, RICH, "vi",
                          client=fake_llm({"move": "dig", "question": DIG}))
    assert got.kind == "follow_up"


# --- route -----------------------------------------------------------------------------------------------

BODY = {"question": QUESTION, "answer": RICH, "lang": "vi"}


@pytest.fixture
def http(monkeypatch):
    app = FastAPI()
    app.include_router(bridge_router.router)
    return TestClient(app)


def test_route_key(http, monkeypatch):
    monkeypatch.setattr(bridge_router, "decide_followup",
                        lambda q, a, lang: FollowupDecision(text=DIG, kind="follow_up"))
    url = "/api/v1/bridge/followup"
    monkeypatch.setattr(settings, "ai_bridge_key", "")
    assert http.post(url, json=BODY, headers={"X-Service-Key": "k"}).status_code == 503
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    assert http.post(url, json=BODY).status_code == 401
    assert http.post(url, json=BODY, headers={"X-Service-Key": "wrong"}).status_code == 401
    ok = http.post(url, json=BODY, headers={"X-Service-Key": "k"})
    assert ok.status_code == 200 and ok.json() == {"text": DIG, "kind": "follow_up"}


def test_route_accepts_the_backend_question_keys_and_missing_optionals(http, monkeypatch):
    seen = {}

    def stub(q, a, lang):
        seen.update(q=q, a=a, lang=lang)
        return FollowupDecision(text=None, kind="none")

    monkeypatch.setattr(bridge_router, "decide_followup", stub)
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    body = {"question": {"id": "q2", "text": "Câu hỏi?", "est_minutes": 3, "followup": "on"}, "answer": "x", "lang": "vi"}
    res = http.post("/api/v1/bridge/followup", json=body, headers={"X-Service-Key": "k"})
    assert res.status_code == 200 and res.json() == {"text": None, "kind": "none"}
    assert seen["q"]["id"] == "q2" and seen["a"] == "x" and seen["lang"] == "vi"


def test_route_timeout_and_crash_are_none(http, monkeypatch):
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    monkeypatch.setattr(bridge_router, "FOLLOWUP_TIMEOUT_S", 0.05)
    monkeypatch.setattr(bridge_router, "decide_followup", lambda q, a, lang: time.sleep(0.4))
    h = {"X-Service-Key": "k"}
    assert http.post("/api/v1/bridge/followup", json=BODY, headers=h).json() == {"text": None, "kind": "none"}

    def boom(q, a, lang):
        raise RuntimeError("secret candidate words")

    monkeypatch.setattr(bridge_router, "decide_followup", boom)
    assert http.post("/api/v1/bridge/followup", json=BODY, headers=h).json() == {"text": None, "kind": "none"}


def test_route_is_mounted_on_the_app():
    from app.main import app

    assert "/api/v1/bridge/followup" in app.openapi()["paths"]


def test_route_logs_counts_not_words(http, monkeypatch, caplog):
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    monkeypatch.setattr(bridge_router, "decide_followup",
                        lambda q, a, lang: FollowupDecision(text=DIG, kind="follow_up"))
    with caplog.at_level("INFO"):
        http.post("/api/v1/bridge/followup", json=BODY, headers={"X-Service-Key": "k"})
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "q1" in text and "follow_up" in text
    assert RICH not in text and DIG not in text and QUESTION["text"] not in text
