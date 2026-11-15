"""The sweeper (C1, spec 3.6): ticks sessions that are due although no worker is there, from the open_sessions registry."""

import logging
import os
import uuid

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import TimingRules
from app.orchestrator.registry import MemoryRegistry, PostgresRegistry
from app.orchestrator.sessions import SessionStore, SweepResult, sweep_due_at
from test.orchestrator.factories import V2_T0, FakeClock, S, make_spec, v2_ctx
from test.orchestrator.test_sessions import REQ, _complete, _join, _says, _state

RULES = TimingRules()
JOINED = {"type": "candidate_joined"}
PRECHECK = {"type": "precheck_result", "passed": True, "consent": True}
SUBMIT = {"type": "part_submitted"}
TICK = {"type": "tick"}
LEFT = {"type": "candidate_left"}


@pytest.fixture
def clock():
    return FakeClock(V2_T0)  # at the scheduled time of a v2 body: a join is not early (F9)


@pytest.fixture
def saver():
    return MemorySaver()


@pytest.fixture
def store(saver, clock, tmp_path):
    return SessionStore(mock_ports, saver, clock, report_dir=tmp_path)


def _row(store, sid):
    rows = {r.session_id: r for r in store.registry.open_rows()}
    return rows.get(sid)


async def _left(store, iid="i1"):
    """A v1 session whose candidate joined, reached Q&A and then left: ``disconnected``, nobody ticking."""
    await _join(store, iid)
    return await store.send(iid, LEFT)


async def _oa_in_coding(store, problems_done=0):
    """An oa session in coding, on problem ``problems_done``; no worker anywhere."""
    spec = make_spec("oa")
    sid = spec.session_id
    await store.create_v2(spec)
    for event in (JOINED, PRECHECK, SUBMIT):  # join, device check, quiz submitted
        await store.send(sid, event)
    for _ in range(problems_done):
        await store.send(sid, SUBMIT)
    assert (await _state(store, sid)).problem_index == problems_done
    return sid


# ----- v1: only a disconnected session is swept ---------------------------------------------------------


async def test_sweep_fires_rejoin_deadline_without_worker(store, clock):
    assert (await _left(store)).state == "disconnected"
    clock.advance(301)
    assert (await store.sweep_due()).ticked == 1  # no worker tick: the server checks the deadline itself
    assert (await store.get("i1")).state == "awaiting_hr"


async def test_sweep_leaves_open_rejoin_window_alone(store, clock):
    await _left(store)
    clock.advance(299)
    assert await store.sweep_due() == SweepResult(ticked=0, worker_lost=0)
    assert (await store.get("i1")).state == "disconnected"
    view = await store.send("i1", {"type": "candidate_rejoined"})
    assert view.state == "in_qa" and _says(view)  # the rejoin still works


async def test_sweep_ignores_in_session_states(store, clock):
    await _join(store)
    clock.advance(100_000)  # far past every in-session deadline: the worker ticks these, not the sweeper
    ctx = await _state(store)
    assert ctx.state.value == "in_qa" and ctx.deadline is not None and ctx.deadline <= clock()
    assert _row(store, "i1").next_due_at is None
    assert (await store.sweep_due()).ticked == 0
    assert (await _state(store)).state.value == "in_qa"


async def test_sweep_never_auto_evaluates_awaiting_hr(store, clock):
    await _left(store)
    clock.advance(301)
    assert (await store.sweep_due()).ticked == 1
    assert _row(store, "i1").state == "awaiting_hr" and _row(store, "i1").next_due_at is None
    clock.advance(TimingRules().hr_timeout_s + 1)  # the 24 h auto-evaluate deadline is long past
    assert (await store.sweep_due()).ticked == 0
    assert (await store.get("i1")).state == "awaiting_hr"


async def test_sweep_keeps_going_when_one_session_fails(store, clock, monkeypatch, caplog):
    await _left(store, "i1")
    await _left(store, "i2")
    clock.advance(301)
    real_send = store.send

    async def flaky(interview_id, event, **kw):
        if interview_id == "i1":
            raise RuntimeError("secret-detail")
        return await real_send(interview_id, event, **kw)

    monkeypatch.setattr(store, "send", flaky)
    with caplog.at_level(logging.INFO):
        assert (await store.sweep_due()).ticked == 1  # i1 failed, i2 was still ticked
    monkeypatch.undo()
    assert (await store.get("i2")).state == "awaiting_hr"
    failed = [r.getMessage() for r in caplog.records if "i1" in r.getMessage()]
    assert len(failed) == 1 and "RuntimeError" in failed[0] and "secret-detail" not in failed[0]
    assert all(r.exc_info is None for r in caplog.records)  # no traceback: it would carry the message
    assert (await store.sweep_due()).ticked == 1  # i1 is still due: the next round tries it again
    assert (await store.get("i1")).state == "awaiting_hr"


