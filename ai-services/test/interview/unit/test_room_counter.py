"""R7: the proctoring count lives in the room metadata, so a reload (new worker job) keeps it.

Fakes only: no LiveKit server is ever called. Logs carry no metadata content.
"""

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from livekit import api as lk_api

from app.agents.interview import agent as agent_mod
from app.agents.interview.agent import _run_orchestrator_session, _wire_proctoring
from app.agents.interview.proctor_policy import ProctorEpisodes
from app.agents.interview.room_counter import merged_metadata, persist_count, read_count
from test.interview.integration.test_orchestrator_wiring import (
    WAIT,
    _Backend,
    _EpParticipant,
    _EpSess,
    _Room,
    _Rig,
    _settle,
    _violation,
)

KEY = "proctor_episodes"


# ---------- pure helpers ----------

@pytest.mark.parametrize(
    "metadata",
    [None, "", "not json", "[]", "3", "null", json.dumps({KEY: "x"}), json.dumps({KEY: None}),
     json.dumps({KEY: True}), json.dumps({KEY: -2}), json.dumps({KEY: 2.5}), json.dumps({"a": 1})],
)
def test_read_count_tolerates_bad_metadata(metadata):
    assert read_count(metadata) == 0


def test_read_count_reads_the_saved_number():
    assert read_count(json.dumps({"a": 1, KEY: 4})) == 4
    assert read_count(json.dumps({"n": 7}), key="n") == 7


def test_merged_metadata_keeps_backend_keys():
    backend = {"interview_id": "iv-1", "config": {"language": "vi"}, KEY: 1}
    out = json.loads(merged_metadata(json.dumps(backend), 3))
    assert out == {"interview_id": "iv-1", "config": {"language": "vi"}, KEY: 3}


@pytest.mark.parametrize("metadata", [None, "", "not json", "[1]", "7"])
def test_merged_metadata_without_an_object_starts_fresh(metadata):
    assert json.loads(merged_metadata(metadata, 2)) == {KEY: 2}


def test_merged_metadata_warns_on_a_non_object(caplog):
    with caplog.at_level(logging.WARNING):
        merged_metadata("secret-looking-text", 2)
    assert caplog.records and "secret-looking-text" not in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        merged_metadata(None, 2)  # the normal fresh room: nothing to warn about
    assert not caplog.records


class _Api:
    def __init__(self, exc: Exception | None = None) -> None:
        self.calls: list = []
        self.exc = exc
        self.room = SimpleNamespace(update_room_metadata=self._update)

    async def _update(self, request):
        self.calls.append(request)
        if self.exc:
            raise self.exc
        return None


async def test_persist_count_updates_the_room_metadata():
    api = _Api()
    await persist_count(api, "room-1", json.dumps({"a": 1}), 2)
    (request,) = api.calls
    assert isinstance(request, lk_api.UpdateRoomMetadataRequest)
    assert request.room == "room-1"
    assert json.loads(request.metadata) == {"a": 1, KEY: 2}


@pytest.mark.parametrize(
    "exc", [RuntimeError("network down"), PermissionError("no grant"), lk_api.TwirpError("not_found", "room gone", status=404)]
)
async def test_persist_count_swallows_errors(exc, caplog):
    with caplog.at_level(logging.WARNING):
        await persist_count(_Api(exc), "room-1", None, 2)  # must not raise
    assert caplog.records


async def test_persist_count_swallows_a_broken_api():
    await persist_count(SimpleNamespace(), "room-1", None, 2)  # no .room at all


# ---------- the worker seeds the count and saves each new one ----------

def _ctx(metadata: str | None, api) -> SimpleNamespace:
    room = _Room()
    room.local_participant = _EpParticipant()
    room.metadata = metadata
    room.name = "room-1"
    return SimpleNamespace(room=room, api=api)


async def _until(predicate) -> None:
    async def poll() -> None:
        while not predicate():
            await asyncio.sleep(0.005)
    await asyncio.wait_for(poll(), WAIT)


