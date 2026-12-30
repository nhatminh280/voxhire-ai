"""The sweeper (C1, spec 3.6): ticks sessions that are due although no worker is there, from the open_sessions registry."""

import asyncio
import logging
import os
import uuid

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import SlowJob
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import TimingRules
from app.orchestrator.api.errors import BadRequest
from app.orchestrator.ports import ListNotifier
from app.orchestrator.store.registry import MemoryRegistry, PostgresRegistry
from app.orchestrator.store.sessions import SessionStore, SweepResult, sweep_due_at
from test.orchestrator.factories import V2_T0, FakeClock, S, make_spec, v2_ctx
from test.orchestrator.test_sessions import _factory, _join, _says, _spec, _state

RULES = TimingRules()
JOINED = {"type": "candidate_joined"}
PRECHECK = {"type": "precheck_result", "passed": True, "consent": True}
QUIZ_SUBMIT = {"type": "part_submitted", "part": "quiz"}


def code_submit(index: int) -> dict:
    return {"type": "part_submitted", "part": "coding", "problem_index": index}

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
    """A screening / ai session whose candidate joined, reached Q&A and then left: ``disconnected``, nobody ticking."""
    await _join(store, iid)
    return await store.send(iid, LEFT)


async def _oa_in_coding(store, problems_done=0):
    """An oa session in coding, on problem ``problems_done``; no worker anywhere."""
    spec = make_spec("oa")
    sid = spec.session_id
    await store.create_v2(spec)
    for event in (JOINED, PRECHECK, QUIZ_SUBMIT):  # join, device check, quiz submitted
        await store.send(sid, event)
    for i in range(problems_done):
        await store.send(sid, code_submit(i))
    assert (await _state(store, sid)).problem_index == problems_done
    return sid


# ----- screening / ai: swept while scheduled, precheck, disconnected or awaiting_hr, never in a part ---------------------------------------------------------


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
    since = (await _state(store)).awaiting_hr_since
    assert _row(store, "i1").state == "awaiting_hr" and _row(store, "i1").next_due_at == since + 24 * 3600
    clock.advance(TimingRules().hr_timeout_s + 1)  # 24 h later: the first HR reminder is due, nothing scores
    assert (await store.sweep_due()).ticked == 1
    assert (await store.get("i1")).state == "awaiting_hr" and (await _state(store)).hr_reminders_sent == 1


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
    clock.advance(60 * 60 - 1)
    assert (await store.sweep_due()).ticked == 0  # one second before the first warning
    clock.advance(1)
    assert (await store.sweep_due()).ticked == 1  # duration_reached: a warning, not an end (the sweeper ticks it)
    assert (await _state(store, sid)).state.value == "in_qa"
    clock.advance(10 * 60)
    assert (await store.sweep_due()).ticked == 1  # cap_in_5m
    clock.advance(5 * 60 - 1)
    assert (await store.sweep_due()).ticked == 0  # one second before the ceiling
    clock.advance(1)
    assert (await store.sweep_due()).ticked == 1
    ctx = await _state(store, sid)
    assert ctx.state.value == "evaluating" and ctx.end_reason.value == "time_cap"


async def test_sweeper_ticks_quan_sat_at_duration_reached(store, clock):
    spec = make_spec("screening", "quan_sat", duration_minutes=40)
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, JOINED)
    await store.send(sid, PRECHECK)  # the first part opens now: cap = 40' + 15'
    opened = clock()
    duration, five_left, cap = opened + 40 * 60, opened + 50 * 60, opened + 55 * 60
    assert _row(store, sid).next_due_at == duration  # the 15'-before-cap mark is the next thing due
    clock.advance(40 * 60 - 1)
    assert (await store.sweep_due()).ticked == 0
    clock.advance(1)
    assert (await store.sweep_due()).ticked == 1
    ctx = await _state(store, sid)
    assert ctx.state.value == "in_qa" and ctx.duration_warned and not ctx.cap_warned
    assert _row(store, sid).next_due_at == five_left
    clock.advance(10 * 60)
    assert (await store.sweep_due()).ticked == 1
    ctx = await _state(store, sid)
    assert ctx.cap_warned and ctx.state.value == "in_qa"
    assert _row(store, sid).next_due_at == cap  # only the cap itself is left


async def test_v2_screening_ai_in_session_is_never_ticked(store, clock):
    """The sweeper never ticks a screening/ai room (only the worker's tick moves its part clocks). One round: the
    ``worker_lost`` notice of a silent worker is sent, but it does not move the state (escalation: later rounds)."""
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
    assert _row(store, sid).next_due_at == ctx.awaiting_hr_since + 24 * 3600  # no deadline; only the HR reminders are due


