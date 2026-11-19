"""``DELETE /sessions/{id}`` and the 30-day retention sweep (plan đợt 3 Task 9; spec 1, 4).

The Orchestrator keeps a working copy of each session; the backend keeps the long-term data. DELETE removes every
trace of a finished session (checkpoint thread, registry rows, stored replies, webhook queue and dead-letter, grading
jobs, the v1 report file, in-memory state), and the sweeper does the same for sessions finished ``ORCH_RETENTION_DAYS``
ago. A fake clock and the mock grader: no LLM, no real sleeps. The ``backends`` fixture runs the store-level tests on
memory and, with ``-m postgres``, on a real Postgres (``ORCHESTRATOR_TEST_DSN``).
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import uuid
from types import SimpleNamespace
from typing import NamedTuple

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import SlowJob
from app.orchestrator import serve
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.adapters.mock.inspector import MockInspector
from app.orchestrator.api.auth import ServiceKeys
from app.orchestrator.background.grading import GraderLoop, MemoryGradingQueue, PostgresGradingQueue
from app.orchestrator.background.outbox import TO_DEAD_SQL, MemoryOutbox, PostgresOutbox
from app.orchestrator.config import retention_days
from app.orchestrator.evidence_pack import build_evidence
from app.orchestrator.serve import build_app
from app.orchestrator.store.jobs import JobRunner
from app.orchestrator.store.registry import MemoryRegistry, PostgresRegistry
from app.orchestrator.store.sessions import SessionStore
from test.orchestrator.factories import V2_T0, FakeClock, make_spec, v2_ctx
from test.orchestrator.test_job_runner import SID as RUN_SID, SPEC as RUN_SPEC, GatedInterview, _to_qa, gated_store, spoke
from test.orchestrator.test_grading_queue import (
    JUDGE_WAIT, SETTINGS, WAIT_S, GatedInspector, ctx_of, grading_job, started, state_of)

KEYS = ServiceKeys(backend="be-secret", worker="wk-secret")
HB = {"X-Contract-Version": "2.0", "X-Service-Key": "be-secret"}
HW = {"X-Contract-Version": "2.0", "X-Service-Key": "wk-secret"}
BOUND = 5.0
DAY = 86_400.0
FOREVER = float("inf")


class Backends(NamedTuple):
    """The stores a ``SessionStore`` is built on; ids are ``prefix + name`` so a shared database never mixes runs."""

    saver: object
    registry: object
    outbox: object
    queue: object
    prefix: str
    clock: FakeClock


def _memory(clock: FakeClock | None = None) -> Backends:
    clock = clock or FakeClock(V2_T0)
    return Backends(MemorySaver(), MemoryRegistry(), MemoryOutbox(),
                    MemoryGradingQueue(lease_s=SETTINGS.lease_s, clock=clock), "", clock)


@pytest.fixture
def clock():
    return FakeClock(V2_T0)


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.postgres)])
def backends(request):
    if request.param == "memory":
        yield _memory()
        return
    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    clock = FakeClock(V2_T0)
    saver, pool = serve.postgres_checkpointer(dsn)
    prefix = f"pg-{uuid.uuid4().hex[:12]}-"
    schema = f"orchtest_{uuid.uuid4().hex[:12]}"  # a schema per run: one run never sees another's grading rows
    registry, outbox = PostgresRegistry(pool), PostgresOutbox(pool)
    registry.setup()
    outbox.setup()
    queue = PostgresGradingQueue(pool, lease_s=SETTINGS.lease_s, clock=clock, schema=schema)
    queue.setup()
    try:
        yield Backends(saver, registry, outbox, queue, prefix, clock)
    finally:
        try:
            with pool.connection() as conn:
                for table in ("open_sessions", "event_replies", "finished_sessions", "webhook_outbox",
                              "webhook_dead"):
                    conn.execute(f"DELETE FROM orchestrator.{table} WHERE session_id LIKE %s", (prefix + "%",))
                for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
                    conn.execute(f"DELETE FROM orchestrator.{table} WHERE thread_id LIKE %s", (prefix + "%",))
                conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        finally:
            pool.close()


def _store(b: Backends, tmp_path, **kw) -> SessionStore:
    return SessionStore(mock_ports, b.saver, b.clock, report_dir=tmp_path, registry=b.registry, outbox=b.outbox,
                        grading=b.queue, **kw)


def _client(store) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=build_app(store, contract="v2", keys=KEYS)),
                             base_url="http://orch")


async def _evaluating(store: SessionStore, clock: FakeClock, *sids: str) -> None:
    """Each id an oa session that ended with both problems submitted; one sweep after the judge window queues the
    first grading job of each (state ``evaluating``)."""
    for sid in sids:
        await store.create_v2(make_spec("oa", session_id=sid))
        for event in ({"type": "candidate_joined"}, {"type": "precheck_result", "passed": True, "consent": True},
                      {"type": "part_submitted", "part": "quiz"},
                      {"type": "part_submitted", "part": "coding", "problem_index": 0},
                      {"type": "part_submitted", "part": "coding", "problem_index": 1}):
            await store.send(sid, event, caller="backend")
    clock.advance(JUDGE_WAIT)
    await store.sweep_due()


async def _grade(store: SessionStore, clock: FakeClock, n: int = 1) -> None:
    loop = GraderLoop(store.grading, store, MockInspector, SETTINGS, clock=clock)
    assert await loop.run_once() == n
    await asyncio.wait_for(loop.settle(), WAIT_S)


async def _completed(store: SessionStore, clock: FakeClock, sid: str) -> None:
    await _evaluating(store, clock, sid)
    await _grade(store, clock)
    assert await state_of(store, sid) == "completed"


async def _canceled(store: SessionStore, sid: str) -> None:
    await store.create_v2(make_spec(session_id=sid))
    view = await store.send(sid, {"type": "hr_decision", "choice": "cancel", "actor": "hr:u1"}, caller="backend")
    assert view.state == "canceled"


async def _failed(store: SessionStore, clock: FakeClock, sid: str) -> None:
    await _evaluating(store, clock, sid)
    job = grading_job(await ctx_of(store, sid))
    await store.send(sid, {"type": "evaluation_failed", "job_id": job.job_id, "evidence_version": 1,
                           "error": "timeout"}, caller="job")
    assert await state_of(store, sid) == "failed"


def _grading_ids(b: Backends, sid: str) -> list[str]:
    if hasattr(b.queue, "rows"):
        return [r.job_id for r in b.queue.rows() if r.session_id == sid]
    with b.queue._pool.connection() as conn:  # Postgres: the queue has no listing
        rows = conn.execute(f"SELECT job_id FROM {b.queue._t} WHERE session_id = %s", (sid,)).fetchall()
    return [r["job_id"] for r in rows]


def _traces(store: SessionStore, b: Backends, sid: str) -> dict[str, object]:
    """Everything the stores and the store's memory still hold for ``sid`` (empty when nothing is left)."""
    left: dict[str, object] = {
        "checkpoint": b.saver.get_tuple({"configurable": {"thread_id": sid}}) is not None,
        "open": [r for r in b.registry.open_rows() if r.session_id == sid],
        "finished": [s for s in b.registry.finished_before(FOREVER, 10_000) if s == sid],
        "webhooks": b.outbox.high_water(sid),
        "dead": b.outbox.dead(sid),
        "grading": _grading_ids(b, sid),
        # kept on purpose per id ever seen: the lock, and the delete count a waiting worker call checks (M1)
        "memory": sorted(name for name, value in vars(store).items() if name not in ("_locks", "_purges")
                         and isinstance(value, (dict, set)) and any(sid in str(k) for k in value)),
        "jobs": sorted(store.jobs._running.get(sid, {})),
    }
    return {k: v for k, v in left.items() if v}


