"""v2 proctoring marks (plan 2b, task 4): stable ids, ``superseded_by``, server time, sent to the Orchestrator only,
``worker_closed`` at the end. Fakes only: no LiveKit, no network."""

import asyncio
import json
import logging
import math
import time
from types import SimpleNamespace

import pytest

from app.agents.interview.v2 import proctor_v2
from app.agents.interview.v2.proctor_v2 import (
    DebouncedPusher,
    LocalProctorFeed,
    StableCheckpointBook,
    wire_proctoring_v2,
)
from app.contracts import ProctorCheckpoints, WorkerClosed
from app.proctor.episodes import EPISODE_GAP_S

SID = "s1"
T0 = 1000.0


def book(sid: str = SID, t0: float = T0) -> StableCheckpointBook:
    return StableCheckpointBook(sid, t0=t0)


def add(b: StableCheckpointBook, ts: float | None, kind: str = "gaze_away", *, now: float | None = None,
        browser: float | None = None, severity: str = "high"):
    return b.add(kind, severity, server_ts=ts, browser_ts=browser, now=ts if now is None else now)


# ---------- StableCheckpointBook ----------

def test_id_is_fixed_at_first_open_even_when_an_earlier_signal_arrives():
    b = book()
    first = add(b, 1010.0)
    add(b, 1007.0, now=1011.0)  # arrives late, is earlier
    assert [c.checkpoint_id for c in b.all()] == [first.checkpoint_id]
    assert first.checkpoint_id == "s1:gaze_away:1010.000"
    assert b.all()[0].start_ts == 1007.0 and b.all()[0].n_signals == 2


def test_a_growing_episode_keeps_its_id_and_extends():
    b = book()
    first = add(b, 1010.0)
    add(b, 1015.0)
    add(b, 1021.0)
    (only,) = b.all()
    assert only.checkpoint_id == first.checkpoint_id
    assert (only.start_ts, only.end_ts, only.n_signals) == (1010.0, 1021.0, 3)
    assert (only.start_s, only.end_s) == (10.0, 21.0)


def test_merge_marks_the_newer_checkpoint_superseded():
    b = book()
    older = add(b, 1010.0)
    newer = add(b, 1025.0)  # 15 s later: its own episode
    assert len(b.all()) == 2 and b.count() == 2
    add(b, 1017.0)  # bridges both (7 s and 8 s gaps)
    by_id = {c.checkpoint_id: c for c in b.all()}
    assert by_id[newer.checkpoint_id].superseded_by == older.checkpoint_id
    keeper = by_id[older.checkpoint_id]
    assert keeper.superseded_by is None
    assert (keeper.start_ts, keeper.end_ts, keeper.n_signals) == (1010.0, 1025.0, 3)
    assert b.count() == 1  # F16: the count skips superseded marks
    assert len(b.all()) == 2  # the superseded mark keeps its slot


def test_keeper_is_the_mark_opened_first_not_the_one_with_the_earlier_start():
    b = book()
    opened_first = add(b, 1100.0)
    opened_second = add(b, 1050.0)  # later arrival, earlier start, 50 s away: its own mark
    for ts in (1058.0, 1066.0, 1074.0, 1082.0, 1090.0):  # bridges, 8 s apart
        add(b, ts)
    by_id = {c.checkpoint_id: c for c in b.all()}
    assert by_id[opened_second.checkpoint_id].superseded_by == opened_first.checkpoint_id
    keeper = by_id[opened_first.checkpoint_id]
    assert keeper.superseded_by is None and keeper.start_ts == 1050.0 and keeper.checkpoint_id.endswith(":1100.000")


def test_a_chain_is_collapsed_onto_the_oldest_opened_mark():
    b = book()
    c = add(b, 1100.0)       # opened first
    a = add(b, 1010.0)       # opened second
    bb = add(b, 1030.0)      # opened third
    add(b, 1020.0)           # a + bb merge: bb superseded by a
    assert {x.checkpoint_id: x.superseded_by for x in b.all()}[bb.checkpoint_id] == a.checkpoint_id
    for ts in (1038.0, 1046.0, 1054.0, 1062.0, 1070.0, 1078.0, 1086.0, 1094.0):
        add(b, ts)           # everything joins c
    sup = {x.checkpoint_id: x.superseded_by for x in b.all()}
    assert sup[c.checkpoint_id] is None
    assert sup[a.checkpoint_id] == c.checkpoint_id and sup[bb.checkpoint_id] == c.checkpoint_id


def test_other_kinds_do_not_merge():
    b = book()
    add(b, 1010.0, "gaze_away")
    add(b, 1012.0, "tab_switch")
    assert b.count() == 2 and all(c.superseded_by is None for c in b.all())