async def test_sweeper_ticks_awaiting_hr_at_each_reminder(saver, clock, tmp_path):
    notifier = ListNotifier()
    store = SessionStore(lambda: mock_ports(notifier), saver, clock, report_dir=tmp_path)
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    clock.advance(RULES.late_window_s)
    assert (await store.sweep_due()).ticked == 1  # no_show -> awaiting_hr
    since = (await _state(store, sid)).awaiting_hr_since
    assert since == V2_T0 + RULES.late_window_s and _row(store, sid).next_due_at == since + 24 * 3600
    for n, hours in enumerate((24, 48, 72), start=1):
        clock.advance(since + hours * 3600 - clock())  # exactly at the mark
        assert (await store.sweep_due()).ticked == 1
        assert (await _state(store, sid)).hr_reminders_sent == n
        row = _row(store, sid)
        assert row.state == "awaiting_hr"
        assert row.next_due_at == (since + (hours + 24 if n < 3 else 336) * 3600)
    reminders = [e for _, e in notifier.items if e.type == "hr_reminder"]
    assert [(e.since, e.hours) for e in reminders] == [(since, 24), (since, 48), (since, 72)]
    clock.advance(since + 336 * 3600 - clock())  # the auto-cancel mark: HR never decided
    assert (await store.sweep_due()).ticked == 1
    assert (await _state(store, sid)).end_reason.value == "hr_timeout"
    assert _row(store, sid) is None  # a canceled session is closed: no open row, so nothing is due
    clock.advance(1000 * 3600)  # nothing more is due
    assert (await store.sweep_due()).ticked == 0


async def test_sweeper_late_tick_after_a_restart_sends_one_reminder(saver, clock, tmp_path):
    notifier = ListNotifier()
    store = SessionStore(lambda: mock_ports(notifier), saver, clock, report_dir=tmp_path)
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    clock.advance(RULES.late_window_s)
    await store.sweep_due()
    since = (await _state(store, sid)).awaiting_hr_since
    clock.advance(since + 50 * 3600 - clock())  # the server was down over the 24 h mark and part of the 48 h one
    assert (await store.sweep_due()).ticked == 1
    assert [e.hours for _, e in notifier.items if e.type == "hr_reminder"] == [48]
    assert _row(store, sid).next_due_at == since + 72 * 3600


def test_sweep_due_at_of_a_v2_awaiting_hr_is_the_next_reminder():
    ctx = v2_ctx(state=S.awaiting_hr, awaiting_hr_since=V2_T0, hr_reason="no_show")
    assert sweep_due_at(ctx, RULES) == V2_T0 + 24 * 3600
    assert sweep_due_at(ctx.model_copy(update={"hr_reminders_sent": 3}), RULES) == V2_T0 + 336 * 3600  # auto-cancel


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


async def test_idle_sweeper_tick_leaves_the_worker_outbox_alone(store, clock):
    """I1: the BE ends the session at the deadline, then a (late) sweeper tick finds nothing to do: the worker still
    gets the ``end`` that waits for it."""
    sid = await _oa_in_coding(store, problems_done=1)  # the last problem
    clock.advance(20 * 60 + 1)
    assert (await store.send(sid, code_submit(1), caller="backend")).queued == 1  # ends the session; end waits in the outbox
    assert (await _state(store, sid)).state.value == "evaluating"
    swept = await store.send(sid, TICK, caller="sweeper")
    assert swept.actions == [] and swept.queued == 0  # an idle sweeper tick queues nothing and takes nothing
    got = await store.send(sid, TICK, caller="worker")
    assert got.actions == [{"end": True}]


async def test_concurrent_sweeps_do_not_lose_the_end(store, clock):
    """I1: two sweep rounds read the same due row (the 5 s loop and ``/internal/sweep``); the second tick is idle."""
    sid = await _oa_in_coding(store, problems_done=1)
    clock.advance(20 * 60 + 1)
    first, second = await asyncio.gather(store.sweep_due(), store.sweep_due())
    assert first.ticked + second.ticked == 1  # one applied the deadline; the idle tick is not counted
    got = await store.send(sid, TICK, caller="worker")
    assert got.state == "evaluating" and got.actions == [{"end": True}]


async def test_idle_sweeper_tick_is_not_counted(store, clock, monkeypatch):
    await _join(store)  # in_qa: nothing due
    monkeypatch.setattr(store.registry, "due", lambda now: ["i1"])  # a stale row: the session is not due
    assert await store.sweep_due() == SweepResult(ticked=0, worker_lost=0)


# ----- the registry row ----------------------------------------------------------------------------------