# ----- the route ------------------------------------------------------------------------------------------


async def test_delete_then_404(tmp_path):
    b = _memory()
    store = _store(b, tmp_path)
    sid = "s-done"
    await _completed(store, b.clock, sid)
    b.registry.save_reply(sid, "e-1", {"state": "completed"})
    report_file = tmp_path / f"{sid}.json"
    report_file.write_text("{}", encoding="utf-8")  # the v1 report file ``_write_report`` leaves, when it wrote one
    assert _traces(store, b, sid)  # there is something to delete
    async with _client(store) as c:
        r = await c.delete(f"/sessions/{sid}", headers=HB)
        assert r.status_code == 200 and r.json() == {"session_id": sid, "deleted": True}
        for path in ("", "/report", "/evidence", "/vocabulary"):
            r = await c.get(f"/sessions/{sid}{path}", headers=HB)
            assert r.status_code == 404, path
        assert (await c.get(f"/sessions/{sid}", headers=HW)).status_code == 404  # the worker's keepalive too
        r = await c.post(f"/sessions/{sid}/events", json={"type": "tick"}, headers=HW)
        assert r.status_code == 404
        assert (await c.delete(f"/sessions/{sid}", headers=HB)).status_code == 404  # twice: unknown now
    assert _traces(store, b, sid) == {}
    assert not report_file.exists()


