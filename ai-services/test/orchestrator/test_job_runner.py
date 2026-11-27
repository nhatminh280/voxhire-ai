"""v2 AI-turn jobs run outside the session lock (``JobRunner``); a worker call waits for its job outside the lock;
``GET`` serves the latest view without the lock.

The interview port is gated by ``threading.Event``s: a test decides when the "LLM" returns, never sleeps to
wait for an interleaving. Every await that could hang has a small ``asyncio.wait_for`` bound as a safety net.
"""

import asyncio
import logging
import threading
import time

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import AgentReply, InterviewContext
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.adapters.mock.interview import MockInterview
from app.orchestrator.api.auth import ServiceKeys
from app.orchestrator.api.errors import BadRequest
from app.orchestrator.config import JobSettings, job_settings
from app.orchestrator.serve import build_app
from app.orchestrator.store.sessions import SessionStore
from test.orchestrator.factories import RULES, V2_T0, FakeClock, make_spec

SPEC = make_spec()  # screening / ai
SID = SPEC.session_id
JOINED = {"type": "candidate_joined", "event_id": "j-1"}
PRECHECK = {"type": "precheck_result", "passed": True, "consent": True, "event_id": "p-1"}
TICK = {"type": "tick"}
BOUND = 5.0  # safety net for an await that must finish (seconds); never the thing a test waits for


def spoke(text: str, n: int) -> dict:
    return {"type": "candidate_spoke", "text": text, "event_id": f"w-{n}"}


class GatedInterview:
    """The mock interview agent behind a gate: ``next_turn`` signals ``entered`` and returns only once ``release``
    is set. ``calls``: the triggers asked for, in order."""

    def __init__(self) -> None:
        self.inner = MockInterview()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls: list[str] = []

    def next_turn(self, ctx: InterviewContext, trigger: str) -> AgentReply:
        self.calls.append(trigger)
        self.entered.set()
        if not self.release.wait(BOUND):
            raise TimeoutError("gate never opened")
        return self.inner.next_turn(ctx, trigger)

    async def wait_entered(self) -> None:
        assert await asyncio.to_thread(self.entered.wait, BOUND), "the job never reached the port"
        self.entered.clear()


@pytest.fixture
def clock():
    return FakeClock(V2_T0)


@pytest.fixture
def gate():
    g = GatedInterview()
    yield g
    g.release.set()  # never leave a pool thread blocked


def gated_store(gate, clock, tmp_path, reply_wait_s: float = BOUND, **kw) -> SessionStore:
    def ports():
        p = mock_ports()
        p.interview = gate
        return p

    return SessionStore(ports, MemorySaver(), clock, report_dir=tmp_path,
                        jobs=JobSettings(llm_workers=4, reply_wait_s=reply_wait_s), **kw)


async def _to_qa(store, sid=SID, spec=SPEC, gate=None):
    """Create, join and pass the device check (backend); the opening question's job is started. With a ``gate`` the
    test lets that job return and the opening question lands in the mailbox, which the worker's tick drains."""
    await store.create_v2(spec)
    await store.send(sid, JOINED, caller="worker")
    await store.send(sid, PRECHECK, caller="backend")
    if gate is not None:
        await gate.wait_entered()
        gate.release.set()
    await asyncio.wait_for(store.jobs.settle(sid), BOUND)
    view = await store.send(sid, TICK, caller="worker")
    assert view.state == "in_qa" and any("say" in a for a in view.actions)
    return view


async def _ctx(store, sid=SID):
    return await store._ctx(await store._open(sid))


async def _candidate_lines(store, sid=SID):
    return [t.content for t in (await _ctx(store, sid)).transcript.turns if t.role == "candidate"]


async def test_get_answers_while_the_agent_job_runs(gate, clock, tmp_path):
    store = gated_store(gate, clock, tmp_path)
    await _to_qa(store, gate=gate)
    gate.release.clear()
    reply = asyncio.create_task(store.send(SID, spoke("em dung index", 1), caller="worker"))
    await gate.wait_entered()  # the worker's call is now waiting for the job
    started = time.perf_counter()
    view = await asyncio.wait_for(store.get(SID, caller="worker"), BOUND)
    assert time.perf_counter() - started < 1.0  # loose on purpose (a loaded gate box); the lock check below is the proof
    assert view.state == "in_qa" and view.actions == [] and not reply.done()
    async with store._lock(SID):  # even a step holding the lock does not hold a GET
        assert (await asyncio.wait_for(store.get(SID), BOUND)).state == "in_qa"
    gate.release.set()
    assert any("say" in a for a in (await asyncio.wait_for(reply, BOUND)).actions)


