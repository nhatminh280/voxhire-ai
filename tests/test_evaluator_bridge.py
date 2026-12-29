"""The backend evaluator calls the AI bridge for follow-ups and screening grades, and falls back to its own code.

Plain pytest, no database and no network: httpx.post is replaced, config is monkeypatched. Run from the repo root:
    python -m pytest -q tests/test_evaluator_bridge.py        (needs backend/requirements.txt + pytest)
"""
import copy
import json
import logging
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import config, evaluator  # noqa: E402

SECRET_WORDS = "mật khẩu bí mật của ứng viên Lan"
URL = "http://ai-services:8001"
QUESTION = {"id": "q1", "text": "Bạn dùng Redis để làm gì?", "expected": "cache; hàng đợi", "tag": "qa", "est_minutes": 3}
SHORT = "Mình dùng nó để làm cache cho API"


class Reply:
    def __init__(self, status=200, body=None, bad_json=False):
        self.status_code = status
        self._body = body
        self._bad = bad_json
        self.content = b"" if status == 204 else b"x"

    def json(self):
        if self._bad:
            raise json.JSONDecodeError(f"Expecting value: {SECRET_WORDS}", "doc", 0)
        return self._body


class Bridge:
    """Stands in for httpx.post: records every call, answers with `reply` (or raises it when it is an exception)."""

    def __init__(self):
        self.calls = []
        self.reply = Reply(200, {})

    def __call__(self, url, **kw):
        self.calls.append({"url": url, **kw})
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def bridge(monkeypatch):
    b = Bridge()
    monkeypatch.setattr(config, "AI_SERVICES_URL", URL)
    monkeypatch.setattr(config, "AI_BRIDGE_KEY", "k-test")
    monkeypatch.setattr(evaluator.httpx, "post", b)
    return b


@pytest.fixture
def llm_calls(monkeypatch):
    """The old code's LLM; counts calls. Returns a fixed follow-up so the old path is recognisable."""
    class Calls(list):
        timeouts: list = []

    calls = Calls()
    timeouts = calls.timeouts = []  # the timeout each LLM call was given

    def fake(messages, max_tokens=300, timeout=20):
        calls.append(messages)
        timeouts.append(timeout)
        return "Bạn đã xử lý mất cache như thế nào?"

    monkeypatch.setattr(evaluator, "llm", fake)
    return calls


def decided(kind, text):
    return Reply(200, {"text": text, "kind": kind, "reason": "decided"})


# ---------- config ----------

def test_config_has_bridge_settings():
    assert config.AI_SERVICES_URL == "" and config.AI_BRIDGE_KEY == ""  # defaults: bridge off


# ---------- bridge off ----------

@pytest.mark.parametrize("url,key", [("", ""), (URL, ""), ("", "k")])
def test_off_is_unchanged(monkeypatch, url, key):
    """Bridge off (either value empty): no call, and the outputs are the ones the code gave before the bridge existed
    (pinned as literals taken from the code at d9078fa, not compared with the new code itself)."""
    monkeypatch.setattr(config, "AI_SERVICES_URL", url)
    monkeypatch.setattr(config, "AI_BRIDGE_KEY", key)

    def boom(*a, **k):
        raise AssertionError("the bridge must not be called when it is off")

    monkeypatch.setattr(evaluator.httpx, "post", boom)
    assert config.LLM_BASE_URL == ""  # no LLM configured: the old code's non-LLM paths
    assert evaluator.followup(QUESTION, SHORT, "vi") == "Bạn có thể kể một ví dụ cụ thể hơn từ trải nghiệm đó không?"
    assert evaluator.followup(QUESTION, SHORT, "en") == "Could you give a concrete example from that experience?"
    assert evaluator.followup(QUESTION, "   ", "vi") is None
    long_covering = ("Mình dùng Redis làm cache cho API và cũng làm hàng đợi công việc nền, " * 4).strip()
    assert evaluator.followup(QUESTION, long_covering, "vi") is None
    rep = _stable(evaluator.evaluate(_screening_ctx()))
    assert rep == {
        "version": 2, "session_type": "screening", "mode": "ai_led", "max_score": 100, "source": "mock",
        "items": [{"label": QUESTION["text"], "score": 1, "asked": True, "tag": "qa", "comment": "8 words",
                   "evidence": [{"text": SECRET_WORDS, "t": 10.0}], "expected_covered": [],
                   "expected_missed": ["cache", "hàng đợi"], "followups": []}],
        "strengths": [], "concerns": ["Thin answer: Bạn dùng Redis để làm gì?"],
        "competencies": {"communication": 1, "technical_depth": 1, "behavioural": None},
        "summary": "1 questions answered, average 1/10.", "score": 10, "overall_score": 10, "verdict_hint": "fail",
        "integrity": None, "integrity_note": "Not proctored."}