async def test_a_v2_report_is_never_written_to_a_file(tmp_path):
    """Final review M4: the v1 report file holds grader rationales and candidate quotes, and nothing in v2 reads it;
    the v2 report lives in the ctx (``GET .../report``) only."""
    b = _memory()
    store = _store(b, tmp_path)
    sid = "s-file"
    await _completed(store, b.clock, sid)
    await store.send(sid, {"type": "tick"}, caller="backend")  # a later view of the completed session
    assert (await store.report(sid)).session_id == sid
    assert list(tmp_path.glob("*.json")) == []


async def test_delete_needs_the_backend_key(tmp_path):
    b = _memory()
    store = _store(b, tmp_path)
    await _canceled(store, "s-c")
    async with _client(store) as c:
        assert (await c.delete("/sessions/s-c", headers=HW)).status_code == 403
        assert (await c.delete("/sessions/s-c", headers={"X-Contract-Version": "2.0"})).status_code == 401
        assert (await c.delete("/sessions/s-c", headers={"X-Service-Key": "be-secret"})).status_code == 400
        assert (await c.get("/sessions/s-c", headers=HB)).json()["state"] == "canceled"  # none of them deleted it


@pytest.mark.parametrize("make", ["scheduled", "evaluating"])
async def test_delete_running_session_is_409(tmp_path, make):
    b = _memory()
    store = _store(b, tmp_path)
    if make == "scheduled":
        await store.create_v2(make_spec(session_id="s-run"))
    else:
        await _evaluating(store, b.clock, "s-run")
    before = _traces(store, b, "s-run")
    before.pop("memory")  # the open-session cache may fill again while the refused call looks at the session
    assert before
    async with _client(store) as c:
        assert (await c.delete("/sessions/s-run", headers=HB)).status_code == 409
        assert (await c.get("/sessions/s-run", headers=HB)).json()["state"] == make  # still there, still working
    after = _traces(store, b, "s-run")
    after.pop("memory")
    assert after == before  # nothing was removed


async def test_delete_removes_queued_grading_and_webhooks(backends, tmp_path):
    b, p = backends, backends.prefix
    store = _store(b, tmp_path)
    done, other = p + "s-done", p + "s-other"
    await _completed(store, b.clock, done)
    await _evaluating(store, b.clock, other)  # a running session next to it: must stay whole
    # a rescore queues a regrade (priority 1) while the session stays completed; one webhook gave up (dead-letter)
    await store.send(done, {"type": "hr_decision", "choice": "rescore", "actor": "hr:u1"}, caller="backend")
    victim = next(r for r in b.outbox.due(FOREVER, 1000) if r.session_id == done)
    b.outbox.to_dead(done, victim.seq, "http_400", b.clock())
    b.registry.save_reply(done, "e-1", {"state": "completed"})
    mine = _traces(store, b, done)
    assert {"checkpoint", "webhooks", "dead", "finished", "memory"} <= set(mine)
    assert len(mine["grading"]) == 2  # the first job (graded) and the regrade (queued)
    keep = _traces(store, b, other)
    assert {"checkpoint", "webhooks", "open", "grading"} <= set(keep)

    counts = await store.delete(done)

    assert _traces(store, b, done) == {}
    assert b.registry.get_reply(done, "e-1") is None
    assert counts["grading"] == 2 and counts["webhooks"] >= 2 and counts["registry"] >= 2  # rows, not ids
    assert _traces(store, b, other) == keep  # another session's rows are untouched
    with pytest.raises(KeyError):
        await store.get(done)


