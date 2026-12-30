"""HTTP server v2: contract header, service keys per caller, error codes, no input echoed (spec 2, 2.1, 4)."""

import asyncio
import logging
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.orchestrator.api import serve_v2
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.api.auth import ServiceKeys
from app.orchestrator.config import TimingRules
from app.orchestrator.store.graph import Session
from app.orchestrator.serve import FAILED_AFTER_APPLY, _contract_config, _cv_analyzer_for, _webhook_config, build_app
from app.orchestrator.store.sessions import SessionStore
from app.orchestrator.background.webhook_sender import DeliveryResult, WebhookConfig
from test.orchestrator.factories import V2_T0, FakeClock, make_spec

KEYS = ServiceKeys(backend="be-secret", worker="wk-secret")
HB = {"X-Contract-Version": "2.0", "X-Service-Key": "be-secret"}
HW = {"X-Contract-Version": "2.0", "X-Service-Key": "wk-secret"}
SPEC = make_spec()  # screening / ai
SID = SPEC.session_id
BODY = SPEC.model_dump(mode="json")
HR = {"kind": "hr", "id": "u1", "name": "Lan"}
CANCEL = {"type": "hr_decision", "event_id": "e-cancel", "choice": "cancel", "actor": HR}
EVENTS = f"/sessions/{SID}/events"
ENV_V2 = {"ORCHESTRATOR_CONTRACT": "v2", "ORCH_KEY_BACKEND": "be-secret", "ORCH_KEY_WORKER": "wk-secret"}


def make_store() -> SessionStore:
    return SessionStore(mock_ports, MemorySaver(), FakeClock(V2_T0), rules=TimingRules())


@pytest.fixture
def client(tmp_path):
    with TestClient(build_app(make_store(), keys=KEYS)) as c:
        yield c


@pytest.fixture
def client_asr():
    with TestClient(build_app(make_store(), keys=KEYS, asr_log_route=True)) as c:
        yield c


def _create(c):
    r = c.post("/sessions", json=BODY, headers=HB)
    assert r.status_code == 200, r.text
    return r.json()


def test_missing_or_wrong_contract_header_400(client_asr):
    client = client_asr
    _create(client)
    for headers in ({"X-Service-Key": "be-secret"}, {**HB, "X-Contract-Version": "1.0"},
                    {**HB, "X-Contract-Version": ""}):
        assert client.post("/sessions", json=BODY, headers=headers).status_code == 400
        assert client.post(EVENTS, json={"type": "tick"}, headers=headers).status_code == 400
        assert client.get(f"/sessions/{SID}", headers=headers).status_code == 400
        assert client.get(f"/sessions/{SID}/vocabulary", headers=headers).status_code == 400
        assert client.get(f"/sessions/{SID}/asr-log", headers=headers).status_code == 400
    health = client.get("/health")  # no header, no key
    assert health.status_code == 200 and health.json() == {"status": "ok", "service": "orchestrator"}


def test_missing_or_wrong_key_401(client_asr):
    client = client_asr
    _create(client)
    only_header = {"X-Contract-Version": "2.0"}
    for headers in (only_header, {**only_header, "X-Service-Key": "nope"}, {**only_header, "X-Service-Key": ""},
                    {**only_header, "X-Service-Key": "be-secret "}):
        for r in (client.post("/sessions", json=BODY, headers=headers),
                  client.post(EVENTS, json={"type": "tick"}, headers=headers),
                  client.get(f"/sessions/{SID}", headers=headers),
                  client.get(f"/sessions/{SID}/vocabulary", headers=headers),
                  client.get(f"/sessions/{SID}/asr-log", headers=headers)):
            assert r.status_code == 401
            assert "be-secret" not in r.text and "wk-secret" not in r.text  # nothing about the keys


def test_threshold_out_of_range_is_422(client):
    for bad in (-1, 5.5):
        assert client.post("/sessions", json={**BODY, "pass_threshold": bad}, headers=HB).status_code == 422
    assert client.get(f"/sessions/{SID}", headers=HB).status_code == 404  # nothing was created
    assert client.post("/sessions", json={**BODY, "pass_threshold": 4.0}, headers=HB).status_code == 200