def _fixed_followup():
    return "Bạn có thể kể một ví dụ cụ thể hơn từ trải nghiệm đó không?"


def _stable(rep):
    rep = copy.deepcopy(rep)
    rep.pop("generated_at", None)
    return rep


# ---------- follow-up ----------

def test_followup_uses_bridge_text(bridge, llm_calls):
    bridge.reply = decided("follow_up", "Vì sao bạn chọn Redis?")
    assert evaluator.followup(QUESTION, SHORT, "vi", position="Backend Engineer") == "Vì sao bạn chọn Redis?"
    bridge.reply = decided("encourage", "Bạn nói thêm một chút được không?")
    assert evaluator.followup(QUESTION, SHORT, "vi") == "Bạn nói thêm một chút được không?"
    assert llm_calls == []


def test_followup_bridge_none_is_a_decision_not_a_fallback(bridge, llm_calls):
    bridge.reply = decided("none", None)
    assert evaluator.followup(QUESTION, SHORT, "vi") is None
    assert llm_calls == []  # no old LLM call, no fixed line


def test_followup_request_shape(bridge):
    bridge.reply = decided("follow_up", "Vì sao?")
    evaluator.followup(QUESTION, SHORT, "vi", position="Backend Engineer")
    (call,) = bridge.calls
    assert call["url"] == f"{URL}/api/v1/bridge/followup"
    assert call["headers"] == {"X-Service-Key": "k-test"}
    assert call["timeout"] == 6
    assert call["json"] == {"question": {"id": "q1", "text": QUESTION["text"], "expected": "cache; hàng đợi", "tag": "qa"},
                            "answer": SHORT, "lang": "vi", "position": "Backend Engineer"}


def test_followup_trailing_slash_in_url(bridge, monkeypatch):
    monkeypatch.setattr(config, "AI_SERVICES_URL", URL + "/")
    bridge.reply = decided("none", None)
    evaluator.followup(QUESTION, SHORT, "vi")
    assert bridge.calls[0]["url"] == f"{URL}/api/v1/bridge/followup"


def test_followup_empty_answer_never_calls_bridge(bridge):
    assert evaluator.followup(QUESTION, "  ", "vi") is None
    assert bridge.calls == []


@pytest.mark.parametrize("reply", [
    Reply(200, {"text": None, "kind": "none", "reason": "unavailable"}),
    Reply(200, {"text": None, "kind": "none", "reason": "unsupported_lang"}),
    Reply(500, {}),
    Reply(401, {}),
    Reply(503, {}),
    Reply(200, bad_json=True),
    Reply(200, ["not", "a", "dict"]),
    Reply(200, {"text": "", "kind": "follow_up", "reason": "decided"}),  # a question kind with no text is malformed
    Reply(200, {"text": "x", "kind": "weird", "reason": "decided"}),
    Reply(200, {"text": "x", "kind": "follow_up"}),  # no reason: not a decision
    Reply(204),
])
def test_followup_unusable_reply_runs_the_old_code(bridge, llm_calls, reply):
    bridge.reply = reply
    assert evaluator.followup(QUESTION, SHORT, "vi") == "Bạn đã xử lý mất cache như thế nào?"
    assert len(llm_calls) == 1


@pytest.mark.parametrize("err", [httpx.ReadTimeout("slow"), httpx.ConnectTimeout("slow"), httpx.WriteTimeout("slow"),
                                 httpx.PoolTimeout("slow")])
def test_followup_timeout_skips_the_second_llm_call(bridge, llm_calls, err):
    bridge.reply = err
    assert evaluator.followup(QUESTION, SHORT, "vi") == _fixed_followup()
    assert evaluator.followup(QUESTION, SHORT, "en") == "Could you give a concrete example from that experience?"
    assert llm_calls == []  # the candidate's wait stays about 6 s


@pytest.mark.parametrize("err", [httpx.ConnectError("refused"), httpx.UnsupportedProtocol("no scheme"),
                                 httpx.ReadError("reset"), httpx.RemoteProtocolError("bad")])
def test_followup_fast_failure_runs_the_old_code_with_its_llm(bridge, llm_calls, err):
    bridge.reply = err
    assert evaluator.followup(QUESTION, SHORT, "vi") == "Bạn đã xử lý mất cache như thế nào?"
    assert len(llm_calls) == 1