def test_signal_time_is_the_server_time():
    b = book()
    cp = add(b, 1010.0, browser=1310.0)  # the browser clock is 300 s off
    assert cp.start_ts == 1010.0 and cp.end_ts == 1010.0
    assert cp.checkpoint_id == "s1:gaze_away:1010.000"


@pytest.mark.parametrize("bad", [None, math.nan, math.inf, -5.0, 0.0, 1e12, True])
def test_missing_or_invalid_server_time_falls_back_to_now(bad):
    b = book()
    cp = b.add("gaze_away", "high", server_ts=bad, browser_ts=1234.0, now=1050.0)
    assert cp.start_ts == 1050.0


@pytest.mark.parametrize("bad_browser", [None, math.nan, "x", 1e12])
def test_a_bad_browser_time_changes_nothing(bad_browser):
    b = book()
    cp = b.add("gaze_away", "high", server_ts=1010.0, browser_ts=bad_browser, now=1010.0)
    assert cp.start_ts == 1010.0 and b.count() == 1


def test_browser_time_orders_signals_that_share_a_server_time():
    b = book()
    add(b, 1010.0, browser=1009.5)
    add(b, 1010.0, browser=1009.0)
    (only,) = b.all()
    assert only.n_signals == 2 and only.start_ts == only.end_ts == 1010.0


def test_low_severity_is_ignored():
    b = book()
    assert add(b, 1010.0, severity="low") is None
    assert add(b, 1010.0, severity="info") is None
    assert b.count() == 0 and b.all() == [] and b.take_dirty() == []


def test_every_checkpoint_carries_the_session_id():
    b = book("abc-123")
    add(b, 1010.0)
    add(b, 1030.0, "tab_switch")
    assert b.all() and all(c.session_id == "abc-123" and c.checkpoint_id.startswith("abc-123:") for c in b.all())


def test_note_is_the_fixed_template():
    b = book()
    add(b, 1010.0)
    add(b, 1014.0)
    assert b.all()[0].note == "Nhìn ra ngoài màn hình (2 tín hiệu trong khoảng 4 giây)"


def test_dirty_has_what_changed_including_a_superseded_mark_and_put_back_restores():
    b = book()
    older = add(b, 1010.0)
    newer = add(b, 1025.0)
    assert {c.checkpoint_id for c in b.take_dirty()} == {older.checkpoint_id, newer.checkpoint_id}
    assert b.take_dirty() == []
    add(b, 1017.0)
    dirty = b.take_dirty()
    assert {c.checkpoint_id for c in dirty} == {older.checkpoint_id, newer.checkpoint_id}
    assert [c for c in dirty if c.checkpoint_id == newer.checkpoint_id][0].superseded_by == older.checkpoint_id
    b.put_back(dirty)
    assert {c.checkpoint_id for c in b.take_dirty()} == {older.checkpoint_id, newer.checkpoint_id}


def test_a_superseded_mark_is_not_changed_by_later_signals():
    b = book()
    older = add(b, 1010.0)
    newer = add(b, 1025.0)
    add(b, 1017.0)
    b.take_dirty()
    add(b, 1030.0)  # extends the keeper only
    assert [c.checkpoint_id for c in b.take_dirty()] == [older.checkpoint_id]
    assert {c.checkpoint_id: c for c in b.all()}[newer.checkpoint_id].end_ts == 1025.0


# ---------- DebouncedPusher ----------

class Pushes:
    def __init__(self, results=None, hang: bool = False) -> None:
        self.calls: list[list] = []
        self.results = list(results or [])
        self.hang = hang

    async def __call__(self, cps) -> bool:
        self.calls.append(list(cps))
        if self.hang:
            await asyncio.Event().wait()
        if self.results:
            r = self.results.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        return True


async def _until(predicate, timeout: float = 2.0) -> None:
    async def poll() -> None:
        while not predicate():
            await asyncio.sleep(0.005)
    await asyncio.wait_for(poll(), timeout)


async def test_pusher_first_signal_goes_at_once_then_a_burst_is_one_request():
    b = book()
    push = Pushes()
    p = DebouncedPusher(push, b, debounce_s=0.05)
    add(b, 1010.0)
    p.schedule()
    await _until(lambda: len(push.calls) == 1)
    for ts in (1011.0, 1012.0, 1013.0):
        add(b, ts)
        p.schedule()
    await _until(lambda: len(push.calls) == 2)
    await asyncio.sleep(0.15)
    assert len(push.calls) == 2
    assert push.calls[1][0].n_signals == 4
    await p.final(1.0)