def test_authentication_comes_before_the_body(client):
    r = client.post("/sessions", content=b"{not json", headers={"X-Contract-Version": "2.0",
                                                                "Content-Type": "application/json"})
    assert r.status_code == 401  # no key: the body rules are not revealed
    assert client.post("/sessions", content=b"{not json", headers={**HB, "Content-Type": "application/json"}
                       ).status_code == 422


def test_worker_key_cannot_create_403(client):
    r = client.post("/sessions", json=BODY, headers=HW)
    assert r.status_code == 403
    assert client.get(f"/sessions/{SID}", headers=HB).status_code == 404  # nothing was created


def test_event_type_permissions(client):
    _create(client)
    assert client.post(EVENTS, json={"type": "tick"}, headers=HB).status_code == 403  # worker event
    assert client.post(EVENTS, json={**CANCEL}, headers=HW).status_code == 403  # backend event
    for internal in ("evaluation_done", "code_snapshot", "no_such_event"):
        for headers in (HB, HW):
            r = client.post(EVENTS, json={"type": internal, "event_id": "e1"}, headers=headers)
            assert r.status_code == 422, (internal, r.text)
    for odd in ([], {"a": 1}, None, 5):  # a type that is not a string (or not hashable) is a 422, never a 500
        r = client.post(EVENTS, json={"type": odd, "event_id": "e1"}, headers=HW)
        assert r.status_code == 422 and r.json()["detail"] == [{"loc": ["type"], "type": "string_type"}]
    assert client.post(EVENTS, json={"event_id": "e1"}, headers=HW).status_code == 422  # no type at all
    assert client.post(EVENTS, json=[1, 2], headers=HW).json()["detail"] == [{"loc": ["body"], "type": "dict_type"}]
    assert client.get(f"/sessions/{SID}", headers=HB).json()["state"] == "scheduled"  # none was applied


def test_event_id_required_except_tick(client):
    _create(client)
    for headers, event in ((HW, {"type": "candidate_joined"}), (HB, {"type": "precheck_result", "passed": True,
                                                                      "consent": True}),
                           (HW, {"type": "candidate_joined", "event_id": None})):
        r = client.post(EVENTS, json=event, headers=headers)
        assert r.status_code == 422
        assert r.json()["detail"] == [{"loc": ["event_id"], "type": "missing"}]
    assert client.get(f"/sessions/{SID}", headers=HB).json()["state"] == "scheduled"
    assert client.post(EVENTS, json={"type": "tick"}, headers=HW).status_code == 200  # tick needs none
    joined = client.post(EVENTS, json={"type": "candidate_joined", "event_id": "e-join"}, headers=HW)
    assert joined.status_code == 200 and joined.json()["state"] == "precheck"
    again = client.post(EVENTS, json={"type": "candidate_joined", "event_id": "e-join"}, headers=HW).json()
    assert again["duplicate"] is True and again["state"] == "precheck" and again["actions"] == joined.json()["actions"]


def test_actor_rules_over_http(client):
    _create(client)
    no_actor = {k: v for k, v in CANCEL.items() if k != "actor"}
    r = client.post(EVENTS, json=no_actor, headers=HB)
    assert r.status_code == 422 and r.json()["detail"] == [{"loc": ["actor"], "type": "dict_type"}]
    odd_kind = {**CANCEL, "actor": {**HR, "kind": "root"}}
    r = client.post(EVENTS, json=odd_kind, headers=HB)
    assert r.status_code == 422 and r.json()["detail"] == [{"loc": ["actor", "kind"], "type": "enum"}]
    interviewer = {**CANCEL, "actor": {**HR, "kind": "interviewer"}}
    assert client.post(EVENTS, json=interviewer, headers=HB).status_code == 403
    assert client.get(f"/sessions/{SID}", headers=HB).json()["state"] == "scheduled"  # none was applied
    r = client.post(EVENTS, json=CANCEL, headers=HB)
    assert r.status_code == 200 and r.json()["state"] == "canceled"


