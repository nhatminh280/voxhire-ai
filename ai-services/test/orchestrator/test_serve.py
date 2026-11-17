"""HTTP server: endpoints of the API contract, error mapping, Postgres checkpoints."""

import logging
import os
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import SeniorityLevel
from app.orchestrator import serve
from app.orchestrator.config import TimingRules
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.store.registry import MemoryRegistry
from app.orchestrator.serve import _asr_log_route, _server_config, build_app, postgres_checkpointer
from app.orchestrator.store.sessions import V1_VIEW_FIELDS, SessionStore
from test.orchestrator.factories import FakeClock, make_request

# Contract body: the server sets scheduled_at, so the client never sends it.
REQUEST = make_request(SeniorityLevel.junior).model_dump(mode="json")
REQUEST.pop("scheduled_at")
BODY = {"interview_id": "int-1", "request": REQUEST}
JOINED = {"type": "candidate_joined"}
GLUE_OFF = "voxhire_detail chỉ nhận khi ORCHESTRATOR_VOXHIRE_GLUE=1"


def make_store(saver=None) -> SessionStore:
    return SessionStore(mock_ports, saver or MemorySaver(), FakeClock())


@pytest.fixture
def client():
    with TestClient(build_app(make_store())) as c:
        yield c


@pytest.fixture
def client_asr():
    with TestClient(build_app(make_store(), asr_log_route=True)) as c:
        yield c


def _spoken_session(c):
    """A session in Q&A where the candidate has said one line carrying an asr segment."""
    c.post("/sessions", json=BODY)
    for ev in (JOINED, {"type": "precheck_result", "passed": True, "consent": True}, {"type": "part_submitted"},
               {"type": "tick"}):
        assert c.post("/sessions/int-1/events", json=ev).status_code == 200
    seg = {"raw": "em dùng phát a pi", "replacements": [
        {"original": "phát a pi", "replacement": "FastAPI", "layer": "match", "score": 0.9}]}
    r = c.post("/sessions/int-1/events", json={"type": "candidate_spoke", "text": "em dùng FastAPI", "asr": [seg]})
    assert r.status_code == 200


def test_asr_log_route_off_by_default(client):
    _spoken_session(client)
    assert client.get("/sessions/int-1/asr-log").status_code == 404  # a real session, route not registered


def test_asr_log_endpoint_when_enabled(client_asr):
    _spoken_session(client_asr)
    body = client_asr.get("/sessions/int-1/asr-log").json()
    assert body["interview_id"] == "int-1" and body["history"] == []
    assert body["current"][0]["text"] == "em dùng FastAPI"
    assert body["current"][0]["segments"][0]["raw"] == "em dùng phát a pi"
    assert client_asr.get("/sessions/nope/asr-log").status_code == 404


def test_oversize_asr_is_trimmed_and_the_turn_applied(client_asr):
    _spoken_session(client_asr)
    seg = {"raw": "y" * 4001, "replacements": []}
    r = client_asr.post("/sessions/int-1/events", json={"type": "candidate_spoke", "text": "em xin hỏi thêm",
                                                        "asr": [seg] * 31})
    assert r.status_code == 200
    current = client_asr.get("/sessions/int-1/asr-log").json()["current"]
    assert current[-1]["text"].endswith("em xin hỏi thêm")
    assert len(current[-1]["segments"]) == 30 and len(current[-1]["segments"][0]["raw"]) == 4000


@pytest.mark.parametrize("bad", ["x", [{"no_raw": 1}]])
def test_malformed_asr_is_dropped_and_the_turn_applied(client_asr, bad):
    _spoken_session(client_asr)
    r = client_asr.post("/sessions/int-1/events", json={"type": "candidate_spoke", "text": "em xin hỏi thêm", "asr": bad})
    assert r.status_code == 200
    current = client_asr.get("/sessions/int-1/asr-log").json()["current"]
    assert len(current) == 1 and current[0]["text"] == "em dùng FastAPI"  # only the earlier, valid turn has an entry