async def test_pusher_puts_back_on_failure_and_a_later_signal_carries_it():
    b = book()
    push = Pushes([False])
    p = DebouncedPusher(push, b, debounce_s=0.01)
    add(b, 1010.0)
    p.schedule()
    await _until(lambda: len(push.calls) == 1)
    await asyncio.sleep(0.02)
    add(b, 1030.0, "tab_switch")
    p.schedule()
    await _until(lambda: len(push.calls) == 2)
    assert {c.kind for c in push.calls[1]} == {"gaze_away", "tab_switch"}
    await p.final(1.0)


async def test_pusher_survives_a_push_that_raises():
    b = book()
    push = Pushes([RuntimeError("boom"), True])
    p = DebouncedPusher(push, b, debounce_s=0.01)
    add(b, 1010.0)
    p.schedule()
    await _until(lambda: len(push.calls) == 1)
    await asyncio.sleep(0.02)
    add(b, 1012.0)
    p.schedule()
    await _until(lambda: len(push.calls) == 2)
    await p.final(1.0)


async def test_final_sends_everything_once_and_nothing_after():
    b = book()
    push = Pushes()
    p = DebouncedPusher(push, b, debounce_s=0.01)
    older = add(b, 1010.0)
    newer = add(b, 1025.0)
    add(b, 1017.0)
    await p.final(1.0)
    assert len(push.calls) == 1
    assert {c.checkpoint_id for c in push.calls[0]} == {older.checkpoint_id, newer.checkpoint_id}
    add(b, 1100.0)
    p.schedule()
    await asyncio.sleep(0.05)
    assert len(push.calls) == 1


async def test_final_with_no_marks_sends_nothing():
    push = Pushes()
    await DebouncedPusher(push, book(), debounce_s=0.01).final(1.0)
    assert push.calls == []


async def test_a_batch_over_100_is_split():
    b = book()
    for i in range(250):
        add(b, 2000.0 + i * 30)  # every signal is its own mark
    push = Pushes()
    p = DebouncedPusher(push, b, debounce_s=0.01)
    await p.final(1.0)
    assert [len(c) for c in push.calls] == [100, 100, 50]


async def test_a_failed_chunk_puts_back_itself_and_the_rest():
    b = book()
    for i in range(150):
        add(b, 2000.0 + i * 30)
    push = Pushes([True, False])
    p = DebouncedPusher(push, b, debounce_s=0.01)
    p.schedule()
    await _until(lambda: len(push.calls) == 2)
    await asyncio.sleep(0.02)
    assert len(b.take_dirty()) == 50


async def test_final_is_bounded_by_its_timeout():
    b = book()
    add(b, 1010.0)
    p = DebouncedPusher(Pushes(hang=True), b, debounce_s=0.01)
    t = time.monotonic()
    await p.final(0.05)
    assert time.monotonic() - t < 1.0


# ---------- other_voice confidence ----------

def _voice(b: StableCheckpointBook, ts: float, level: str | None):
    return b.add("other_voice", "high", server_ts=ts, browser_ts=None, now=ts, level=level)


def test_other_voice_note_has_level():
    b = book()
    assert _voice(b, 1010.0, "cao").note == "Giọng người khác (1 tín hiệu), độ chắc cao"
    b2 = book()
    assert _voice(b2, 1010.0, "vua").note == "Giọng người khác (1 tín hiệu), độ chắc vừa"
    b3 = book()
    assert _voice(b3, 1010.0, None).note.endswith(", độ chắc vừa")


def test_episode_level_is_highest():
    b = book()
    _voice(b, 1010.0, "cao")
    cp = _voice(b, 1015.0, "vua")
    assert cp.n_signals == 2 and cp.note.endswith(", độ chắc cao")
    b2 = book()
    _voice(b2, 1010.0, "vua")
    cp2 = _voice(b2, 1015.0, "cao")
    assert cp2.note == "Giọng người khác (2 tín hiệu trong khoảng 5 giây), độ chắc cao"
    # a separate later episode does not inherit the level
    cp3 = _voice(b2, 1500.0, "vua")
    assert cp3.note.endswith(", độ chắc vừa")
    assert b2.all()[0].note.endswith(", độ chắc cao")


def test_other_kinds_note_unchanged():
    b = book()
    cp = b.add("gaze_away", "high", server_ts=1010.0, browser_ts=None, now=1010.0, level="cao")
    assert cp.note == "Nhìn ra ngoài màn hình (1 tín hiệu)"


# ---------- LocalProctorFeed ----------

def test_feed_buffers_before_attach():
    feed = LocalProctorFeed()
    for i in range(60):
        feed.emit("other_voice", 1000.0 + i, "cao")
    got: list = []
    feed.attach(lambda kind, ts, level: got.append((kind, ts, level)))
    assert len(got) == 50 and got[0] == ("other_voice", 1000.0, "cao")
    feed.emit("other_voice", 2000.0, "vua")  # after attach: straight through
    assert got[-1] == ("other_voice", 2000.0, "vua") and len(got) == 51