async def test_row_follows_state_and_session_type(store, clock):
    await store.create_v2(_spec("i1"))
    assert _row(store, "i1").state == "scheduled" and _row(store, "i1").session_type == "screening"
    await _join(store, "i2")
    assert _row(store, "i2").state == "in_qa"
    await store.send("i2", LEFT)
    left = _row(store, "i2")
    assert left.state == "disconnected" and left.next_due_at == clock() + RULES.rejoin_window_s
    clock.advance(301)
    await store.sweep_due()
    since = (await _state(store, "i2")).awaiting_hr_since
    assert _row(store, "i2").state == "awaiting_hr" and _row(store, "i2").next_due_at == since + 24 * 3600
    spec = make_spec("oa")
    await store.create_v2(spec)
    assert _row(store, spec.session_id).session_type == "oa"


async def test_row_is_dropped_when_completed(tmp_path):
    from test.orchestrator.test_grading_queue import SETTINGS, WAIT_S, GatedInspector, oa_store, state_of
    from app.orchestrator.background.grading import GraderLoop

    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)  # an oa session whose grading job is queued
    assert _row(store, sid) is not None  # evaluating: the row stays until the report is in
    loop = GraderLoop(store.grading, store, lambda: GatedInspector(gated=False), SETTINGS, clock=clock)
    await loop.run_once()
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert await state_of(store, sid) == "completed"
    assert _row(store, sid) is None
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
    await store.create_v2(_spec("i1"))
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


async def test_failure_after_the_event_is_applied_is_repaired_by_the_sweeper(store, clock, monkeypatch):
    """I2: ``candidate_left`` is in the checkpoint, the call fails before the row is written (500)."""
    await _join(store)

    async def boom(*_a, **_k):
        raise RuntimeError("after-step-secret")

    monkeypatch.setattr(store, "_start_jobs", boom)
    with pytest.raises(RuntimeError):
        await store.send("i1", LEFT)
    monkeypatch.undo()
    assert (await _state(store)).state.value == "disconnected"
    assert _row(store, "i1").state == "in_qa"  # the row is stale
    assert store._unindexed == {"i1"}
    clock.advance(301)
    assert (await store.sweep_due()).ticked == 1  # the sweep rewrites the row from the checkpoint, then ticks it
    assert (await store.get("i1")).state == "awaiting_hr"


async def test_restart_reindexes_every_open_row_from_its_checkpoint(saver, clock, tmp_path):
    """I2: ``_unindexed`` is memory only: after a restart a stale row (row says in_qa, checkpoint says disconnected)
    is rewritten by the first sweep."""
    registry = MemoryRegistry()
    first = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry)
    await _left(first, "i1")
    registry.upsert_open("i1", "in_qa", None, None)  # what a crash between the event and the row write leaves
    second = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry)
    assert await second.reopen() == 1
    assert second._unindexed == {"i1"}
    clock.advance(301)
    assert (await second.sweep_due()).ticked == 1
    assert (await second.get("i1")).state == "awaiting_hr"
    assert second._unindexed == set()


async def test_reindex_failures_log_at_first_tenth_hundredth(store, clock, monkeypatch, caplog):
    await _join(store)
    real_upsert = store.registry.upsert_open

    def broken(*_a, **_k):
        raise OSError("down")

    monkeypatch.setattr(store.registry, "upsert_open", broken)
    with caplog.at_level(logging.INFO):
        await store.send("i1", LEFT)  # failure 1, logged by the event call
        for _ in range(100):  # failures 2..101, one per round
            await store.sweep_due()
    lines = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(lines) == 3 and [m.split(", ")[-1] for m in lines] == ["1 in a row", "10 in a row", "100 in a row"]
    assert all("i1" in m and "OSError" in m for m in lines)
    monkeypatch.setattr(store.registry, "upsert_open", real_upsert)
    await store.sweep_due()
    assert store._unindexed == set() and not any(k.endswith("i1") for k in store._sweep_failures)
    assert _row(store, "i1").state == "disconnected"


async def test_reindex_that_cannot_open_the_session_is_throttled_too(store, monkeypatch, caplog):
    await _join(store)
    store._unindexed.add("i1")

    async def broken(_iid):
        raise OSError("db-down")

    monkeypatch.setattr(store, "_open", broken)
    with caplog.at_level(logging.INFO):
        for _ in range(101):
            await store.sweep_due()
    lines = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(lines) == 3 and [m.split(", ")[-1] for m in lines] == ["1 in a row", "10 in a row", "100 in a row"]
    monkeypatch.undo()
    await store.sweep_due()
    assert store._unindexed == set() and not any(k.endswith("i1") for k in store._sweep_failures)