# ----- v2: which clocks run without a worker (spec 3.4, 3.5) ---------------------------------------------


async def test_v2_oa_clock_runs_without_worker(store, clock):
    sid = await _oa_in_coding(store)
    clock.advance(20 * 60 + 1)  # problem 1 ran out of time
    assert (await store.sweep_due()).ticked == 1
    ctx = await _state(store, sid)
    assert ctx.state.value == "in_coding" and ctx.problem_index == 1
    assert (await store.sweep_due()).ticked == 0  # the next problem has its own full clock


async def test_v2_quan_sat_cap_ends_without_worker(store, clock):
    spec = make_spec("human")  # quan_sat, 60 minutes
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, JOINED)
    await store.send(sid, PRECHECK)
    assert (await store.get(sid)).state == "in_qa"
    clock.advance(60 * 60 + 15 * 60 - 1)
    assert (await store.sweep_due()).ticked == 0  # one second before the ceiling
    clock.advance(2)
    assert (await store.sweep_due()).ticked == 1
    ctx = await _state(store, sid)
    assert ctx.state.value == "evaluating" and ctx.end_reason.value == "time_cap"


async def test_v2_screening_ai_in_session_is_never_swept(store, clock):
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, JOINED, caller="worker")
    await store.send(sid, PRECHECK, caller="backend")
    view = await store.send(sid, TICK, caller="worker")
    assert view.state == "in_qa" and _says(view)
    clock.advance(60 * 60)  # far past the Q&A deadline
    assert _row(store, sid).state == "in_qa" and _row(store, sid).next_due_at is None
    assert (await store.sweep_due()).ticked == 0
    assert (await store.get(sid)).state == "in_qa"


async def test_v2_no_show_by_sweeper_goes_awaiting_hr(store, clock):
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    assert _row(store, sid).next_due_at == V2_T0 + RULES.late_window_s
    clock.advance(RULES.late_window_s - 1)
    assert (await store.sweep_due()).ticked == 0
    clock.advance(2)
    assert (await store.sweep_due()).ticked == 1
    ctx = await _state(store, sid)
    assert ctx.state.value == "awaiting_hr" and ctx.hr_reason == "no_show" and ctx.deadline is None
    assert _row(store, sid).next_due_at is None  # v2 awaiting_hr has no deadline: never swept again


async def test_v2_early_join_moves_to_precheck_at_minus_10(saver, tmp_path):
    clock = FakeClock(V2_T0 - 3600)  # an hour before the scheduled time
    store = SessionStore(mock_ports, saver, clock, report_dir=tmp_path)
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    assert (await store.send(sid, JOINED)).state == "scheduled"  # waiting room: the link is not open yet
    assert _row(store, sid).next_due_at == V2_T0 - RULES.early_join_s
    clock.advance(3600 - RULES.early_join_s - 1)
    assert (await store.sweep_due()).ticked == 0
    clock.advance(2)
    assert (await store.sweep_due()).ticked == 1
    assert (await store.get(sid)).state == "precheck"


async def test_sweeper_tick_actions_wait_for_worker(store, clock):
    sid = await _oa_in_coding(store, problems_done=1)  # the last problem
    clock.advance(20 * 60 + 1)
    assert (await store.sweep_due()).ticked == 1
    assert (await store.get(sid)).state == "evaluating"
    assert (await store.get(sid)).actions == []  # a read never takes what waits for the worker
    got = await store.send(sid, TICK, caller="worker")  # the worker's next call receives the end
    assert got.state == "evaluating" and got.actions == [{"end": True}] and got.queued == 0
    again = await store.send(sid, TICK, caller="worker")
    assert again.actions == []  # handed over once


# ----- the registry row ----------------------------------------------------------------------------------


async def test_row_follows_state_and_session_type(store, clock):
    await store.create("i1", REQ)
    assert _row(store, "i1").state == "scheduled" and _row(store, "i1").session_type is None
    await _join(store, "i2")
    assert _row(store, "i2").state == "in_qa"
    await store.send("i2", LEFT)
    left = _row(store, "i2")
    assert left.state == "disconnected" and left.next_due_at == clock() + RULES.rejoin_window_s
    clock.advance(301)
    await store.sweep_due()
    assert _row(store, "i2").state == "awaiting_hr" and _row(store, "i2").next_due_at is None
    spec = make_spec("oa")
    await store.create_v2(spec)
    assert _row(store, spec.session_id).session_type == "oa"


async def test_row_is_dropped_when_completed(store, clock):
    view = await _complete(store, clock)
    assert view.state == "completed"
    assert _row(store, "i1") is None
    assert (await store.sweep_due()).ticked == 0