def test_event_route_calls_the_checks_once_in_order(client, monkeypatch):
    _create(client)
    calls: list[str] = []
    real_type, real_actor, real_send = serve_v2.check_event_type, serve_v2.check_actor, client.app.state.store.send

    def spy_type(caller, event_type):
        calls.append(f"type:{caller}:{event_type}")
        return real_type(caller, event_type)

    def spy_actor(event):
        calls.append("actor")
        return real_actor(event)

    async def spy_send(session_id, event, **kw):
        calls.append(f"send:{kw.get('caller')}:{event.get('actor')}")
        return await real_send(session_id, event, **kw)

    monkeypatch.setattr(serve_v2, "check_event_type", spy_type)
    monkeypatch.setattr(serve_v2, "check_actor", spy_actor)
    monkeypatch.setattr(client.app.state.store, "send", spy_send)
    assert client.post(EVENTS, json=CANCEL, headers=HB).status_code == 200
    # check_actor ran once: ``send`` gets the rewritten actor ("kind:id"), never the dict, never rewritten twice
    assert calls == ["type:backend:hr_decision", "actor", "send:backend:hr:u1"]


def test_create_then_same_body_then_conflict(client):
    first = client.post("/sessions", json=BODY, headers=HB).json()
    assert (first["state"], first["created"], first["session_id"]) == ("scheduled", True, SID)
    assert client.post("/sessions", json=BODY, headers=HB).json()["created"] is False
    r = client.post("/sessions", json={**BODY, "hr_notes": "khác"}, headers=HB)
    assert r.status_code == 409 and "khác" not in r.text


def test_view_has_session_id_not_interview_id(client):
    created = _create(client)
    sent = client.post(EVENTS, json={"type": "candidate_joined", "event_id": "e1"}, headers=HW).json()
    got = client.get(f"/sessions/{SID}", headers=HW).json()
    for view in (created, sent, got):
        assert view["session_id"] == SID and "interview_id" not in view
        assert {"session_type", "mode", "duplicate", "last_seq", "hr_decision", "state", "actions", "rejected",
                "queued", "retracted", "progress", "hr_questions", "created"} <= set(view)
    assert (created["session_type"], created["mode"]) == ("screening", "ai")


def test_unknown_session_404(client):
    assert client.get("/sessions/nope", headers=HB).status_code == 404
    assert client.get("/sessions/nope/vocabulary", headers=HW).status_code == 404
    assert client.post("/sessions/nope/events", json={"type": "tick"}, headers=HW).status_code == 404


def test_unsafe_session_id_is_422(client):
    assert client.post("/sessions", json={**BODY, "session_id": "../x"}, headers=HB).status_code == 422
    assert client.get("/sessions/a%20b", headers=HB).status_code == 422


def test_unsafe_session_id_422_is_loc_and_type_without_the_id(client):
    _create(client)
    for r in (client.get("/sessions/a%20b", headers=HB),
              client.get("/sessions/a%20b/vocabulary", headers=HW),
              client.post("/sessions/a%20b/events", json={"type": "tick"}, headers=HW)):
        assert r.status_code == 422
        assert r.json()["detail"] == [{"loc": ["path", "session_id"], "type": "string_pattern_mismatch"}]
        assert "a b" not in r.text and "a%20b" not in r.text


def test_422_never_echoes_input(client):
    r = client.post("/sessions", json={**BODY, "candidate": {"name": "", "cv_text": "CV-BÍ-MẬT"}}, headers=HB)
    assert r.status_code == 422 and "CV-BÍ-MẬT" not in r.text and all(set(e) == {"loc", "type"} for e in r.json()["detail"])
    # the same for a body FastAPI itself would have rejected, and for a malformed event
    r = client.post("/sessions", content='{"cv_text": "CV-BÍ-MẬT"'.encode(), headers={**HB, "Content-Type": "application/json"})
    assert r.status_code == 422 and "CV-BÍ-MẬT" not in r.text
    _create(client)
    r = client.post(EVENTS, json={"type": "precheck_result", "event_id": "e1", "passed": "CV-BÍ-MẬT",
                                  "consent": True}, headers=HB)
    assert r.status_code == 422 and "CV-BÍ-MẬT" not in r.text
    assert r.json()["detail"] and all(set(e) == {"loc", "type"} for e in r.json()["detail"])