async def test_reindex_does_not_cache_an_ended_session(store, monkeypatch):
    await store.create_v2(_spec("i1"))
    real_drop = store.registry.drop_open

    def broken(*_a, **_k):
        raise OSError("down")

    monkeypatch.setattr(store.registry, "drop_open", broken)
    await store.send("i1", {"type": "hr_decision", "choice": "cancel", "actor": "hr-1"})  # canceled; row not dropped
    assert store._unindexed == {"i1"} and "i1" not in store._sessions
    await store.sweep_due()  # still down: the id stays, the session is not kept in memory
    assert store._unindexed == {"i1"} and "i1" not in store._sessions
    monkeypatch.setattr(store.registry, "drop_open", real_drop)
    await store.sweep_due()
    assert store._unindexed == set() and "i1" not in store._sessions and _row(store, "i1") is None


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


async def test_v2_candidate_left_without_worker_waits_for_hr_until_auto_cancel(store, clock):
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
    assert (await store.sweep_due()).ticked == 1  # one reminder (the 72 h mark), never an auto-evaluation
    ctx = await _state(store, sid)
    assert ctx.state.value == "awaiting_hr" and _row(store, sid).next_due_at == ctx.awaiting_hr_since + 336 * 3600
    assert (await store.sweep_due()).ticked == 0
    clock.advance(5 * 24 * 3600)  # past 14 days: the session cancels itself
    assert (await store.sweep_due()).ticked == 1
    assert (await _state(store, sid)).state.value == "canceled" and _row(store, sid) is None  # closed: nothing due


# ----- restart --------------------------------------------------------------------------------------------


async def test_reopen_counts_open_rows(store, saver, clock, tmp_path):
    await _left(store, "i1")
    await _join(store, "i2")
    await store.create_v2(_spec("i3"))
    await store.send("i3", {"type": "hr_decision", "choice": "cancel", "actor": "hr-1"})  # canceled: no row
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


# ----- lost worker (spec 3.6) -----------------------------------------------------------------------------

async def _oa_with_worker(store, sid_spec=None):
    """An oa session in coding whose worker has just ticked: the worker clock starts now."""
    spec = sid_spec or make_spec("oa")
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, JOINED, caller="worker")
    await store.send(sid, PRECHECK, caller="backend")
    await store.send(sid, QUIZ_SUBMIT, caller="backend")
    await store.send(sid, TICK, caller="worker")
    assert (await store.get(sid)).state == "in_coding"
    return sid


async def _screening_ai_with_worker(store):
    """A screening/ai session in Q&A whose worker has just ticked."""
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, JOINED, caller="worker")
    await store.send(sid, PRECHECK, caller="backend")
    await store.send(sid, TICK, caller="worker")
    assert (await store.get(sid)).state == "in_qa"
    return sid


def _spy_lost(monkeypatch, store):
    """Record every ``worker_lost`` the sweeper sends: (session id, event, send kwargs)."""
    sent = []
    real = store.send

    async def spy(session_id, event, **kw):
        if event.get("type") == "worker_lost":
            sent.append((session_id, event, kw))
        return await real(session_id, event, **kw)

    monkeypatch.setattr(store, "send", spy)
    return sent


async def test_worker_lost_notice_once_after_15s(store, clock, monkeypatch):
    sid = await _oa_with_worker(store)
    sent = _spy_lost(monkeypatch, store)
    clock.advance(14)
    assert await store.sweep_due() == SweepResult(ticked=0, worker_lost=0)
    clock.advance(2)  # 16 s without a worker event
    assert await store.sweep_due() == SweepResult(ticked=0, worker_lost=1)
    assert [(i, e["silent_s"], kw) for i, e, kw in sent] == [(sid, 16, {"caller": "sweeper"})]
    clock.advance(30)
    assert (await store.sweep_due()).worker_lost == 0  # told once, not every round
    assert len(sent) == 1
    ctx = await _state(store, sid)
    assert ctx.state.value == "in_coding" and ctx.hr_reason is None  # oa: only a notice


async def test_oa_is_notified_once_and_never_goes_to_hr(store, clock, monkeypatch):
    sid = await _oa_with_worker(store)
    sent = _spy_lost(monkeypatch, store)
    clock.advance(16)
    assert (await store.sweep_due()).worker_lost == 1
    clock.advance(200)  # far past the 2' mark of screening/ai
    assert (await store.sweep_due()).worker_lost == 0
    clock.advance(500)
    assert (await store.sweep_due()).worker_lost == 0
    assert [e["silent_s"] for _, e, _ in sent][0] == 16
    assert store._watch[sid].stage == 2  # the watch is done: no more attempts
    assert (await _state(store, sid)).state.value == "in_coding"


async def test_worker_back_resets_the_watch(store, clock):
    sid = await _oa_with_worker(store)
    clock.advance(16)
    assert (await store.sweep_due()).worker_lost == 1  # the notice
    await store.send(sid, TICK, caller="worker")  # the worker is back
    assert store._watch[sid].stage == 0
    clock.advance(14)
    assert (await store.sweep_due()).worker_lost == 0  # no new notice yet
    clock.advance(2)  # 16 s of silence since the worker's call
    assert (await store.sweep_due()).worker_lost == 1  # a new one