async def test_get_serves_the_view_of_the_last_call(gate, clock, tmp_path):
    """The snapshot follows every create / send, and a session not seen since a restart is read once from the
    checkpoint."""
    store = gated_store(gate, clock, tmp_path)
    assert (await store.create_v2(SPEC)).state == "scheduled"
    assert (await store.get(SID)).state == "scheduled"
    await store.send(SID, JOINED, caller="worker")
    first = await store.get(SID)
    assert (first.state, first.actions, first.rejected, first.created) == ("precheck", [], [], False)
    reborn = SessionStore(mock_ports, store._checkpointer, clock, report_dir=tmp_path)
    assert (await reborn.get(SID)) == first
    with pytest.raises(KeyError):
        await reborn.get("nope-1")


async def test_worker_get_is_still_a_sighting_without_the_lock(gate, clock, tmp_path):
    """F1: a worker-key GET restarts the worker-lost watch, also while a step holds the lock."""
    store = gated_store(gate, clock, tmp_path)
    await _to_qa(store, gate=gate)
    clock.advance(10)
    async with store._lock(SID):
        await asyncio.wait_for(store.get(SID, caller="worker"), BOUND)
        assert store._watch[SID].last_at == clock() and store._watch[SID].stage == 0
        await store.get(SID, caller="backend")
    clock.advance(10)
    await store.get(SID, caller="backend")
    assert store._watch[SID].last_at == clock() - 10  # a backend GET is no sighting


async def test_other_session_events_pass_while_one_job_runs(gate, clock, tmp_path):
    other = make_spec(session_id="s-other")
    gated: list[bool] = [True]

    def ports():  # the first session's interview port is gated, the second's is the plain mock
        p = mock_ports()
        if gated.pop() if gated else False:
            p.interview = gate
        return p

    store = SessionStore(ports, MemorySaver(), clock, report_dir=tmp_path, jobs=JobSettings(llm_workers=4))
    await store.create_v2(SPEC)
    await store.send(SID, JOINED, caller="worker")
    await store.send(SID, PRECHECK, caller="backend")  # the opening question of SID blocks in the port
    await gate.wait_entered()
    view = await asyncio.wait_for(_to_qa(store, other.session_id, other), BOUND)
    assert view.state == "in_qa"
    answered = await asyncio.wait_for(store.send(other.session_id, spoke("em dung index", 1), caller="worker"), BOUND)
    assert any("say" in a for a in answered.actions)
    assert (await _ctx(store)).pending_jobs  # SID's job is still out
    gate.release.set()
    await asyncio.wait_for(store.jobs.settle(SID), BOUND)
    assert (await _ctx(store)).pending_jobs == []


async def test_worker_gets_the_say_in_the_same_reply_when_the_job_is_fast(gate, clock, tmp_path):
    store = gated_store(gate, clock, tmp_path)
    await _to_qa(store, gate=gate)
    asked = (await _ctx(store)).transcript.turns[-1].content
    gate.release.clear()
    reply = asyncio.create_task(store.send(SID, spoke("em dung index", 1), caller="worker"))
    await gate.wait_entered()
    await asyncio.wait_for(store._lock(SID).acquire(), BOUND)  # it waits for the job outside the lock
    store._lock(SID).release()
    assert not reply.done()
    gate.release.set()
    view = await asyncio.wait_for(reply, BOUND)
    ctx = await _ctx(store)
    says = [a["say"] for a in view.actions if "say" in a]
    assert says == [ctx.transcript.turns[-1].content] and says != [asked]
    assert ctx.pending_jobs == [] and store._outbox.get(SID, []) == []
    again = await store.send(SID, spoke("em dung index", 1), caller="worker")  # the saved reply has the say too
    assert again.duplicate and again.actions == view.actions


