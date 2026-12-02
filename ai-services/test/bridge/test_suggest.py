"""Bridge suggest-questions route: key check, the stored question shape, 503 on any failure (fake LLM, no network)."""

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.bridge import suggest as bridge_suggest
from app.api import bridge_router
from app.config import settings
from app.agents.planning import suggest as sg
from app.agents.planning.cv_analysis import CvGrounding
from app.agents.planning.suggest import SuggestRequest
from test.planning.test_suggest_questions import _Fake

URL = "/api/v1/bridge/suggest-questions"
KEY = {"X-Service-Key": "k"}
BODY = {
    "session_id": "s-123", "position": "AI Engineer", "jd": "AI engineer: RAG, Python, Kubernetes",
    "cv": "Xây dựng pipeline RAG cho 2 triệu tài liệu.", "language": "vi", "level": "mid",
    "existing": ["Giới thiệu về bản thân?"], "candidate_name": "ignored extra key",
}
QUESTION_KEYS = {"text", "tag", "expected", "competency", "must_ask", "followup", "est_minutes"}


@pytest.fixture(autouse=True)
def _real_path(monkeypatch):
    """A machine with LLM_PROVIDER=mock must not switch the suggestion to its mock path."""
    monkeypatch.setattr(bridge_suggest, "get_agent_runner", lambda agent: None)


@pytest.fixture
def http(monkeypatch):
    app = FastAPI()
    app.include_router(bridge_router.router)
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    return TestClient(app, raise_server_exceptions=False)


def test_route_key(http, monkeypatch):
    monkeypatch.setattr(bridge_suggest, "_client", lambda deadline: pytest.fail("the LLM client was built"))
    assert http.post(URL, json=BODY).status_code == 401
    assert http.post(URL, json=BODY, headers={"X-Service-Key": "wrong"}).status_code == 401
    monkeypatch.setattr(settings, "ai_bridge_key", "")
    assert http.post(URL, json=BODY, headers=KEY).status_code == 503


def test_good_key_returns_the_questions_in_the_stored_shape(http, monkeypatch):
    fake = _Fake()
    monkeypatch.setattr(bridge_suggest, "_client", lambda deadline: fake)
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
    monkeypatch.setattr(bridge_suggest, "_client", lambda deadline: _Fake())
    body = {"session_id": "s", "position": "Dev", "jd": "Python"}
    assert http.post(URL, json=body, headers=KEY).status_code == 200


@pytest.mark.parametrize("missing", ["session_id", "position", "jd"])
def test_a_missing_required_field_is_422(http, missing):
    body = {k: v for k, v in BODY.items() if k != missing}
    assert http.post(URL, json=body, headers=KEY).status_code == 422


@pytest.mark.parametrize("jd, cv", [("", ""), ("   ", "\n\t "), ("", "  ")], ids=["empty", "blank", "blank_cv"])
def test_no_jd_and_no_cv_is_422_without_any_model_call(http, monkeypatch, caplog, jd, cv):
    caplog.set_level("INFO")
    monkeypatch.setattr(bridge_suggest, "_client", lambda deadline: pytest.fail("the LLM client was built"))
    monkeypatch.setattr(bridge_router, "suggest_for_session", lambda *a: pytest.fail("the suggestion ran"))
    r = http.post(URL, json={**BODY, "jd": jd, "cv": cv}, headers=KEY)
    assert r.status_code == 422 and r.json() == {"detail": "need_jd_or_cv"}  # not the 503 of a failure
    assert "s-123" in caplog.text


@pytest.mark.parametrize("jd, cv", [("Python", ""), ("", "Xây dựng pipeline RAG"), ("  ", "x")])
def test_a_jd_or_a_cv_alone_is_enough(http, monkeypatch, jd, cv):
    fake = _Fake()
    monkeypatch.setattr(bridge_suggest, "_client", lambda deadline: fake)
    assert http.post(URL, json={**BODY, "jd": jd, "cv": cv}, headers=KEY).status_code == 200
    assert fake.calls


def test_model_failure_is_503_and_the_log_has_no_candidate_text(http, monkeypatch, caplog):
    monkeypatch.setattr(bridge_suggest, "_client", lambda deadline: _Fake(suggest_error=RuntimeError("secret candidate words")))
    r = http.post(URL, json=BODY, headers=KEY)
    assert r.status_code == 503 and r.json() == {"detail": "suggest_unavailable"}
    assert "secret candidate words" not in caplog.text and BODY["cv"] not in caplog.text


def test_no_question_left_is_503(http, monkeypatch):
    monkeypatch.setattr(bridge_suggest, "_client", lambda deadline: _Fake(questions=[]))
    assert http.post(URL, json=BODY, headers=KEY).status_code == 503