async def test_worker_get_refreshes_the_watch_and_a_backend_get_does_not(store, clock):
    """F1: a worker-key GET is a sighting (keepalive); a backend GET is not. No FSM step, no checkpoint, no webhook."""
    sid = await _screening_ai_with_worker(store)
    clock.advance(10)
    await store.get(sid, caller="backend")
    assert store._watch[sid].last_at != clock()  # not a sighting
    await store.get(sid, caller="worker")
    assert store._watch[sid].last_at == clock() and store._watch[sid].stage == 0
    clock.advance(10)  # 20 s since the worker's tick, 10 s since its GET
    assert (await store.sweep_due()).worker_lost == 0
    clock.advance(6)  # 16 s since the GET
    assert (await store.sweep_due()).worker_lost == 1


async def test_backend_get_alone_does_not_keep_the_worker_alive(store, clock):
    sid = await _screening_ai_with_worker(store)
    for _ in range(3):
        clock.advance(5)
        await store.get(sid, caller="backend")
        await store.get(sid)  # no caller (internal reads)
    assert (await store.sweep_due()).worker_lost == 1  # 15 s of worker silence


async def test_worker_get_resets_stage_after_the_notice(store, clock):
    sid = await _oa_with_worker(store)
    clock.advance(16)
    assert (await store.sweep_due()).worker_lost == 1
    await store.get(sid, caller="worker")
    assert store._watch[sid].stage == 0


async def test_worker_get_changes_no_state_and_queues_no_webhook(store, clock):
    sid = await _screening_ai_with_worker(store)
    before = await store.get(sid)
    clock.advance(5)
    after = await store.get(sid, caller="worker")
    assert after == before  # same state, same webhook sequence number: nothing was applied or queued


async def test_worker_get_of_an_unknown_session_still_raises_keyerror(store):
    with pytest.raises(KeyError):
        await store.get("nope-1", caller="worker")


async def test_worker_tick_that_changes_nothing_still_counts(store, clock):
    sid = await _oa_with_worker(store)
    for _ in range(4):  # idle ticks write no checkpoint but are worker events
        clock.advance(10)
        await store.send(sid, TICK, caller="worker")
        assert (await store.sweep_due()).worker_lost == 0
    assert store._watch[sid].last_at == clock()


async def test_screening_ai_awaiting_hr_after_120s(store, clock):
    sid = await _screening_ai_with_worker(store)
    clock.advance(16)
    assert (await store.sweep_due()).worker_lost == 1  # notice only
    assert (await store.get(sid)).state == "in_qa"
    clock.advance(103)  # 119 s of silence
    assert (await store.sweep_due()).worker_lost == 0
    assert (await store.get(sid)).state == "in_qa"
    clock.advance(2)  # 121 s
    assert (await store.sweep_due()).worker_lost == 1
    view = await store.get(sid)
    assert view.state == "awaiting_hr"
    assert view.hr_decision["reason"] == "worker_lost" and view.hr_decision["options"] == ["continue", "score_partial", "cancel"]
    assert view.hr_decision["since"] == clock()
    ctx = await _state(store, sid)
    assert ctx.hr_reason == "worker_lost" and ctx.resume_to.value == "in_qa" and ctx.deadline is None
    assert sid not in store._watch  # out of the room: nobody to watch
    assert _row(store, sid).state == "awaiting_hr" and _row(store, sid).next_due_at == clock() + 24 * 3600
    clock.advance(10 * 24 * 3600)
    assert await store.sweep_due() == SweepResult(ticked=1, worker_lost=0)  # the 72 h reminder; never auto-evaluated
    assert await store.sweep_due() == SweepResult(ticked=0, worker_lost=0)
    assert (await store.get(sid)).state == "awaiting_hr"


async def test_screening_ai_late_sweeper_still_tells_hr_first(store, clock):
    sid = await _screening_ai_with_worker(store)
    clock.advance(150)  # the sweeper was late or down: the silence is already past 2'
    assert (await store.sweep_due()).worker_lost == 1  # one step per round: the notice comes first
    assert (await store.get(sid)).state == "in_qa"
    assert (await store.sweep_due()).worker_lost == 1  # then the escalation
    assert (await store.get(sid)).state == "awaiting_hr"


@pytest.mark.parametrize("choice, state", [("cancel", "canceled"), ("score_partial", "evaluating"),
                                          ("continue", "disconnected")])