def test_feed_logs_a_count_when_the_pre_attach_buffer_dropped_signals(caplog):
    caplog.set_level(logging.WARNING, logger="interview-agent")
    feed = LocalProctorFeed()
    for i in range(55):
        feed.emit("other_voice", 1000.0 + i, "cao")
    feed.attach(lambda *a: None)
    msgs = [r.getMessage() for r in caplog.records if "dropped" in r.getMessage()]
    assert len(msgs) == 1 and "5" in msgs[0]
    quiet = LocalProctorFeed()
    quiet.emit("other_voice", 1000.0, "cao")
    quiet.attach(lambda *a: None)  # nothing dropped: nothing logged
    assert len([r for r in caplog.records if "dropped" in r.getMessage()]) == 1


def test_feed_logs_dropped_count_at_close_when_never_attached(caplog):
    caplog.set_level(logging.WARNING, logger="interview-agent")
    feed = LocalProctorFeed()
    for i in range(52):
        feed.emit("other_voice", 1000.0 + i, "cao")
    feed.close()
    assert len([r for r in caplog.records if "dropped" in r.getMessage()]) == 1


def test_feed_drops_after_close():
    feed = LocalProctorFeed()
    got: list = []
    feed.attach(lambda *a: got.append(a))
    feed.emit("other_voice", 1000.0, "cao")
    feed.close()
    feed.emit("other_voice", 1001.0, "cao")
    assert len(got) == 1
    late = LocalProctorFeed()
    late.emit("other_voice", 1000.0, "cao")
    late.close()
    late.attach(lambda *a: got.append(a))  # nothing buffered is delivered after close
    late.emit("other_voice", 1002.0, "cao")
    assert len(got) == 1


def test_feed_handler_error_does_not_reach_the_emitter():
    feed = LocalProctorFeed()

    def boom(*_a):
        raise RuntimeError("x")

    feed.attach(boom)
    feed.emit("other_voice", 1000.0, "cao")


# ---------- wire_proctoring_v2 ----------

class _Packet:
    def __init__(self, payload: dict, identity: str | None = None) -> None:
        self.data = json.dumps(payload).encode()
        self.participant = SimpleNamespace(identity=identity) if identity is not None else None


class _Local:
    def __init__(self) -> None:
        self.sent: list[tuple[dict, list[str] | None]] = []

    async def publish_data(self, payload, *, reliable, destination_identities=None) -> None:
        self.sent.append((json.loads(payload), destination_identities))


class _Room:
    def __init__(self, metadata: str | None = None) -> None:
        self.handlers: dict[str, list] = {}
        self.local_participant = _Local()
        self.remote_participants: dict = {}
        self.metadata = metadata
        self.name = "room-1"

    def on(self, event: str):
        def _decorator(fn):
            self.handlers.setdefault(event, []).append(fn)
            return fn
        return _decorator

    def emit(self, event: str, *args) -> None:
        for fn in list(self.handlers.get(event, [])):
            fn(*args)

    def of_type(self, kind: str) -> list[tuple[dict, list[str] | None]]:
        return [(m, to) for m, to in self.local_participant.sent if m.get("type") == kind]


class _Sender:
    """A fake ``send_event``: records events and answers a scripted result (bool or a reply dict)."""

    def __init__(self, results=None, hang_types=()) -> None:
        self.events: list[dict] = []
        self.results = list(results or [])
        self.hang_types = set(hang_types)

    async def __call__(self, event: dict):
        self.events.append(event)
        if event["type"] in self.hang_types:
            await asyncio.Event().wait()
        return self.results.pop(0) if self.results else True

    def of_type(self, kind: str) -> list[dict]:
        return [e for e in self.events if e["type"] == kind]


_RIGS: list["Rig"] = []


@pytest.fixture(autouse=True)
async def _close_rigs():
    yield
    for rig in _RIGS:
        rig.closed.set()
    await asyncio.sleep(0.05)
    _RIGS.clear()