def test_evidence_events_over_http_and_a_bad_recording_url_is_not_echoed(client):
    _create(client)
    mark = {"checkpoint_id": f"{SID}:gaze_away:1.000", "session_id": SID, "kind": "gaze_away", "start_ts": 1.0,
            "end_ts": 2.0, "start_s": 0.0, "end_s": 1.0, "n_signals": 3, "note": "mẫu"}
    assert client.post(EVENTS, json={"type": "proctor_checkpoints", "event_id": "m1", "checkpoints": [mark]},
                       headers=HW).status_code == 200
    assert client.post(EVENTS, json={"type": "worker_closed", "event_id": "w1", "job_id": "AJ_1"},
                       headers=HW).status_code == 200
    rec = {"type": "recording_ready", "event_id": "r1", "composite": {"url": "ftp://rec.example/URL-BÍ-MẬT", "started_at": 1.0},
           "tracks": []}
    assert client.post(EVENTS, json=rec, headers=HW).status_code == 403  # the BE sends it, not the worker
    r = client.post(EVENTS, json=rec, headers=HB)
    assert r.status_code == 422 and "BÍ-MẬT" not in r.text and "rec.example" not in r.text
    assert all(set(e) == {"loc", "type"} for e in r.json()["detail"])
    good = {**rec, "composite": {"url": "https://rec.example/URL-BÍ-MẬT", "started_at": 1.0}}
    r = client.post(EVENTS, json=good, headers=HB)  # a scheduled session: refused by the FSM, still no URL in the reply
    assert r.status_code == 200 and "BÍ-MẬT" not in r.text and "rec.example" not in r.text


def test_event_for_the_wrong_session_type_is_422(client):
    _create(client)
    r = client.post(EVENTS, json={"type": "quiz_answered", "event_id": "e1", "index": 0, "choice": "A"}, headers=HB)
    assert r.status_code == 422
    assert r.json()["detail"] == [{"loc": ["type"], "type": "not_for_session_type"}]


def test_judge_result_over_http_on_screening_is_422(client):
    _create(client)
    body = {"type": "judge_result", "event_id": "e1", "ts": 1, "problem_index": 0, "problem_id": "p1", "version": 1,
            "language": "python", "trigger": "submit", "status": "ok", "code": "x", "groups": {}, "score": None,
            "code_sha256": "0" * 64, "judge_version": "1.0.0"}
    r = client.post(EVENTS, json=body, headers=HB)
    assert r.status_code == 422
    assert r.json()["detail"] == [{"loc": ["type"], "type": "not_for_session_type"}]


def test_worker_reads_view_and_vocabulary_but_not_asr_log(client_asr):
    _create(client_asr)
    assert client_asr.get(f"/sessions/{SID}", headers=HW).status_code == 200
    vocab = client_asr.get(f"/sessions/{SID}/vocabulary", headers=HW)
    assert vocab.status_code == 200 and set(vocab.json()) == {"session_id", "phase", "terms"}
    assert vocab.json()["session_id"] == SID and vocab.json()["terms"]
    assert client_asr.get(f"/sessions/{SID}/vocabulary", headers=HB).status_code == 200
    assert client_asr.get(f"/sessions/{SID}/asr-log", headers=HW).status_code == 403
    log = client_asr.get(f"/sessions/{SID}/asr-log", headers=HB)
    assert log.status_code == 200 and set(log.json()) == {"session_id", "current", "history"}
    assert log.json()["session_id"] == SID
    assert client_asr.get("/sessions/nope/asr-log", headers=HB).status_code == 404


def test_asr_log_route_off_by_default(client):
    _create(client)
    assert client.get(f"/sessions/{SID}/asr-log", headers=HB).status_code == 404


