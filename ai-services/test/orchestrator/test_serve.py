"""HTTP server (v2): the dev asr-log route, vocabulary, shutdown, env config, Postgres checkpoints, the sweeper.

The v1 routes are gone; the shared behaviour these tests used to cover over them runs through the v2 routes. The route
rules themselves (header, keys, 4xx codes, no input echoed) are in ``test_serve_v2.py``.
"""

import itertools
import logging
import os
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.orchestrator import serve
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.api.auth import ServiceKeys
from app.orchestrator.config import TimingRules
from app.orchestrator.serve import _asr_log_route, _server_config, build_app, postgres_checkpointer
from app.orchestrator.store.registry import MemoryRegistry
from app.orchestrator.store.sessions import SessionStore
from test.orchestrator.factories import V2_T0, FakeClock, make_spec

KEYS = ServiceKeys(backend="be-secret", worker="wk-secret")
HB = {"X-Contract-Version": "2.0", "X-Service-Key": "be-secret"}
HW = {"X-Contract-Version": "2.0", "X-Service-Key": "wk-secret"}
BODY = make_spec().model_dump(mode="json")  # screening / ai
SID = BODY["session_id"]
EVENTS = f"/sessions/{SID}/events"
_event_ids = itertools.count(1)
_PRECHECK = {"type": "precheck_result", "passed": True, "consent": True}


def make_store(saver=None, clock=None, registry=None) -> SessionStore:
    return SessionStore(mock_ports, saver or MemorySaver(), clock or FakeClock(V2_T0), registry=registry)


@pytest.fixture
def client():
    with TestClient(build_app(make_store(), keys=KEYS)) as c:
        yield c


@pytest.fixture
def client_asr():
    with TestClient(build_app(make_store(), keys=KEYS, asr_log_route=True)) as c:
        yield c


def _send(c, event, headers):
    """POST one event with a fresh ``event_id`` (v2 needs one on every event but ``tick``)."""
    r = c.post(EVENTS, json={"event_id": f"e-{next(_event_ids)}", **event}, headers=headers)
    assert r.status_code == 200, r.text
    return r


def _in_qa(c):
    """Create the session and bring it to Q&A: the worker joins, the backend reports the pre-check, one tick."""
    assert c.post("/sessions", json=BODY, headers=HB).status_code == 200
    _send(c, {"type": "candidate_joined"}, HW)
    _send(c, _PRECHECK, HB)
    _send(c, {"type": "tick"}, HW)


def _spoken_session(c):
    """A session in Q&A where the candidate has said one line carrying an asr segment."""
    _in_qa(c)
    seg = {"raw": "em dùng phát a pi", "replacements": [
        {"original": "phát a pi", "replacement": "FastAPI", "layer": "match", "score": 0.9}]}
    _send(c, {"type": "candidate_spoke", "text": "em dùng FastAPI", "asr": [seg]}, HW)


def _asr_log(c):
    return c.get(f"/sessions/{SID}/asr-log", headers=HB)


def test_asr_log_endpoint_when_enabled(client_asr):
    _spoken_session(client_asr)
    body = _asr_log(client_asr).json()
    assert body["session_id"] == SID and body["history"] == []
    assert body["current"][0]["text"] == "em dùng FastAPI"
    assert body["current"][0]["segments"][0]["raw"] == "em dùng phát a pi"
    assert client_asr.get("/sessions/nope/asr-log", headers=HB).status_code == 404


def test_oversize_asr_is_trimmed_and_the_turn_applied(client_asr):
    _spoken_session(client_asr)
    seg = {"raw": "y" * 4001, "replacements": []}
    _send(client_asr, {"type": "candidate_spoke", "text": "em xin hỏi thêm", "asr": [seg] * 31}, HW)
    current = _asr_log(client_asr).json()["current"]
    assert current[-1]["text"].endswith("em xin hỏi thêm")
    assert len(current[-1]["segments"]) == 30 and len(current[-1]["segments"][0]["raw"]) == 4000


@pytest.mark.parametrize("bad", ["x", [{"no_raw": 1}]])
def test_malformed_asr_is_dropped_and_the_turn_applied(client_asr, bad):
    _spoken_session(client_asr)
    _send(client_asr, {"type": "candidate_spoke", "text": "em xin hỏi thêm", "asr": bad}, HW)
    current = _asr_log(client_asr).json()["current"]
    assert len(current) == 1 and current[0]["text"] == "em dùng FastAPI"  # only the earlier, valid turn has an entry