class Rig:
    def __init__(self, sender: _Sender | None = None, metadata: str | None = None, job_id: str = "AJ_job1",
                 with_api: bool = True, local: LocalProctorFeed | None = None) -> None:
        self.room = _Room(metadata)
        self.closed = asyncio.Event()
        self.sender = sender or _Sender()
        self.saved: list = []
        self.shutdown_callbacks: list = []
        extra = {}
        if with_api:
            async def update_room_metadata(req) -> None:
                self.saved.append(req)
            extra["api"] = SimpleNamespace(room=SimpleNamespace(update_room_metadata=update_room_metadata))
        self.ctx = SimpleNamespace(room=self.room, add_shutdown_callback=self.shutdown_callbacks.append, **extra)
        _RIGS.append(self)
        self.t0 = wire_proctoring_v2(self.ctx, self.closed, SID, self.sender, job_id, local=local)

    def signal(self, kind: str = "tab_switch", severity: str = "high", ts: float | None = None,
               server_ts: float | None = None, identity: str | None = None) -> None:
        msg: dict = {"type": "proctor:violation", "kind": kind, "severity": severity}
        if ts is not None:
            msg["ts"] = ts
        if server_ts is not None:
            msg["server_ts"] = server_ts
        self.room.emit("data_received", _Packet(msg, identity))

    async def close(self) -> None:
        self.closed.set()
        await _until(lambda: self.sender.of_type("worker_closed"))
        await asyncio.sleep(0.02)


async def test_signals_go_to_the_orchestrator_as_proctor_checkpoints():
    rig = Rig()
    now = time.time()
    rig.signal("gaze_away", server_ts=now, ts=now + 300)
    await _until(lambda: rig.sender.of_type("proctor_checkpoints"))
    event = rig.sender.of_type("proctor_checkpoints")[0]
    ProctorCheckpoints.model_validate({**event, "ts": 1.0})  # the server's own model accepts it
    (cp,) = event["checkpoints"]
    assert cp["session_id"] == SID and cp["checkpoint_id"].startswith(f"{SID}:gaze_away:")
    assert cp["start_ts"] == now and cp["superseded_by"] is None


async def test_non_high_signals_send_nothing():
    rig = Rig()
    rig.signal("gaze_away", severity="low", server_ts=time.time())
    await asyncio.sleep(0.1)
    assert rig.sender.events == [] and rig.room.local_participant.sent == []


async def test_violation_without_server_time_uses_now():
    rig = Rig()
    before = time.time()
    rig.signal("tab_switch", ts=5.0)  # a BE that did not stamp server_ts: arrival time, not the browser's
    await _until(lambda: rig.sender.of_type("proctor_checkpoints"))
    cp = rig.sender.of_type("proctor_checkpoints")[0]["checkpoints"][0]
    assert before <= cp["start_ts"] <= time.time()


async def test_violation_from_a_participant_is_dropped(caplog):
    rig = Rig()
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        rig.signal("tab_switch", server_ts=time.time(), identity="candidate-s1")
    await asyncio.sleep(0.1)
    assert rig.sender.events == [] and rig.room.local_participant.sent == []
    assert "dropped" in caplog.text


async def test_hr_live_messages_go_to_hr_prefix_only():
    rig = Rig()
    rig.room.remote_participants.update({"iv-s1-1": object(), "candidate-s1": object(), "hr-s1-2": object()})
    now = time.time()
    rig.signal("tab_switch", server_ts=now)
    await _until(lambda: rig.room.of_type("ui:proctor_checkpoint"))
    sent = rig.room.local_participant.sent
    assert {m["type"] for m, _ in sent} == {"ui:proctor_count", "ui:proctor_checkpoint"}
    for _msg, to in sent:
        assert to and all(i.startswith("hr-s1-") for i in to)
        assert "iv-s1-1" not in to and "candidate-s1" not in to
        assert {f"hr-s1-{n}" for n in range(1, 6)} <= set(to)  # F3: hidden HR tabs are reached without being listed
    count = rig.room.of_type("ui:proctor_count")[0][0]
    assert count["count"] == 1 and count["kind"] == "tab_switch"
    assert rig.room.of_type("ui:proctor_checkpoint")[0][0]["checkpoint"]["session_id"] == SID


async def test_marks_are_silent_for_the_candidate_and_never_end_the_session():
    rig = Rig()
    t = time.time()
    for i in range(12):  # separate episodes, more than twice the limit that once ended an interview
        rig.signal("tab_switch", server_ts=t + i * (EPISODE_GAP_S + 5))
    await _until(lambda: len(rig.room.of_type("ui:proctor_checkpoint")) == 12)
    await asyncio.sleep(0.1)
    assert not rig.closed.is_set()  # nothing ends the session
    for msg, to in rig.room.local_participant.sent:  # nothing for the whole room, the candidate or the mic
        assert to and all(i.startswith("hr-s1-") for i in to), msg
        assert msg["type"].startswith("ui:proctor_"), msg
    assert {e["type"] for e in rig.sender.events} == {"proctor_checkpoints"}