def test_asr_log_route_env():
    assert _asr_log_route({}) is False
    assert _asr_log_route({"ORCHESTRATOR_ASR_LOG_ROUTE": " 1 "}) is True
    assert _asr_log_route({"ORCHESTRATOR_ASR_LOG_ROUTE": "true"}) is False
    assert _asr_log_route({"ORCHESTRATOR_ASR_LOG_ROUTE": ""}) is False


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "service": "orchestrator"}


def test_create_by_contract_then_events(client):
    r = client.post("/sessions", json=BODY)
    assert r.status_code == 200
    assert r.json()["state"] == "scheduled" and r.json()["created"] is True
    r = client.post("/sessions/int-1/events", json=JOINED)
    assert r.status_code == 200 and r.json()["state"] == "precheck"
    r = client.get("/sessions/int-1")
    assert r.status_code == 200
    assert r.json()["state"] == "precheck" and r.json()["actions"] == []


def test_create_twice(client):
    assert client.post("/sessions", json=BODY).json()["created"] is True
    client.post("/sessions/int-1/events", json=JOINED)
    again = client.post("/sessions", json=BODY)
    assert again.status_code == 200
    assert again.json()["created"] is False and again.json()["state"] == "precheck"  # not reset


def test_glue_body_rejected_when_glue_off(client):
    r = client.post("/sessions", json={"interview_id": "int-1", "voxhire_detail": {"id": "int-1"}})
    assert r.status_code == 422
    assert r.json()["detail"] == GLUE_OFF
    assert client.get("/sessions/int-1").status_code == 404  # nothing was created


def test_both_or_neither_body_422(client):
    both = client.post("/sessions", json={**BODY, "voxhire_detail": {"id": "int-1"}})
    neither = client.post("/sessions", json={"interview_id": "int-1"})
    assert both.status_code == 422 and neither.status_code == 422
    assert client.get("/sessions/int-1").status_code == 404


def test_bad_request_body_422(client):
    r = client.post("/sessions", json={"interview_id": "int-1", "request": {"position": "x"}})
    assert r.status_code == 422  # jd and level missing


def test_bad_request_body_422_names_the_field_not_the_input(client):
    """I2: the v1 422 keeps the declared field name in ``loc`` (not ``"[key]"``) and never echoes the input."""
    r = client.post("/sessions", json={"interview_id": "int-1", "request": {"position": "secret-position"}})
    errors = r.json()["detail"]
    assert {"loc": ["jd"], "type": "missing"} in errors
    assert all(set(e) == {"loc", "type"} for e in errors)
    assert "secret-position" not in r.text


def test_unknown_session_404(client):
    assert client.get("/sessions/nope").status_code == 404
    assert client.post("/sessions/nope/events", json=JOINED).status_code == 404


def test_vocabulary_endpoint(client):
    client.post("/sessions", json=BODY)
    r = client.get("/sessions/int-1/vocabulary")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"interview_id", "phase", "terms"}  # no candidate text, no actions
    assert body["interview_id"] == "int-1" and body["phase"] == "qa" and body["terms"]
    assert {"sql", "docker"} <= {t.lower() for t in body["terms"]}  # the plan's skills (mock plan)
    assert client.get("/sessions/int-1").json()["actions"] == []  # read-only: nothing was handed out
    assert client.get("/sessions/nope/vocabulary").status_code == 404


def test_internal_or_bad_event_422(client):
    client.post("/sessions", json=BODY)
    for bad in ({"type": "start"}, {"type": "no_such_event"}, {"type": "quiz_answered", "index": "x"}):
        r = client.post("/sessions/int-1/events", json=bad)
        assert r.status_code == 422, bad
    assert client.get("/sessions/int-1").json()["state"] == "scheduled"  # none was applied


def test_unsafe_id_422(client):
    assert client.post("/sessions", json={**BODY, "interview_id": "../x"}).status_code == 422


def test_failure_after_event_is_500(client):
    client.post("/sessions", json=BODY)

    async def boom(*a, **k):
        raise RuntimeError("applied but failed")

    client.app.state.store.send = boom
    r = client.post("/sessions/int-1/events", json=JOINED)
    assert r.status_code == 500 and "applied but failed" in r.json()["detail"]


def test_shutdown_callback_runs():
    calls: list[int] = []
    with TestClient(build_app(make_store(), on_shutdown=lambda: calls.append(1))):
        assert calls == []  # nothing runs at startup
    assert calls == [1]


