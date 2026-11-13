"""Silent proctoring in the worker: signals become HR checkpoints, the candidate notices nothing.

Fakes only (room, session, backend): nothing is spoken, muted, ended; HR gets targeted messages and the backend
gets checkpoints. Every wait is bounded so a bug cannot hang the suite.
"""

import asyncio
import inspect
import json
import logging
import time
from types import SimpleNamespace

import pytest

from app.agents.interview import agent as agent_mod
from app.agents.interview.agent import _wire_proctoring
from app.config import settings
from app.proctor.episodes import EPISODE_GAP_S

IV = "iv-1"
HR = f"hr-{IV}"
WAIT = 2.0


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
    def __init__(self) -> None:
        self.handlers: dict[str, list] = {}
        self.local_participant = _Local()
        self.metadata = None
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


class _Session:
    """Any call at all on the session is a failure of silence: it is recorded and asserted empty."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str):
        def _call(*args, **kwargs):
            self.calls.append(name)
            raise AssertionError(f"session.{name} must not be called for a proctoring signal")
        return _call


class _Backend:
    def __init__(self, results: list[bool] | None = None, hang: bool = False) -> None:
        self.calls: list[list[dict]] = []
        self.results = list(results or [])
        self.hang = hang
        self.ended: list[str] = []

    async def upsert_proctor_checkpoints(self, interview_id, checkpoints) -> bool:
        assert interview_id == IV
        self.calls.append([cp.model_dump(mode="json") for cp in checkpoints])
        if self.hang:
            await asyncio.Event().wait()
        return self.results.pop(0) if self.results else True

    async def end_interview(self, interview_id) -> None:
        self.ended.append(interview_id)


_RIGS: list["_Rig"] = []


@pytest.fixture(autouse=True)
async def _close_rigs():
    """A rig's close-watcher task must not outlive its test."""
    yield
    for rig in _RIGS:
        rig.closed.set()
    await asyncio.sleep(0.05)
    _RIGS.clear()


class _Rig:
    def __init__(self, metadata: str | None = None, backend: _Backend | None = None, ctx_extra: dict | None = None):
        self.room = _Room()
        self.room.metadata = metadata
        self.session = _Session()
        self.closed = asyncio.Event()
        self.backend = backend or _Backend()
        self.shutdown_callbacks: list = []
        self.ctx = SimpleNamespace(
            room=self.room, add_shutdown_callback=self.shutdown_callbacks.append, **(ctx_extra or {})
        )
        _RIGS.append(self)
        _wire_proctoring(self.session, self.ctx, self.closed, self.backend, IV, "vi")

    def signal(self, kind="tab_switch", severity="high", ts=None, identity=None, **extra) -> None:
        msg = {"type": "proctor:violation", "kind": kind, "severity": severity, **extra}
        if ts is not None:
            msg["ts"] = ts
        self.room.emit("data_received", _Packet(msg, identity))


async def _until(predicate, timeout: float = WAIT) -> None:
    async def poll() -> None:
        while not predicate():
            await asyncio.sleep(0.005)
    await asyncio.wait_for(poll(), timeout)


async def _quiet(rig: _Rig, seconds: float = 0.1) -> None:
    await asyncio.sleep(seconds)


def _assert_silent(rig: _Rig) -> None:
    assert rig.session.calls == []  # no say / interrupt / clear_user_turn / commit_user_turn / generate_reply
    assert rig.backend.ended == []
    assert not rig.closed.is_set()
    for msg, to in rig.room.local_participant.sent:
        assert to == [HR], msg  # nothing proctoring-related ever goes to the whole room or the candidate
        assert msg["type"].startswith("ui:proctor_"), msg  # and in particular no control:mic


async def test_violation_is_silent_for_the_candidate():
    rig = _Rig()
    rig.signal("phone_detected", ts=time.time())
    rig.signal("tab_switch", ts=time.time())
    await _until(lambda: len(rig.backend.calls) >= 1)
    await _quiet(rig)
    _assert_silent(rig)
    assert [m["type"] for m, _ in rig.room.local_participant.sent].count("control:mic") == 0


async def test_hr_gets_count_and_checkpoint():
    rig = _Rig()
    t = time.time()
    rig.signal("gaze_away", ts=t)
    await _until(lambda: rig.room.of_type("ui:proctor_checkpoint"))
    (count, count_to), = rig.room.of_type("ui:proctor_count")
    assert count == {"type": "ui:proctor_count", "count": 1, "kind": "gaze_away"} and count_to == [HR]
    (cp_msg, cp_to), = rig.room.of_type("ui:proctor_checkpoint")
    assert cp_to == [HR]
    cp = cp_msg["checkpoint"]
    assert cp["kind"] == "gaze_away" and cp["n_signals"] == 1
    assert cp["checkpoint_id"] == f"{IV}:gaze_away:{t:.3f}"
    # a second signal of the same episode: same count, no new checkpoint message
    rig.signal("gaze_away", ts=t + 1)
    await _quiet(rig)
    assert len(rig.room.of_type("ui:proctor_checkpoint")) == 1
    assert len(rig.room.of_type("ui:proctor_count")) == 1