def test_client_that_cannot_be_built_is_503(http, monkeypatch):
    def boom(deadline):
        raise RuntimeError("no settings")

    monkeypatch.setattr(bridge_suggest, "_client", boom)
    assert http.post(URL, json=BODY, headers=KEY).status_code == 503


def test_route_timeout_is_503(http, monkeypatch):
    monkeypatch.setattr(bridge_router, "SUGGEST_TIMEOUT_S", 0.05)
    monkeypatch.setattr(bridge_router, "suggest_for_session", lambda sid, req, deadline: time.sleep(0.4))
    r = http.post(URL, json=BODY, headers=KEY)
    assert r.status_code == 503 and r.json() == {"detail": "suggest_unavailable"}


def test_suggest_runs_on_its_own_pool_not_the_default_one(http, monkeypatch):
    seen = []
    monkeypatch.setattr(bridge_router, "suggest_for_session",
                        lambda sid, req, deadline: seen.append(__import__("threading").current_thread().name))
    http.post(URL, json=BODY, headers=KEY)
    assert seen and seen[0].startswith("bridge-suggest")


# --- fix round 1: limits, deadline, queue -----------------------------------------------------------------------


@pytest.mark.parametrize("field, value", [
    ("existing", [f"q{i}?" for i in range(41)]),
    ("existing", ["x" * 1001]),
    ("jd", "j" * 100001),
    ("cv", "c" * 100001),
    ("position", "p" * 201),
    ("session_id", "s" * 101),
])
def test_absurd_sizes_are_422(http, field, value):
    assert http.post(URL, json={**BODY, field: value}, headers=KEY).status_code == 422


def test_the_limits_themselves_are_accepted(http, monkeypatch):
    monkeypatch.setattr(bridge_suggest, "_client", lambda deadline: _Fake())
    body = {**BODY, "existing": ["x" * 1000] * 40}
    assert http.post(URL, json=body, headers=KEY).status_code == 200


def test_suggest_pool_has_room_for_a_few_simultaneous_clicks():
    assert bridge_router._SUGGEST_POOL._max_workers >= 4


def test_the_deadline_counts_from_the_arrival_of_the_request(http, monkeypatch):
    """One worker, held by another job until 1 s after the request arrived: the request waits in the queue, and the
    deadline the worker then sees must already have that wait used (it fails if the deadline were set when the
    worker starts)."""
    from concurrent.futures import ThreadPoolExecutor
    import threading

    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bridge-suggest")
    monkeypatch.setattr(bridge_router, "_SUGGEST_POOL", pool)
    gate, held = threading.Event(), threading.Event()
    pool.submit(lambda: (held.set(), gate.wait(10)))
    assert held.wait(5)  # the worker is taken
    arrived = []
    seen = []

    def fake(sid, req, deadline):
        seen.append(deadline - time.monotonic())
        return None

    monkeypatch.setattr(bridge_router, "suggest_for_session", fake)
    original = pool.submit

    def submit_then_release(*args, **kwargs):  # the route has queued the request: let the worker go after 1 s
        arrived.append(time.monotonic())
        threading.Timer(1.0, gate.set).start()
        return original(*args, **kwargs)

    monkeypatch.setattr(pool, "submit", submit_then_release)
    try:
        http.post(URL, json=BODY, headers=KEY)
    finally:
        gate.set()
        pool.shutdown(wait=True)
    assert arrived and 0 < seen[0] <= bridge_router.SUGGEST_DEADLINE_S - 0.9  # the 1 s queue time is already spent
    assert bridge_router.SUGGEST_DEADLINE_S < bridge_router.SUGGEST_TIMEOUT_S  # the route cap sits above the deadline


def test_mock_provider_makes_no_call_and_the_route_answers_503(http, monkeypatch):
    monkeypatch.setattr(bridge_suggest, "get_agent_runner", lambda agent: object())  # LLM_PROVIDER=mock
    monkeypatch.setattr(bridge_suggest, "_client", lambda deadline: pytest.fail("the LLM client was built"))
    assert bridge_suggest.suggest_for_session("s", SuggestRequest(position="P", jd="j"), time.monotonic() + 30) is None
    r = http.post(URL, json=BODY, headers=KEY)
    assert r.status_code == 503 and r.json() == {"detail": "suggest_unavailable"}


def test_a_request_whose_deadline_passed_in_the_queue_makes_no_call(monkeypatch):
    def no_client(deadline):
        pytest.fail("the LLM client was used after the deadline")

    monkeypatch.setattr(bridge_suggest, "_client", no_client)
    got = bridge_suggest.suggest_for_session("s", SuggestRequest(position="P", jd="j", cv="c"), time.monotonic() - 1)
    assert got is None