def test_v2_serves_no_docs(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_build_app_needs_keys():
    with pytest.raises(TypeError, match="keys"):
        build_app(make_store())  # type: ignore[call-arg]
    assert build_app(make_store(), keys=KEYS) is not None


def test_contract_config():
    assert _contract_config(ENV_V2) == KEYS
    env_keys = {k: v for k, v in ENV_V2.items() if k != "ORCHESTRATOR_CONTRACT"}
    assert _contract_config(env_keys) == KEYS  # unset means v2
    assert _contract_config({**env_keys, "ORCHESTRATOR_CONTRACT": "  "}) == KEYS  # so does an empty value
    for bad in ({**ENV_V2, "ORCH_KEY_BACKEND": ""}, {**ENV_V2, "ORCH_KEY_WORKER": "  "},
                {k: v for k, v in ENV_V2.items() if k != "ORCH_KEY_WORKER"},
                {k: v for k, v in ENV_V2.items() if k != "ORCH_KEY_BACKEND"},
                {**ENV_V2, "ORCH_KEY_WORKER": "be-secret"}, {**ENV_V2, "ORCHESTRATOR_CONTRACT": "v3"},
                {**ENV_V2, "ORCHESTRATOR_CONTRACT": "V2 "}):
        with pytest.raises(ValueError) as exc:
            _contract_config(bad)
        assert "be-secret" not in str(exc.value) and "wk-secret" not in str(exc.value)  # names only, never values
    with pytest.raises(ValueError, match="ORCH_KEY_WORKER"):
        _contract_config({**ENV_V2, "ORCH_KEY_WORKER": ""})
    with pytest.raises(ValueError, match="ORCH_KEY_BACKEND"):
        _contract_config({**ENV_V2, "ORCH_KEY_BACKEND": ""})


def test_contract_v1_is_refused_at_startup():
    """The v1 API is gone: ``ORCHESTRATOR_CONTRACT=v1`` (with or without keys) is a clear error, never a fallback."""
    for env in ({**ENV_V2, "ORCHESTRATOR_CONTRACT": "v1"}, {"ORCHESTRATOR_CONTRACT": "v1"}):
        with pytest.raises(ValueError, match="ORCHESTRATOR_CONTRACT") as exc:
            _contract_config(env)
        assert "v1" in str(exc.value) and "be-secret" not in str(exc.value)


def test_contract_config_strips_keys():
    env = {"ORCHESTRATOR_CONTRACT": " v2 ", "ORCH_KEY_BACKEND": "  be-secret\n", "ORCH_KEY_WORKER": "\twk-secret "}
    assert _contract_config(env) == KEYS
    # the same key with different padding is still the same key
    with pytest.raises(ValueError, match="different"):
        _contract_config({**ENV_V2, "ORCH_KEY_BACKEND": "k", "ORCH_KEY_WORKER": " k "})


MARKER = "MARKER-CHU-UNG-VIEN"


def test_500_never_carries_the_error_message(client, monkeypatch, caplog):
    """The cause can quote candidate text (pydantic ``input_value``, a DB row): neither body nor log may carry it."""
    _create(client)
    assert client.post(EVENTS, json={"type": "candidate_joined", "event_id": "e-join"}, headers=HW).status_code == 200

    def boom(self, *_a, **_k):
        raise ValueError(f"input_value={MARKER}")

    monkeypatch.setattr(Session, "send", boom)
    caplog.set_level(logging.DEBUG)
    r = client.post(EVENTS, json={"type": "candidate_spoke", "event_id": "e-say", "text": MARKER}, headers=HW)
    assert r.status_code == 500
    assert r.json() == {"detail": FAILED_AFTER_APPLY}
    assert MARKER not in r.text
    assert MARKER not in caplog.text and all(rec.exc_info is None for rec in caplog.records)
    assert any("ValueError" in rec.getMessage() for rec in caplog.records)  # the class of the cause is logged


def test_internal_sweep_needs_backend_key():
    with TestClient(build_app(make_store(), keys=KEYS, sweep=False)) as c:
        assert c.post("/internal/sweep", headers=HW).status_code == 403  # the worker may not
        assert c.post("/internal/sweep", headers={**HB, "X-Service-Key": "wrong"}).status_code == 401
        assert c.post("/internal/sweep", headers={"X-Contract-Version": "2.0"}).status_code == 401
        assert c.post("/internal/sweep", headers={"X-Service-Key": "be-secret"}).status_code == 400
        assert c.post("/internal/sweep", headers=HB).status_code == 200


def test_internal_sweep_runs_one_round():
    clock = FakeClock(V2_T0)
    store = SessionStore(mock_ports, MemorySaver(), clock, rules=TimingRules())
    with TestClient(build_app(store, keys=KEYS, sweep=False)) as c:
        _create(c)
        assert c.post("/internal/sweep", headers=HB).json() == {"ticked": 0, "worker_lost": 0}  # nothing due yet
        clock.advance(TimingRules().late_window_s + 1)  # past the no-show deadline, nobody ticked
        r = c.post("/internal/sweep", headers=HB)
        assert r.status_code == 200 and r.json() == {"ticked": 1, "worker_lost": 0}
        assert c.get(f"/sessions/{SID}", headers=HB).json()["state"] == "awaiting_hr"
        assert c.post("/internal/sweep", headers=HB).json() == {"ticked": 0, "worker_lost": 0}


def test_shutdown_still_closes_the_cv_analyses_when_the_job_runner_close_raises():
    store = make_store()
    closed = []

    async def bad_jobs_close() -> None:
        raise RuntimeError("jobs close failed")

    async def cv_close() -> None:
        closed.append("cv")

    store.jobs.close = bad_jobs_close  # type: ignore[method-assign]
    store.close_cv = cv_close  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="jobs close failed"):
        with TestClient(build_app(store, keys=KEYS, sweep=False)):
            pass
    assert closed == ["cv"]