@pytest.mark.parametrize("via", ["orchestrator_style_ctx", "live_room_ctx"])
async def test_many_episodes_never_end_the_session(via):
    # the job snapshot (Orchestrator path wires before connect) or the live room metadata (legacy path)
    if via == "orchestrator_style_ctx":
        rig = _Rig()
        rig.room.metadata = None
        rig.ctx.job = SimpleNamespace(room=SimpleNamespace(name="room-1", metadata=None))
    else:
        rig = _Rig(metadata=json.dumps({"other": 1}))
    n = 2 * settings.proctoring_max_violations
    t = time.time()
    for i in range(n):
        rig.signal("tab_switch", ts=t + i * (EPISODE_GAP_S + 5))  # separate episodes
    await _until(lambda: rig.room.of_type("ui:proctor_count") and rig.room.of_type("ui:proctor_count")[-1][0]["count"] == n)
    await _quiet(rig)
    _assert_silent(rig)
    assert len(rig.room.of_type("ui:proctor_checkpoint")) == n


def test_both_entrypoints_wire_the_same_silent_signature():
    # the legacy path (entrypoint) and the Orchestrator path (_run_orchestrator_session) call it without reminder hooks
    legacy = inspect.getsource(agent_mod.entrypoint)
    orch = inspect.getsource(agent_mod._run_orchestrator_session)
    assert "_wire_proctoring(session, ctx, closed, backend, config.interview_id, config.language)" in legacy
    assert "_wire_proctoring(session, ctx, closed, backend, interview_id, config.language)" in orch
    assert list(inspect.signature(_wire_proctoring).parameters) == [
        "session", "ctx", "closed", "backend", "interview_id", "language",
    ]


async def test_info_and_tab_return_do_nothing():
    rig = _Rig()
    rig.signal("gaze_away", severity="info", ts=time.time())
    rig.signal("tab_return", severity="info", ts=time.time())
    rig.signal("tab_switch", severity="low", ts=time.time())
    await _quiet(rig, 0.2)
    assert rig.room.local_participant.sent == []
    assert rig.backend.calls == []


async def test_participant_violation_is_dropped():
    rig = _Rig()
    rig.signal("phone_detected", ts=time.time(), identity="candidate-iv-1")
    rig.signal("phone_detected", ts=time.time(), identity="hr-iv-1")
    await _quiet(rig, 0.2)
    assert rig.room.local_participant.sent == []
    assert rig.backend.calls == []
    rig.closed.set()
    await _quiet(rig, 0.1)
    assert rig.backend.calls == []  # nothing in the book: nothing to push on close either


async def test_burst_is_coalesced():
    rig = _Rig()
    t = time.time()
    for i in range(20):
        rig.signal("gaze_away", ts=t + i * 0.025)
        await asyncio.sleep(0.025)  # 20 signals in about 0.5 s
    await _until(lambda: rig.backend.calls and rig.backend.calls[-1][0]["n_signals"] == 20, timeout=4.0)
    await _quiet(rig, 0.3)
    assert len(rig.backend.calls) <= 2
    assert rig.backend.calls[-1][0]["n_signals"] == 20


async def test_push_failure_keeps_pending():
    rig = _Rig(backend=_Backend(results=[False, True]))
    t = time.time()
    rig.signal("tab_switch", ts=t)
    await _until(lambda: len(rig.backend.calls) == 1)
    await _quiet(rig)
    rig.signal("phone_detected", ts=t + 100)  # a later signal triggers the next push
    await _until(lambda: len(rig.backend.calls) == 2)
    second = rig.backend.calls[1]
    assert {cp["kind"] for cp in second} == {"tab_switch", "phone_detected"}  # the failed one went along


async def test_failed_push_is_retried_by_a_signal_that_came_during_it():
    gate = asyncio.Event()

    class _Slow(_Backend):
        async def upsert_proctor_checkpoints(self, interview_id, checkpoints) -> bool:
            ok = await super().upsert_proctor_checkpoints(interview_id, checkpoints)
            if len(self.calls) == 1:
                await gate.wait()
            return ok

    rig = _Rig(backend=_Slow(results=[False, True]))
    t = time.time()
    rig.signal("tab_switch", ts=t)
    await _until(lambda: len(rig.backend.calls) == 1)
    rig.signal("phone_detected", ts=t + 100)  # arrives while the first push is in flight
    gate.set()
    await _until(lambda: len(rig.backend.calls) == 2, timeout=4.0)
    assert {cp["kind"] for cp in rig.backend.calls[1]} == {"tab_switch", "phone_detected"}