async def test_delete_clears_the_memory_kept_per_session(tmp_path):
    b = _memory()
    store = _store(b, tmp_path)
    await _canceled(store, "s-c")
    # state the store keeps per id while it works: all of it must go with the session
    store._outbox["s-c"] = [{"type": "say"}]
    store._held["s-c"], store._held_at["s-c"], store._held_asr["s-c"] = ["x"], 1.0, [{}]
    store._sweep_failures.update({"s-c": 1, "sync:s-c": 1, "grade:s-c": 1, "index:s-c": 1, "reindex:s-c": 1})
    store._unindexed.add("s-c")
    store._unsynced.add("s-c")
    store._ungraded.add("s-c")
    store._queued["s-c"] = "s-c:j1"
    store._turn_jobs["s-c"] = "s-c:j2"
    moved = store._turn_moved["s-c"] = asyncio.Event()
    assert _traces(store, b, "s-c")["memory"]
    await store.delete("s-c")
    assert _traces(store, b, "s-c") == {}
    assert moved.is_set()  # a worker call still waiting on this session wakes up, finds nothing, and ends


async def test_a_worker_waiting_for_its_turn_saves_no_reply_after_the_session_is_deleted(clock, tmp_path):
    """The race of a worker call that waits outside the lock for its AI turn while the turn fails (the session is
    ``failed``) and the BE deletes the session."""
    gate = GatedInterview()
    store = gated_store(gate, clock, tmp_path)
    try:
        await _to_qa(store, gate=gate)
        gate.release.clear()
        waiter = asyncio.create_task(store.send(RUN_SID, spoke("em dung index", 1), caller="worker"))
        await gate.wait_entered()  # the worker's call now waits for its AI turn, outside the lock
        lock = store._lock(RUN_SID)
        await lock.acquire()
        job = (await store._ctx(await store._open(RUN_SID))).pending_jobs[0]
        fail = asyncio.create_task(store.send(
            RUN_SID, {"type": "agent_failed", "agent": "interview", "error": "boom", "job_id": job.job_id},
            caller="job"))
        await asyncio.sleep(0)  # queued on the lock, first
        delete = asyncio.create_task(store.delete(RUN_SID))
        await asyncio.sleep(0)  # queued second; the waiter wakes (and queues third) once the failure is applied
        lock.release()
        assert (await asyncio.wait_for(fail, BOUND)).state == "failed"
        await asyncio.wait_for(delete, BOUND)
        with pytest.raises(KeyError):
            await asyncio.wait_for(waiter, BOUND)  # a clean "no such session", not a crash on its own bookkeeping
    finally:
        gate.release.set()
    assert store.registry.get_reply(RUN_SID, "w-1") is None  # no reply came back to life
    assert store._waiting == {} and not store.registry.finished_before(FOREVER, 1000)
    assert [r for r in store.registry.open_rows() if r.session_id == RUN_SID] == []
    with pytest.raises(KeyError):
        await store.get(RUN_SID)


async def test_delete_while_a_regrade_runs_leaves_nothing_behind(tmp_path, caplog):
    b = _memory()
    store = _store(b, tmp_path)
    await _completed(store, b.clock, "s-done")
    await store.send("s-done", {"type": "hr_decision", "choice": "rescore", "actor": "hr:u1"}, caller="backend")
    inspector = GatedInspector()
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=b.clock)
    assert await loop.run_once() == 1
    await started(inspector, 1)  # the regrade is inside the Inspector call
    with caplog.at_level(logging.WARNING):
        await store.delete("s-done")
        inspector.release.set()  # its answer arrives after the delete: nobody is left to take it
        await asyncio.wait_for(loop.settle(), WAIT_S)
        await loop.drain_threads()
    assert _traces(store, b, "s-done") == {}  # the late answer re-created nothing
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_job_runner_cancel_stops_the_jobs_of_one_session():
    release = threading.Event()
    entered = threading.Event()

    class Slow:
        def run_job(self, ctx, job):
            entered.set()
            release.wait(WAIT_S)
            return []

    async def send(*args, **kwargs):
        raise AssertionError("a cancelled job must not apply a result")

    runner = JobRunner(lambda sid: Slow(), send, workers=1)
    job = SlowJob(job_id="s-1:j1", kind="agent_turn", trigger="x", evidence_version=None, issued_at=V2_T0)
    task = runner.start("s-1", job, SimpleNamespace())
    assert await asyncio.to_thread(entered.wait, WAIT_S)
    assert runner.cancel("s-1") == 1
    assert runner.running("s-1") == set() and "s-1" not in runner._running
    release.set()
    await asyncio.wait([task], timeout=WAIT_S)
    assert task.cancelled()
    assert runner.cancel("s-1") == 0
    await runner.close()