def test_followup_timeout_still_uses_the_coverage_check(bridge, llm_calls):
    bridge.reply = httpx.ReadTimeout("slow")
    long_covering = ("Mình dùng Redis làm cache cho API và cũng làm hàng đợi công việc nền, " * 4).strip()
    assert len(long_covering.split()) >= 40
    assert evaluator.followup(QUESTION, long_covering, "vi") is None
    assert llm_calls == []


class Clock:
    """A fake time.monotonic: the bridge call advances it by `bridge_secs`."""

    def __init__(self, monkeypatch, bridge, bridge_secs):
        self.now = 1000.0
        real_bridge = bridge.__call__
        monkeypatch.setattr(evaluator, "time", type("T", (), {"monotonic": lambda _s=None: self.now})())

        def slow_post(url, **kw):
            self.now += bridge_secs
            return real_bridge(url, **kw)

        monkeypatch.setattr(evaluator.httpx, "post", slow_post)


def test_followup_slow_unavailable_reply_skips_the_llm(bridge, llm_calls, monkeypatch):
    """ai-services cuts at ~4.5 s and answers 200 unavailable: no second wait, the fixed line."""
    bridge.reply = Reply(200, {"text": None, "kind": "none", "reason": "unavailable"})
    Clock(monkeypatch, bridge, 4.5)
    assert evaluator.followup(QUESTION, SHORT, "vi") == _fixed_followup()
    assert llm_calls == []


def test_followup_slow_5xx_skips_the_llm_but_keeps_the_coverage_check(bridge, llm_calls, monkeypatch):
    bridge.reply = Reply(503, {})
    Clock(monkeypatch, bridge, 3.0)
    long_covering = ("Mình dùng Redis làm cache cho API và cũng làm hàng đợi công việc nền, " * 4).strip()
    assert evaluator.followup(QUESTION, long_covering, "vi") is None
    assert llm_calls == []


@pytest.mark.parametrize("secs, expected", [(0.2, 5.8), (1.0, 5.0), (1.5, 4.5)])
def test_followup_fast_unavailable_runs_the_llm_with_the_rest_of_6s(bridge, llm_calls, monkeypatch, secs, expected):
    bridge.reply = Reply(200, {"text": None, "kind": "none", "reason": "unavailable"})
    Clock(monkeypatch, bridge, secs)
    assert evaluator.followup(QUESTION, SHORT, "vi") == "Bạn đã xử lý mất cache như thế nào?"
    assert len(llm_calls) == 1
    assert llm_calls.timeouts == [pytest.approx(expected)]


def test_followup_llm_timeout_never_drops_below_half_a_second(monkeypatch):
    seen = []
    monkeypatch.setattr(evaluator, "llm", lambda m, max_tokens=300, timeout=20: seen.append(timeout))
    monkeypatch.setattr(evaluator, "_bridge", lambda *a, **k: (None, False))
    monkeypatch.setattr(evaluator, "FOLLOWUP_SLOW_AFTER", 10)  # force the LLM path at a late 5.9 s
    ticks = iter([0.0, 5.9])
    monkeypatch.setattr(evaluator, "time", type("T", (), {"monotonic": lambda _s=None: next(ticks)})())
    evaluator.followup(QUESTION, SHORT, "vi")
    assert seen == [0.5]


def test_followup_decided_reply_is_unchanged_even_when_slow(bridge, llm_calls, monkeypatch):
    bridge.reply = decided("follow_up", "Vì sao bạn chọn Redis?")
    Clock(monkeypatch, bridge, 4.0)
    assert evaluator.followup(QUESTION, SHORT, "vi") == "Vì sao bạn chọn Redis?"
    assert llm_calls == []


def test_followup_other_errors_run_the_old_code(bridge, llm_calls):
    bridge.reply = RuntimeError("boom")  # not a transport error: the old code, including its own LLM call
    assert evaluator.followup(QUESTION, SHORT, "vi") == "Bạn đã xử lý mất cache như thế nào?"
    assert len(llm_calls) == 1


# ---------- evaluate ----------

def _screening_ctx(mode="ai_led"):
    return {"type": "screening", "mode": mode, "language": "vi", "position": "Backend Engineer",
            "events": [{"kind": "tab_switch", "counted": True, "review_status": "unreviewed", "details": {}}],
            "transcript": [],
            "questions": [QUESTION],
            "answers": [{"question_id": "q1", "question_text": QUESTION["text"], "text": SECRET_WORDS, "t": 10.0}],
            "asked": {}}