async def test_slow_job_reply_comes_through_the_mailbox_on_the_next_call(gate, clock, tmp_path):
    store = gated_store(gate, clock, tmp_path, reply_wait_s=0.05)
    await _to_qa(store, gate=gate)
    gate.release.clear()
    view = await asyncio.wait_for(store.send(SID, spoke("em dung index", 1), caller="worker"), BOUND)
    assert view.actions == [] and (await _ctx(store)).pending_jobs  # waited ORCH_REPLY_WAIT_S, nothing yet
    gate.release.set()
    await asyncio.wait_for(store.jobs.settle(SID), BOUND)
    nxt = await store.send(SID, TICK, caller="worker")
    says = [a["say"] for a in nxt.actions if "say" in a]
    assert says == [(await _ctx(store)).transcript.turns[-1].content]


async def test_tick_of_the_same_session_is_not_blocked_by_its_job(gate, clock, tmp_path):
    store = gated_store(gate, clock, tmp_path)
    await _to_qa(store, gate=gate)
    gate.release.clear()
    reply = asyncio.create_task(store.send(SID, spoke("em dung index", 1), caller="worker"))
    await gate.wait_entered()
    clock.advance(1)
    tick = await asyncio.wait_for(store.send(SID, TICK, caller="worker"), BOUND)
    backend = await asyncio.wait_for(store.send(SID, TICK, caller="backend"), BOUND)
    assert tick.state == backend.state == "in_qa" and not reply.done()
    gate.release.set()
    assert any("say" in a for a in (await asyncio.wait_for(reply, BOUND)).actions)


def test_job_caller_cannot_be_used_over_http(gate, clock, tmp_path):
    """No HTTP caller can send a job's result: ``agent_turn`` / ``agent_failed`` with the pending job's id are 422
    for both keys, and nothing is applied."""
    store = gated_store(gate, clock, tmp_path)
    keys = ServiceKeys(backend="be-secret", worker="wk-secret")
    be = {"X-Contract-Version": "2.0", "X-Service-Key": "be-secret"}
    wk = {**be, "X-Service-Key": "wk-secret"}
    job_id = f"{SID}:j1"
    with TestClient(build_app(store, contract="v2", keys=keys, sweep=False)) as client:
        assert client.post("/sessions", json=SPEC.model_dump(mode="json"), headers=be).status_code == 200
        assert client.post(f"/sessions/{SID}/events", json=JOINED, headers=wk).status_code == 200
        assert client.post(f"/sessions/{SID}/events", json=PRECHECK, headers=be).status_code == 200
        assert gate.entered.wait(BOUND)  # the job is out: a forged result would match its id
        for headers in (be, wk):
            for body in FORGED:
                r = client.post(f"/sessions/{SID}/events", json=body, headers=headers)
                assert r.status_code == 422, (headers["X-Service-Key"], body["type"])
        ctx = store._sessions[SID].ctx
        assert [j.job_id for j in ctx.pending_jobs] == [job_id]  # nothing forged applied
        assert "Cau gia?" not in [t.content for t in ctx.transcript.turns]
        gate.release.set()


FORGED = [{"type": "agent_turn", "event_id": "x-1", "trigger": "qa_start", "text": "Cau gia?", "job_id": f"{SID}:j1"},
          {"type": "agent_failed", "event_id": "x-2", "agent": "interview", "error": "x", "job_id": f"{SID}:j1"}]


async def test_only_the_job_caller_carries_a_job_id(gate, clock, tmp_path):
    store = gated_store(gate, clock, tmp_path)
    await store.create_v2(SPEC)
    await store.send(SID, JOINED, caller="worker")
    await store.send(SID, PRECHECK, caller="backend")
    await gate.wait_entered()
    for caller in ("worker", "backend", "sweeper", None):
        with pytest.raises(BadRequest):
            await store.send(SID, FORGED[1], caller=caller)
    for body in ({"type": "agent_failed", "agent": "interview", "error": "x"}, {"type": "tick", "job_id": "x"},
                 {"type": "candidate_spoke", "text": "x"}):
        with pytest.raises(BadRequest):
            await store.send(SID, body, caller="job")
    assert [j.job_id for j in (await _ctx(store)).pending_jobs] == [f"{SID}:j1"]
    gate.release.set()
    await asyncio.wait_for(store.jobs.settle(SID), BOUND)