async def test_row_is_dropped_when_canceled(store, clock):
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    clock.advance(RULES.late_window_s + 1)
    await store.sweep_due()
    assert _row(store, sid).state == "awaiting_hr"
    done = await store.send(sid, {"type": "hr_decision", "choice": "cancel", "actor": "hr:u1"})
    assert done.state == "canceled"
    assert _row(store, sid) is None


async def test_sweep_drops_row_without_checkpoint(store, clock, caplog):
    store.registry.upsert_open("ghost", "disconnected", clock() - 1)
    with caplog.at_level(logging.INFO):
        assert (await store.sweep_due()).ticked == 0
        assert (await store.sweep_due()).ticked == 0  # the second round has nothing to say
    assert _row(store, "ghost") is None
    lines = [r for r in caplog.records if "ghost" in r.getMessage()]
    assert len(lines) == 1 and lines[0].levelno == logging.WARNING
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_registry_failure_does_not_fail_the_event(store, monkeypatch, caplog):
    def broken(*_a, **_k):
        raise OSError("db-password-in-message")

    monkeypatch.setattr(store.registry, "upsert_open", broken)
    await store.create("i1", REQ)
    view = await store.send("i1", JOINED)
    assert view.state == "precheck"  # the event was applied and answered
    messages = [r.getMessage() for r in caplog.records]
    assert any("i1" in m and "OSError" in m for m in messages)
    assert not any("db-password" in m for m in messages)


async def test_failed_row_write_is_retried_by_the_next_sweep(store, clock, monkeypatch, caplog):
    await _join(store)  # row: in_qa, nothing due
    real_upsert = store.registry.upsert_open
    down = {"on": True}

    def flaky(*args, **kw):
        if down["on"]:
            raise OSError("db-down-secret")
        return real_upsert(*args, **kw)

    monkeypatch.setattr(store.registry, "upsert_open", flaky)
    with caplog.at_level(logging.INFO):
        assert (await store.send("i1", LEFT)).state == "disconnected"  # applied and answered; the row write failed
    assert _row(store, "i1").state == "in_qa" and _row(store, "i1").next_due_at is None  # stale, as in C1
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and "i1" in errors[0].getMessage() and "OSError" in errors[0].getMessage()
    assert "db-down-secret" not in errors[0].getMessage()
    await store.sweep_due()  # still down: nothing breaks, the id stays in the retry set
    assert store._unindexed == {"i1"}
    down["on"] = False  # the database is back
    await store.sweep_due()  # re-indexes first
    assert _row(store, "i1").state == "disconnected" and _row(store, "i1").next_due_at == clock() + 300
    assert store._unindexed == set()
    clock.advance(301)
    assert (await store.sweep_due()).ticked == 1
    assert (await store.get("i1")).state == "awaiting_hr"


async def test_failed_row_write_heals_on_resent_event_id(store, clock, monkeypatch):
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, {**JOINED, "event_id": "j-1"}, caller="worker")
    await store.send(sid, {**PRECHECK, "event_id": "p-1"}, caller="backend")
    await store.send(sid, TICK, caller="worker")
    real_upsert, real_save = store.registry.upsert_open, store.registry.save_reply

    def broken(*_a, **_k):
        raise OSError("down")

    monkeypatch.setattr(store.registry, "upsert_open", broken)
    monkeypatch.setattr(store.registry, "save_reply", broken)  # the database is down: no row, no stored reply
    await store.send(sid, {**LEFT, "event_id": "l-1"}, caller="worker")
    assert _row(store, sid).state == "in_qa"  # stale
    monkeypatch.setattr(store.registry, "upsert_open", real_upsert)
    monkeypatch.setattr(store.registry, "save_reply", real_save)
    again = await store.send(sid, {**LEFT, "event_id": "l-1"}, caller="worker")  # the client retries: checkpoint path
    assert again.duplicate and _row(store, sid).state == "disconnected"
    assert _row(store, sid).next_due_at == clock() + 300


async def test_report_write_failure_still_updates_the_row(store, clock, monkeypatch):
    await _join(store)
    await store.send("i1", LEFT)
    clock.advance(301)
    await store.sweep_due()
    assert _row(store, "i1").state == "awaiting_hr"

    def broken(_ctx):
        raise OSError("disk full")

    monkeypatch.setattr(store, "_write_report", broken)
    with pytest.raises(RuntimeError):  # applied, but the call failed after it
        await store.send("i1", {"type": "hr_decision", "choice": "score_partial", "actor": "hr-1"})
    assert _row(store, "i1") is None  # completed: the row went before the report write was tried