# ----- retention ------------------------------------------------------------------------------------------


async def test_retention_sweep_deletes_old_finished_sessions(tmp_path):
    b = _memory()
    clock = b.clock
    store = _store(b, tmp_path, retention_days=30)
    await _canceled(store, "s-a")  # the registry drops the row of a canceled session: finished_sessions remembers it
    a_at = clock()
    await _failed(store, clock, "s-f")  # a failed one keeps its open row (HR may rescore it)
    f_at = clock()
    await store.create_v2(make_spec(session_id="s-run"))  # still scheduled: never old enough
    clock.t = a_at + 10 * DAY
    await _canceled(store, "s-b")
    assert [r.session_id for r in b.registry.open_rows() if r.session_id == "s-f"] == ["s-f"]

    clock.t = a_at + 30 * DAY - 1
    assert await store.sweep_retention() == 0  # one second short of 30 days
    assert _traces(store, b, "s-a") and _traces(store, b, "s-f")

    clock.t = a_at + 30 * DAY
    assert await store.sweep_retention() == 1  # a is 30 days old now; f finished a little later
    assert _traces(store, b, "s-a") == {} and _traces(store, b, "s-f")
    assert (await store.get("s-b")).state == "canceled" and (await store.get("s-run")).state == "scheduled"
    assert await store.sweep_retention() == 0

    clock.t = f_at + 30 * DAY
    assert await store.sweep_retention() == 1  # f; b (10 days after a) is not yet 30 days old
    assert _traces(store, b, "s-f") == {} and _traces(store, b, "s-b")

    clock.t = a_at + 40 * DAY
    assert await store.sweep_retention() == 1  # b
    assert _traces(store, b, "s-b") == {}
    clock.advance(365 * DAY)
    assert await store.sweep_retention() == 0 and (await store.get("s-run")).state == "scheduled"


async def test_retention_period_is_the_store_setting(tmp_path):
    b = _memory()
    store = _store(b, tmp_path, retention_days=2)
    await _canceled(store, "s-a")
    b.clock.advance(2 * DAY - 1)
    assert await store.sweep_retention() == 0
    b.clock.advance(1)
    assert await store.sweep_retention() == 1
    assert _store(_memory(), tmp_path)._retention_s == 30 * DAY  # the default


async def test_retention_leaves_a_session_that_is_not_finished_any_more(tmp_path):
    b = _memory()
    store = _store(b, tmp_path)
    await _failed(store, b.clock, "s-f")
    await store.send("s-f", {"type": "hr_decision", "choice": "rescore", "actor": "hr:u1"}, caller="backend")
    assert await state_of(store, "s-f") == "evaluating"
    assert b.registry.finished_before(FOREVER, 10) == []  # the store cleared the mark when the state left "failed"
    b.registry.mark_finished("s-f", "failed", b.clock() - 90 * DAY)  # a stale mark (a restart forgot to clear it)
    assert await store.sweep_retention() == 0
    assert (await store.get("s-f")).state == "evaluating"
    assert b.registry.finished_before(FOREVER, 10) == []  # and the sweep dropped the stale mark


async def test_retention_cleans_what_a_half_done_delete_left(backends, tmp_path):
    b, p = backends, backends.prefix
    store = _store(b, tmp_path)
    sid = p + "s-half"
    await _canceled(store, sid)
    b.registry.save_reply(sid, "e-1", {"state": "canceled"})
    b.saver.delete_thread(sid)  # a crash after the checkpoint went and before the rest
    store._sessions.pop(sid, None)
    store._views.pop(sid, None)
    assert _traces(store, b, sid)
    b.clock.advance(31 * DAY)
    assert await store.sweep_retention() == 1
    assert _traces(store, b, sid) == {}
    assert b.registry.get_reply(sid, "e-1") is None