def _bridge_report(score=82):
    return {"version": 2, "session_type": "screening", "mode": "ai_led", "source": "inspector", "max_score": 100,
            "items": [{"label": "Q", "score": 8, "asked": True, "evidence": []}], "strengths": [], "concerns": [],
            "competencies": {"communication": 8}, "summary": "ok", "generated_at": "2026-11-26T00:00:00+00:00",
            "score": score, "overall_score": score}


@pytest.mark.parametrize("score,verdict", [(82, "pass"), (70, "pass"), (60, "borderline"), (49, "fail")])
def test_evaluate_uses_bridge_keeps_integrity(bridge, score, verdict):
    bridge.reply = Reply(200, _bridge_report(score))
    rep = evaluator.evaluate(_screening_ctx())
    assert rep["source"] == "inspector" and rep["score"] == score and rep["overall_score"] == score
    assert rep["verdict_hint"] == verdict == evaluator._verdict(score)
    assert rep["integrity"] is None and rep["integrity_note"] == "Not proctored."


def test_evaluate_request_shape(bridge):
    bridge.reply = Reply(200, _bridge_report())
    ctx = _screening_ctx()
    ctx["session_id"] = "sess-1"
    ctx["jd_text"] = "We need a backend engineer"
    evaluator.evaluate(ctx)
    (call,) = bridge.calls
    assert call["url"] == f"{URL}/api/v1/bridge/evaluate"
    assert call["headers"] == {"X-Service-Key": "k-test"}
    assert call["timeout"] == 180
    sent = call["json"]
    assert sent["session_id"] == "sess-1" and sent["jd_text"] == "We need a backend engineer"
    assert sent["questions"] == ctx["questions"] and sent["answers"] == ctx["answers"]
    assert "events" not in sent  # integrity marks never leave the backend (rule #12)


def test_evaluate_sends_no_server_check_state(bridge):
    # m3: the server video check's state is integrity data too: it never reaches the screening grader
    bridge.reply = Reply(200, _bridge_report())
    ctx = {**_screening_ctx(), "server_checking": True, "server_not_checked": ["server_video"]}
    evaluator.evaluate(ctx)
    (call,) = bridge.calls
    sent = call["json"]
    assert "server_checking" not in sent and "server_not_checked" not in sent and "events" not in sent
    assert ctx["server_checking"] is True and ctx["server_not_checked"] == ["server_video"]  # ctx is not changed


@pytest.mark.parametrize("reply", [Reply(204), Reply(500, {}), Reply(503, {}), Reply(200, bad_json=True),
                                   Reply(200, {"no": "report"}), Reply(200, {**_bridge_report(), "score": None}),
                                   Reply(200, [1]), httpx.ReadTimeout("slow"), httpx.ConnectError("refused"),
                                   RuntimeError("boom")])
def test_evaluate_204_or_error_falls_back(bridge, monkeypatch, reply):
    monkeypatch.setattr(evaluator, "llm", lambda *a, **k: None)  # no LLM: the old report is the mock one
    bridge.reply = reply
    rep = evaluator.evaluate(_screening_ctx())
    assert rep["source"] == "mock"
    assert rep["integrity"] is None and rep["integrity_note"] == "Not proctored."
    assert len(bridge.calls) == 1


def test_evaluate_fallback_equals_bridge_off(bridge, monkeypatch):
    monkeypatch.setattr(evaluator, "llm", lambda *a, **k: None)
    bridge.reply = Reply(500, {})
    with_bridge = _stable(evaluator.evaluate(_screening_ctx()))
    monkeypatch.setattr(config, "AI_BRIDGE_KEY", "")
    assert _stable(evaluator.evaluate(_screening_ctx())) == with_bridge


@pytest.mark.parametrize("t", ["oa", "interview"])
def test_evaluate_only_screening_goes_to_the_bridge(bridge, t):
    ctx = {"type": t, "mode": "ai_led", "language": "en", "position": "Dev", "events": [], "transcript": [],
           "oa": {"score": 70, "quiz": [], "coding": []}, "segments": [], "scorecards": [], "notes": []}
    evaluator.evaluate(ctx)
    assert bridge.calls == []


def test_evaluate_does_not_mutate_the_ctx(bridge):
    bridge.reply = Reply(200, _bridge_report())
    ctx = _screening_ctx()
    before = copy.deepcopy(ctx)
    evaluator.evaluate(ctx)
    assert ctx == before