async def test_failing_session_logs_at_first_tenth_hundredth_failure(store, clock, monkeypatch, caplog):
    await _left(store)
    clock.advance(301)
    real_send = store.send
    failing = {"on": True}

    async def flaky(interview_id, event, **kw):
        if failing["on"]:
            raise RuntimeError("boom")
        return await real_send(interview_id, event, **kw)

    monkeypatch.setattr(store, "send", flaky)
    with caplog.at_level(logging.INFO):
        for _ in range(101):
            await store.sweep_due()
    lines = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(lines) == 3 and [m.split(", ")[-1] for m in lines] == ["1 in a row", "10 in a row", "100 in a row"]
    assert _row(store, "i1") is not None  # never dropped: that would recreate C1
    failing["on"] = False
    assert (await store.sweep_due()).ticked == 1  # the next healthy round works and resets the count
    assert "i1" not in store._sweep_failures


async def test_v2_candidate_left_without_worker_waits_for_hr_forever(store, clock):
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, {**JOINED, "event_id": "j-1"}, caller="worker")
    await store.send(sid, {**PRECHECK, "event_id": "p-1"}, caller="backend")
    await store.send(sid, TICK, caller="worker")
    await store.send(sid, {**LEFT, "event_id": "l-1"}, caller="worker")  # then no more events at all
    assert _row(store, sid).state == "disconnected"
    clock.advance(301)
    assert (await store.sweep_due()).ticked == 1
    ctx = await _state(store, sid)
    assert ctx.state.value == "awaiting_hr" and ctx.hr_reason == "candidate_left"
    clock.advance(10 * 24 * 3600)
    assert (await store.sweep_due()).ticked == 0  # HR decides: never auto-evaluated or canceled
    assert (await _state(store, sid)).state.value == "awaiting_hr"


# ----- restart --------------------------------------------------------------------------------------------


async def test_reopen_counts_open_rows(store, saver, clock, tmp_path):
    await _left(store, "i1")
    await _join(store, "i2")
    await _complete(store, clock, "i3")  # completed: no row
    second = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=store.registry)
    assert await second.reopen() == 2
    assert second._sessions == {}  # nothing is loaded: a due row is opened from its checkpoint when it is ticked


async def test_restart_sweeps_from_registry(saver, clock, tmp_path):
    registry = MemoryRegistry()  # one registry for both stores: it stands for the database
    first = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry)
    await _left(first, "i1")
    clock.advance(301)
    second = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry)  # a new process
    assert await second.reopen() == 1
    assert (await second.sweep_due()).ticked == 1  # no GET first: the row alone is enough
    assert (await second.get("i1")).state == "awaiting_hr"
    assert (await second.sweep_due()).ticked == 0


# ----- the pure function ---------------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["evaluating", "awaiting_review", "awaiting_hr", "completed", "failed", "canceled"])
def test_sweep_due_at_is_none_in_end_states(state):
    ctx = v2_ctx(state=S(state), deadline=V2_T0 + 5)
    assert sweep_due_at(ctx, RULES) is None


def test_sweep_due_at_v2_screening_ai_only_scheduled_and_disconnected():
    for state, expected in (("scheduled", V2_T0 + 5), ("disconnected", V2_T0 + 5), ("precheck", None),
                            ("in_qa", None), ("in_closing", None)):
        ctx = v2_ctx(state=S(state), deadline=V2_T0 + 5)
        assert sweep_due_at(ctx, RULES) == expected, state


def test_sweep_due_at_v2_oa_and_quan_sat_follow_next_due():
    for spec in (make_spec("oa"), make_spec("human")):
        ctx = v2_ctx(spec, state=S.precheck, deadline=V2_T0 + 5)
        assert sweep_due_at(ctx, RULES) == V2_T0 + 5


# ----- Postgres ------------------------------------------------------------------------------------------


@pytest.fixture
def postgres():
    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    from app.orchestrator.serve import postgres_checkpointer
    saver, pool = postgres_checkpointer(dsn)
    registry = PostgresRegistry(pool)
    registry.setup()
    prefix = f"pg-{uuid.uuid4().hex}-"
    try:
        yield saver, registry, prefix
    finally:
        try:
            with pool.connection() as conn:
                conn.execute("DELETE FROM orchestrator.open_sessions WHERE session_id LIKE %s", (prefix + "%",))
        finally:
            pool.close()


@pytest.mark.postgres
async def test_restart_sweeps_from_postgres_registry(postgres, clock, tmp_path):
    saver, registry, prefix = postgres
    first = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry)
    sid = f"{prefix}i1"
    await _left(first, sid)
    row = next(r for r in registry.open_rows() if r.session_id == sid)
    assert row.state == "disconnected" and row.session_type is None and row.next_due_at == clock() + 300
    clock.advance(301)
    second = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry)  # a restart
    assert await second.reopen() >= 1
    assert (await second.sweep_due()).ticked >= 1
    assert (await second.get(sid)).state == "awaiting_hr"
    assert next(r for r in registry.open_rows() if r.session_id == sid).next_due_at is None