async def test_retention_failure_is_logged_with_ids_only_and_tried_again(tmp_path, caplog):
    class Flaky(MemoryOutbox):
        fail = True

        def purge(self, session_id):
            if self.fail:
                raise ConnectionError("db down s3cr3t")
            return super().purge(session_id)

    b = _memory()._replace(outbox=Flaky())
    store = _store(b, tmp_path)
    await _canceled(store, "s-a")
    b.clock.advance(31 * DAY)
    with caplog.at_level(logging.INFO):
        assert await store.sweep_retention() == 0  # the outbox is down: the session stays whole, the sweep goes on
    assert "s-a" in caplog.text and "ConnectionError" in caplog.text and "s3cr3t" not in caplog.text
    assert (await store.get("s-a")).state == "canceled"
    b.outbox.fail = False
    assert await store.sweep_retention() == 1 and _traces(store, b, "s-a") == {}


async def test_sweeper_runs_the_retention_round_about_every_hour():
    calls = SimpleNamespace(due=0, retention=0)
    now = SimpleNamespace(t=-1000.0)

    class Fake:
        async def reopen(self):
            return 0

        async def sweep_due(self):
            calls.due += 1
            return SimpleNamespace(ticked=0, worker_lost=0)

        async def sweep_retention(self):
            calls.retention += 1
            if calls.retention == 1:
                raise ConnectionError("db down")  # a failing round must not end the sweeper
            return 0

    def clock():
        now.t += 1000.0  # each round is 1000 s on the sweeper's clock
        return now.t

    task = asyncio.create_task(serve._sweeper(Fake(), sweep_s=0, retention_s=3600.0, clock=clock))
    for _ in range(1000):
        if calls.due >= 8:
            break
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert calls.due >= 8 and calls.retention == 2  # rounds at 0 s and at 4000 s, not every round


def test_retention_days_setting():
    assert retention_days({}) == 30 and retention_days({"ORCH_RETENTION_DAYS": " "}) == 30
    assert retention_days({"ORCH_RETENTION_DAYS": "7"}) == 7
    for bad in ("0", "-3", "abc", "1.5", "inf"):
        with pytest.raises(ValueError, match="ORCH_RETENTION_DAYS"):
            retention_days({"ORCH_RETENTION_DAYS": bad})


# ----- the stores -----------------------------------------------------------------------------------------


def _hook(sid: str, seq: int) -> dict:
    return {"event_id": f"{sid}-{seq}", "seq": seq, "type": "session.state_changed", "session_id": sid,
            "application_id": "app-1", "ts": "2026-11-17T00:00:00Z", "data": {"state": "in_qa", "n": seq}}


def test_registry_finished_marks(backends):
    r, p = backends.registry, backends.prefix
    r.mark_finished(p + "a", "canceled", 100.0)
    r.mark_finished(p + "b", "failed", 50.0)
    r.mark_finished(p + "c", "completed", 200.0)

    def mine(cutoff):
        return [s[len(p):] for s in r.finished_before(cutoff, 1000) if s.startswith(p)]

    assert mine(100.0) == ["b", "a"]  # oldest first; the cutoff itself counts
    assert mine(99.0) == ["b"] and mine(49.0) == []
    r.mark_finished(p + "a", "canceled", 999.0)  # same state again: the first finish time stays
    assert mine(100.0) == ["b", "a"]
    r.mark_finished(p + "a", "failed", 300.0)  # a different finished state is a new finish
    assert mine(FOREVER) == ["b", "c", "a"]
    assert r.finished_before(FOREVER, 1) != [] and len(r.finished_before(FOREVER, 1)) == 1  # the limit holds
    r.clear_finished(p + "b")
    r.clear_finished(p + "never-there")  # nothing to clear: not an error
    assert mine(FOREVER) == ["c", "a"]