@pytest.mark.postgres
def test_postgres_round_trip():
    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    import psycopg
    iid = f"pg-{uuid.uuid4().hex}"  # fresh id per run: the test can be repeated
    body = {"interview_id": iid, "request": REQUEST}
    saver, pool = postgres_checkpointer(dsn)
    try:
        with TestClient(build_app(make_store(saver))) as c:
            assert c.post("/sessions", json=body).json()["state"] == "scheduled"
            assert c.post(f"/sessions/{iid}/events", json=JOINED).json()["state"] == "precheck"
        pool.close()
        saver, pool = postgres_checkpointer(dsn)  # "restart": a new store, same database
        with TestClient(build_app(make_store(saver))) as c:
            assert c.get(f"/sessions/{iid}").json()["state"] == "precheck"
        with psycopg.connect(dsn, autocommit=True) as conn:
            row = conn.execute("SELECT to_regclass('orchestrator.checkpoints')").fetchone()
            assert row[0] is not None
    finally:
        try:
            saver.delete_thread(iid)  # leave no rows behind
        finally:
            pool.close()


def test_server_config_defaults_and_blanks():
    assert _server_config({}) == ("0.0.0.0", 8002, "", False, TimingRules(qa_silence_s=30))
    blank = {"ORCHESTRATOR_HOST": " ", "ORCHESTRATOR_PORT": "", "ORCHESTRATOR_DSN": "  ",
             "ORCHESTRATOR_VOXHIRE_GLUE": "", "ORCHESTRATOR_QA_SILENCE_S": " "}
    assert _server_config(blank) == ("0.0.0.0", 8002, "", False, TimingRules(qa_silence_s=30))


def test_server_config_values():
    env = {"ORCHESTRATOR_HOST": "127.0.0.1", "ORCHESTRATOR_PORT": " 8012 ",
           "ORCHESTRATOR_DSN": " postgresql://x/y ", "ORCHESTRATOR_VOXHIRE_GLUE": "1"}
    assert _server_config(env) == ("127.0.0.1", 8012, "postgresql://x/y", True,
                                   TimingRules(qa_silence_s=30))
    assert _server_config({"ORCHESTRATOR_VOXHIRE_GLUE": "0"})[3] is False


def test_server_qa_silence_default_30():
    # I1/R6: the voice server waits longer than the thesis default (20 s); it counts from the end of playout
    assert _server_config({})[4].qa_silence_s == 30
    assert TimingRules().qa_silence_s == 20  # the thesis default stays untouched
    assert _server_config({"ORCHESTRATOR_QA_SILENCE_S": " 25 "})[4].qa_silence_s == 25
    assert _server_config({})[4].coding_silence_s == 60


@pytest.mark.parametrize("bad", ["abc", "0", "-5", "2.5"])
def test_server_qa_silence_rejects_bad_values(bad):
    with pytest.raises(ValueError, match="ORCHESTRATOR_QA_SILENCE_S"):
        _server_config({"ORCHESTRATOR_QA_SILENCE_S": bad})


def test_serve_backend_event_returns_queued(client):
    client.post("/sessions", json=BODY)
    r = client.post("/sessions/int-1/events", json={"type": "code_run", "passed": 1, "total": 2})
    assert r.status_code == 200
    assert r.json()["actions"] == [] and r.json()["queued"] >= 0
    assert client.post("/sessions/int-1/events", json=JOINED).json()["queued"] == 0  # worker event


def test_v1_view_fields_unchanged(client):
    """v1 wire responses carry exactly the v1 keys: the v2 fields of the view are never served on v1."""
    created = client.post("/sessions", json=BODY)
    sent = client.post("/sessions/int-1/events", json=JOINED)
    got = client.get("/sessions/int-1")
    for r in (created, sent, got):
        assert r.status_code == 200
        assert set(r.json()) == V1_VIEW_FIELDS
    assert created.json()["interview_id"] == "int-1"