async def test_worker_lost_hr_options_are_accepted(store, clock, choice, state):
    sid = await _screening_ai_with_worker(store)
    clock.advance(150)
    await store.sweep_due()
    await store.sweep_due()
    assert (await store.get(sid)).hr_decision["options"] == ["continue", "score_partial", "cancel"]
    done = await store.send(sid, {"type": "hr_decision", "choice": choice, "actor": "hr:u1"}, caller="backend")
    assert done.state == state


async def test_screening_ai_left_in_precheck_ends_as_precheck_failed(store, clock):
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, JOINED, caller="worker")  # joined, then the worker is gone
    assert (await store.get(sid)).state == "precheck" and sid in store._watch
    clock.advance(901)  # past the 15' limit
    for _ in range(3):
        await store.sweep_due()
    view = await store.get(sid)
    assert view.state == "awaiting_hr"
    assert view.hr_decision["reason"] == "precheck_failed" and view.hr_decision["options"] == ["reschedule", "cancel"]
    ctx = await _state(store, sid)
    assert ctx.hr_reason == "precheck_failed" and ctx.resume_to is None
    assert sid not in store._watch


async def test_screening_ai_precheck_worker_lost_is_one_notice_then_the_limit(store, clock, monkeypatch):
    """The 15 s notice goes out; the 2' step does not escalate in precheck (F17), so HR hears exactly once."""
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, JOINED, caller="worker")
    sent = _spy_lost(monkeypatch, store)
    clock.advance(16)
    assert (await store.sweep_due()).worker_lost == 1  # the notice
    clock.advance(110)  # 126 s: the 2' step is due, but it is not for precheck
    assert (await store.sweep_due()).worker_lost == 0
    assert [s[1]["silent_s"] for s in sent] == [16.0, 126.0]  # the second one is a no-op: "not due", nothing sent to HR
    assert store._watch[sid].stage == 2
    clock.advance(30)
    assert (await store.sweep_due()).worker_lost == 0 and len(sent) == 2  # the watch is done: no more sends
    assert (await store.get(sid)).state == "precheck"
    assert (await _state(store, sid)).hr_reason is None
    clock.advance(800)  # 926 s since the join
    await store.sweep_due()
    assert (await _state(store, sid)).hr_reason == "precheck_failed"


async def test_worker_lost_in_precheck_then_in_qa_escalates_to_awaiting_hr(store, clock, monkeypatch):
    """I1: the worker died in precheck (one notice, stage 2). The BE's precheck_result moves the session into in_qa,
    where the watch must escalate again: the 2' step then ends in ``awaiting_hr worker_lost`` (spec 3.6)."""
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, JOINED, caller="worker")
    sent = _spy_lost(monkeypatch, store)
    clock.advance(16)
    assert (await store.sweep_due()).worker_lost == 1  # the one HR notice
    clock.advance(110)
    assert (await store.sweep_due()).worker_lost == 0  # the 2' step is not for precheck
    assert store._watch[sid].stage == 2
    assert (await store.send(sid, PRECHECK)).state == "in_qa"
    assert store._watch[sid].stage == 1  # back to the notice stage; ``last_at`` is the last worker sighting
    clock.advance(5)
    assert (await store.sweep_due()).worker_lost == 1
    ctx = await _state(store, sid)
    assert ctx.state == S.awaiting_hr and ctx.hr_reason == "worker_lost"
    assert sid not in store._watch
    assert len(sent) == 3  # the 15 s notice, the no-op in precheck, the escalation


async def test_rejoin_started_holds_the_window_and_moves_the_row(store, clock):
    sid = await _screening_ai_with_worker(store)
    await store.send(sid, LEFT, caller="worker")
    left_at = clock()
    clock.advance(100)
    done = await store.send(sid, {"type": "candidate_rejoin_started"}, caller="backend")
    assert done.state == "disconnected" and done.actions == []  # a BE event: nothing for the worker
    due = left_at + 100 + RULES.rejoin_hold_s + (RULES.rejoin_window_s - 100)
    assert _row(store, sid).next_due_at == due
    clock.advance(RULES.rejoin_window_s - 100 + 1)  # past the plain 5': still held
    await store.sweep_due()
    assert (await store.get(sid)).state == "disconnected"
    clock.advance(due - clock())
    await store.sweep_due()
    assert (await store.get(sid)).state == "awaiting_hr"


async def test_backend_events_do_not_count_as_worker(store, clock, monkeypatch):
    sid = await _oa_with_worker(store)
    sent = _spy_lost(monkeypatch, store)
    for _ in range(2):  # a backend event every 5 s, no worker call
        clock.advance(5)
        await store.send(sid, {"type": "code_run", "problem_index": 0, "passed": 1, "total": 2}, caller="backend")
        await store.send(sid, TICK, caller="backend")
        assert (await store.sweep_due()).worker_lost == 0
    clock.advance(5)  # 15 s since the worker's last call, backend events or not
    await store.send(sid, TICK, caller="backend")
    assert store._watch[sid].last_at == clock() - 15
    assert (await store.sweep_due()).worker_lost == 1
    assert len(sent) == 1