@pytest.fixture
def live_analyzer(monkeypatch):
    """``make_cv_analyzer`` replaced by one that returns a marker: no LLM client is built, nothing goes out."""
    from app.orchestrator.adapters.live import cv_analysis

    marker = object()
    monkeypatch.setattr(cv_analysis, "make_cv_analyzer", lambda: marker)
    return marker


@pytest.mark.parametrize("env", [{}, {"ORCH_CV_ANALYSIS": ""}, {"ORCH_CV_ANALYSIS": "1"}, {"ORCH_CV_ANALYSIS": "On"}])
def test_v2_server_wires_the_cv_analyzer_when_the_flag_is_on(env, live_analyzer):
    assert _cv_analyzer_for(env) is live_analyzer


@pytest.mark.parametrize("value", ["0", "false", "OFF"])
def test_cv_analysis_flag_off_wires_none(value, live_analyzer):
    assert _cv_analyzer_for({"ORCH_CV_ANALYSIS": value}) is None


def test_bad_cv_analysis_flag_refuses_to_start_and_names_the_variable(live_analyzer):
    with pytest.raises(ValueError, match="ORCH_CV_ANALYSIS"):
        _cv_analyzer_for({"ORCH_CV_ANALYSIS": "maybe"})


def test_worker_get_over_http_is_a_keepalive_and_backend_get_is_not():
    """F1: GET /sessions/{id} with the worker key counts as seeing the worker (3.6); with the backend key it does not."""
    rules = TimingRules()
    for headers, lost in ((HW, 0), (HB, 1)):
        clock = FakeClock(V2_T0)
        store = SessionStore(mock_ports, MemorySaver(), clock, rules=rules)
        with TestClient(build_app(store, keys=KEYS, sweep=False)) as c:
            _create(c)
            assert c.post(EVENTS, json={"type": "candidate_joined", "event_id": "j1"}, headers=HW).status_code == 200
            clock.advance(rules.worker_lost_notice_s - 5)
            assert c.get(f"/sessions/{SID}", headers=headers).status_code == 200
            clock.advance(rules.worker_lost_notice_s - 5)  # 2 x 10 s from the join, 10 s from the GET
            assert c.post("/internal/sweep", headers=HB).json()["worker_lost"] == lost


def test_worker_lost_over_http_is_422(client):
    _create(client)
    for headers in (HB, HW):  # internal event: no caller may send it
        r = client.post(EVENTS, json={"type": "worker_lost", "event_id": "wl-1", "silent_s": 130}, headers=headers)
        assert r.status_code == 422
        assert r.json()["detail"] == [{"loc": ["type"], "type": "value_error"}]
    assert client.get(f"/sessions/{SID}", headers=HB).json()["state"] == "scheduled"


def test_422_never_echoes_client_dict_keys(client):
    body = {**BODY, "screening": {**BODY["screening"], "weights": {"KHOA-BI-MAT": 1}}}
    r = client.post("/sessions", json=body, headers=HB)
    assert r.status_code == 422 and "KHOA-BI-MAT" not in r.text


def test_422_hides_a_dict_key_whose_value_is_wrong(client):
    def post(weights):
        body = {**BODY, "screening": {**BODY["screening"], "weights": weights}}
        return client.post("/sessions", json=body, headers=HB)

    r = post({"KHOA-BI-MAT": "abc"})  # bad key and bad value
    assert r.status_code == 422 and "KHOA-BI-MAT" not in r.text
    assert r.json()["detail"] == [
        {"loc": ["screening", "weights", "[key]"], "type": "enum"},
        {"loc": ["screening", "weights", "[key]"], "type": "float_parsing"},
    ]
    r = post({"problem_solving": "abc"})  # a valid key with a bad value is hidden too
    assert r.json()["detail"] == [{"loc": ["screening", "weights", "[key]"], "type": "float_parsing"}]