async def test_legacy_path_seeds_from_room_metadata_and_ends(monkeypatch):
    monkeypatch.setattr(agent_mod, "_PROCTOR_END_AFTER", 5)
    monkeypatch.setattr(agent_mod, "_PROCTOR_MIC_ACK_TIMEOUT", 0.001)
    api = _Api()
    ctx = _ctx(json.dumps({"interview_id": "iv-1", KEY: 4}), api)
    reminding, closed, backend, ended = asyncio.Event(), asyncio.Event(), _Backend(), []
    sess = _EpSess(reminding)
    _wire_proctoring(sess, ctx, closed, reminding, backend, "iv-1", "vi",
                     on_end=lambda: ended.append(1))
    ctx.room.emit("data_received", _violation("tab_switch"))  # the 5th violation after a reload
    await asyncio.wait_for(closed.wait(), WAIT)
    await _until(lambda: api.calls)
    assert ended == [1] and backend.ended == ["iv-1"]
    assert json.loads(api.calls[0].metadata) == {"interview_id": "iv-1", KEY: 5}


async def test_legacy_path_starts_at_one_without_metadata(monkeypatch):
    monkeypatch.setattr(agent_mod, "_PROCTOR_END_AFTER", 5)
    monkeypatch.setattr(agent_mod, "_PROCTOR_MIC_ACK_TIMEOUT", 0.001)
    api = _Api()
    ctx = _ctx(None, api)
    reminding = asyncio.Event()
    sess = _EpSess(reminding)
    _wire_proctoring(sess, ctx, asyncio.Event(), reminding, _Backend(), "iv-1", "vi")
    ctx.room.emit("data_received", _violation("tab_switch"))
    await _settle(reminding, sess, 1)
    await _until(lambda: api.calls)
    assert json.loads(api.calls[0].metadata) == {KEY: 1}


async def test_episodes_path_saves_each_new_episode(monkeypatch):
    monkeypatch.setattr(agent_mod, "_PROCTOR_MIC_ACK_TIMEOUT", 0.001)
    api = _Api()
    ctx = _ctx(json.dumps({"keep": "me", KEY: 2}), api)
    reminding = asyncio.Event()
    sess = _EpSess(reminding)
    eps = ProctorEpisodes(end_after=5, cooldown_s=15.0, start_count=2)
    _wire_proctoring(sess, ctx, asyncio.Event(), reminding, _Backend(), "iv-1", "vi", episodes=eps)
    for kind in ("tab_switch", "gaze_away", "tab_switch"):  # one episode (signals within the gap)
        ctx.room.emit("data_received", _violation(kind))
    await _settle(reminding, sess, 1)
    await _until(lambda: api.calls)
    assert len(api.calls) == 1  # repeated signals of one episode save once
    assert json.loads(api.calls[0].metadata) == {"keep": "me", KEY: 3}


async def test_a_failing_save_does_not_stop_the_reminder(monkeypatch):
    monkeypatch.setattr(agent_mod, "_PROCTOR_MIC_ACK_TIMEOUT", 0.001)
    api = _Api(RuntimeError("no permission"))
    ctx = _ctx(None, api)
    reminding = asyncio.Event()
    sess = _EpSess(reminding)
    _wire_proctoring(sess, ctx, asyncio.Event(), reminding, _Backend(), "iv-1", "vi",
                     episodes=ProctorEpisodes(end_after=5, cooldown_s=15.0))
    ctx.room.emit("data_received", _violation("tab_switch"))
    await _settle(reminding, sess, 1)
    assert len(sess.said) == 1 and api.calls


async def test_no_api_on_the_context_is_fine(monkeypatch):
    monkeypatch.setattr(agent_mod, "_PROCTOR_MIC_ACK_TIMEOUT", 0.001)
    ctx = SimpleNamespace(room=_Room())  # the shape older tests use: no api, no metadata, no name
    ctx.room.local_participant = _EpParticipant()
    reminding = asyncio.Event()
    sess = _EpSess(reminding)
    _wire_proctoring(sess, ctx, asyncio.Event(), reminding, _Backend(), "iv-1", "vi",
                     episodes=ProctorEpisodes(end_after=5, cooldown_s=15.0))
    ctx.room.emit("data_received", _violation("tab_switch"))
    await _settle(reminding, sess, 1)
    assert len(sess.said) == 1


