"""Bridge follow-up: one answer in, one decision out, through interview_core with a scripted fake LLM."""

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.bridge.followup import FollowupDecision, decide_followup
from app.agents.interview_core.lines import ENCOURAGE_UNKNOWN
from app.agents.interview_core.lines_en import ENCOURAGE_UNKNOWN as ENCOURAGE_UNKNOWN_EN
from app.agents.interview_core.scripted_llm import scripted_client, scripted_settings
from app.api import bridge_router
from app.config import settings
from app.text_vi import has_vietnamese_marks

QUESTION = {"id": "q1", "text": "Bạn đã dùng Docker trong dự án nào chưa?", "expected": "image, container", "tag": "docker"}
RICH = ("mình dùng Docker để đóng gói dịch vụ backend và chạy cùng cơ sở dữ liệu trong môi trường phát triển "
        "của nhóm, có viết cả tệp compose")
DIG = "Khi một container bị dừng đột ngột thì bạn kiểm tra điều gì đầu tiên?"


def fake_llm(*turns):
    return scripted_client(scripted_settings(), list(turns), [])


class Recording:
    """Records every call, then fails it (so the decision is unavailable)."""

    def __init__(self):
        self.calls = []

    def call_with_record(self, agent, messages, result_type, *, interview_id=None, **kw):
        self.calls.append((agent, messages, interview_id))
        raise RuntimeError("stop")

    call = call_with_record


class Exploding:
    """A client that must not be called."""

    def call_with_record(self, *a, **k):
        raise AssertionError("the LLM was called")

    call = call_with_record


def test_no_experience_moves_on():
    got = decide_followup(QUESTION, "Em chưa dùng ạ", "vi", client=Exploding())
    assert got == FollowupDecision(text=None, kind="none", reason="decided")


def test_unknown_gets_one_encouragement():
    got = decide_followup(QUESTION, "Dạ em không biết ạ", "vi", client=Exploding())
    assert got.kind == "encourage" and got.text in ENCOURAGE_UNKNOWN and got.reason == "decided"


def test_rich_answer_follow_up():
    got = decide_followup(QUESTION, RICH, "vi", client=fake_llm({"move": "dig", "question": DIG}))
    assert got.kind == "follow_up" and got.text == DIG and got.text.endswith("?") and got.reason == "decided"


def test_thin_answer_the_model_moves_on_is_reasked_as_a_follow_up():
    got = decide_followup(QUESTION, "dạ có dùng", "vi", client=fake_llm({"move": "next", "question": "Sang câu khác."}))
    assert got.kind == "follow_up" and QUESTION["text"] in got.text


def test_llm_failure_is_none_and_unavailable():
    got = decide_followup(QUESTION, RICH, "vi", client=fake_llm(*[{"error": 500}] * 3))
    assert got == FollowupDecision(text=None, kind="none", reason="unavailable")


def test_llm_failure_on_a_thin_answer_is_none_not_a_reask():
    got = decide_followup(QUESTION, "dạ có dùng", "vi", client=fake_llm(*[{"error": 500}] * 3))
    assert got == FollowupDecision(text=None, kind="none", reason="unavailable")


def test_guard_blocking_both_drafts_is_decided_none():
    # unsafe drafts: the safe choice is no follow-up, and the backend's unguarded LLM must not ask instead
    bad = {"move": "dig", "question": "Bạn hãy nói rõ hơn về cách kiểm tra được không?"}  # imperative: hard rule
    got = decide_followup(QUESTION, RICH, "vi", client=fake_llm(bad, bad, bad))
    assert got == FollowupDecision(text=None, kind="none", reason="decided")
    thin = decide_followup(QUESTION, "dạ có dùng", "vi", client=fake_llm(bad, bad, bad))
    assert thin == FollowupDecision(text=None, kind="none", reason="decided")


def test_any_exception_is_unavailable():
    assert decide_followup(QUESTION, RICH, "vi", client=Recording()).reason == "unavailable"


@pytest.mark.parametrize("answer", ["  ", "", "\n"])
def test_empty_answer_is_none(answer):
    got = decide_followup(QUESTION, answer, "vi", client=Exploding())
    assert got == FollowupDecision(text=None, kind="none", reason="decided")


QUESTION_EN = {"id": "q1", "text": "Have you used Docker in a project?", "expected": "image, container", "tag": "docker"}
RICH_EN = ("I used Docker to package our backend services and run them with the database in the team's "
           "development environment, and I wrote the compose file too")
DIG_EN = "When a container stops unexpectedly, what do you check first?"


def test_followup_accepts_english():
    # R2: interview_core has an English path, so an English answer is decided (English prompt, lines, detectors)
    got = decide_followup(QUESTION_EN, RICH_EN, "en", client=fake_llm({"move": "dig", "question": DIG_EN}))
    assert got == FollowupDecision(text=DIG_EN, kind="follow_up", reason="decided")
    got = decide_followup(QUESTION_EN, "I don't know.", "en", client=Exploding())
    assert got.kind == "encourage" and got.text in ENCOURAGE_UNKNOWN_EN and got.reason == "decided"