async def test_a_merge_tells_hr_the_marks_again_and_the_count_drops():
    rig = Rig()
    t = time.time()
    rig.signal("gaze_away", server_ts=t)
    rig.signal("gaze_away", server_ts=t + 15)
    rig.signal("gaze_away", server_ts=t + 7)
    await _until(lambda: rig.room.of_type("ui:proctor_checkpoints"))
    snapshot = rig.room.of_type("ui:proctor_checkpoints")[-1][0]["checkpoints"]
    assert len(snapshot) == 2  # the merged-away mark is there too, so HR's page can drop it
    keeper = [c for c in snapshot if c["superseded_by"] is None]
    gone = [c for c in snapshot if c["superseded_by"] is not None]
    assert len(keeper) == 1 and len(gone) == 1 and gone[0]["superseded_by"] == keeper[0]["checkpoint_id"]
    assert rig.room.of_type("ui:proctor_count")[-1][0]["count"] == 1


async def test_an_hr_tab_that_joins_late_gets_the_marks():
    rig = Rig()
    rig.room.emit("participant_connected", SimpleNamespace(identity="hr-s1-1"))  # nothing yet: nothing sent
    await asyncio.sleep(0.02)
    assert rig.room.local_participant.sent == []
    rig.signal("tab_switch", server_ts=time.time())
    await _until(lambda: rig.room.of_type("ui:proctor_checkpoint"))
    rig.room.emit("participant_connected", SimpleNamespace(identity="iv-s1-1"))
    rig.room.emit("participant_connected", SimpleNamespace(identity="hr-s1-1"))
    await _until(lambda: rig.room.of_type("ui:proctor_checkpoints"))
    assert len(rig.room.of_type("ui:proctor_checkpoints")) == 1
    assert len(rig.room.of_type("ui:proctor_checkpoints")[0][0]["checkpoints"]) == 1


async def test_an_hr_tab_that_joins_after_a_merge_gets_the_superseded_mark_with_its_pointer():
    rig = Rig()
    t = time.time()
    for ts in (t, t + 15, t + 7):
        rig.signal("gaze_away", server_ts=ts)
    await _until(lambda: rig.room.of_type("ui:proctor_checkpoints"))
    before = len(rig.room.of_type("ui:proctor_checkpoints"))
    rig.room.emit("participant_connected", SimpleNamespace(identity="hr-s1-2"))
    await _until(lambda: len(rig.room.of_type("ui:proctor_checkpoints")) > before)
    snapshot = rig.room.of_type("ui:proctor_checkpoints")[-1][0]["checkpoints"]
    assert sorted(c["superseded_by"] is None for c in snapshot) == [False, True]
    assert rig.room.of_type("ui:proctor_count")[-1][0]["count"] == 1


async def test_final_push_sends_all_then_worker_closed():
    rig = Rig(job_id="AJ_job1")
    now = time.time()
    rig.signal("gaze_away", server_ts=now)
    rig.signal("tab_switch", server_ts=now + 1)
    await rig.close()
    types = [e["type"] for e in rig.sender.events]
    assert types[-1] == "worker_closed" and types.count("worker_closed") == 1
    assert types[-2] == "proctor_checkpoints"
    assert len(rig.sender.events[-2]["checkpoints"]) == 2
    WorkerClosed.model_validate({**rig.sender.events[-1], "ts": 1.0})
    assert rig.sender.events[-1]["job_id"] == "AJ_job1"


async def test_worker_closed_is_sent_even_with_no_marks():
    rig = Rig()
    await rig.close()
    assert [e["type"] for e in rig.sender.events] == ["worker_closed"]


async def test_worker_closed_job_id_is_made_valid():
    rig = Rig(job_id="_.-AJ job/1\n")
    await rig.close()
    job_id = rig.sender.of_type("worker_closed")[0]["job_id"]
    WorkerClosed.model_validate({"type": "worker_closed", "job_id": job_id, "ts": 1.0})
    assert job_id == "AJjob1"
    rig2 = Rig(job_id="")
    await rig2.close()
    assert rig2.sender.of_type("worker_closed")[0]["job_id"] == "job"


async def test_worker_closed_goes_even_when_the_final_push_times_out(monkeypatch):
    monkeypatch.setattr(proctor_v2, "FINAL_PUSH_TIMEOUT_S", 0.05)
    monkeypatch.setattr(proctor_v2, "WORKER_CLOSED_TIMEOUT_S", 0.05)
    rig = Rig(_Sender(hang_types={"proctor_checkpoints"}))
    rig.signal("tab_switch", server_ts=time.time())
    await _until(lambda: rig.sender.of_type("proctor_checkpoints"))
    await rig.close()
    assert rig.sender.of_type("worker_closed")


async def test_a_hanging_worker_closed_does_not_hold_the_close_for_ever(monkeypatch):
    monkeypatch.setattr(proctor_v2, "WORKER_CLOSED_TIMEOUT_S", 0.05)
    rig = Rig(_Sender(hang_types={"worker_closed"}))
    rig.closed.set()
    await _until(lambda: rig.sender.of_type("worker_closed"))
    await asyncio.sleep(0.15)
    assert len(rig.sender.of_type("worker_closed")) == 1  # (no hang left: the rig fixture would not clean up)