def test_code_snapshot_with_file_paths_is_refused_without_echoing_them(client):
    _create(client)
    event = {"type": "code_snapshot", "event_id": "e-snap", "files": {"SECRET/path.py": 5}}
    for headers in (HB, HW):  # a v1-only event: refused before its body is read
        r = client.post(EVENTS, json=event, headers=headers)
        assert r.status_code == 422 and "SECRET" not in r.text and "path.py" not in r.text


# ----- webhooks: config and the delivery loop -----------------------------------------------------------


def test_webhook_config():
    assert _webhook_config({}) is None
    assert _webhook_config({"BACKEND_WEBHOOK_URL": "   ", "BACKEND_WEBHOOK_KEY": "k"}) is None
    config = _webhook_config({"BACKEND_WEBHOOK_URL": " http://be.invalid/hook ", "BACKEND_WEBHOOK_KEY": " k1 "})
    assert config == WebhookConfig(url="http://be.invalid/hook", key="k1")
    for env in ({"BACKEND_WEBHOOK_URL": "http://be.invalid/hook"},
                {"BACKEND_WEBHOOK_URL": "http://be.invalid/hook", "BACKEND_WEBHOOK_KEY": "  "}):
        with pytest.raises(ValueError) as err:
            _webhook_config(env)
        assert "BACKEND_WEBHOOK_KEY" in str(err.value) and "be.invalid" not in str(err.value)


class _ScriptedSender:
    """``deliver_once`` answers the scripted results, then ``DeliveryResult(0, 0, 0)``; raises ``fail`` once if set."""

    def __init__(self, results, fail=None):
        self.results, self.calls, self.fail = list(results), 0, fail

    async def deliver_once(self):
        self.calls += 1
        if self.fail is not None:
            fail, self.fail = self.fail, None
            raise fail
        return self.results.pop(0) if self.results else DeliveryResult(0, 0, 0)


async def _until(predicate, timeout=2.0):
    end = time.monotonic() + timeout
    while not predicate() and time.monotonic() < end:
        await asyncio.sleep(0.005)
    assert predicate()