def test_v1_422_never_echoes_input(client):
    body = {"interview_id": "int-1", "request": {**{k: v for k, v in REQUEST.items() if k != "jd"},
                                                 "cv": "CV-BÍ-MẬT"}}  # jd missing: the body is invalid
    r = client.post("/sessions", json=body)
    assert r.status_code == 422 and "CV-BÍ-MẬT" not in r.text
    assert r.json()["detail"] and all(set(e) == {"loc", "type"} for e in r.json()["detail"])
    # a malformed request inside the contract body (pydantic error raised in the handler) and a malformed event
    r = client.post("/sessions", json={"interview_id": "int-1", "request": {**REQUEST, "cv": ["CV-BÍ-MẬT"]}})
    assert r.status_code == 422 and "CV-BÍ-MẬT" not in r.text
    assert all(set(e) == {"loc", "type"} for e in r.json()["detail"])
    client.post("/sessions", json=BODY)
    r = client.post("/sessions/int-1/events", json={"type": "quiz_answered", "index": "CV-BÍ-MẬT"})
    assert r.status_code == 422 and "CV-BÍ-MẬT" not in r.text
    assert all(set(e) == {"loc", "type"} for e in r.json()["detail"])


def test_v1_422_hides_the_file_paths_of_a_code_snapshot(client):
    client.post("/sessions", json=BODY)
    r = client.post("/sessions/int-1/events", json={"type": "code_snapshot", "files": {"SECRET/path.py": 5}})
    assert r.status_code == 422 and "SECRET" not in r.text and "path.py" not in r.text
    assert r.json()["detail"] == [{"loc": ["code_snapshot", "files", "[key]"], "type": "string_type"}]


def test_v1_fixed_message_422_stays_a_string(client):
    r = client.post("/sessions", json={"interview_id": "../x", "request": REQUEST})
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)  # no input in it: unchanged
    r = client.post("/sessions", json={"interview_id": "int-1"})
    assert r.status_code == 422 and r.json()["detail"] == "send exactly one of 'request' or 'voxhire_detail'"


def test_v1_is_the_default_contract(client):
    """No header and no key: the v1 routes answer as before; there is no v2 behaviour unless asked for."""
    assert client.post("/sessions", json=BODY).status_code == 200
    assert client.get("/sessions/int-1", headers={"X-Contract-Version": "9"}).status_code == 200
    assert client.get("/openapi.json").status_code == 200


def test_v1_500_log_has_no_error_message(client, monkeypatch, caplog):
    """v1 keeps its 500 body; the log names the cause's class only (the message can quote candidate text)."""
    import logging
    from app.orchestrator.store.graph import Session
    client.post("/sessions", json=BODY)
    client.post("/sessions/int-1/events", json=JOINED)

    def boom(self, *_a, **_k):
        raise ValueError("input_value=MARKER-CHU-UNG-VIEN")

    monkeypatch.setattr(Session, "send", boom)
    caplog.set_level(logging.DEBUG)
    r = client.post("/sessions/int-1/events", json={"type": "candidate_spoke", "text": "MARKER-CHU-UNG-VIEN"})
    assert r.status_code == 500
    assert "MARKER-CHU-UNG-VIEN" not in caplog.text and all(rec.exc_info is None for rec in caplog.records)
    assert any("ValueError" in rec.getMessage() for rec in caplog.records)


# ----- C1: the background sweeper -----------------------------------------------------------------------