async def test_held_line_rule_still_holds_with_jobs(gate, clock, tmp_path):
    """I1: the opening question comes from a backend event, so it reaches the worker through the mailbox. A
    candidate line that arrives while it is being made, or while it waits in the mailbox, is held and becomes the
    start of the next line."""
    store = gated_store(gate, clock, tmp_path)
    await store.create_v2(SPEC)
    await store.send(SID, JOINED, caller="worker")
    await store.send(SID, PRECHECK, caller="backend")
    await gate.wait_entered()
    early = await store.send(SID, spoke("alo", 1), caller="worker")  # the question is still being made
    assert early.state == "in_qa" and "alo" not in " ".join(await _candidate_lines(store))
    gate.release.set()
    await asyncio.wait_for(store.jobs.settle(SID), BOUND)
    queued = await store.send(SID, spoke("em nghe", 2), caller="worker")  # the question waits in the mailbox
    assert any("say" in a for a in queued.actions)  # the held call hands the question over
    assert await _candidate_lines(store) == []
    answered = await asyncio.wait_for(store.send(SID, spoke("em dung index", 3), caller="worker"), BOUND)
    assert await _candidate_lines(store) == ["alo em nghe em dung index"]
    assert any("say" in a for a in answered.actions)


async def test_job_result_is_stamped_at_apply_time(gate, clock, tmp_path):
    store = gated_store(gate, clock, tmp_path)
    await _to_qa(store, gate=gate)
    gate.release.clear()
    reply = asyncio.create_task(store.send(SID, spoke("em dung index", 1), caller="worker"))
    await gate.wait_entered()
    answered_at = (await _ctx(store)).transcript.turns[-1].ts
    clock.advance(7)  # the "LLM" took 7 s
    gate.release.set()
    await asyncio.wait_for(reply, BOUND)
    ctx = await _ctx(store)
    assert ctx.transcript.turns[-1].role == "agent" and ctx.transcript.turns[-1].ts == answered_at + 7 == clock()
    assert ctx.silence_due == clock() + RULES.qa_silence_s  # the silence counts from when the line was said


async def test_rejoin_after_a_dropped_turn_job_asks_again(gate, clock, tmp_path):
    """The candidate answered and left before the reply was made: the job is dropped and its reply refused; the
    rejoin asks for the reply again (I32, as v1 does for a reply dropped as stale), so the session is not silent."""
    store = gated_store(gate, clock, tmp_path)
    await _to_qa(store, gate=gate)
    gate.release.clear()
    answer = asyncio.create_task(store.send(SID, spoke("em dung index", 1), caller="worker"))
    await gate.wait_entered()
    clock.advance(2)
    await store.send(SID, {"type": "candidate_left", "event_id": "l-1"}, caller="worker")
    assert (await _ctx(store)).pending_jobs == []
    gate.release.set()
    assert [a for a in (await asyncio.wait_for(answer, BOUND)).actions if "say" in a] == []  # stale: never said
    ctx = await _ctx(store)
    assert ctx.state.value == "disconnected" and ctx.transcript.turns[-1].role == "candidate"
    clock.advance(10)
    back = await asyncio.wait_for(store.send(SID, {"type": "candidate_rejoined", "event_id": "r-1"},
                                             caller="worker"), BOUND)
    ctx = await _ctx(store)
    assert back.state == "in_qa" and gate.calls[-1] == "qa_answer"
    assert ctx.job_seq == 3 and ctx.pending_jobs == []
    says = [a["say"] for a in back.actions if "say" in a]
    assert len(says) == 2 and says[-1] == ctx.transcript.turns[-1].content  # the rejoin line, then the reply


class BlocksOnce(GatedInterview):
    """Only the call after ``armed = True`` waits for ``release``; every other call answers at once."""

    def __init__(self) -> None:
        super().__init__()
        self.armed = False

    def next_turn(self, ctx: InterviewContext, trigger: str) -> AgentReply:
        if not self.armed:
            self.calls.append(trigger)
            return self.inner.next_turn(ctx, trigger)
        self.armed = False
        return super().next_turn(ctx, trigger)