async def test_deliverer_loops_while_it_is_sending_then_waits(monkeypatch):
    from app.orchestrator import serve
    monkeypatch.setattr(serve, "DELIVER_S", 30.0)
    store = make_store()
    sender = _ScriptedSender([DeliveryResult(2, 0, 0), DeliveryResult(0, 0, 1), DeliveryResult(1, 0, 0)])
    task = asyncio.create_task(serve._deliverer(sender, store))
    try:
        await _until(lambda: store.webhook_wake is not None)
        await asyncio.sleep(0.05)
        assert sender.calls == 0  # waits for a wake (or DELIVER_S)
        store.webhook_wake.set()
        await _until(lambda: sender.calls == 4)  # three passes that did something, one empty
        await asyncio.sleep(0.05)
        assert sender.calls == 4
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_deliverer_makes_a_fresh_wake_event_at_every_start(monkeypatch):
    """T10(2): a store reused across two lifespans must not keep an Event that belongs to the first loop."""
    from app.orchestrator import serve
    monkeypatch.setattr(serve, "DELIVER_S", 30.0)
    store = make_store()
    events = []
    for _ in range(2):
        sender = _ScriptedSender([DeliveryResult(1, 0, 0)])
        task = asyncio.create_task(serve._deliverer(sender, store))
        try:
            await _until(lambda: store.webhook_wake is not None and store.webhook_wake not in events)
            events.append(store.webhook_wake)
            store.webhook_wake.set()
            await _until(lambda: sender.calls == 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert events[0] is not events[1]


async def test_sweeper_retries_reopen_until_it_works_once(monkeypatch, caplog):
    """T10(3): one failing ``reopen`` at startup is tried again in the next round; once it works it is not repeated."""
    from app.orchestrator import serve
    monkeypatch.setattr(serve, "SWEEP_S", 0.01)
    store = make_store()
    spec = make_spec()
    await store.create_v2(spec)
    store._unsynced.clear()
    store._unindexed.clear()
    store._watch.clear()

    async def no_repair() -> None:  # keep the seeded sets visible: the repair pass would empty them
        return None

    monkeypatch.setattr(store, "_reindex_failed", no_repair)
    calls = []
    real_open_rows = store.registry.open_rows

    def flaky_open_rows():
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("db down")
        return real_open_rows()

    monkeypatch.setattr(store.registry, "open_rows", flaky_open_rows)
    task = asyncio.create_task(serve._sweeper(store))
    try:
        with caplog.at_level(logging.INFO):
            await _until(lambda: len(calls) >= 2)
        await asyncio.sleep(0.1)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert len(calls) == 2  # failed once, worked once, then never again
    assert any("ConnectionError" in r.getMessage() and "db down" not in r.getMessage()
               for r in caplog.records if r.levelno >= logging.ERROR)
    assert spec.session_id in store._unsynced and spec.session_id in store._unindexed  # seeded by the 2nd try


async def test_deliverer_survives_a_failing_pass_and_logs_only_the_class(monkeypatch, caplog):
    from app.orchestrator import serve
    monkeypatch.setattr(serve, "DELIVER_S", 0.01)
    sender = _ScriptedSender([DeliveryResult(1, 0, 0)], fail=RuntimeError("http://be.invalid/secret"))
    task = asyncio.create_task(serve._deliverer(sender, make_store()))
    try:
        with caplog.at_level(logging.INFO):
            await _until(lambda: sender.calls >= 4)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors and all("RuntimeError" in m and "secret" not in m for m in errors)


def test_the_app_delivers_queued_webhooks_in_the_background():
    from app.orchestrator.background.outbox import MemoryOutbox
    from app.orchestrator.background.webhook_sender import WebhookSender
    got = []

    def be(request: httpx.Request) -> httpx.Response:
        got.append(request.content)
        return httpx.Response(200)

    clock = FakeClock(V2_T0)
    outbox = MemoryOutbox()
    store = SessionStore(mock_ports, MemorySaver(), clock, rules=TimingRules(), outbox=outbox)
    sender = WebhookSender(outbox, WebhookConfig(url="http://be.invalid/hook", key="k"), clock,
                           transport=httpx.MockTransport(be))
    with TestClient(build_app(store, keys=KEYS, sender=sender)) as c:
        _create(c)
        assert c.post(EVENTS, json={"type": "candidate_joined", "event_id": "e-join"}, headers=HW).status_code == 200
        end = time.monotonic() + 3
        while outbox.pending_count() and time.monotonic() < end:
            time.sleep(0.01)
        assert outbox.pending_count() == 0 and len(got) >= 1


def test_main_gives_the_grader_loop_its_inspector_through_inspector_for_grading(monkeypatch):
    """Pins the wiring in ``serve.main``: a config error while the grader builds the ports is ``ProviderUnavailable``
    (the queue waits), not an ``LlmConfigError`` that would be counted as a failed attempt. The old plain lambda fails it."""
    import dotenv
    import uvicorn

    from app.llm.errors import LlmConfigError
    from app.orchestrator import serve
    from app.orchestrator.adapters.live import session_ports
    from app.orchestrator.ports import ProviderUnavailable

    def broken_ports():
        raise LlmConfigError("configs/llm.toml is missing")

    seen: dict = {}

    class RecordingLoop:
        def __init__(self, queue, store, inspector, settings, **kw):
            seen["inspector"] = inspector

    for name in ("ORCHESTRATOR_DSN", "BACKEND_WEBHOOK_URL", "BACKEND_WEBHOOK_KEY"):
        monkeypatch.delenv(name, raising=False)
    for name, value in ENV_V2.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("BACKEND_WEBHOOK_URL", "http://be.invalid/hook")  # so main() builds the delivery loop
    monkeypatch.setenv("BACKEND_WEBHOOK_KEY", "k")
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)  # never read a real .env in tests
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)  # build the app, do not serve
    monkeypatch.setattr(session_ports, "live_session_ports", broken_ports)
    monkeypatch.setattr(serve, "GraderLoop", RecordingLoop)
    real_build_app = serve.build_app

    def recording_build_app(*args, **kw):
        seen["build_kwargs"] = kw
        return real_build_app(*args, **kw)

    monkeypatch.setattr(serve, "build_app", recording_build_app)
    serve.main()
    assert seen["build_kwargs"].get("sender") is not None  # the webhook delivery loop is wired
    assert seen["build_kwargs"].get("grader") is not None  # the grading loop is wired
    with pytest.raises(ProviderUnavailable) as info:
        seen["inspector"]()
    assert isinstance(info.value.__cause__, LlmConfigError)