async def test_close_pushes_the_full_list_once():
    rig = _Rig()
    t = time.time()
    rig.signal("tab_switch", ts=t)
    rig.signal("phone_detected", ts=t + 100)
    await _until(lambda: rig.backend.calls)
    before = len(rig.backend.calls)
    rig.closed.set()
    await _until(lambda: len(rig.backend.calls) == before + 1)
    last = rig.backend.calls[-1]
    assert {cp["kind"] for cp in last} == {"tab_switch", "phone_detected"}
    # the job-shutdown hook that follows does not push a second time
    await asyncio.wait_for(rig.shutdown_callbacks[0](), WAIT)
    rig.signal("gaze_away", ts=t + 300)  # after the close: dropped
    await _quiet(rig, 0.2)
    assert len(rig.backend.calls) == before + 1


async def test_job_shutdown_without_closed_pushes_the_full_list():
    rig = _Rig()
    rig.signal("tab_switch", ts=time.time())
    await _until(lambda: rig.backend.calls)
    await asyncio.wait_for(rig.shutdown_callbacks[0](), WAIT)
    assert len(rig.backend.calls) == 2  # the loop's push + the final one with book.all()


async def test_close_push_is_bounded(monkeypatch):
    monkeypatch.setattr(agent_mod, "FINAL_PUSH_TIMEOUT_S", 0.3)
    rig = _Rig(backend=_Backend(hang=True))
    rig.signal("tab_switch", ts=time.time())
    await _until(lambda: rig.backend.calls)  # the first push hangs in flight
    started = time.monotonic()
    await asyncio.wait_for(rig.shutdown_callbacks[0](), 0.3 + 0.5)
    assert time.monotonic() - started < 0.3 + 0.5
    assert len(rig.backend.calls) == 2  # the hung one was cancelled, the final one timed out
    assert not rig.closed.is_set()


async def test_t0_survives_a_new_job():
    api = SimpleNamespace(room=SimpleNamespace(update_room_metadata=None))
    saved: list = []

    async def _update(request):
        saved.append(request)
    api.room.update_room_metadata = _update
    rig = _Rig(metadata=json.dumps({"proctor_t0": 1000.0}), ctx_extra={"api": api})
    rig.signal("tab_switch", ts=1012.0)
    await _until(lambda: rig.backend.calls)
    (cp,) = rig.backend.calls[0]
    assert cp["start_s"] == 12.0 and cp["checkpoint_id"] == f"{IV}:tab_switch:1012.000"
    await _quiet(rig)
    assert saved == []  # an existing t0 is never overwritten


async def test_t0_is_saved_by_the_first_job():
    saved: list = []

    async def _update(request):
        saved.append(request)

    api = SimpleNamespace(room=SimpleNamespace(update_room_metadata=_update))
    before = time.time()
    _Rig(metadata=json.dumps({"other": 1}), ctx_extra={"api": api})
    await _until(lambda: saved)
    meta = json.loads(saved[0].metadata)
    assert meta["other"] == 1 and before <= meta["proctor_t0"] <= time.time()
    assert "proctor_episodes" not in meta  # the old count key is not written any more


async def test_hr_join_gets_the_full_list():
    rig = _Rig()
    t = time.time()
    rig.signal("tab_switch", ts=t)
    rig.signal("phone_detected", ts=t + 100)
    await _until(lambda: len(rig.room.of_type("ui:proctor_checkpoint")) == 2)
    rig.room.local_participant.sent.clear()
    rig.room.emit("participant_connected", SimpleNamespace(identity=f"candidate-{IV}"))
    await _quiet(rig)
    assert rig.room.local_participant.sent == []  # the candidate's own (re)join gets nothing
    rig.room.emit("participant_connected", SimpleNamespace(identity=HR))
    await _until(lambda: len(rig.room.local_participant.sent) == 2)
    (full, full_to), = rig.room.of_type("ui:proctor_checkpoints")
    assert full_to == [HR] and [c["kind"] for c in full["checkpoints"]] == ["tab_switch", "phone_detected"]
    (count, count_to), = rig.room.of_type("ui:proctor_count")
    assert count_to == [HR] and count["count"] == 2 and count["kind"] == "phone_detected"