async def test_a_reply_does_not_wait_for_a_dropped_job(clock, tmp_path):
    """The old LLM call is still out when the candidate leaves and comes back: the job it ran for is dropped, so
    neither the answer's call nor the rejoin waits for it (only the session's current turn job is waited for)."""
    port = BlocksOnce()
    store = gated_store(port, clock, tmp_path)
    try:
        await _to_qa(store)
        port.armed = True
        answer = asyncio.create_task(store.send(SID, spoke("em dung index", 1), caller="worker"))
        await port.wait_entered()  # j2 blocks in the port and stays blocked
        clock.advance(2)
        await store.send(SID, {"type": "candidate_left", "event_id": "l-1"}, caller="worker")
        started = time.perf_counter()
        assert [a for a in (await asyncio.wait_for(answer, BOUND)).actions if "say" in a] == []
        assert time.perf_counter() - started < 1.0  # woken by the drop, not by ORCH_REPLY_WAIT_S
        clock.advance(10)
        started = time.perf_counter()
        back = await asyncio.wait_for(store.send(SID, {"type": "candidate_rejoined", "event_id": "r-1"},
                                                 caller="worker"), BOUND)
        assert time.perf_counter() - started < 1.0  # j3 answered at once; the blocked j2 is not waited for
        assert store.jobs.is_running(SID, f"{SID}:j2")  # the old call is indeed still out
        says = [a["say"] for a in back.actions if "say" in a]
        assert len(says) == 2 and says[-1] == (await _ctx(store)).transcript.turns[-1].content
    finally:
        port.release.set()
        await asyncio.wait_for(store.jobs.settle(SID), BOUND)


async def test_a_waiting_worker_is_not_taken_for_lost(gate, clock, tmp_path):
    """A worker call that waits for its job is a live worker: the sweeper's worker_lost finds it alive."""
    store = gated_store(gate, clock, tmp_path)
    await _to_qa(store, gate=gate)
    gate.release.clear()
    reply = asyncio.create_task(store.send(SID, spoke("em dung index", 1), caller="worker"))
    await gate.wait_entered()
    clock.advance(RULES.worker_lost_notice_s + 5)
    lost = await asyncio.wait_for(store.send(SID, {"type": "worker_lost", "silent_s": 20.0}, caller="sweeper"), BOUND)
    assert lost.rejected == ["worker_lost: not due"]
    gate.release.set()
    await asyncio.wait_for(reply, BOUND)
    assert store._watch[SID].last_at == clock() and store._watch[SID].stage == 0


async def test_cancelled_wait_keeps_the_actions_in_the_mailbox(gate, clock, tmp_path):
    """A worker call cancelled while it waits loses nothing: what it already took from the mailbox goes back first,
    and the job's line follows."""
    store = gated_store(gate, clock, tmp_path)
    await store.create_v2(SPEC)
    await store.send(SID, JOINED, caller="worker")
    await store.send(SID, PRECHECK, caller="backend")
    await gate.wait_entered()
    gate.release.set()
    await asyncio.wait_for(store.jobs.settle(SID), BOUND)
    queued = list(store._outbox[SID])
    gate.release.clear()
    clock.advance(RULES.qa_silence_s + 1)  # the silence nudge is an agent turn: a job
    reply = asyncio.create_task(store.send(SID, TICK, caller="worker"))
    await gate.wait_entered()
    reply.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reply
    assert store._outbox[SID] == queued
    gate.release.set()
    await asyncio.wait_for(store.jobs.settle(SID), BOUND)
    assert store._outbox[SID][:len(queued)] == queued


async def test_a_db_blip_after_the_wait_keeps_the_turn_line(gate, clock, tmp_path, monkeypatch):
    """Final review M1: once its AI turn is in, the waiting worker call reads no checkpoint to learn whether the
    session was deleted meanwhile, so a saver that fails right then cannot lose the line it was waiting for."""
    store = gated_store(gate, clock, tmp_path)
    await _to_qa(store, gate=gate)
    gate.release.clear()
    blip = threading.Event()  # set once the turn's result is applied: the next checkpoint read fails, once
    real_get = store._checkpointer.get_tuple

    def get_tuple(config):
        if blip.is_set():
            blip.clear()
            raise ConnectionError("db blip")
        return real_get(config)

    real_track = store._track_turn_job

    def track(ctx):
        real_track(ctx)
        if not any(j.kind == "agent_turn" for j in ctx.pending_jobs):  # the turn's line just landed
            blip.set()

    monkeypatch.setattr(store._checkpointer, "get_tuple", get_tuple)
    monkeypatch.setattr(store, "_track_turn_job", track)
    reply = asyncio.create_task(store.send(SID, spoke("em dung index", 1), caller="worker"))
    await gate.wait_entered()
    gate.release.set()
    view = await asyncio.wait_for(reply, BOUND)
    assert any("say" in a for a in view.actions)
    assert not any("say" in a for a in store._outbox.get(SID, []))  # handed over once, not left behind too