async def test_sweeper_ticks_do_not_count_as_worker(store, clock):
    sid = await _oa_with_worker(store)
    clock.advance(20 * 60 + 1)  # the sweeper ticks problem 1 over by itself
    result = await store.sweep_due()
    assert result.ticked == 1 and result.worker_lost == 1  # and finds the worker gone for 20 minutes
    assert (await _state(store, sid)).problem_index == 1


async def test_worker_lost_is_not_applied_when_the_worker_came_back_first(store, clock, monkeypatch):
    sid = await _screening_ai_with_worker(store)
    clock.advance(16)
    await store.sweep_due()  # stage 1
    clock.advance(110)  # 126 s of silence: the next round would send the 2' escalation
    real_send = store.send

    async def worker_first(session_id, event, **kw):
        if event.get("type") == "worker_lost":  # the worker's call wins the session's lock
            await real_send(session_id, TICK, caller="worker")
        return await real_send(session_id, event, **kw)

    monkeypatch.setattr(store, "send", worker_first)
    assert (await store.sweep_due()).worker_lost == 0
    monkeypatch.undo()
    assert (await store.get(sid)).state == "in_qa"
    assert store._watch[sid].stage == 0 and store._watch[sid].last_at == clock()


class _ClockMovingInterview:
    """Mock interview whose turns take ``seconds`` on the fake clock once ``armed`` (an LLM that answers slowly)."""

    def __init__(self, clock, seconds):
        self._inner = mock_ports().interview
        self._clock, self._seconds, self.armed = clock, seconds, False

    def next_turn(self, ctx, trigger):
        if self.armed:
            self._clock.advance(self._seconds)
        return self._inner.next_turn(ctx, trigger)


async def test_slow_worker_call_counts_from_its_end(saver, clock, tmp_path):
    slow = _ClockMovingInterview(clock, 130)  # one answer takes 130 s inside the store's lock
    store = SessionStore(_factory(slow), saver, clock, report_dir=tmp_path)
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, JOINED, caller="worker")
    await store.send(sid, PRECHECK, caller="backend")
    await store.send(sid, TICK, caller="worker")
    slow.armed = True
    await store.send(sid, {"type": "candidate_spoke", "text": "em tra loi", "event_id": "w-1"}, caller="worker")
    assert store._watch[sid].last_at == clock()  # stamped when the call ended, not when it took the lock
    assert await store.sweep_due() == SweepResult(ticked=0, worker_lost=0)  # no false notice or escalation
    assert (await store.get(sid)).state == "in_qa"
    clock.advance(16)
    assert (await store.sweep_due()).worker_lost == 1  # a real silence is still found


async def test_worker_call_that_fails_in_a_non_room_state_leaves_no_watch(store):
    spec = make_spec("oa")
    await store.create_v2(spec)
    with pytest.raises(BadRequest):  # candidate_mic is for screening/ai only
        await store.send(spec.session_id, {"type": "candidate_mic", "muted": True, "event_id": "m-1"}, caller="worker")
    assert store._watch == {}
    await store.send(spec.session_id, TICK, caller="worker")  # scheduled: not in a room either
    assert store._watch == {}


async def test_leaving_the_room_drops_the_watch(store, clock):
    sid = await _oa_with_worker(store)
    assert sid in store._watch
    await store.send(sid, LEFT, caller="worker")
    assert (await store.get(sid)).state == "disconnected" and sid not in store._watch
    clock.advance(100)
    assert (await store.sweep_due()).worker_lost == 0  # the rejoin window is the clock now
    await store.send(sid, {"type": "candidate_rejoined"}, caller="worker")
    assert (await store.get(sid)).state == "in_coding" and store._watch[sid].last_at == clock()


async def test_session_that_goes_to_evaluation_drops_the_watch(store, clock):
    sid = await _oa_with_worker(store)
    await store.send(sid, code_submit(0), caller="backend")
    await store.send(sid, code_submit(1), caller="backend")  # the last problem handed in
    assert (await store.get(sid)).state == "evaluating" and sid not in store._watch
    clock.advance(1000)
    assert (await store.sweep_due()).worker_lost == 0


async def test_pre_room_sessions_are_not_watched(store, clock):
    spec = make_spec()
    await store.create_v2(spec)
    await store.send(spec.session_id, TICK, caller="worker")  # scheduled: no room yet
    assert store._watch == {}
    clock.advance(1000)
    assert (await store.sweep_due()).worker_lost == 0


