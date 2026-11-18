"""SessionStore copies each step's webhooks from the checkpoint into the outbox, repairs missed copies, and keeps the
registry row until the copy is done (spec 5.3, plan 2a task 10)."""

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.background.outbox import MemoryOutbox
from app.orchestrator.store.registry import MemoryRegistry
from app.orchestrator.store.sessions import SessionStore
from test.orchestrator.factories import V2_T0, FakeClock, make_request, make_spec
from test.orchestrator.test_sessions import _state

JOINED = {"type": "candidate_joined"}
PRECHECK = {"type": "precheck_result", "passed": True, "consent": True}
TICK = {"type": "tick"}
CANCEL = {"type": "hr_decision", "choice": "cancel", "actor": "hr:u1"}
SPEC = make_spec()  # screening / ai
SID = SPEC.session_id


@pytest.fixture
def clock():
    return FakeClock(V2_T0)


@pytest.fixture
def saver():
    return MemorySaver()


@pytest.fixture
def outbox():
    return MemoryOutbox()


@pytest.fixture
def store(saver, clock, outbox, tmp_path):
    return SessionStore(mock_ports, saver, clock, report_dir=tmp_path, outbox=outbox)


def _seqs(outbox, sid=SID):
    return sorted(seq for (s, seq) in outbox._rows if s == sid)


def _row(store, sid=SID):
    return {r.session_id: r for r in store.registry.open_rows()}.get(sid)


def _failing(monkeypatch, outbox, times):
    """Make the next ``times`` calls of ``outbox.enqueue`` raise; the rest go through."""
    real = outbox.enqueue
    left = [times]

    def enqueue(hooks, now):
        if left[0] > 0:
            left[0] -= 1
            raise OSError("outbox down")
        return real(hooks, now)

    monkeypatch.setattr(outbox, "enqueue", enqueue)


async def test_each_call_queues_its_webhooks(store, clock, outbox):
    await store.create_v2(SPEC)
    assert _seqs(outbox) == []  # a new session at scheduled has said nothing yet
    view = await store.send(SID, JOINED)
    ctx = await _state(store, SID)
    assert _seqs(outbox)[0] == 1
    assert _seqs(outbox) == list(range(1, ctx.webhook_seq + 1))
    assert view.last_seq == ctx.webhook_seq == outbox.high_water(SID) > 0
    first = outbox.due(clock())[0]
    assert (first.seq, first.event_id) == (1, f"{SID}:1")
    assert store.webhook_outbox is outbox


async def test_v1_session_queues_nothing(store, outbox):
    await store.create("i1", make_request())
    await store.send("i1", JOINED)
    assert outbox.pending_count() == 0 and store._unsynced == set()


async def test_one_call_with_several_steps_queues_all_of_them(store, outbox):
    """``follow_up`` makes a second step in the same call: ``last_webhooks`` covers only that one, so the copy walks the
    history from the outbox high-water."""
    await store.create_v2(SPEC)
    view = await store.send(SID, JOINED, follow_up=lambda ctx, ev: [PRECHECK])
    ctx = await _state(store, SID)
    assert ctx.state.value == "in_qa" and ctx.webhook_seq >= 2
    assert _seqs(outbox) == list(range(1, ctx.webhook_seq + 1))
    assert view.last_seq == outbox.high_water(SID) == ctx.webhook_seq


async def test_enqueue_failure_is_repaired_from_history(store, clock, outbox, monkeypatch, caplog):
    """Review Focus 3: the copy fails for two calls; the calls still answer; the sweep copies seq 1..n in a row."""
    await store.create_v2(SPEC)
    _failing(monkeypatch, outbox, 2)
    with caplog.at_level("INFO"):
        joined = await store.send(SID, JOINED)
        prechecked = await store.send(SID, PRECHECK)
    assert (joined.state, prechecked.state) == ("precheck", "in_qa")
    assert _seqs(outbox) == [] and store._unsynced == {SID}
    errors = [r.getMessage() for r in caplog.records if r.levelno >= 40]
    assert errors and all("OSError" in m and "outbox down" not in m for m in errors)
    await store.sweep_due()
    ctx = await _state(store, SID)
    assert _seqs(outbox) == list(range(1, ctx.webhook_seq + 1)) and ctx.webhook_seq > 2
    assert store._unsynced == set()