async def test_an_error_after_the_wait_puts_the_actions_back(gate, clock, tmp_path, monkeypatch):
    """Final review M1: any failure between the wait and the saved reply (not only a cancel) puts what the call held
    back at the front of the mailbox, so the worker's next call still gets it."""
    store = gated_store(gate, clock, tmp_path)
    await _to_qa(store, gate=gate)
    gate.release.clear()
    real = store._worker_call_ends
    worker_entries = []

    def ends(interview_id, caller):
        if caller == "worker":
            worker_entries.append(caller)
            if len(worker_entries) == 2:  # the waiting call takes the lock again
                raise RuntimeError("boom")
        return real(interview_id, caller)

    monkeypatch.setattr(store, "_worker_call_ends", ends)
    queued = {"ui": "hr_note"}  # a backend event's action, waiting in the mailbox for this call
    store._outbox[SID] = [queued]
    reply = asyncio.create_task(store.send(SID, spoke("em dung index", 1), caller="worker"))
    await gate.wait_entered()
    gate.release.set()
    with pytest.raises(RuntimeError):
        await asyncio.wait_for(reply, BOUND)
    outbox = store._outbox[SID]
    assert outbox[0] == queued and any("say" in a for a in outbox[1:])  # in order: held first, then the turn's line
    assert store._waiting == {}
    monkeypatch.setattr(store, "_worker_call_ends", real)
    view = await store.send(SID, TICK, caller="worker")
    assert view.actions[0] == queued and any("say" in a for a in view.actions) and SID not in store._outbox


async def test_a_failing_job_is_logged_and_settles(gate, clock, tmp_path, caplog, monkeypatch):
    store = gated_store(gate, clock, tmp_path)
    await store.create_v2(SPEC)
    await store.send(SID, JOINED, caller="worker")

    def boom(self, ctx, job):
        raise RuntimeError("candidate words must not be logged")

    monkeypatch.setattr("app.orchestrator.store.runner.Runner.run_job", boom)
    with caplog.at_level(logging.ERROR):
        await store.send(SID, PRECHECK, caller="backend")
        await asyncio.wait_for(store.jobs.settle(SID), BOUND)
    assert any(f"{SID}:j1" in r.getMessage() and "RuntimeError" in r.getMessage() for r in caplog.records)
    assert "candidate words" not in caplog.text
    assert (await _ctx(store)).pending_jobs[0].job_id == f"{SID}:j1"  # left for the lost-job sweep (Task 3)


async def test_close_cancels_the_jobs_and_stops_the_pool(gate, clock, tmp_path):
    store = gated_store(gate, clock, tmp_path)
    await store.create_v2(SPEC)
    await store.send(SID, JOINED, caller="worker")
    await store.send(SID, PRECHECK, caller="backend")
    await gate.wait_entered()
    await asyncio.wait_for(store.jobs.close(), BOUND)
    assert store.jobs.running(SID) == set()
    gate.release.set()
    with pytest.raises(RuntimeError):  # a closed pool takes no new job
        store.jobs._pool.submit(int)


async def test_llm_pool_size_comes_from_config(clock, tmp_path):
    assert job_settings({}) == JobSettings(llm_workers=8, reply_wait_s=30.0)
    assert job_settings({"ORCH_LLM_WORKERS": " 3 ", "ORCH_REPLY_WAIT_S": "2.5"}) == JobSettings(llm_workers=3,
                                                                                                 reply_wait_s=2.5)
    for env, name in (({"ORCH_LLM_WORKERS": "0"}, "ORCH_LLM_WORKERS"), ({"ORCH_LLM_WORKERS": "x"}, "ORCH_LLM_WORKERS"),
                      ({"ORCH_REPLY_WAIT_S": "-1"}, "ORCH_REPLY_WAIT_S")):
        with pytest.raises(ValueError, match=name):
            job_settings(env)
    store = SessionStore(mock_ports, MemorySaver(), clock, report_dir=tmp_path,
                         jobs=job_settings({"ORCH_LLM_WORKERS": "3"}))
    assert store.jobs.workers == 3 and store.jobs._pool._max_workers == 3
    assert SessionStore(mock_ports, MemorySaver(), clock, report_dir=tmp_path).jobs.workers == 8