async def test_early_join_opened_by_the_sweeper_starts_the_watch(saver, tmp_path):
    clock = FakeClock(V2_T0 - 3600)
    store = SessionStore(mock_ports, saver, clock, report_dir=tmp_path)
    spec = make_spec()
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, JOINED, caller="worker")
    assert (await store.get(sid)).state == "scheduled" and sid not in store._watch
    clock.advance(3600 - RULES.early_join_s + 1)
    assert (await store.sweep_due()).ticked == 1  # precheck opens with no worker call at all
    assert store._watch[sid].last_at == clock()
    clock.advance(16)
    assert (await store.sweep_due()).worker_lost == 1


async def test_failing_worker_lost_does_not_stop_the_round(store, clock, monkeypatch, caplog):
    bad = await _oa_with_worker(store, make_spec("oa", session_id="oa-bad"))
    good = await _oa_with_worker(store, make_spec("oa", session_id="oa-good"))
    clock.advance(16)
    real_send = store.send

    async def flaky(session_id, event, **kw):
        if event.get("type") == "worker_lost" and session_id == bad:
            raise RuntimeError("secret-detail")
        return await real_send(session_id, event, **kw)

    monkeypatch.setattr(store, "send", flaky)
    with caplog.at_level(logging.INFO):
        assert (await store.sweep_due()).worker_lost == 1  # the other session was still told
    lines = [r.getMessage() for r in caplog.records if bad in r.getMessage()]
    assert len(lines) == 1 and "RuntimeError" in lines[0] and "secret-detail" not in lines[0]
    assert all(r.exc_info is None for r in caplog.records)
    assert store._watch[good].stage == 1 and store._watch[bad].stage == 0
    monkeypatch.undo()
    assert (await store.sweep_due()).worker_lost == 1  # the failed one is tried again: its stage did not move
    assert store._watch[bad].stage == 1


async def test_worker_lost_is_never_accepted_from_a_caller(store):
    sid = await _oa_with_worker(store)
    body = {"type": "worker_lost", "silent_s": 99}
    for kw in ({}, {"caller": "worker"}, {"caller": "backend"}):
        with pytest.raises(BadRequest):
            await store.send(sid, body, **kw)
    view = await store.send(sid, body, caller="sweeper")  # the sweeper's own event is parsed, but the worker is fine
    assert view.state == "in_coding" and view.rejected  # not applied: the store checks the silence itself


async def test_restart_gives_worker_15s(saver, clock, tmp_path):
    registry = MemoryRegistry()  # one registry for both stores: it stands for the database
    first = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry)
    sid = await _oa_with_worker(first)
    clock.advance(1000)  # the old process was down for a long time
    second = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry)  # a new process
    assert await second.reopen() == 1
    assert second._watch[sid].last_at == clock() and second._watch[sid].stage == 0
    clock.advance(14)
    assert (await second.sweep_due()).worker_lost == 0
    clock.advance(2)
    assert (await second.sweep_due()).worker_lost == 1  # 16 s after the restart


async def test_reopen_watches_only_sessions_in_the_room(saver, clock, tmp_path):
    registry = MemoryRegistry()
    first = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry)
    oa = await _oa_with_worker(first)
    await first.create_v2(make_spec(session_id="late-1"))  # scheduled: no room yet
    second = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry)
    assert await second.reopen() == 2
    assert set(second._watch) == {oa}


# ----- the pure function ---------------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["awaiting_review", "awaiting_hr", "completed", "failed", "canceled"])
def test_sweep_due_at_is_none_in_end_states(state):
    ctx = v2_ctx(state=S(state), deadline=V2_T0 + 5)
    assert sweep_due_at(ctx, RULES) is None


def test_sweep_due_at_in_evaluating_is_the_evidence_due_until_the_grading_job():
    # wave 3: evaluating waits for the evidence (test_fsm_v2_evaluating); its deadline is not one
    ctx = v2_ctx(state=S.evaluating, deadline=V2_T0 + 5, ended_at=V2_T0)
    assert sweep_due_at(ctx, RULES) == V2_T0 + RULES.evidence_wait_s
    graded = ctx.model_copy(update={"pending_jobs": [SlowJob(job_id="s-screening:j1", kind="evaluation",
                                                             trigger="first", evidence_version=1, issued_at=V2_T0)]})
    assert sweep_due_at(graded, RULES) is None


def test_sweep_due_at_v2_screening_ai_only_scheduled_precheck_and_disconnected():
    # precheck is swept too (M2): the AI says nothing there, and a candidate who left must still reach precheck_failed
    for state, expected in (("scheduled", V2_T0 + 5), ("disconnected", V2_T0 + 5), ("precheck", V2_T0 + 5),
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