async def test_a_history_gap_queues_what_is_left_and_moves_the_mark_on(store, outbox, monkeypatch, caplog):
    """T10(1): the saver lost a step. The copy queues the rest, moves the high-water to the newest seq, logs one ERROR
    and leaves ``_unsynced``; the next event is copied from there (the BE sees the seq hole and reads by GET)."""
    from app.orchestrator.store.graph import Session, WebhookHistoryGap
    await store.create_v2(SPEC)
    _failing(monkeypatch, outbox, 2)
    await store.send(SID, JOINED)
    await store.send(SID, PRECHECK)
    assert _seqs(outbox) == [] and store._unsynced == {SID}
    real = Session.webhooks_since

    def with_a_hole(self, seq):
        hooks = real(self, seq)
        raise WebhookHistoryGap([h for h in hooks if h["seq"] != 2])

    monkeypatch.setattr(Session, "webhooks_since", with_a_hole)
    with caplog.at_level("INFO"):
        await store.sweep_due()
        await store.sweep_due()  # nothing left to repair: no second line
    ctx = await _state(store, SID)
    assert ctx.webhook_seq > 2
    assert _seqs(outbox) == [n for n in range(1, ctx.webhook_seq + 1) if n != 2]
    assert outbox.high_water(SID) == store._webhook_hw[SID] == ctx.webhook_seq
    assert store._unsynced == set()
    errors = [r.getMessage() for r in caplog.records if r.levelno >= 40 and "gap" in r.getMessage()]
    assert len(errors) == 1 and "WebhookHistoryGap" in errors[0] and SID in errors[0]
    monkeypatch.undo()
    await store.send(SID, {"type": "tick"})
    after = await _state(store, SID)
    assert max(_seqs(outbox)) == after.webhook_seq and 2 not in _seqs(outbox)


async def test_the_next_good_call_copies_what_the_failed_ones_missed(store, outbox, monkeypatch):
    await store.create_v2(SPEC)
    _failing(monkeypatch, outbox, 1)
    await store.send(SID, JOINED)
    assert _seqs(outbox) == []
    await store.send(SID, PRECHECK)
    ctx = await _state(store, SID)
    assert _seqs(outbox) == list(range(1, ctx.webhook_seq + 1)) and store._unsynced == set()


async def test_restart_repairs_missing_webhooks(saver, clock, tmp_path):
    registry = MemoryRegistry()
    full = MemoryOutbox()
    first = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry, outbox=full)
    await first.create_v2(SPEC)
    await first.send(SID, JOINED)
    await first.send(SID, PRECHECK)
    await first.jobs.settle(SID)  # the opening question's job lands as a later step of its own
    top = (await _state(first, SID)).webhook_seq
    assert top > 1
    partial = MemoryOutbox()  # what a crash left: only the first message was copied
    partial.enqueue([full._rows[(SID, 1)].body], clock())
    second = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry, outbox=partial)
    assert await second.reopen() == 1
    assert second._unsynced == {SID}
    await second.sweep_due()
    assert _seqs(partial) == list(range(1, top + 1)) and second._unsynced == set()


async def test_completed_row_is_kept_until_outbox_caught_up(store, clock, outbox, monkeypatch):
    await store.create_v2(SPEC)
    clock.advance(10_000)  # no show: awaiting_hr
    await store.sweep_due()
    assert _row(store).state == "awaiting_hr"
    _failing(monkeypatch, outbox, 1)
    done = await store.send(SID, CANCEL)
    assert done.state == "canceled"
    assert _row(store) is not None  # the last webhook did not reach the outbox: the row stays
    assert store._unsynced == {SID}
    await store.sweep_due()
    ctx = await _state(store, SID)
    assert _row(store) is None and store._unsynced == set()
    assert _seqs(outbox) == list(range(1, ctx.webhook_seq + 1))


async def test_duplicate_event_id_queues_nothing_new(store, outbox):
    await store.create_v2(SPEC)
    event = {**JOINED, "event_id": "e-join"}
    first = await store.send(SID, event)
    before = (_seqs(outbox), outbox.pending_count())
    again = await store.send(SID, event)
    assert not first.duplicate and again.duplicate
    assert (_seqs(outbox), outbox.pending_count()) == before and again.last_seq == first.last_seq


async def test_idle_ticks_do_not_rewrite_the_registry_row(store, monkeypatch):
    await store.create_v2(SPEC)
    await store.send(SID, JOINED)
    await store.send(SID, PRECHECK)
    await store.jobs.settle(SID)  # the opening question's job has landed: its pending time left the row (a write)
    writes = []
    real = store.registry.upsert_open
    monkeypatch.setattr(store.registry, "upsert_open", lambda *a, **k: (writes.append(a), real(*a, **k)))
    for _ in range(3):
        view = await store.send(SID, TICK, caller="worker")
        assert view.idle
    assert writes == []
    await store.send(SID, {"type": "candidate_left"})  # a real change is written
    assert len(writes) == 1


async def test_a_failed_row_write_is_not_cached_as_written(store, monkeypatch):
    await store.create_v2(SPEC)
    real = store.registry.upsert_open

    def broken(*_a, **_k):
        raise OSError("registry down")

    monkeypatch.setattr(store.registry, "upsert_open", broken)
    await store.send(SID, JOINED)
    assert SID in store._unindexed
    monkeypatch.setattr(store.registry, "upsert_open", real)
    await store.send(SID, TICK, caller="worker")  # same state as the failed write: it must be written now
    assert _row(store).state == "precheck" and SID not in store._unindexed