async def test_job_shutdown_without_closed_also_does_the_final_push():
    rig = Rig()
    rig.signal("tab_switch", server_ts=time.time())
    await _until(lambda: rig.sender.of_type("proctor_checkpoints"))
    (callback,) = rig.shutdown_callbacks
    await callback()
    assert [e["type"] for e in rig.sender.events][-1] == "worker_closed"


async def test_close_runs_once_and_later_signals_are_ignored():
    rig = Rig()
    await rig.close()
    rig.signal("tab_switch", server_ts=time.time())
    await asyncio.sleep(0.05)
    await rig.shutdown_callbacks[0]()
    assert [e["type"] for e in rig.sender.events] == ["worker_closed"]


async def test_a_failed_push_is_retried_by_the_final_push():
    rig = Rig(_Sender(results=[False]))
    rig.signal("tab_switch", server_ts=time.time())
    await _until(lambda: rig.sender.of_type("proctor_checkpoints"))
    await rig.close()
    assert len(rig.sender.of_type("proctor_checkpoints")) == 2


async def test_a_rejected_reply_is_logged_and_not_retried(caplog):
    reply = {"state": "in_qa", "rejected": ["too many checkpoints"], "actions": []}
    rig = Rig(_Sender(results=[reply]))
    with caplog.at_level(logging.WARNING, logger="interview-agent"):
        rig.signal("tab_switch", server_ts=time.time())
        await _until(lambda: rig.sender.of_type("proctor_checkpoints"))
        await asyncio.sleep(0.05)
    assert "rejected" in caplog.text and "too many checkpoints" not in caplog.text
    n = len(rig.sender.of_type("proctor_checkpoints"))
    rig.signal("tab_switch", server_ts=time.time() + 100)  # the mark that was rejected is not put back
    await _until(lambda: len(rig.sender.of_type("proctor_checkpoints")) == n + 1)
    assert len(rig.sender.of_type("proctor_checkpoints")[-1]["checkpoints"]) == 1


async def test_t0_is_saved_in_the_room_when_missing_and_returned():
    rig = Rig()
    t0 = rig.t0()
    assert abs(t0 - time.time()) < 5
    await _until(lambda: rig.saved)
    assert json.loads(rig.saved[0].metadata)["proctor_t0"] == t0
    assert rig.t0() == t0


async def test_t0_from_the_room_is_kept_and_not_saved_again():
    rig = Rig(metadata=json.dumps({"proctor_t0": 1234.5, "other": 1}))
    assert rig.t0() == 1234.5
    await asyncio.sleep(0.05)
    assert rig.saved == []
    rig.signal("tab_switch", server_ts=1244.5)
    await _until(lambda: rig.sender.of_type("proctor_checkpoints"))
    cp = rig.sender.of_type("proctor_checkpoints")[0]["checkpoints"][0]
    assert (cp["start_s"], cp["end_s"]) == (10.0, 10.0)


async def test_no_room_api_still_works():
    rig = Rig(with_api=False)
    assert rig.t0() > 0


async def test_t0_survives_a_new_job_from_the_job_snapshot():
    """The voice path wires proctoring BEFORE ctx.connect(): the live room metadata is still empty and the previous
    job's t0 is only in the job's room snapshot."""
    saved: list = []

    async def update_room_metadata(request) -> None:
        saved.append(request)

    room = _Room("")
    room.name = ""
    sender = _Sender()
    ctx = SimpleNamespace(
        room=room, add_shutdown_callback=lambda cb: None,
        api=SimpleNamespace(room=SimpleNamespace(update_room_metadata=update_room_metadata)),
        job=SimpleNamespace(room=SimpleNamespace(name="room-1", metadata=json.dumps({"proctor_t0": 1000.0}))))
    closed = asyncio.Event()
    t0 = wire_proctoring_v2(ctx, closed, SID, sender, "AJ_job1")
    assert t0() == 1000.0
    room.emit("data_received", _Packet({"type": "proctor:violation", "kind": "tab_switch", "severity": "high",
                                        "server_ts": 1012.0}))
    await _until(lambda: sender.of_type("proctor_checkpoints"))
    (cp,) = sender.of_type("proctor_checkpoints")[0]["checkpoints"]
    assert cp["start_s"] == 12.0
    await asyncio.sleep(0.05)
    assert saved == []  # the snapshot's t0 is kept, nothing is saved
    closed.set()
    await _until(lambda: sender.of_type("worker_closed"))