def test_evaluate_sends_no_candidate_name(bridge):
    """Decision 1A: a room transcript names the candidate as `speaker`; it must not be anywhere in the sent JSON."""
    bridge.reply = Reply(200, _bridge_report())
    ctx = _screening_ctx("human_led")
    ctx["transcript"] = [{"speaker": "Nguyễn Văn Lan", "role": "candidate", "text": "Mình dùng Redis", "t": 5.0},
                         {"speaker": "Trần HR", "role": "interviewer", "text": "Vì sao?", "t": 9.0}]
    before = copy.deepcopy(ctx)
    evaluator.evaluate(ctx)
    sent = bridge.calls[0]["json"]
    assert "Nguyễn Văn Lan" not in json.dumps(sent, ensure_ascii=False)
    assert sent["transcript"][0] == {"speaker": None, "role": "candidate", "text": "Mình dùng Redis", "t": 5.0}
    assert sent["transcript"][1]["speaker"] == "Trần HR"  # only the candidate is anonymised
    assert ctx == before  # a copy: the caller's ctx keeps the name


# ---------- the two call sites ----------

def test_candidate_route_passes_the_case_position(monkeypatch):
    """routes/candidate.py screening_answer hands s.case.position to evaluator.followup."""
    from types import SimpleNamespace as NS

    from backend.app.entities import now
    from backend.app.routes import candidate

    seen = {}

    def fake_followup(q, text, lang, position=None):
        seen.update(q=q, text=text, lang=lang, position=position)
        return "Vì sao?"

    class FakeDb:
        def scalars(self, *_):
            return NS(first=lambda: None)

        def add(self, _):
            pass

        def commit(self):
            pass

    s = NS(status="in_progress", mode="ai_led", started_at=now(), duration_min=60, live={},
           structure={"screening": {"questions": [{"id": "q1", "text": "T", "est_minutes": 3}], "followups_max": 3}},
           case=NS(language="vi", position="Backend Engineer"))
    monkeypatch.setattr(candidate, "candidate_session", lambda sid, a, db: s)
    monkeypatch.setattr(candidate.sv, "lock_session", lambda db, sid, case=True: s)  # no row locks on the fake db
    monkeypatch.setattr(candidate.evaluator, "followup", fake_followup)
    out = candidate.screening_answer("sid", candidate.ScreeningAnswerIn(question_id="q1", text="câu trả lời"), None, FakeDb())
    assert out == {"followup": "Vì sao?", "reason": None}
    assert seen["position"] == "Backend Engineer" and seen["lang"] == "vi" and seen["text"] == "câu trả lời"


def test_post_session_passes_session_id_and_jd_text(monkeypatch):
    """services.run_post_session hands the ctx plus session_id and the case's jd_text to evaluator.evaluate."""
    from contextlib import contextmanager
    from types import SimpleNamespace as NS

    from backend.app import services

    got = {}
    case = NS(jd_text="We need a backend engineer")
    s = NS(id="sess-9", type="screening", mode="ai_led", status="evaluating", case=case, case_id="c1", report=None,
           structure={}, live={}, consent_at=None)

    @contextmanager
    def fake_db_session():
        yield NS(get=lambda model, sid: s, commit=lambda: None)

    def fake_evaluate(ctx):
        got.update(ctx)
        return {"score": 50}

    monkeypatch.setattr(services, "db_session", fake_db_session)
    monkeypatch.setattr(services, "lock_session", lambda db, sid, case=True: s)  # no row locks on the fake db
    monkeypatch.setattr(services, "evidence_ctx", lambda db, sess: {"type": "screening", "events": []})
    monkeypatch.setattr(services, "ai_assist", lambda sess: True)
    monkeypatch.setattr(services, "touch", lambda c: None)
    monkeypatch.setattr(services, "schedule_rollup", lambda cid: None)
    monkeypatch.setattr(services.events, "publish", lambda *a, **k: None)
    monkeypatch.setattr(services.evaluator, "evaluate", fake_evaluate)
    services.run_post_session("sess-9")
    assert got["session_id"] == "sess-9" and got["jd_text"] == "We need a backend engineer" and got["type"] == "screening"
    assert s.report == {"score": 50}


# ---------- logs ----------

def test_no_candidate_text_in_logs(bridge, caplog, llm_calls):
    caplog.set_level(logging.DEBUG)
    for reply in (RuntimeError(f"boom {SECRET_WORDS}"), httpx.ReadTimeout(f"slow {SECRET_WORDS}"),
                  Reply(500, {"detail": SECRET_WORDS}), Reply(200, bad_json=True)):
        bridge.reply = reply
        evaluator.followup(QUESTION, SECRET_WORDS, "vi")
        evaluator.evaluate(_screening_ctx())
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert caplog.records, "a failing bridge should leave a log line"
    assert "bí mật" not in text and "Lan" not in text and "Redis" not in text
    assert "/followup" in text and "/evaluate" in text  # the route is logged