async def _orchestrator_seen(monkeypatch, configure) -> dict:
    rig = _Rig(monkeypatch)
    configure(rig.ctx)
    seen: dict = {}
    monkeypatch.setattr(agent_mod, "_wire_proctoring", lambda *a, **kw: seen.update(kw))
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.session.emit("close", None)
    await rig.finish(task)
    return seen


async def test_worker_seeds_count_from_room_metadata(monkeypatch):
    def live(ctx) -> None:
        ctx.room.metadata = json.dumps({KEY: 3})

    seen = await _orchestrator_seen(monkeypatch, live)
    assert seen["episodes"].count == 3  # Orchestrator path


async def test_orchestrator_path_falls_back_to_the_job_snapshot_before_connect(monkeypatch):
    def snapshot(ctx) -> None:
        ctx.room.metadata = ""  # not connected yet: the live room has nothing
        ctx.job = SimpleNamespace(room=SimpleNamespace(metadata=json.dumps({KEY: 2}), name="room-1"))

    seen = await _orchestrator_seen(monkeypatch, snapshot)
    assert seen["episodes"].count == 2


async def test_orchestrator_path_without_metadata_starts_at_zero(monkeypatch):
    seen = await _orchestrator_seen(monkeypatch, lambda ctx: None)
    assert seen["episodes"].count == 0


async def test_saves_land_in_order_even_when_the_first_is_slower(monkeypatch):
    """Final review M5: each save waits for the one before it, so a slow first write (count 1) can
    never land after the second (count 2) and leave the lower count in the room."""
    monkeypatch.setattr(agent_mod, "_PROCTOR_MIC_ACK_TIMEOUT", 0.001)
    stored: list[int] = []
    delays = [0.05, 0.0]  # the first write is the slow one

    async def slow_persist(api_client, room_name, metadata, count):
        await asyncio.sleep(delays.pop(0))
        stored.append(count)

    monkeypatch.setattr(agent_mod, "persist_count", slow_persist)
    ctx = _ctx(None, _Api())
    reminding = asyncio.Event()
    sess = _EpSess(reminding)
    eps = ProctorEpisodes(end_after=9, cooldown_s=15.0, gap_s=-1.0)  # every signal opens a new episode
    _wire_proctoring(sess, ctx, asyncio.Event(), reminding, _Backend(), "iv-1", "vi", episodes=eps)
    ctx.room.emit("data_received", _violation("tab_switch"))
    ctx.room.emit("data_received", _violation("gaze_away"))
    assert eps.count == 2
    await _until(lambda: len(stored) == 2)
    assert stored == [1, 2]  # the room ends with the higher count


async def test_legacy_path_does_not_save_an_unknown_kind(monkeypatch):
    """M5 (merge fix): an unknown kind is no warning; it is not counted, so nothing reaches the room
    metadata and the next real warning is saved as 1."""
    monkeypatch.setattr(agent_mod, "_PROCTOR_END_AFTER", 5)
    monkeypatch.setattr(agent_mod, "_PROCTOR_MIC_ACK_TIMEOUT", 0.001)
    api = _Api()
    ctx = _ctx(None, api)
    reminding = asyncio.Event()
    sess = _EpSess(reminding)
    _wire_proctoring(sess, ctx, asyncio.Event(), reminding, _Backend(), "iv-1", "vi")
    ctx.room.emit("data_received", _violation("made_up"))
    await asyncio.sleep(0.02)
    assert api.calls == []
    ctx.room.emit("data_received", _violation("tab_switch"))
    await _settle(reminding, sess, 1)
    await _until(lambda: api.calls)
    assert [json.loads(c.metadata) for c in api.calls] == [{KEY: 1}]