def test_followup_english_prompt_is_english():
    llm = Recording()
    assert decide_followup(QUESTION_EN, RICH_EN, "en", client=llm).reason == "unavailable"
    text = " ".join(str(m.get("content", "")) for m in llm.calls[0][1])
    assert QUESTION_EN["text"] in text and RICH_EN in text
    assert "the open position" in text and not has_vietnamese_marks(text)  # English prompt, English default position


@pytest.mark.parametrize("lang", ["fr", "ja", "", "english"])
def test_other_languages_stay_unsupported_and_never_call_the_llm(lang):
    got = decide_followup(QUESTION, "I used Docker to ship a backend service to staging.", lang, client=Exploding())
    assert got == FollowupDecision(text=None, kind="none", reason="unsupported_lang")


def test_never_returns_next_main():
    got = decide_followup(QUESTION, RICH, "vi", client=fake_llm({"move": "next", "question": "Sang câu khác nhé?"}))
    assert got == FollowupDecision(text=None, kind="none", reason="decided")


def test_question_without_text_is_none_and_unavailable():
    got = decide_followup({"id": "q1", "text": " "}, RICH, "vi", client=Exploding())
    assert got == FollowupDecision(text=None, kind="none", reason="unavailable")


def test_call_log_id_carries_the_question_id():
    rec = Recording()
    decide_followup(QUESTION, RICH, "vi", client=rec)
    assert rec.calls and {c[2] for c in rec.calls} == {"bridge-followup:q1"}


def test_position_reaches_the_model_context_else_a_placeholder():
    rec = Recording()
    decide_followup(QUESTION, RICH, "vi", position="Backend Engineer", client=rec)
    assert "Backend Engineer" in rec.calls[0][1][1]["content"]
    other = Recording()
    decide_followup(QUESTION, RICH, "vi", client=other)
    assert "vị trí ứng tuyển" in other.calls[0][1][1]["content"]
    blank = Recording()
    decide_followup(QUESTION, RICH, "vi", position="  ", client=blank)
    assert "vị trí ứng tuyển" in blank.calls[0][1][1]["content"]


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
                        lambda q, a, lang, position=None: FollowupDecision(text=DIG, kind="follow_up"))
    url = "/api/v1/bridge/followup"
    monkeypatch.setattr(settings, "ai_bridge_key", "")
    assert http.post(url, json=BODY, headers={"X-Service-Key": "k"}).status_code == 503
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    assert http.post(url, json=BODY).status_code == 401
    assert http.post(url, json=BODY, headers={"X-Service-Key": "wrong"}).status_code == 401
    ok = http.post(url, json=BODY, headers={"X-Service-Key": "k"})
    assert ok.status_code == 200 and ok.json() == {"text": DIG, "kind": "follow_up", "reason": "decided"}


def test_route_accepts_the_backend_question_keys_and_missing_optionals(http, monkeypatch):
    seen = {}

    def stub(q, a, lang, position=None):
        seen.update(q=q, a=a, lang=lang, position=position)
        return FollowupDecision(text=None, kind="none")

    monkeypatch.setattr(bridge_router, "decide_followup", stub)
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    body = {"question": {"id": "q2", "text": "Câu hỏi?", "est_minutes": 3, "followup": "on"}, "answer": "x", "lang": "vi"}
    res = http.post("/api/v1/bridge/followup", json=body, headers={"X-Service-Key": "k"})
    assert res.status_code == 200 and res.json() == {"text": None, "kind": "none", "reason": "decided"}
    assert seen["q"]["id"] == "q2" and seen["a"] == "x" and seen["lang"] == "vi" and seen["position"] is None
    http.post("/api/v1/bridge/followup", json={**body, "position": "Data Analyst"}, headers={"X-Service-Key": "k"})
    assert seen["position"] == "Data Analyst"


def test_route_lang_is_required(http, monkeypatch):
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    body = {"question": QUESTION, "answer": RICH}
    assert http.post("/api/v1/bridge/followup", json=body, headers={"X-Service-Key": "k"}).status_code == 422


def test_route_timeout_and_crash_are_none(http, monkeypatch):
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    monkeypatch.setattr(bridge_router, "FOLLOWUP_TIMEOUT_S", 0.05)
    monkeypatch.setattr(bridge_router, "decide_followup", lambda q, a, lang, position=None: time.sleep(0.4))
    h = {"X-Service-Key": "k"}
    gone = {"text": None, "kind": "none", "reason": "unavailable"}
    assert http.post("/api/v1/bridge/followup", json=BODY, headers=h).json() == gone

    def boom(q, a, lang, position=None):
        raise RuntimeError("secret candidate words")

    monkeypatch.setattr(bridge_router, "decide_followup", boom)
    assert http.post("/api/v1/bridge/followup", json=BODY, headers=h).json() == gone


def test_route_is_mounted_on_the_app():
    from app.main import app

    assert "/api/v1/bridge/followup" in app.openapi()["paths"]


def test_route_logs_counts_not_words(http, monkeypatch, caplog):
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    monkeypatch.setattr(bridge_router, "decide_followup",
                        lambda q, a, lang, position=None: FollowupDecision(text=DIG, kind="follow_up"))
    with caplog.at_level("INFO"):
        http.post("/api/v1/bridge/followup", json=BODY, headers={"X-Service-Key": "k"})
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "q1" in text and "follow_up" in text
    assert RICH not in text and DIG not in text and QUESTION["text"] not in text