async def test_logs_carry_no_detail_text(caplog):
    caplog.set_level(logging.DEBUG)
    rig = _Rig()
    rig.signal("gaze_away", ts=time.time(), detail="SECRET-DETAIL-TEXT looked at the phone")
    await _until(lambda: rig.backend.calls)
    rig.closed.set()
    await _quiet(rig)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "SECRET-DETAIL-TEXT" not in text and "looked at" not in text
    assert "proctoring violation: gaze_away (high)" in text
    assert "proctoring checkpoints pushed: 1" in text


async def test_push_failure_log_line(caplog):
    caplog.set_level(logging.INFO)
    rig = _Rig(backend=_Backend(results=[False]))
    rig.signal("gaze_away", ts=time.time())
    await _until(lambda: "proctoring checkpoints push failed: 1" in "\n".join(r.getMessage() for r in caplog.records))


# ---------- task 3 review: reload on the Orchestrator path (I3) and the small guards (M1, M2, M5) ----------

async def test_t0_survives_a_new_job_from_the_job_snapshot():
    """Orchestrator path: proctoring is wired BEFORE ctx.connect(), the live room metadata is still empty and the
    previous job's t0 is only in the job's room snapshot."""
    saved: list = []

    async def _update(request):
        saved.append(request)

    api = SimpleNamespace(room=SimpleNamespace(update_room_metadata=_update))
    rig = _Rig(metadata="", ctx_extra={
        "api": api,
        "job": SimpleNamespace(room=SimpleNamespace(name="room-1", metadata=json.dumps({"proctor_t0": 1000.0}))),
    })
    rig.signal("tab_switch", ts=1012.0)
    await _until(lambda: rig.backend.calls)
    (cp,) = rig.backend.calls[0]
    assert cp["start_s"] == 12.0 and cp["checkpoint_id"] == f"{IV}:tab_switch:1012.000"
    await _quiet(rig)
    assert saved == []  # the snapshot's t0 is kept, nothing is saved


async def test_t0_is_saved_with_the_job_room_name_before_connect():
    """Before connect the live room has no name: the job's room name is used, the snapshot's other keys are kept."""
    saved: list = []

    async def _update(request):
        saved.append(request)

    api = SimpleNamespace(room=SimpleNamespace(update_room_metadata=_update))
    room = _Room()
    room.name = ""
    room.metadata = ""
    ctx = SimpleNamespace(
        room=room, api=api,
        job=SimpleNamespace(room=SimpleNamespace(name="room-1", metadata=json.dumps({"other": 7}))),
    )
    before = time.time()
    closed = asyncio.Event()
    _wire_proctoring(_Session(), ctx, closed, _Backend(), IV, "vi")
    await _until(lambda: saved)
    closed.set()
    await _quiet(SimpleNamespace(), 0.05)
    (request,) = saved
    assert request.room == "room-1"
    meta = json.loads(request.metadata)
    assert meta["other"] == 7 and before <= meta["proctor_t0"] <= time.time()


async def test_a_raising_backend_does_not_kill_the_push_loop():
    class _Raising(_Backend):
        async def upsert_proctor_checkpoints(self, interview_id, checkpoints) -> bool:
            await super().upsert_proctor_checkpoints(interview_id, checkpoints)
            if len(self.calls) == 1:
                raise RuntimeError("boom")
            return True

    rig = _Rig(backend=_Raising())
    t = time.time()
    rig.signal("tab_switch", ts=t)
    await _until(lambda: len(rig.backend.calls) == 1)
    await _quiet(rig)
    rig.signal("phone_detected", ts=t + 100)  # the next signal pushes again, with the batch that failed
    await _until(lambda: len(rig.backend.calls) == 2)
    assert {cp["kind"] for cp in rig.backend.calls[1]} == {"tab_switch", "phone_detected"}


async def test_shutdown_without_closed_leaves_no_pending_watcher():
    rig = _Rig()
    await asyncio.wait_for(rig.shutdown_callbacks[0](), WAIT)
    await _quiet(rig, 0.05)
    leftover = [t for t in asyncio.all_tasks() if "_on_closed" in repr(t) and not t.done()]
    assert leftover == []  # the close-watcher was cancelled with the job


async def test_a_failed_push_is_logged_once_by_the_worker(caplog):
    caplog.set_level(logging.DEBUG)
    rig = _Rig(backend=_Backend(results=[False]))
    rig.signal("gaze_away", ts=time.time())
    await _until(lambda: rig.backend.calls)
    await _quiet(rig)
    msgs = [r.getMessage() for r in caplog.records if r.name == "interview-agent"]
    assert msgs.count("proctoring checkpoints push failed: 1") == 1
    assert not [m for m in msgs if "push error" in m]