def test_asr_log_route_env():
    assert _asr_log_route({}) is False
    assert _asr_log_route({"ORCHESTRATOR_ASR_LOG_ROUTE": " 1 "}) is True
    assert _asr_log_route({"ORCHESTRATOR_ASR_LOG_ROUTE": "true"}) is False
    assert _asr_log_route({"ORCHESTRATOR_ASR_LOG_ROUTE": ""}) is False


def test_vocabulary_endpoint(client):
    assert client.post("/sessions", json=BODY, headers=HB).status_code == 200
    r = client.get(f"/sessions/{SID}/vocabulary", headers=HW)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"session_id", "phase", "terms"}  # no candidate text, no actions
    assert body["session_id"] == SID and body["phase"] == "qa" and body["terms"]
    assert {"sql", "docker"} <= {t.lower() for t in body["terms"]}  # the plan's skills (mock plan)
    assert client.get(f"/sessions/{SID}", headers=HB).json()["actions"] == []  # read-only: nothing was handed out
    assert client.get("/sessions/nope/vocabulary", headers=HW).status_code == 404


def test_shutdown_callback_runs():
    calls: list[int] = []
    with TestClient(build_app(make_store(), keys=KEYS, on_shutdown=lambda: calls.append(1))):
        assert calls == []  # nothing runs at startup
    assert calls == [1]


@pytest.mark.postgres
def test_postgres_round_trip():
    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    import psycopg
    sid = f"pg-{uuid.uuid4().hex}"  # fresh id per run: the test can be repeated
    body = {**BODY, "session_id": sid}
    events = f"/sessions/{sid}/events"
    saver, pool = postgres_checkpointer(dsn)
    try:
        with TestClient(build_app(make_store(saver), keys=KEYS)) as c:
            assert c.post("/sessions", json=body, headers=HB).json()["state"] == "scheduled"
            r = c.post(events, json={"type": "candidate_joined", "event_id": "e-1"}, headers=HW)
            assert r.json()["state"] == "precheck"
        pool.close()
        saver, pool = postgres_checkpointer(dsn)  # "restart": a new store, same database
        with TestClient(build_app(make_store(saver), keys=KEYS)) as c:
            assert c.get(f"/sessions/{sid}", headers=HB).json()["state"] == "precheck"
        with psycopg.connect(dsn, autocommit=True) as conn:
            row = conn.execute("SELECT to_regclass('orchestrator.checkpoints')").fetchone()
            assert row[0] is not None
    finally:
        try:
            saver.delete_thread(sid)  # leave no rows behind
        finally:
            pool.close()


def test_server_config_defaults_and_blanks():
    assert _server_config({}) == ("0.0.0.0", 8002, "", TimingRules(qa_silence_s=30))
    blank = {"ORCHESTRATOR_HOST": " ", "ORCHESTRATOR_PORT": "", "ORCHESTRATOR_DSN": "  ",
             "ORCHESTRATOR_QA_SILENCE_S": " "}
    assert _server_config(blank) == ("0.0.0.0", 8002, "", TimingRules(qa_silence_s=30))


def test_server_config_values():
    env = {"ORCHESTRATOR_HOST": "127.0.0.1", "ORCHESTRATOR_PORT": " 8012 ",
           "ORCHESTRATOR_DSN": " postgresql://x/y "}
    assert _server_config(env) == ("127.0.0.1", 8012, "postgresql://x/y", TimingRules(qa_silence_s=30))


def test_server_qa_silence_default_30():
    # I1/R6: the voice server waits longer than the thesis default (20 s); it counts from the end of playout
    assert _server_config({})[3].qa_silence_s == 30
    assert TimingRules().qa_silence_s == 20  # the thesis default stays untouched
    assert _server_config({"ORCHESTRATOR_QA_SILENCE_S": " 25 "})[3].qa_silence_s == 25
    assert _server_config({})[3].coding_silence_s == 60