async def test_t0_is_saved_with_the_job_room_name_before_connect():
    """Before connect the live room has no name: the job's room name is used, the snapshot's other keys are kept."""
    saved: list = []

    async def update_room_metadata(request) -> None:
        saved.append(request)

    room = _Room("")
    room.name = ""
    ctx = SimpleNamespace(
        room=room, add_shutdown_callback=lambda cb: None,
        api=SimpleNamespace(room=SimpleNamespace(update_room_metadata=update_room_metadata)),
        job=SimpleNamespace(room=SimpleNamespace(name="room-1", metadata=json.dumps({"other": 7}))))
    closed = asyncio.Event()
    before = time.time()
    wire_proctoring_v2(ctx, closed, SID, _Sender(), "AJ_job1")
    await _until(lambda: saved)
    closed.set()
    await asyncio.sleep(0.05)
    (request,) = saved
    assert request.room == "room-1"
    meta = json.loads(request.metadata)
    assert meta["other"] == 7 and before <= meta["proctor_t0"] <= time.time()


async def test_logs_carry_no_detail_text(caplog):
    caplog.set_level(logging.DEBUG)
    rig = Rig()
    rig.room.emit("data_received", _Packet({"type": "proctor:violation", "kind": "gaze_away", "severity": "high",
                                            "server_ts": time.time(), "detail": "SECRET-DETAIL-TEXT looked at the phone"}))
    await _until(lambda: rig.sender.of_type("proctor_checkpoints"))
    await rig.close()
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "SECRET-DETAIL-TEXT" not in text and "looked at" not in text
    assert "proctoring violation: gaze_away (high)" in text
    assert "proctoring checkpoints pushed: 1" in text


async def test_a_failed_push_is_logged_once_by_the_worker(caplog):
    caplog.set_level(logging.DEBUG)
    rig = Rig(_Sender(results=[False]))
    rig.signal("gaze_away", server_ts=time.time())
    await _until(lambda: rig.sender.of_type("proctor_checkpoints"))
    await asyncio.sleep(0.1)
    msgs = [r.getMessage() for r in caplog.records if r.name == "interview-agent"]
    assert msgs.count("proctoring checkpoints push failed: 1") == 1
    assert not [m for m in msgs if "push error" in m]


async def test_shutdown_without_closed_leaves_no_pending_watcher():
    rig = Rig()
    await asyncio.wait_for(rig.shutdown_callbacks[0](), 2.0)
    await asyncio.sleep(0.05)
    leftover = [t for t in asyncio.all_tasks() if "_on_closed" in repr(t) and not t.done()]
    assert leftover == []  # the close-watcher was cancelled with the job


def test_the_v1_push_to_the_backend_is_not_used_here():
    assert not hasattr(proctor_v2, "BackendClient")


# ---------- worker-local signals ----------

async def test_local_signal_reaches_book_hr_and_push(caplog):
    caplog.set_level(logging.INFO, logger="interview-agent")
    feed = LocalProctorFeed()
    rig = Rig(local=feed)
    rig.room.remote_participants.update({"hr-s1-1": object()})
    now = time.time()
    feed.emit("other_voice", now, "cao")
    await _until(lambda: rig.sender.of_type("proctor_checkpoints"))
    (cp,) = rig.sender.of_type("proctor_checkpoints")[0]["checkpoints"]
    assert cp["kind"] == "other_voice" and cp["start_ts"] == now
    assert cp["note"] == "Giọng người khác (1 tín hiệu), độ chắc cao"
    await _until(lambda: rig.room.of_type("ui:proctor_checkpoint"))
    count = rig.room.of_type("ui:proctor_count")[0][0]
    assert count["count"] == 1 and count["kind"] == "other_voice"
    assert "proctoring local signal: other_voice (cao)" in caplog.text


async def test_local_signal_buffered_before_wire_is_delivered():
    feed = LocalProctorFeed()
    now = time.time()
    feed.emit("other_voice", now, "vua")
    rig = Rig(local=feed)
    await _until(lambda: rig.sender.of_type("proctor_checkpoints"))
    assert rig.sender.of_type("proctor_checkpoints")[0]["checkpoints"][0]["note"].endswith(", độ chắc vừa")


async def test_local_signal_ignored_when_closing():
    feed = LocalProctorFeed()
    rig = Rig(local=feed)
    await rig.close()
    feed.emit("other_voice", time.time(), "cao")
    await asyncio.sleep(0.05)
    assert not rig.sender.of_type("proctor_checkpoints")


async def test_relayed_other_voice_without_level_still_marks_vua():
    rig = Rig()
    rig.signal("other_voice", server_ts=time.time())
    await _until(lambda: rig.sender.of_type("proctor_checkpoints"))
    assert rig.sender.of_type("proctor_checkpoints")[0]["checkpoints"][0]["note"].endswith(", độ chắc vừa")