def _wait_for(check, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


def _left_session(c):
    """A session in Q&A whose candidate left: ``disconnected``, no worker around."""
    c.post("/sessions", json=BODY)
    for ev in (JOINED, {"type": "precheck_result", "passed": True, "consent": True}, {"type": "part_submitted"},
               {"type": "tick"}):
        assert c.post("/sessions/int-1/events", json=ev).status_code == 200
    assert c.post("/sessions/int-1/events", json={"type": "candidate_left"}).json()["state"] == "disconnected"


def _spy_store(monkeypatch, store, *, first_sweep_fails=False, reopen_fails=False):
    calls = {"reopen": 0, "sweep": 0}
    real_sweep = store.sweep_due

    async def reopen():
        calls["reopen"] += 1
        if reopen_fails:
            raise OSError("reopen-secret")
        return 0

    async def sweep():
        calls["sweep"] += 1
        if first_sweep_fails and calls["sweep"] == 1:
            raise RuntimeError("sweep-secret")
        return await real_sweep()

    monkeypatch.setattr(store, "reopen", reopen)
    monkeypatch.setattr(store, "sweep_due", sweep)
    monkeypatch.setattr(serve, "SWEEP_S", 0.01)
    return calls


def test_sweep_interval_is_five_seconds():
    assert serve.SWEEP_S == 5.0


def test_lifespan_starts_and_cancels_sweeper(monkeypatch):
    store = make_store()
    calls = _spy_store(monkeypatch, store)
    shutdown_saw = {}
    with TestClient(build_app(store, on_shutdown=lambda: shutdown_saw.update(sweeps=calls["sweep"]))):
        assert _wait_for(lambda: calls["sweep"] >= 2)
        assert calls["reopen"] == 1  # once, before the loop
    after = calls["sweep"]
    time.sleep(0.1)
    assert calls["sweep"] == after  # cancelled: no sweep after shutdown
    assert shutdown_saw == {"sweeps": after}  # on_shutdown ran after the sweeper was cancelled and awaited


def test_sweep_off_starts_nothing(monkeypatch):
    store = make_store()
    calls = _spy_store(monkeypatch, store)
    with TestClient(build_app(store, sweep=False)):
        time.sleep(0.15)
    assert calls == {"reopen": 0, "sweep": 0}


def test_sweeper_survives_a_failing_sweep(monkeypatch, caplog):
    store = make_store()
    calls = _spy_store(monkeypatch, store, first_sweep_fails=True)
    with caplog.at_level(logging.INFO), TestClient(build_app(store)):
        assert _wait_for(lambda: calls["sweep"] >= 3)  # the loop kept going after the first one raised
    failed = [r.getMessage() for r in caplog.records if "sweep failed" in r.getMessage()]
    assert failed == ["sweep failed (RuntimeError)"]  # the class only, no message
    assert not any("sweep-secret" in r.getMessage() or r.exc_info for r in caplog.records)


def test_sweeper_survives_a_failing_reopen(monkeypatch, caplog):
    store = make_store()
    calls = _spy_store(monkeypatch, store, reopen_fails=True)
    with caplog.at_level(logging.INFO), TestClient(build_app(store)):
        assert _wait_for(lambda: calls["sweep"] >= 2)
    assert any("(OSError)" in r.getMessage() for r in caplog.records)
    assert not any("reopen-secret" in r.getMessage() for r in caplog.records)


def test_sweeper_logs_info_only_when_a_round_did_something(monkeypatch, caplog):
    store = make_store()
    calls = _spy_store(monkeypatch, store)
    with caplog.at_level(logging.INFO), TestClient(build_app(store)):
        assert _wait_for(lambda: calls["sweep"] >= 5)  # many empty rounds
    assert not [r for r in caplog.records if r.name == serve.logger.name and r.levelno == logging.INFO]


def test_sweeper_ends_a_left_session_without_any_worker(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(serve, "SWEEP_S", 0.01)
    with TestClient(build_app(SessionStore(mock_ports, MemorySaver(), clock))) as c:
        _left_session(c)
        clock.advance(301)
        assert _wait_for(lambda: c.get("/sessions/int-1").json()["state"] == "awaiting_hr")


def test_restart_reopens_a_stuck_session_and_sweeps_it(monkeypatch):
    clock = FakeClock()
    saver = MemorySaver()
    registry = MemoryRegistry()  # the database both processes share
    monkeypatch.setattr(serve, "SWEEP_S", 0.01)
    with TestClient(build_app(SessionStore(mock_ports, saver, clock, registry=registry), sweep=False)) as c:
        _left_session(c)  # the first process
    clock.advance(301)
    store = SessionStore(mock_ports, saver, clock, registry=registry)  # a restart: nothing open in memory
    results = []
    real_sweep = store.sweep_due

    async def recording_sweep():
        results.append(await real_sweep())
        return results[-1]

    monkeypatch.setattr(store, "sweep_due", recording_sweep)
    with TestClient(build_app(store)) as c:
        # no request touches the session: the registry row and the sweep alone must tick it
        assert _wait_for(lambda: sum(r.ticked for r in results) == 1)
        assert c.get("/sessions/int-1").json()["state"] == "awaiting_hr"