@pytest.mark.parametrize("bad", ["abc", "0", "-5", "2.5"])
def test_server_qa_silence_rejects_bad_values(bad):
    with pytest.raises(ValueError, match="ORCHESTRATOR_QA_SILENCE_S"):
        _server_config({"ORCHESTRATOR_QA_SILENCE_S": bad})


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
    _in_qa(c)
    assert _send(c, {"type": "candidate_left"}, HW).json()["state"] == "disconnected"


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
    with TestClient(build_app(store, keys=KEYS, on_shutdown=lambda: shutdown_saw.update(sweeps=calls["sweep"]))):
        assert _wait_for(lambda: calls["sweep"] >= 2)
        assert calls["reopen"] == 1  # once, before the loop
    after = calls["sweep"]
    time.sleep(0.1)
    assert calls["sweep"] == after  # cancelled: no sweep after shutdown
    assert shutdown_saw == {"sweeps": after}  # on_shutdown ran after the sweeper was cancelled and awaited


def test_sweep_off_starts_nothing(monkeypatch):
    store = make_store()
    calls = _spy_store(monkeypatch, store)
    with TestClient(build_app(store, keys=KEYS, sweep=False)):
        time.sleep(0.15)
    assert calls == {"reopen": 0, "sweep": 0}


def test_sweeper_survives_a_failing_sweep(monkeypatch, caplog):
    store = make_store()
    calls = _spy_store(monkeypatch, store, first_sweep_fails=True)
    with caplog.at_level(logging.INFO), TestClient(build_app(store, keys=KEYS)):
        assert _wait_for(lambda: calls["sweep"] >= 3)  # the loop kept going after the first one raised
    failed = [r.getMessage() for r in caplog.records if "sweep failed" in r.getMessage()]
    assert failed == ["sweep failed (RuntimeError)"]  # the class only, no message
    assert not any("sweep-secret" in r.getMessage() or r.exc_info for r in caplog.records)


def test_sweeper_survives_a_failing_reopen(monkeypatch, caplog):
    store = make_store()
    calls = _spy_store(monkeypatch, store, reopen_fails=True)
    with caplog.at_level(logging.INFO), TestClient(build_app(store, keys=KEYS)):
        assert _wait_for(lambda: calls["sweep"] >= 2)
    assert any("(OSError)" in r.getMessage() for r in caplog.records)
    assert not any("reopen-secret" in r.getMessage() for r in caplog.records)


def test_sweeper_logs_info_only_when_a_round_did_something(monkeypatch, caplog):
    store = make_store()
    calls = _spy_store(monkeypatch, store)
    with caplog.at_level(logging.INFO), TestClient(build_app(store, keys=KEYS)):
        assert _wait_for(lambda: calls["sweep"] >= 5)  # many empty rounds
    assert not [r for r in caplog.records if r.name == serve.logger.name and r.levelno == logging.INFO]


def test_sweeper_ends_a_left_session_without_any_worker(monkeypatch):
    clock = FakeClock(V2_T0)
    monkeypatch.setattr(serve, "SWEEP_S", 0.01)
    with TestClient(build_app(make_store(clock=clock), keys=KEYS)) as c:
        _left_session(c)
        clock.advance(301)
        assert _wait_for(lambda: c.get(f"/sessions/{SID}", headers=HB).json()["state"] == "awaiting_hr")


def test_restart_reopens_a_stuck_session_and_sweeps_it(monkeypatch):
    clock = FakeClock(V2_T0)
    saver = MemorySaver()
    registry = MemoryRegistry()  # the database both processes share
    monkeypatch.setattr(serve, "SWEEP_S", 0.01)
    with TestClient(build_app(make_store(saver, clock, registry), keys=KEYS, sweep=False)) as c:
        _left_session(c)  # the first process
    clock.advance(301)
    store = make_store(saver, clock, registry)  # a restart: nothing open in memory
    results = []
    real_sweep = store.sweep_due

    async def recording_sweep():
        results.append(await real_sweep())
        return results[-1]

    monkeypatch.setattr(store, "sweep_due", recording_sweep)
    with TestClient(build_app(store, keys=KEYS)) as c:
        # no request touches the session: the registry row and the sweep alone must tick it
        assert _wait_for(lambda: sum(r.ticked for r in results) == 1)
        assert c.get(f"/sessions/{SID}", headers=HB).json()["state"] == "awaiting_hr"