def test_registry_purge_removes_every_row_of_one_session(backends):
    r, p = backends.registry, backends.prefix
    for name in ("a", "b"):
        r.upsert_open(p + name, "failed", None, "oa")
        r.save_reply(p + name, "e-1", {"n": 1})
        r.save_reply(p + name, "e-2", {"n": 2})
        r.mark_finished(p + name, "failed", 1.0)
    assert r.purge(p + "a") == 4  # open row + two replies + finished mark
    assert r.purge(p + "a") == 0  # again: nothing left, not an error
    assert [x.session_id for x in r.open_rows() if x.session_id.startswith(p)] == [p + "b"]
    assert r.get_reply(p + "a", "e-1") is None and r.get_reply(p + "b", "e-2") == {"n": 2}
    assert [s for s in r.finished_before(FOREVER, 1000) if s.startswith(p)] == [p + "b"]


def test_outbox_purge_removes_queue_and_dead_letter_of_one_session(backends):
    o, p = backends.outbox, backends.prefix
    a, b = p + "a", p + "b"
    o.enqueue([_hook(a, 1), _hook(a, 2), _hook(a, 3), _hook(b, 1)], now=0)
    o.mark_sent(a, 1, 1.0)
    o.to_dead(a, 2, "http_400", 2.0)
    assert o.high_water(a) == 3 and len(o.dead(a)) == 1
    assert o.purge(a) == 3  # a sent row, a pending one and a dead-letter row
    assert o.purge(a) == 0
    assert o.high_water(a) == 0 and o.dead(a) == []
    assert [(r.session_id, r.seq) for r in o.due(10.0, 1000) if r.session_id.startswith(p)] == [(b, 1)]
    # a sender that was mid-delivery answers late: nothing comes back to life
    o.mark_sent(a, 3, 5.0)
    o.mark_retry(a, 3, 1, 9.0, 5.0)
    o.to_dead(a, 3, "expired", 5.0)
    assert o.high_water(a) == 0 and o.dead(a) == []


def test_to_dead_and_purge_in_two_connections_leave_no_dead_row(backends):
    """A sender giving up on a webhook (``to_dead``) while the session is purged: whichever statement comes first,
    no dead-letter row (it holds the webhook body) survives. The sender's transaction stays open until ``purge`` is
    seen waiting on the row lock, so the interleaving is the one that used to leave a dead row behind."""
    o, p = backends.outbox, backends.prefix
    if not isinstance(o, PostgresOutbox):
        pytest.skip("Postgres only: it is about row locks")
    a = p + "a"
    o.enqueue([_hook(a, 1)], now=0)
    purged = []
    with o._pool.connection() as sender, o._pool.connection() as watcher:
        with sender.transaction():
            sender.execute(TO_DEAD_SQL, (a, 1, "http_400", 5.0))  # the row is locked and moved, not committed yet
            thread = threading.Thread(target=lambda: purged.append(o.purge(a)))
            thread.start()
            for _ in range(250):  # bounded: wait until purge is blocked on the sender's row lock
                waiting = watcher.execute("SELECT count(*) AS n FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                                          "AND datname = current_database()").fetchone()["n"]
                if waiting:
                    break
                time.sleep(0.02)
            assert waiting and thread.is_alive(), "purge did not wait for the sender's row lock"
        thread.join(10)
    assert not thread.is_alive() and purged
    assert o.dead(a) == [] and o.high_water(a) == 0


def test_grading_purge_removes_every_job_of_one_session(backends):
    q, p, clock = backends.queue, backends.prefix, backends.clock

    def put(name: str, n: int, version: int) -> str:
        sid = p + name
        job = SlowJob(job_id=f"{sid}:j{n}", kind="evaluation", trigger="first", evidence_version=version,
                      issued_at=V2_T0)
        q.enqueue(job, build_evidence(v2_ctx(make_spec("oa", session_id=sid)), version), 0)
        return job.job_id

    first = put("a", 1, 1)
    second = put("a", 2, 2)
    other = put("b", 1, 1)
    (running,) = q.claim(1, clock())  # one of them is being graded right now
    assert running.job_id in (first, second, other)
    assert q.purge(p + "a") == 2  # the superseded row and the running one
    assert q.purge(p + "a") == 0
    # the grader's late answers about a purged job are no-ops
    q.finish(first)
    q.fail(second, "timeout", clock() + 30)
    q.release(second)
    rest = [j.job_id for j in q.claim(10, clock() + 10 * SETTINGS.lease_s) if j.session_id.startswith(p)]
    assert rest == [other]