class _Clock:
    def __init__(self, now=0.0):
        self.now = now

    def __call__(self):
        return self.now


class _SeenSettings:
    """Stands in for LlmClient: remembers the settings it was built with and answers a prepared result."""

    built = []

    def __init__(self, settings, budget, logger):
        self.settings = settings
        _SeenSettings.built.append(settings)

    def call(self, agent, messages, result_type, *, interview_id=None):
        return _Fake().call(agent, messages, result_type, interview_id=interview_id)


def _deadline_client(clock, deadline):
    from app.llm.budget import Budget
    from app.llm.settings import load_settings

    _SeenSettings.built = []
    s = load_settings()
    return bridge_suggest.DeadlineClient(s, Budget(1.0), None, deadline, clock=clock, make_client=_SeenSettings)


def test_each_call_gets_the_time_left_as_its_timeout_with_a_first_token_guard():
    clock = _Clock(0.0)
    client = _deadline_client(clock, deadline=30.0)
    client.call("cv_analysis", [], CvGrounding)
    cv = _SeenSettings.built[-1].for_agent("cv_analysis")
    assert cv.timeout_s == 12 and cv.first_token_timeout_s == pytest.approx(9.0)  # its own 12 s, first token 75 %
    clock.now = 14.0  # 16 s left: the question call gets min(20, 16)
    client.call("suggest_questions", [], sg._Batch)
    q = _SeenSettings.built[-1].for_agent("suggest_questions")
    assert q.timeout_s == pytest.approx(16.0) and q.first_token_timeout_s == pytest.approx(10.0)  # the configured 10 s is tighter than 75 % of 16


def test_cv_analysis_is_skipped_when_it_would_eat_the_question_call():
    from app.llm.errors import LlmTimeout

    clock = _Clock(25.0)  # 5 s left: not enough for both
    client = _deadline_client(clock, deadline=30.0)
    with pytest.raises(LlmTimeout):
        client.call("cv_analysis", [], CvGrounding)
    assert _SeenSettings.built == []  # no model call was made
    client.call("suggest_questions", [], sg._Batch)  # the question call still runs with what is left
    assert _SeenSettings.built[-1].for_agent("suggest_questions").timeout_s == pytest.approx(5.0)


def test_no_call_when_the_deadline_is_nearly_gone():
    from app.llm.errors import LlmTimeout

    client = _deadline_client(_Clock(28.0), deadline=30.0)
    with pytest.raises(LlmTimeout):
        client.call("suggest_questions", [], sg._Batch)
    assert _SeenSettings.built == []


def test_a_slow_cv_analysis_falls_back_to_the_jd_and_the_route_answers_in_time():
    """End to end with the real wrapper: step 1 is skipped for lack of time, step 2 sees the JD-only prompt."""
    clock = _Clock(24.0)
    client = _deadline_client(clock, deadline=30.0)
    got = sg.suggest_questions(SuggestRequest(position="P", jd="JDTEXT", cv="some cv"), client, interview_id="x")
    assert got is not None and len(got) == 5
    assert [s.for_agent("suggest_questions").timeout_s for s in _SeenSettings.built] == [pytest.approx(6.0)]


def test_a_first_answer_that_eats_the_time_leaves_no_retry_and_no_third_call(caplog):
    """Seam: DeadlineClient + the retry. The 1st question call returns an unusable shape and the clock is then at
    28 s of 30: the retry is refused without a request, the result is None and the log says no_questions."""
    import logging

    clock = _Clock(10.0)
    calls = []

    class _Slow:
        def __init__(self, settings, budget, logger):
            pass

        def call(self, agent, messages, result_type, *, interview_id=None):
            calls.append(agent)
            if agent == "cv_analysis":
                return _Fake().call(agent, messages, result_type, interview_id=interview_id)
            clock.now = 28.0
            return result_type.model_validate({"questions": [{"junk": "x"}] * 5})

    from app.llm.budget import Budget
    from app.llm.settings import load_settings

    client = bridge_suggest.DeadlineClient(load_settings(), Budget(1.0), None, 30.0, clock=clock, make_client=_Slow)
    with caplog.at_level(logging.INFO):
        got = sg.suggest_questions(SuggestRequest(position="P", jd="JD", cv=""), client, interview_id="x")
    assert got is None
    assert calls == ["suggest_questions"]  # one model call, no retry request
    assert "outcome=no_questions" in caplog.text and "failed:" not in caplog.text
