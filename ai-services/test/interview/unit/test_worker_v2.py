"""v2 worker session (plan 2b, task 6): the entrypoint switch (F9), the first view (unreachable / end state / unknown
mode: the job ends without a word), oa and quan_sat without an ``AgentSession``, screening/ai through the voice path
with ONE driver (F2, F8), waiting for the candidate (F4), silent modes that keep ticking while the candidate is away
(F5), ``candidate_left`` only on the candidate's own disconnect (F6), and F15(a): the driver's reply reaches the
proctoring push (real driver, no seam).

Fakes only: no LiveKit, no network, no real STT / TTS. Every wait is bounded.
Pin tests (green as soon as the module exists; they guard v1 staying as it was): the v1 rows of
``test_entrypoint_routes_v2_only_with_contract_and_session_id`` and ``test_wire_transcript_with_a_backend_still_flushes``.
"""

import asyncio
import json
import logging
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from livekit import rtc
from livekit.agents import AutoSubscribe

from app.agents.interview import agent as agent_mod
from app.agents.interview import orchestrator_path as op
from app.agents.interview.room import wiring as wiring_mod
from app.agents.interview.v2 import worker_v2
from app.agents.interview.v2.proctor_v2 import LocalProctorFeed
from app.agents.interview.domain.transcript_log import TranscriptLog
from app.agents.interview.orchestrator_path import OrchestratorDriver
from app.agents.interview.v2.speakers_v2 import Speaker
from app.agents.interview.v2.worker_v2 import run_v2_session, wait_for_candidate
from app.agents.interview.voice import agent as voice_agent
from app.agents.interview.voice import session as voice_session
from app.agents.interview.voice.voice_tap import VoiceTap
from test.interview.unit.test_orchestrator_driver_v2 import V2Client, V2Rig
from test.interview.unit.test_orchestrator_path import view

WAIT = 3.0
SID = "s1"
CAND = f"candidate-{SID}"
CLIENT_INITIATED = 1  # rtc.DisconnectReason.CLIENT_INITIATED: a clean leave
NETWORK_DROP = 9  # rtc.DisconnectReason.SIGNAL_CLOSE: not one of the close-on-disconnect reasons


# ---------- fakes ----------

class FakeRoom:
    """``.on(event)`` as a decorator or ``.on(event, fn)``, several handlers per event; ``emit`` runs them."""

    def __init__(self, *, metadata: str | None = None) -> None:
        self.handlers: dict[str, list] = {}
        self.remote_participants: dict = {}
        self.metadata = metadata
        self.name = "room-1"
        self.sent: list[tuple[dict, list[str] | None]] = []
        self.disconnected = False

        async def publish_data(payload, reliable=True, destination_identities=None) -> None:
            self.sent.append((json.loads(payload), destination_identities))

        self.local_participant = SimpleNamespace(publish_data=publish_data)

    def on(self, event: str, fn=None):
        def _add(callback):
            self.handlers.setdefault(event, []).append(callback)
            return callback
        return _add(fn) if fn is not None else _add

    def off(self, event: str, fn) -> None:
        if fn in self.handlers.get(event, []):
            self.handlers[event].remove(fn)

    def emit(self, event: str, *args) -> None:
        for fn in list(self.handlers.get(event, [])):
            fn(*args)

    async def disconnect(self) -> None:
        self.disconnected = True
        self.emit("disconnected", "client_initiated")  # like the real ``Room.disconnect()``

    def of_type(self, kind: str) -> list[tuple[dict, list[str] | None]]:
        return [(m, to) for m, to in self.sent if m.get("type") == kind]


def person(identity: str, name: str = "", reason=None):
    return SimpleNamespace(identity=identity, name=name, disconnect_reason=reason, track_publications={})


class FakeCtx:
    def __init__(self, job_id: str = "AJ_job-1") -> None:
        self.room = FakeRoom()
        self.job = SimpleNamespace(id=job_id, metadata="{}")
        self.log: list[str] = []
        self.connect_kwargs: dict | None = None
        self.shutdowns: list[str] = []
        self.callbacks: list = []

    async def connect(self, **kwargs) -> None:
        self.log.append("connect")
        self.connect_kwargs = kwargs

    def shutdown(self, reason: str = "") -> None:
        self.shutdowns.append(reason)

    def add_shutdown_callback(self, callback) -> None:
        self.callbacks.append(callback)

    async def run_shutdown_callbacks(self) -> None:
        for callback in self.callbacks:
            await callback()  # livekit accepts callbacks without the reason argument


class SessionClient(V2Client):
    """A scripted Orchestrator whose ``GET /sessions/{id}`` carries the type / mode (the view of spec 4.2)."""

    def __init__(self, session_type="oa", mode=None, state="in_quiz", script=None) -> None:
        super().__init__(script, state)
        self.session_type, self.mode = session_type, mode
        self.state = state  # what GET answers (``default_state`` is what events answer)

    async def get_session(self, session_id: str) -> dict:
        self.gets.append(session_id)
        if self.get_results:
            result = self.get_results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        return {**view(self.state), "session_type": self.session_type, "mode": self.mode}


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(worker_v2, "WAIT_POLL_S", 0.02)
    monkeypatch.setattr(worker_v2, "TICK_S", 0.01)
    monkeypatch.setattr(worker_v2, "FETCH_RETRY_S", 0.0)
    monkeypatch.setattr(op, "BOOTSTRAP_RETRY_S", 0.0)
    monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", False)
    monkeypatch.setattr(agent_mod.settings, "asr_fix_whisper_prompt", "off")
    monkeypatch.setattr(worker_v2.settings, "orchestrator_contract", "v2")
    monkeypatch.setattr(worker_v2.settings, "orch_key_worker", "k")


@pytest.fixture(autouse=True)
async def _settle_background():
    """The proctoring close push (spawned when ``closed`` is set) finishes before the loop goes away."""
    yield
    await asyncio.sleep(0.05)


def use_client(monkeypatch, client) -> None:
    monkeypatch.setattr(worker_v2, "OrchestratorClient", lambda url, **kw: client)


def forbid_voice(monkeypatch) -> list[str]:
    """No AgentSession, no STT, no transcriber may be built (oa)."""
    built: list[str] = []

    def boom(name):
        def _raise(*a, **k):
            built.append(name)
            raise AssertionError(f"{name} must not be built")
        return _raise

    monkeypatch.setattr(voice_agent, "AgentSession", boom("AgentSession"))
    monkeypatch.setattr(voice_session, "_build_orchestrator_session", boom("_build_orchestrator_session"))
    monkeypatch.setattr(worker_v2, "build_stt", boom("build_stt"))
    monkeypatch.setattr(worker_v2, "SpeakerTranscriber", boom("SpeakerTranscriber"))
    return built


async def until(cond, timeout: float = WAIT) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not cond():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached"
        await asyncio.sleep(0.005)


def types(client) -> list[str]:
    return [e["type"] for e in client.events]


def spy_session_closed(monkeypatch) -> list[dict]:
    """Every ``on_session_closed`` call with its keyword arguments."""
    calls: list[dict] = []
    orig = OrchestratorDriver.on_session_closed

    async def spy(self, **kw):
        calls.append(kw)
        return await orig(self, **kw)

    monkeypatch.setattr(OrchestratorDriver, "on_session_closed", spy)
    return calls


def run(ctx, metadata=None) -> asyncio.Task:
    meta = metadata or {"session_id": SID, "config": {"language": "vi"}}
    return asyncio.create_task(run_v2_session(ctx, meta))


async def finish(task: asyncio.Task) -> None:
    await asyncio.wait_for(task, WAIT)


# ---------- entrypoint switch ----------

V2_META = {"session_id": SID, "config": {"language": "vi"}}
V1_META = {"interview_id": "iv-1", "config": {"language": "vi"}}


def _entry(monkeypatch, *, contract: str, metadata: dict):
    calls: dict = {"v2": 0, "v1": 0}

    async def v2(ctx, md):
        calls["v2"] += 1
        calls["v2_args"] = md

    async def v1(ctx, md, *rest, **kw):
        calls["v1"] += 1
        calls["v1_args"] = (md, rest, kw)
        return True

    monkeypatch.setattr(agent_mod, "run_v2_session", v2)
    monkeypatch.setattr(agent_mod, "_run_orchestrator_session", v1)
    monkeypatch.setattr(agent_mod, "BackendClient", lambda url, service_key="": SimpleNamespace())
    monkeypatch.setattr(agent_mod.settings, "orchestrator_contract", contract)
    ctx = FakeCtx()
    ctx.job.metadata = json.dumps(metadata)
    return ctx, calls


async def test_entrypoint_routes_v2_only_with_contract_and_session_id(monkeypatch):
    ctx, calls = _entry(monkeypatch, contract="v2", metadata=V2_META)
    await agent_mod.entrypoint(ctx)
    assert (calls["v2"], calls["v1"]) == (1, 0) and calls["v2_args"] == V2_META and not ctx.shutdowns

    # contract v2 but a v1 dispatch (interview_id, no session_id): the unchanged v1 path, one backend argument
    ctx, calls = _entry(monkeypatch, contract="v2", metadata=V1_META)
    await agent_mod.entrypoint(ctx)
    assert (calls["v2"], calls["v1"]) == (0, 1)
    assert calls["v1_args"][0] == V1_META and calls["v1_args"][2] == {} and len(calls["v1_args"][1]) == 1

    # no contract and a v1 dispatch: v1 as before
    ctx, calls = _entry(monkeypatch, contract="", metadata=V1_META)
    await agent_mod.entrypoint(ctx)
    assert (calls["v2"], calls["v1"]) == (0, 1)


@pytest.mark.parametrize("contract", ["", "v1"])
async def test_session_id_without_v2_contract_ends_the_job_without_voice(monkeypatch, contract, caplog):
    """F9: a misconfigured worker must never run the mock-plan console path in a real room."""
    ctx, calls = _entry(monkeypatch, contract=contract, metadata={**V2_META, "extra": "secret-text"})
    with caplog.at_level(logging.INFO):
        await agent_mod.entrypoint(ctx)
    assert (calls["v2"], calls["v1"]) == (0, 0)
    assert len(ctx.shutdowns) == 1 and ctx.log == []  # ended, never connected
    assert SID in caplog.text and "secret-text" not in caplog.text


# ---------- the first view ----------

async def test_v2_unreachable_orchestrator_ends_the_job_silently(monkeypatch, caplog):
    client = SessionClient()
    client.get_results = [httpx.ConnectError("http://orch.internal/secret"), httpx.ConnectError("again")]
    use_client(monkeypatch, client)
    monkeypatch.setattr(voice_session, "_run_orchestrator_session", lambda *a, **k: pytest.fail("no voice"))
    ctx = FakeCtx()
    with caplog.at_level(logging.INFO):
        await finish(run(ctx))
    assert ctx.log == [] and len(ctx.shutdowns) == 1 and client.events == []
    assert SID in caplog.text and "ConnectError" in caplog.text and "orch.internal" not in caplog.text


async def test_missing_worker_key_ends_the_job(monkeypatch, caplog):
    monkeypatch.setattr(worker_v2.settings, "orch_key_worker", "")
    ctx = FakeCtx()
    with caplog.at_level(logging.INFO):
        await finish(run(ctx))
    assert ctx.log == [] and len(ctx.shutdowns) == 1
    assert "ValueError" in caplog.text


@pytest.mark.parametrize("state", ["completed", "canceled", "awaiting_hr", "evaluating"])
async def test_end_state_view_ends_before_connecting(monkeypatch, state):
    client = SessionClient(state=state)
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    await finish(run(ctx))
    assert ctx.log == [] and len(ctx.shutdowns) == 1 and client.events == []


async def test_unknown_session_type_mode_combination_ends_the_job_with_ids_only(monkeypatch, caplog):  # F20
    client = SessionClient(session_type="oa", mode="ai")
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    with caplog.at_level(logging.INFO):
        await finish(run(ctx))
    assert ctx.log == [] and len(ctx.shutdowns) == 1 and client.events == []
    assert SID in caplog.text and "ValueError" in caplog.text


async def test_invalid_session_id_ends_the_job(monkeypatch):
    use_client(monkeypatch, SessionClient())
    ctx = FakeCtx()
    await finish(run(ctx, {"session_id": "../etc", "config": {}}))
    assert ctx.log == [] and len(ctx.shutdowns) == 1


# ---------- wait_for_candidate ----------

async def test_wait_for_candidate_returns_true_when_candidate_present():
    room = FakeRoom()
    room.remote_participants[CAND] = person(CAND)
    polled: list[int] = []

    async def poll():
        polled.append(1)
        return {"state": "in_qa"}

    assert await wait_for_candidate(room, SID, poll, every_s=0.01) is True
    assert polled == []  # nothing to wait for: no poll


async def test_wait_for_candidate_returns_true_when_the_candidate_arrives():
    room = FakeRoom()

    async def poll():
        return {"state": "scheduled"}

    waiter = asyncio.create_task(wait_for_candidate(room, SID, poll, every_s=0.5))
    await asyncio.sleep(0.02)
    assert not waiter.done()
    room.remote_participants[CAND] = person(CAND)
    room.emit("participant_connected", person(CAND))
    assert await asyncio.wait_for(waiter, WAIT) is True
    assert room.handlers["participant_connected"] == []  # the listener is gone


async def test_wait_for_candidate_ignores_other_participants():
    room = FakeRoom()

    async def poll():
        return {"state": "scheduled"}

    waiter = asyncio.create_task(wait_for_candidate(room, SID, poll, every_s=0.01))
    room.remote_participants["hr-s1-1"] = person("hr-s1-1")
    room.emit("participant_connected", person("hr-s1-1"))
    await asyncio.sleep(0.05)
    assert not waiter.done()
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)


async def test_wait_for_candidate_returns_false_when_session_ends():
    room = FakeRoom()
    states = iter(["scheduled", "scheduled", "awaiting_hr"])

    async def poll():
        return {"state": next(states)}

    assert await wait_for_candidate(room, SID, poll, every_s=0.01) is False


async def test_wait_for_candidate_survives_a_failed_poll():
    room = FakeRoom()
    answers = iter([RuntimeError("down"), {"state": "scheduled"}, {"state": "canceled"}])

    async def poll():
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a

    assert await wait_for_candidate(room, SID, poll, every_s=0.01) is False


# ---------- oa ----------

async def test_oa_builds_no_agent_session_and_no_stt(monkeypatch):
    built = forbid_voice(monkeypatch)
    client = SessionClient("oa", None, "scheduled", script={
        "candidate_joined": [view("precheck")], "tick": [view("in_quiz"), view("awaiting_hr")]})
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    closed_calls = spy_session_closed(monkeypatch)
    await finish(run(ctx))
    assert built == []
    assert ctx.connect_kwargs == {"auto_subscribe": AutoSubscribe.SUBSCRIBE_NONE}
    assert types(client)[0] == "candidate_joined" and set(types(client)) <= {"candidate_joined", "tick", "worker_closed"}
    assert ctx.room.disconnected and len(ctx.shutdowns) == 1
    assert closed_calls == [{"candidate_gone": False}]  # the server ended it, the candidate did not leave


async def test_candidate_joined_carries_the_rooms_t0(monkeypatch):
    forbid_voice(monkeypatch)
    client = SessionClient("oa", None, "scheduled", script={
        "candidate_joined": [view("precheck")], "tick": [view("awaiting_hr")]})
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    ctx.room.metadata = json.dumps({"proctor_t0": 1_794_600_000.5})
    ctx.room.remote_participants[CAND] = person(CAND)
    await finish(run(ctx))
    joined = client.events[0]
    assert joined["type"] == "candidate_joined" and joined["t0"] == 1_794_600_000.5


async def test_oa_job_end_pushes_worker_closed_through_the_shutdown_callback(monkeypatch):
    forbid_voice(monkeypatch)
    client = SessionClient("oa", None, "in_quiz", script={"tick": [view("awaiting_hr")]})
    use_client(monkeypatch, client)
    ctx = FakeCtx(job_id="AJ_job-9")
    ctx.room.remote_participants[CAND] = person(CAND)
    await finish(run(ctx))
    await ctx.run_shutdown_callbacks()
    closed = [e for e in client.events if e["type"] == "worker_closed"]
    assert len(closed) == 1 and closed[0]["job_id"] == "AJ_job-9"


async def test_oa_keeps_ticking_while_the_candidate_is_away_and_ends_on_the_servers_word(monkeypatch):
    """F5: no window timer, no ``expiring`` refusal; the loop ends only when the server says so."""
    forbid_voice(monkeypatch)
    client = SessionClient("oa", None, "in_quiz")
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx)
    await until(lambda: "tick" in types(client))
    # the candidate's connection drops (not a clean reason): candidate_left, and ticks go on
    del ctx.room.remote_participants[CAND]
    ctx.room.emit("participant_disconnected", person(CAND, reason=NETWORK_DROP))
    await until(lambda: "candidate_left" in types(client))
    n = types(client).count("tick")
    await until(lambda: types(client).count("tick") >= n + 3)
    assert not task.done()
    ctx.room.remote_participants[CAND] = person(CAND)  # they come back
    ctx.room.emit("participant_connected", person(CAND))
    await until(lambda: "candidate_rejoined" in types(client))
    client.script["tick"] = [view("awaiting_hr")]  # the server ends the session
    await finish(task)
    assert len(ctx.shutdowns) == 1


async def test_oa_clean_leave_is_also_a_drop_and_the_job_stays(monkeypatch):
    forbid_voice(monkeypatch)
    client = SessionClient("oa", None, "in_quiz")
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx)
    await until(lambda: "tick" in types(client))
    del ctx.room.remote_participants[CAND]
    ctx.room.emit("participant_disconnected", person(CAND, reason=CLIENT_INITIATED))
    await until(lambda: "candidate_left" in types(client))
    await asyncio.sleep(0.1)
    assert not task.done() and not ctx.shutdowns
    client.script["tick"] = [view("completed")]
    await finish(task)


async def test_worker_own_room_disconnect_ends_the_job_without_candidate_left(monkeypatch):  # F6
    forbid_voice(monkeypatch)
    client = SessionClient("oa", None, "in_quiz")
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    calls = spy_session_closed(monkeypatch)
    task = run(ctx)
    await until(lambda: "tick" in types(client))
    ctx.room.emit("disconnected", "duplicate_identity")
    await finish(task)
    assert "candidate_left" not in types(client)
    assert calls == [{"candidate_gone": False}]


async def test_oa_waits_for_the_candidate_and_polls_the_view(monkeypatch):
    """F4: no candidate_joined until the candidate is in the room; the worker keeps in touch while it waits."""
    forbid_voice(monkeypatch)
    client = SessionClient("oa", None, "scheduled", script={"candidate_joined": [view("precheck")],
                                                           "tick": [view("awaiting_hr")]})
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    task = run(ctx)
    await until(lambda: len(client.gets) >= 3)  # first view + polls while the room is empty
    assert client.events == []
    ctx.room.remote_participants[CAND] = person(CAND)
    ctx.room.emit("participant_connected", person(CAND))
    await finish(task)
    assert types(client)[0] == "candidate_joined"


async def test_view_ending_while_waiting_leaves_without_a_word(monkeypatch):
    forbid_voice(monkeypatch)
    client = SessionClient("oa", None, "scheduled")
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    task = run(ctx)
    await until(lambda: len(client.gets) >= 2)
    client.state = "canceled"
    await finish(task)
    assert "candidate_joined" not in types(client) and len(ctx.shutdowns) == 1 and ctx.room.disconnected


# ---------- quan_sat ----------

class FakeTranscriber:
    instances: list["FakeTranscriber"] = []

    def __init__(self, room, sid, stt_factory, on_final, closed, on_failure, **kw) -> None:
        self.room, self.sid, self.stt_factory = room, sid, stt_factory
        self.on_final, self.closed, self.on_failure = on_final, closed, on_failure
        self.started = False
        self.interviewers_talking = False
        self.voice_tap = None  # set by ``set_voice_tap`` (only when the other-voice sensor is on)
        FakeTranscriber.instances.append(self)

    def start(self) -> None:
        self.started = True

    def set_voice_tap(self, tap) -> None:
        self.voice_tap = tap

    def interviewer_speaking(self) -> bool:
        return self.interviewers_talking


def quan_sat_setup(monkeypatch, state="in_qa", script=None):
    FakeTranscriber.instances = []
    built: list = []
    monkeypatch.setattr(voice_agent, "AgentSession", lambda **k: pytest.fail("no AgentSession in quan_sat"))
    monkeypatch.setattr(voice_session, "_build_orchestrator_session", lambda *a, **k: pytest.fail("no AgentSession"))
    monkeypatch.setattr(worker_v2, "SpeakerTranscriber", FakeTranscriber)
    monkeypatch.setattr(worker_v2, "build_stt", lambda s, lang, *, scribe=None: built.append(("stt", lang, scribe)) or "stt-obj")
    monkeypatch.setattr(worker_v2.silero.VAD, "load", staticmethod(lambda **k: built.append("vad") or "vad-obj"))

    class Adapter:
        def __init__(self, stt, vad) -> None:
            built.append(("adapter", stt, vad))

        def stream(self):
            return "fresh-stream"

    monkeypatch.setattr(worker_v2, "StreamAdapter", Adapter)
    client = SessionClient("screening", "quan_sat", state, script=script)
    use_client(monkeypatch, client)
    return client, built


async def test_quan_sat_builds_transcriber_not_agent_session(monkeypatch):
    client, built = quan_sat_setup(monkeypatch)
    ctx = FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx, {"session_id": SID, "config": {"language": "en"}})
    await until(lambda: FakeTranscriber.instances)
    (tr,) = FakeTranscriber.instances
    assert tr.started and tr.sid == SID and tr.room is ctx.room
    assert ("stt", "en", False) in built and "vad" in built  # the interviewer path never gets Scribe
    assert tr.stt_factory() == "fresh-stream"  # a fresh STT stream per call
    assert ctx.connect_kwargs == {"auto_subscribe": AutoSubscribe.AUDIO_ONLY}
    client.script["tick"] = [view("awaiting_hr")]
    await finish(task)
    assert tr.closed.is_set()  # the transcriber stops with the job


async def test_quan_sat_language_defaults_to_vi(monkeypatch):
    client, built = quan_sat_setup(monkeypatch)
    ctx = FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx, {"session_id": SID})
    await until(lambda: FakeTranscriber.instances)
    assert ("stt", "vi", False) in built
    client.script["tick"] = [view("awaiting_hr")]
    await finish(task)


async def test_quan_sat_finals_go_to_the_orchestrator_per_speaker(monkeypatch):
    client, _ = quan_sat_setup(monkeypatch)
    ctx = FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx)
    await until(lambda: FakeTranscriber.instances)
    (tr,) = FakeTranscriber.instances
    await until(lambda: "tick" in types(client))  # the bootstrap ran (a line heard before it is dropped, M1)
    await tr.on_final(Speaker("candidate", CAND, "An"), "em xin chào")
    await tr.on_final(Speaker("interviewer", "iv-s1-1", "Bình"), "mời bạn giới thiệu")
    spoke = [e for e in client.events if e["type"] in ("candidate_spoke", "interviewer_spoke")]
    assert [(e["type"], e["text"]) for e in spoke] == [
        ("candidate_spoke", "em xin chào"), ("interviewer_spoke", "mời bạn giới thiệu")]
    assert spoke[1]["participant_id"] == "iv-s1-1" and spoke[1]["name"] == "Bình"
    tr.on_failure("stt_stream_failed")
    tr.on_failure("stt_stream_failed")  # throttled: one report
    await until(lambda: "worker_degraded" in types(client))
    await asyncio.sleep(0.05)
    degraded = [e for e in client.events if e["type"] == "worker_degraded"]
    assert len(degraded) == 1 and degraded[0]["component"] == "stt" and degraded[0]["error_code"] == "stt_stream_failed"
    client.script["tick"] = [view("awaiting_hr")]
    await finish(task)


async def test_quan_sat_vad_waits_longer(monkeypatch):
    client, built = quan_sat_setup(monkeypatch)
    loads: list[dict] = []
    monkeypatch.setattr(worker_v2.silero.VAD, "load", staticmethod(lambda **k: loads.append(k) or "vad-obj"))
    ctx = FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx)
    await until(lambda: FakeTranscriber.instances)
    assert loads == [{"min_speech_duration": 0.25, "min_silence_duration": 1.2}]  # nobody waits for a reply here
    client.script["tick"] = [view("awaiting_hr")]
    await finish(task)


async def test_quan_sat_drops_hallucinated_finals(monkeypatch, caplog):
    client, _ = quan_sat_setup(monkeypatch)
    ctx = FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx)
    await until(lambda: FakeTranscriber.instances)
    (tr,) = FakeTranscriber.instances
    await until(lambda: "tick" in types(client))
    ghost = "Hãy đăng ký kênh để ủng hộ mình nhé!"
    with caplog.at_level(logging.INFO):
        await tr.on_final(Speaker("candidate", CAND, "An"), ghost)
        await tr.on_final(Speaker("candidate", CAND, "An"), "em xin chào")
    spoke = [e for e in client.events if e["type"] in ("candidate_spoke", "interviewer_spoke")]
    assert [e["text"] for e in spoke] == ["em xin chào"]  # the invented line never reached the orchestrator
    dropped = [r for r in caplog.records if "hallucinated" in r.getMessage()]
    assert len(dropped) == 1 and str(len(ghost)) in dropped[0].getMessage()
    assert "ủng hộ" not in caplog.text  # counts only, never the words
    client.script["tick"] = [view("awaiting_hr")]
    await finish(task)


async def test_quan_sat_presence_and_hr_only_marks_are_wired(monkeypatch):
    client, _ = quan_sat_setup(monkeypatch)
    ctx = FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    ctx.room.remote_participants["iv-s1-1"] = person("iv-s1-1", "Bình")
    task = run(ctx)
    await until(lambda: "interviewer_joined" in types(client))
    ev = next(e for e in client.events if e["type"] == "interviewer_joined")
    assert ev["participant_id"] == "iv-s1-1" and ev["name"] == "Bình"
    ctx.room.emit("data_received", SimpleNamespace(
        data=json.dumps({"type": "proctor:violation", "kind": "gaze_away", "severity": "high",
                         "server_ts": time.time()}).encode(), participant=None))
    await until(lambda: ctx.room.of_type("ui:proctor_count"))
    (_, to) = ctx.room.of_type("ui:proctor_count")[0]
    assert to and all(i.startswith("hr-s1-") for i in to)  # never iv-* or candidate-*
    client.script["tick"] = [view("awaiting_hr")]
    await finish(task)


# ---------- quan_sat: the other-voice sensor ----------

class _Embedder:
    def embed(self, pcm, sample_rate):
        raise AssertionError("no audio in these tests")


@pytest.fixture
def voice_model(tmp_path, monkeypatch):
    """The switch on and a model path that exists; ``VoiceEmbedder.load`` is a recording fake (one embedder)."""
    path = tmp_path / "model.onnx"
    path.write_bytes(b"x")
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", True)
    monkeypatch.setattr(voice_session.settings, "proctor_voice_model", str(path))
    box = SimpleNamespace(loads=[], embedder=_Embedder())

    def load(p):
        box.loads.append(p)
        return box.embedder

    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(load))
    return box


def spy_wiring(monkeypatch) -> dict:
    """The keyword arguments the job gave ``wire_proctoring_v2`` (the real one still runs)."""
    seen: dict = {}
    original = worker_v2.wire_proctoring_v2

    def spy(*a, **kw):
        seen.clear()
        seen.update(kw)
        return original(*a, **kw)

    monkeypatch.setattr(worker_v2, "wire_proctoring_v2", spy)
    return seen


async def _run_quan_sat(monkeypatch, *, ctx=None, session_type="screening", end=True):
    client, built = quan_sat_setup(monkeypatch)
    client.session_type = session_type
    ctx = ctx or FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx)
    await until(lambda: FakeTranscriber.instances)
    if end:
        client.script["tick"] = [view("awaiting_hr")]
        await finish(task)
    return client, ctx, task


async def test_quan_sat_local_feed_passed_to_proctoring(monkeypatch, voice_model):
    wired = spy_wiring(monkeypatch)
    _, ctx, _ = await _run_quan_sat(monkeypatch)
    assert isinstance(wired["local"], LocalProctorFeed)
    (tr,) = FakeTranscriber.instances
    tap = tr.voice_tap
    assert isinstance(tap, VoiceTap) and tap._embedder is voice_model.embedder
    # no AI voice here: "someone else is talking" is the interviewers' own VAD (their voice can leak into the mic)
    assert tap._agent_speaking() is False
    tr.interviewers_talking = True
    assert tap._agent_speaking() is True
    assert tap._expects_agent_refs is False  # no TTS references in the observe modes
    assert tap._vad_tail_s == worker_v2._VAD_MIN_SILENCE_S == 1.2  # this path's own VAD tail
    assert voice_model.loads == [voice_session.settings.proctor_voice_model]


async def test_quan_sat_human_observe_is_tapped_too(monkeypatch, voice_model):
    wired = spy_wiring(monkeypatch)
    await _run_quan_sat(monkeypatch, session_type="human")
    assert isinstance(wired["local"], LocalProctorFeed)
    assert isinstance(FakeTranscriber.instances[0].voice_tap, VoiceTap)


async def test_quan_sat_tap_closes_with_the_job_and_logs_the_stats_once(monkeypatch, voice_model, caplog):
    wired = spy_wiring(monkeypatch)
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        await _run_quan_sat(monkeypatch)
    tap = FakeTranscriber.instances[0].voice_tap
    assert tap._closed and tap._sensor is None  # vectors dropped
    assert wired["local"].emit("other_voice", 1.0, "cao") is None  # the feed is closed
    assert len([r for r in caplog.records if "voice check: session end" in r.getMessage()]) == 1


async def test_quan_sat_tap_closes_when_the_job_fails(monkeypatch, voice_model, caplog):
    async def broken(*a, **k):
        raise RuntimeError("the view failed")

    monkeypatch.setattr(worker_v2, "await_candidate_view", broken)
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        _, ctx, task = await _run_quan_sat(monkeypatch, end=False)
        await finish(task)
    tap = FakeTranscriber.instances[0].voice_tap
    assert tap._closed and tap._sensor is None
    assert len([r for r in caplog.records if "voice check: session end" in r.getMessage()]) == 1


async def test_quan_sat_sensor_off_without_model_or_switch(monkeypatch, voice_model):
    wired = spy_wiring(monkeypatch)
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", False)
    await _run_quan_sat(monkeypatch)
    assert "local" not in wired and FakeTranscriber.instances[0].voice_tap is None
    assert voice_model.loads == []
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", True)
    monkeypatch.setattr(voice_session.settings, "proctor_voice_model", "/no/such/model.onnx")
    await _run_quan_sat(monkeypatch)
    assert "local" not in wired and FakeTranscriber.instances[0].voice_tap is None  # (load only logs its INFO line)


async def test_oa_no_tap(monkeypatch, voice_model):
    wired = spy_wiring(monkeypatch)
    forbid_voice(monkeypatch)
    client = SessionClient("oa", None, "scheduled", script={
        "candidate_joined": [view("precheck")], "tick": [view("in_quiz"), view("awaiting_hr")]})
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    ctx.proc = SimpleNamespace(userdata={voice_session.VOICE_EMBEDDER_KEY: _Embedder()})  # even a prewarmed one
    await finish(run(ctx))
    assert "local" not in wired  # oa hears nothing: no feed, no tap
    assert voice_model.loads == []


async def test_quan_sat_takes_the_prewarmed_embedder_without_loading(monkeypatch, voice_model):
    prewarmed = _Embedder()
    ctx = FakeCtx()
    ctx.proc = SimpleNamespace(userdata={voice_session.VOICE_EMBEDDER_KEY: prewarmed})
    wired = spy_wiring(monkeypatch)
    await _run_quan_sat(monkeypatch, ctx=ctx)
    assert FakeTranscriber.instances[0].voice_tap._embedder is prewarmed
    assert isinstance(wired["local"], LocalProctorFeed)
    assert voice_model.loads == []  # no load, no thread


async def test_quan_sat_prewarmed_embedder_is_used_even_without_a_model_file(monkeypatch, voice_model):
    monkeypatch.setattr(voice_session.settings, "proctor_voice_model", "")
    ctx = FakeCtx()
    ctx.proc = SimpleNamespace(userdata={voice_session.VOICE_EMBEDDER_KEY: _Embedder()})
    await _run_quan_sat(monkeypatch, ctx=ctx)
    assert isinstance(FakeTranscriber.instances[0].voice_tap, VoiceTap)


async def test_quan_sat_prewarmed_embedder_with_the_switch_off_is_not_used(monkeypatch, voice_model):
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", False)
    ctx = FakeCtx()
    ctx.proc = SimpleNamespace(userdata={voice_session.VOICE_EMBEDDER_KEY: _Embedder()})
    wired = spy_wiring(monkeypatch)
    await _run_quan_sat(monkeypatch, ctx=ctx)
    assert "local" not in wired and FakeTranscriber.instances[0].voice_tap is None


async def test_quan_sat_slow_model_load_leaves_the_job_unchanged(monkeypatch, voice_model):
    gate = threading.Event()
    monkeypatch.setattr(voice_session, "VOICE_MODEL_LOAD_TIMEOUT_S", 0.1)
    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(lambda p: gate.wait(5) and _Embedder()))
    wired = spy_wiring(monkeypatch)
    started = asyncio.get_running_loop().time()
    try:
        client, _, _ = await _run_quan_sat(monkeypatch)
    finally:
        gate.set()
    assert asyncio.get_running_loop().time() - started < 2.0  # it did not wait for the load
    (tr,) = FakeTranscriber.instances
    assert tr.started and tr.voice_tap is None  # transcribing as ever, the sensor is off
    assert wired["local"].emit("other_voice", 1.0, "cao") is None  # the idle feed was closed
    assert "candidate_left" not in types(client)


async def test_quan_sat_failing_model_load_means_sensor_off(monkeypatch, voice_model, caplog):
    def boom(p):
        raise RuntimeError("loader")

    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(boom))
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        await _run_quan_sat(monkeypatch)
    assert FakeTranscriber.instances[0].voice_tap is None
    assert any("load failed (RuntimeError)" in r.getMessage() for r in caplog.records)


async def test_quan_sat_cancel_during_the_model_load_cancels_it(monkeypatch, voice_model):
    gate = threading.Event()
    monkeypatch.setattr(voice_session, "VOICE_MODEL_LOAD_TIMEOUT_S", 30.0)
    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(lambda p: gate.wait(5) and _Embedder()))
    loads: list = []
    original = voice_session._begin_voice_load
    monkeypatch.setattr(voice_session, "_begin_voice_load", lambda src: (loads.append(original(src)), loads[-1])[1])
    client, ctx, task = await _run_quan_sat(monkeypatch, end=False)
    try:
        await asyncio.sleep(0.05)
        assert not task.done() and not loads[0].done()  # waiting for the model (the STT already runs)
        assert FakeTranscriber.instances[0].started
        task.cancel()
        await asyncio.wait({task}, timeout=WAIT)
        assert loads[0].cancelled()
    finally:
        gate.set()


# ---------- screening/ai through the voice path ----------

class FakeSession:
    """The AgentSession stand-in: ``.on(event)`` decorator, ``start``, ``say``."""

    def __init__(self, log: list) -> None:
        self.handlers: dict[str, list] = {}
        self.log = log
        self.user_state = "listening"
        self.agent_state = "listening"
        self.said: list[str] = []
        self.say_error: Exception | None = None

    def on(self, event: str):
        def _add(fn):
            self.handlers.setdefault(event, []).append(fn)
            return fn
        return _add

    def emit(self, event: str, *args) -> None:
        for fn in list(self.handlers.get(event, [])):
            fn(*args)

    async def start(self, *, agent, room, room_options=None) -> None:
        self.log.append("session.start")
        self.room_options = room_options

    def say(self, text: str, allow_interruptions: bool = True):
        if self.say_error:
            raise self.say_error
        self.said.append(text)

        class Handle:
            interrupted = False

            async def wait_for_playout(self_inner) -> None:
                return None

        return Handle()


def ai_setup(monkeypatch, state="in_qa", script=None):
    client = SessionClient("screening", "ai", state, script=script)
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    session = FakeSession(ctx.log)
    monkeypatch.setattr(voice_session, "_build_orchestrator_session", lambda config, **kw: session)
    monkeypatch.setattr(voice_session, "_ORCH_TICK_S", 0.01)
    monkeypatch.setattr(voice_session, "_REJOIN_GRACE_S", 0.0)
    monkeypatch.setattr(voice_session, "_rejoin_window_s", lambda: 5.0)
    monkeypatch.setattr(agent_mod, "BackendClient", lambda *a, **k: pytest.fail("the v2 worker never calls the BE"))
    return client, ctx, session


async def test_ai_mode_runs_the_voice_path_with_one_driver_and_v2_metadata_only(monkeypatch):
    """F2 + F8: one driver / one ``EventIds`` (every event id distinct), metadata without ``interview_id``."""
    client, ctx, session = ai_setup(monkeypatch, "in_qa", script={
        "candidate_left": [view("disconnected")], "candidate_rejoined": [view("in_qa", [{"say": "Chào bạn"}])],
        "tick": [view("in_qa")]})
    ctx.room.remote_participants[CAND] = person(CAND)
    ctx.room.remote_participants["iv-s1-1"] = person("iv-s1-1", "Bình")
    closed_calls = spy_session_closed(monkeypatch)
    task = run(ctx)
    await until(lambda: session.said)
    assert session.said == ["Chào bạn"]
    await until(lambda: "agent_spoke" in types(client) and "interviewer_joined" in types(client))
    ids = [e["event_id"] for e in client.events if e["type"] != "tick"]
    assert ids and len(ids) == len(set(ids))
    # a single proctoring wire: one mark, one push
    ctx.room.emit("data_received", SimpleNamespace(
        data=json.dumps({"type": "proctor:violation", "kind": "gaze_away", "severity": "high",
                         "server_ts": time.time()}).encode(), participant=None))
    await until(lambda: "proctor_checkpoints" in types(client))
    await asyncio.sleep(0.05)
    assert types(client).count("proctor_checkpoints") == 1
    assert not ctx.room.of_type("ui:progress")  # the v2 mirror never broadcasts progress (the BE webhook does)
    left_before = types(client).count("candidate_left")
    session.emit("close", None)  # the worker's own close: the candidate is still there
    await finish(task)
    assert closed_calls == [{"candidate_gone": False}]
    assert types(client).count("candidate_left") == left_before


async def test_ai_mode_candidate_clean_leave_sends_candidate_left(monkeypatch):  # F6: the candidate's own disconnect
    client, ctx, session = ai_setup(monkeypatch, "in_qa", script={
        "candidate_left": [view("disconnected")], "candidate_rejoined": [view("in_qa")], "tick": [view("in_qa")]})
    ctx.room.remote_participants[CAND] = person(CAND)
    closed_calls = spy_session_closed(monkeypatch)
    task = run(ctx)
    await until(lambda: "candidate_rejoined" in types(client))
    base = types(client).count("candidate_left")
    del ctx.room.remote_participants[CAND]
    ctx.room.emit("participant_disconnected", person(CAND, reason=CLIENT_INITIATED))
    session.emit("close", None)
    await finish(task)
    assert closed_calls == [{"candidate_gone": True}]
    assert types(client).count("candidate_left") == base + 1


async def test_ai_mode_worker_kick_after_a_candidate_drop_and_return_says_nothing(monkeypatch):  # F6
    client, ctx, session = ai_setup(monkeypatch, "in_qa", script={
        "candidate_left": [view("disconnected")], "candidate_rejoined": [view("in_qa")], "tick": [view("in_qa")]})
    ctx.room.remote_participants[CAND] = person(CAND)
    closed_calls = spy_session_closed(monkeypatch)
    task = run(ctx)
    await until(lambda: "candidate_rejoined" in types(client))
    ctx.room.emit("participant_disconnected", person(CAND, reason=NETWORK_DROP))  # a network drop...
    await until(lambda: types(client).count("candidate_left") == 2)
    ctx.room.emit("participant_connected", person(CAND))  # ...and the candidate is back
    await until(lambda: types(client).count("candidate_rejoined") == 2)
    n = types(client).count("candidate_left")
    ctx.room.emit("disconnected", "duplicate_identity")  # a newer job took agent-<sid>: the worker is kicked
    await finish(task)
    assert closed_calls == [{"candidate_gone": False}]
    assert types(client).count("candidate_left") == n


async def test_ai_mode_waits_for_the_candidate_before_rejoining(monkeypatch):  # F4
    client, ctx, session = ai_setup(monkeypatch, "disconnected", script={
        "candidate_rejoined": [view("in_qa")], "tick": [view("in_qa")]})
    task = run(ctx)
    await until(lambda: "session.start" in ctx.log and len(client.gets) >= 3)
    assert "candidate_rejoined" not in types(client)
    ctx.room.remote_participants[CAND] = person(CAND)
    ctx.room.emit("participant_connected", person(CAND))
    await until(lambda: "candidate_rejoined" in types(client))
    session.emit("close", None)
    await finish(task)


async def test_ai_mode_session_ending_while_waiting_leaves(monkeypatch):
    client, ctx, session = ai_setup(monkeypatch, "scheduled")
    task = run(ctx)
    await until(lambda: len(client.gets) >= 2)
    client.state = "canceled"
    await finish(task)
    assert set(types(client)) <= {"worker_closed"} and ctx.room.disconnected and len(ctx.shutdowns) == 1


async def test_ai_mode_say_failure_reports_tts_degraded(monkeypatch):
    client, ctx, session = ai_setup(monkeypatch, "in_qa", script={
        "candidate_left": [view("disconnected")], "candidate_rejoined": [view("in_qa", [{"say": "Chào bạn"}])],
        "tick": [view("in_qa")]})
    session.say_error = RuntimeError("AgentSession isn't running")
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx)
    await until(lambda: "worker_degraded" in types(client))
    ev = next(e for e in client.events if e["type"] == "worker_degraded")
    assert ev["component"] == "tts" and ev["error_code"] == "say_failed"
    session.emit("close", None)
    await finish(task)


async def test_ai_mode_hr_mirror_sends_questions_to_hr_only(monkeypatch):
    client, ctx, session = ai_setup(monkeypatch, "in_qa", script={
        "candidate_left": [view("disconnected")],
        "candidate_rejoined": [{**view("in_qa"), "hr_questions": [{"id": "q1", "text": "Hỏi thêm"}]}],
        "tick": [view("in_qa")]})
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx)
    await until(lambda: ctx.room.of_type("ui:hr_questions"))
    (msg, to) = ctx.room.of_type("ui:hr_questions")[0]
    assert msg["items"][0]["text"] == "Hỏi thêm" and to and all(i.startswith("hr-s1-") for i in to)
    session.emit("close", None)
    await finish(task)


# ---------- _wire_transcript without a backend ----------

async def test_wire_transcript_without_backend_does_not_flush(monkeypatch):  # F20: not vacuous
    flushed: list = []

    async def flush(*a, **k):
        flushed.append(1)

    monkeypatch.setattr(wiring_mod, "_flush", flush)
    room = FakeRoom()
    log = TranscriptLog()
    record = wiring_mod._wire_transcript(FakeSession([]), None, SID, log, None, room=room, record_candidate=False)
    record("candidate", "em chào anh")
    record("agent", "chào bạn")
    for _ in range(5):
        await asyncio.sleep(0)
    assert flushed == []  # no flush task
    assert [t.role for t in log.pending()] == ["candidate", "agent"]  # still recorded, never flushed
    shown = [(m["role"], m["text"]) for m, _ in room.sent if m["type"] == "ui:transcript"]
    assert shown == [("candidate", "em chào anh"), ("agent", "chào bạn")]  # still shown in the room
    assert {t for t in asyncio.all_tasks() if t is not asyncio.current_task()} == set()  # nothing left running


async def test_wire_transcript_with_a_backend_still_flushes(monkeypatch):  # pin: v1 unchanged
    flushed: list = []

    async def flush(backend, interview_id, transcript, lock):
        flushed.append(interview_id)

    monkeypatch.setattr(wiring_mod, "_flush", flush)
    record = wiring_mod._wire_transcript(FakeSession([]), object(), "iv-1", TranscriptLog(), None,
                                         record_candidate=False)
    record("candidate", "x")
    await asyncio.sleep(0.01)
    assert flushed == ["iv-1"]


# ---------- F15(a): the driver's reply reaches the proctoring push (real driver, no seam) ----------

async def test_rejected_reply_reaches_the_proctoring_push_through_the_real_driver(caplog):
    from test.interview.unit.test_proctor_v2 import Rig as ProctorRig

    rig = V2Rig(silent=True, script={"proctor_checkpoints": [view("in_qa", rejected=["checkpoint_cap"])]})
    prig = ProctorRig(sender=rig.driver.send_event)
    with caplog.at_level(logging.WARNING):
        prig.signal("gaze_away", server_ts=time.time())
        await until(lambda: "rejected by the orchestrator" in caplog.text)
    assert "rejected by the orchestrator: 1" in caplog.text
    assert rig.types.count("proctor_checkpoints") == 1  # no retry
    prig.closed.set()
    await asyncio.sleep(0.05)


async def test_send_event_returns_the_server_reply_and_false_on_failure():
    rig = V2Rig(silent=True, script={"worker_degraded": [view("in_qa", rejected=["x"])]})
    reply = await rig.driver.send_event({"type": "worker_degraded", "component": "stt", "error_code": "x"})
    assert isinstance(reply, dict) and reply["rejected"] == ["x"]
    bad = V2Rig(silent=True, script={"worker_degraded": [httpx.ConnectError("x")]})
    assert await bad.driver.send_event({"type": "worker_degraded", "component": "stt", "error_code": "x"}) is False


async def test_a_view_that_is_not_an_object_counts_as_unreachable(monkeypatch):
    client = SessionClient()
    client.get_results = [["not", "a", "view"], "nope"]
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    await finish(run(ctx))
    assert ctx.log == [] and len(ctx.shutdowns) == 1 and client.events == []


# ---------- fix round 1: the worker's own room disconnect, and the order at close ----------

def violation_msg(kind: str = "gaze_away") -> SimpleNamespace:
    return SimpleNamespace(
        data=json.dumps({"type": "proctor:violation", "kind": kind, "severity": "high",
                         "server_ts": time.time()}).encode(), participant=None)


async def test_ai_mode_room_disconnect_closes_the_job_without_candidate_left(monkeypatch):
    """A kick (DUPLICATE_IDENTITY / ``lk kick``) disconnects the worker's room; RoomIO does not close the AgentSession for it."""
    client, ctx, session = ai_setup(monkeypatch, "in_qa", script={
        "candidate_left": [view("disconnected")], "candidate_rejoined": [view("in_qa")], "tick": [view("in_qa")]})
    ctx.room.remote_participants[CAND] = person(CAND)
    closed_calls = spy_session_closed(monkeypatch)
    task = run(ctx)
    await until(lambda: "tick" in types(client))
    left = types(client).count("candidate_left")
    ctx.room.emit("disconnected", "duplicate_identity")  # the room goes; the session is NOT closed
    await finish(task)
    ticks = types(client).count("tick")
    await asyncio.sleep(0.1)
    assert types(client).count("tick") == ticks  # the old worker no longer ticks beside the new one
    assert closed_calls == [{"candidate_gone": False}]
    assert types(client).count("candidate_left") == left
    await until(lambda: "worker_closed" in types(client))  # prompt: the leave skipped candidate_left
    assert "worker_degraded" not in types(client) and "agent_spoke" not in types(client)


async def test_say_failure_reports_nothing_once_the_job_is_closing():
    rig = V2Rig(silent=False)
    closed = asyncio.Event()
    worker_v2.wire_voice_reports(FakeSession([]), rig.driver, closed)
    closed.set()
    rig.driver.on_say_failed()
    await asyncio.sleep(0.05)
    assert "worker_degraded" not in rig.types
    live = V2Rig(silent=False)
    worker_v2.wire_voice_reports(FakeSession([]), live.driver, asyncio.Event())
    live.driver.on_say_failed()
    await until(lambda: "worker_degraded" in live.types)


def _before(events: list[str], first: str, later: str) -> bool:
    """The last ``first`` comes before the last ``later``."""
    last = lambda name: max(i for i, t in enumerate(events) if t == name)  # noqa: E731
    return last(first) < last(later)


async def test_ai_clean_leave_sends_candidate_left_before_the_final_push_and_worker_closed(monkeypatch):
    client, ctx, session = ai_setup(monkeypatch, "in_qa", script={
        "candidate_left": [view("disconnected")], "candidate_rejoined": [view("in_qa")], "tick": [view("in_qa")]})
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx)
    await until(lambda: "candidate_rejoined" in types(client))
    ctx.room.emit("data_received", violation_msg())
    await until(lambda: "proctor_checkpoints" in types(client))
    client.delay = 0.05  # a slow server widens the race for the driver's send lock
    del ctx.room.remote_participants[CAND]
    ctx.room.emit("participant_disconnected", person(CAND, reason=CLIENT_INITIATED))
    session.emit("close", None)
    await finish(task)
    await until(lambda: "worker_closed" in types(client))
    events = types(client)
    assert events.count("proctor_checkpoints") == 2  # the live push and the final one
    assert _before(events, "candidate_left", "proctor_checkpoints") and _before(events, "candidate_left", "worker_closed")


async def test_oa_clean_leave_sends_candidate_left_before_the_final_push_and_worker_closed(monkeypatch):
    forbid_voice(monkeypatch)
    client = SessionClient("oa", None, "in_quiz")
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx)
    await until(lambda: "tick" in types(client))
    ctx.room.emit("data_received", violation_msg())
    await until(lambda: "proctor_checkpoints" in types(client))
    client.delay = 0.05
    del ctx.room.remote_participants[CAND]
    ctx.room.emit("participant_disconnected", person(CAND, reason=CLIENT_INITIATED))
    await until(lambda: "candidate_left" in types(client))
    client.script["tick"] = [view("awaiting_hr")]  # the server ends it
    await finish(task)
    await until(lambda: "worker_closed" in types(client))
    events = types(client)
    assert events.count("proctor_checkpoints") == 2
    assert _before(events, "candidate_left", "proctor_checkpoints") and _before(events, "candidate_left", "worker_closed")


async def test_the_leave_sequences_own_room_disconnect_does_not_start_the_proctor_close(monkeypatch):
    """``Room.disconnect()`` emits ``disconnected`` in the middle of the leave: the close push must wait for the leave."""
    forbid_voice(monkeypatch)
    client = SessionClient("oa", None, "in_quiz", script={"tick": [view("awaiting_hr")]})
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    ctx.room.remote_participants[CAND] = person(CAND)
    order: list[str] = []
    orig = OrchestratorDriver.on_session_closed

    async def spy(self, **kw):
        order.append("on_session_closed:start")
        await orig(self, **kw)
        order.append("on_session_closed:done")

    monkeypatch.setattr(OrchestratorDriver, "on_session_closed", spy)
    real_send = client.send

    async def send(sid, event):
        if event["type"] == "worker_closed":
            order.append("worker_closed")
        return await real_send(sid, event)

    client.send = send
    await finish(run(ctx))
    await until(lambda: "worker_closed" in order)
    assert order.index("on_session_closed:done") < order.index("worker_closed")


# ---------- final fix wave: I1 (absent candidate), M1, M2, M3 ----------

@pytest.fixture
def short_grace(monkeypatch):
    monkeypatch.setattr(worker_v2, "ABSENT_GRACE_S", 0.1)


async def test_wait_for_candidate_tells_absent_once_after_the_grace_in_a_part(short_grace):
    room = FakeRoom()
    told: list[int] = []

    async def poll():
        return {"state": "in_qa"}

    async def on_absent():
        told.append(1)
        return True

    waiter = asyncio.create_task(wait_for_candidate(room, SID, poll, 0.02, on_absent))
    await asyncio.sleep(0.05)
    assert told == []  # inside the grace
    await until(lambda: told)
    await asyncio.sleep(0.15)
    assert told == [1] and not waiter.done()  # once, and the wait goes on
    room.remote_participants[CAND] = person(CAND)
    room.emit("participant_connected", person(CAND))
    assert await asyncio.wait_for(waiter, WAIT) is True


@pytest.mark.parametrize("state", ["scheduled", "precheck", "disconnected", "awaiting_hr"])
async def test_wait_for_candidate_tells_nothing_outside_a_part(short_grace, state):
    room = FakeRoom()
    polls = iter([{"state": state}] * 12 + [{"state": "canceled"}])

    async def poll():
        return next(polls)

    async def on_absent():
        pytest.fail("the server already handles this state")

    assert await asyncio.wait_for(wait_for_candidate(room, SID, poll, 0.02, on_absent), WAIT) is False


async def test_wait_for_candidate_does_not_tell_when_the_candidate_comes_inside_the_grace(monkeypatch):
    monkeypatch.setattr(worker_v2, "ABSENT_GRACE_S", 0.3)
    room = FakeRoom()

    async def poll():
        return {"state": "in_qa"}

    async def on_absent():
        pytest.fail("the candidate came in time")

    waiter = asyncio.create_task(wait_for_candidate(room, SID, poll, 0.02, on_absent))
    await asyncio.sleep(0.05)
    room.remote_participants[CAND] = person(CAND)
    room.emit("participant_connected", person(CAND))
    assert await asyncio.wait_for(waiter, WAIT) is True


async def test_wait_for_candidate_tries_again_when_the_tell_failed(short_grace):
    room = FakeRoom()
    answers = iter([False, True])
    calls: list[int] = []

    async def poll():
        return {"state": "in_coding"}

    async def on_absent():
        calls.append(1)
        return next(answers)

    waiter = asyncio.create_task(wait_for_candidate(room, SID, poll, 0.02, on_absent))
    await until(lambda: len(calls) == 2)
    await asyncio.sleep(0.15)
    assert len(calls) == 2  # told: no third
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)


@pytest.mark.parametrize("state", ["scheduled", "precheck"])
async def test_wait_for_candidate_polls_at_its_pace_after_the_grace_outside_a_part(short_grace, state):
    room = FakeRoom()
    polls: list[int] = []
    ending = {"on": False}

    async def poll():
        polls.append(1)
        return {"state": "canceled" if ending["on"] else state}

    async def on_absent():
        pytest.fail("the server already handles this state")

    waiter = asyncio.create_task(wait_for_candidate(room, SID, poll, 0.05, on_absent))
    await asyncio.sleep(0.4)  # grace 0.1 s, then ~6 polls at every_s; the bug polls without pause
    assert len(polls) <= 12 and not waiter.done()
    ending["on"] = True
    assert await asyncio.wait_for(waiter, WAIT) is False


async def test_wait_for_candidate_retries_a_failed_absent_at_its_pace(short_grace):
    room = FakeRoom()
    polls: list[int] = []
    calls: list[int] = []

    async def poll():
        polls.append(1)
        return {"state": "in_qa"}

    async def on_absent():
        calls.append(1)
        return False

    waiter = asyncio.create_task(wait_for_candidate(room, SID, poll, 0.05, on_absent))
    await asyncio.sleep(0.4)
    assert len(polls) <= 12
    assert 1 < len(calls) <= len(polls)  # tried again, but only at the poll pace
    room.remote_participants[CAND] = person(CAND)
    room.emit("participant_connected", person(CAND))
    assert await asyncio.wait_for(waiter, WAIT) is True


@pytest.mark.parametrize("session_type,mode,state", [
    ("oa", None, "in_quiz"), ("screening", "quan_sat", "in_qa"), ("screening", "ai", "in_qa")])
async def test_absent_candidate_in_a_part_gets_candidate_left_once_in_every_mode(monkeypatch, short_grace,
                                                                                  session_type, mode, state):
    """I1: a re-dispatched worker finds the part running and nobody in the room."""
    if session_type == "screening" and mode == "ai":
        client, ctx, session = ai_setup(monkeypatch, state, script={
            "candidate_left": [view("disconnected")], "candidate_rejoined": [view("in_qa")], "tick": [view("in_qa")]})
    else:
        if mode == "quan_sat":
            client, _ = quan_sat_setup(monkeypatch, state)
        else:
            forbid_voice(monkeypatch)
            client = SessionClient(session_type, mode, state)
            use_client(monkeypatch, client)
        session = None
        ctx = FakeCtx()
    task = run(ctx)
    await until(lambda: "candidate_left" in types(client))
    left = next(e for e in client.events if e["type"] == "candidate_left")
    assert left["event_id"]
    await asyncio.sleep(0.2)
    assert types(client).count("candidate_left") == 1  # once
    assert set(types(client)) == {"candidate_left"}  # and nothing else: nobody is there to bootstrap with
    # the server's rejoin window ran out: the poll sees the end state and the job leaves without a word more
    client.state = "awaiting_hr"
    await finish(task)
    await until(lambda: "worker_closed" in types(client))
    assert types(client).count("candidate_left") == 1


async def test_absent_then_arriving_candidate_is_rejoined_by_the_bootstrap(monkeypatch, short_grace):
    forbid_voice(monkeypatch)
    client = SessionClient("oa", None, "in_quiz", script={"candidate_rejoined": [view("in_quiz")]})
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    task = run(ctx)
    await until(lambda: "candidate_left" in types(client))
    client.state = "disconnected"  # what GET answers now
    ctx.room.remote_participants[CAND] = person(CAND)
    ctx.room.emit("participant_connected", person(CAND))
    await until(lambda: "candidate_rejoined" in types(client))
    assert types(client)[:2] == ["candidate_left", "candidate_rejoined"]
    client.script["tick"] = [view("awaiting_hr")]
    await finish(task)


async def test_no_candidate_left_while_the_state_is_not_a_part(monkeypatch, short_grace):
    forbid_voice(monkeypatch)
    client = SessionClient("oa", None, "precheck")
    use_client(monkeypatch, client)
    ctx = FakeCtx()
    task = run(ctx)
    await asyncio.sleep(0.3)
    assert client.events == []
    client.state = "canceled"
    await finish(task)


async def test_ai_mode_candidate_back_after_the_local_window_is_still_rejoined(monkeypatch):  # M2
    """The server's 60 s hold may still accept a return the worker's own window already gave up on."""
    client, ctx, session = ai_setup(monkeypatch, "in_qa", script={
        "candidate_left": [view("disconnected")], "candidate_rejoined": [view("in_qa")]})
    monkeypatch.setattr(voice_session, "_rejoin_window_s", lambda: 0.05)
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx)
    await until(lambda: "candidate_rejoined" in types(client))
    del ctx.room.remote_participants[CAND]
    ctx.room.emit("participant_disconnected", person(CAND, reason=NETWORK_DROP))
    await until(lambda: types(client).count("candidate_left") == 2)
    client.script["tick"] = [view("disconnected")] * 500  # the server's own deadline is not due yet
    ticks = types(client).count("tick")
    await until(lambda: types(client).count("tick") > ticks)  # the local timer fired: it is ticking out
    ctx.room.remote_participants[CAND] = person(CAND)
    ctx.room.emit("participant_connected", person(CAND))
    await until(lambda: types(client).count("candidate_rejoined") == 2)  # the server decides, not the worker
    session.emit("close", None)
    await finish(task)


async def test_ai_mode_the_server_can_still_refuse_a_late_return(monkeypatch):  # M2
    client, ctx, session = ai_setup(monkeypatch, "in_qa", script={
        "candidate_left": [view("disconnected")], "candidate_rejoined": [view("in_qa"), view("awaiting_hr")]})
    monkeypatch.setattr(voice_session, "_rejoin_window_s", lambda: 0.05)
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx)
    await until(lambda: "candidate_rejoined" in types(client))
    del ctx.room.remote_participants[CAND]
    ctx.room.emit("participant_disconnected", person(CAND, reason=NETWORK_DROP))
    await until(lambda: types(client).count("candidate_left") == 2)
    client.script["tick"] = [view("disconnected")] * 500  # the server's own deadline is not due yet
    ticks = types(client).count("tick")
    await until(lambda: types(client).count("tick") > ticks)
    ctx.room.remote_participants[CAND] = person(CAND)
    ctx.room.emit("participant_connected", person(CAND))
    await finish(task)  # the reply is an end state: the job ends by itself
    assert types(client).count("candidate_rejoined") == 2


async def test_ai_mode_keepalive_is_stopped_when_the_path_raises_before_the_leave(monkeypatch):  # M3
    client, ctx, session = ai_setup(monkeypatch, "in_qa")
    drivers: list[OrchestratorDriver] = []
    orig_init = OrchestratorDriver.__init__

    def init(self, *a, **k):
        orig_init(self, *a, **k)
        drivers.append(self)

    monkeypatch.setattr(OrchestratorDriver, "__init__", init)

    async def boom(**kw):
        raise RuntimeError("connect failed")

    monkeypatch.setattr(ctx, "connect", boom)
    ctx.room.remote_participants[CAND] = person(CAND)
    await finish(run(ctx))  # run_v2_session ends the job instead of raising
    (driver,) = drivers
    await asyncio.sleep(0)
    assert driver._keepalive_task is None and driver.ended
    assert len(ctx.shutdowns) == 1


# ---------- report STT (AssemblyAI) on the voice path: refs on the turns, revisions before worker_closed ----------

class HangingAssembly:
    """``AssemblyAIClient`` stand-in: each ``transcribe`` waits for ``gate`` (never set: AssemblyAI hangs)."""

    def __init__(self, text: str = "em dùng FastAPI và Redis") -> None:
        self.text = text
        self.gate = asyncio.Event()
        self.calls: list[list[str]] = []
        self.closed = False
        self.left: list[str] = []  # the ids it says AssemblyAI still holds when stopped

    async def transcribe(self, audio: bytes, keyterms: list[str], language: str = "vi") -> str:
        self.calls.append(list(keyterms))
        await self.gate.wait()
        return self.text

    async def delete(self, transcript_id: str) -> bool:
        return True

    async def wait_cleanups(self, timeout_s: float) -> None:
        return None

    def stop(self) -> list[str]:
        return list(self.left)

    async def aclose(self) -> None:
        self.closed = True


def report_setup(monkeypatch, script=None, aai=None):
    """screening/ai with STT_REPORT_BATCH and a key: the real report transcriber on a fake AssemblyAI; returns the
    voice agent and the transcriber as built (``box``)."""
    from app.agents.interview.voice import report_stt as rs

    monkeypatch.setattr(rs.settings, "stt_report_batch", True)
    monkeypatch.setattr(rs.settings, "assemblyai_api_key", "k")
    monkeypatch.setattr(rs.settings, "stt_whole_turn", True)
    # never the developer's real file: a sweep there would "delete" its ids through the fake
    pending_path = Path(tempfile.mkdtemp()) / "pending.jsonl"
    monkeypatch.setattr(rs.settings, "stt_report_pending_path", str(pending_path))
    aai = aai or HangingAssembly()
    monkeypatch.setattr(rs, "AssemblyAIClient", lambda key: aai)
    box: dict = {"pending_path": pending_path}
    real_build, real_voice = voice_session.build_report_stt, voice_session.OrchestratorVoiceAgent

    def build(*a, **k):
        box["report"] = real_build(*a, **k)
        return box["report"]

    def make_voice(*a, **k):
        box["voice"] = real_voice(*a, **k)
        return box["voice"]

    monkeypatch.setattr(voice_session, "build_report_stt", build)
    monkeypatch.setattr(voice_session, "OrchestratorVoiceAgent", make_voice)
    client, ctx, session = ai_setup(monkeypatch, "in_qa", script=script or {
        "candidate_left": [view("disconnected")], "candidate_rejoined": [view("in_qa")], "tick": [view("in_qa")]})
    ctx.room.remote_participants[CAND] = person(CAND)
    client.vocab_terms = ["FastAPI", "Redis"]
    return client, ctx, session, aai, box


def _turn_frames() -> list:
    """One turn's audio as the voice agent submits it: its segments' frames."""
    n = 8000
    return [rtc.AudioFrame(data=bytes(n * 2), sample_rate=16000, num_channels=1, samples_per_channel=n)]


def _leave(ctx, session) -> None:
    del ctx.room.remote_participants[CAND]
    ctx.room.emit("participant_disconnected", person(CAND, reason=CLIENT_INITIATED))
    session.emit("close", None)


async def test_leave_drains_report_stt_before_worker_closed(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="interview-agent")
    client, ctx, session, aai, box = report_setup(monkeypatch)
    task = run(ctx)
    await until(lambda: "candidate_rejoined" in types(client) and box.get("report") is not None)
    report = box["report"]
    await until(lambda: report._keyterms == ["FastAPI", "Redis"])  # the session vocabulary reaches the keyterms
    report.submit("AJ_job-1-t1", _turn_frames())
    await until(lambda: aai.calls)
    assert aai.calls == [["FastAPI", "Redis"]]
    _leave(ctx, session)
    await asyncio.sleep(0.05)
    assert "worker_closed" not in types(client)  # the leave waits for the revision still on its way
    aai.gate.set()  # AssemblyAI answers inside the drain
    await finish(task)
    await until(lambda: "worker_closed" in types(client))
    events = types(client)
    assert events.index("candidate_left") < events.index("transcript_revised") < events.index("worker_closed")
    (revised,) = [e for e in client.events if e["type"] == "transcript_revised"]
    assert revised["ref"] == "AJ_job-1-t1" and revised["text"] == aai.text and revised["event_id"]
    assert "report stt: drain 1/1" in [r.getMessage() for r in caplog.records]
    assert aai.closed
    assert not any(aai.text in r.getMessage() for r in caplog.records)


async def test_drain_bounded_when_assemblyai_hangs(monkeypatch, caplog):
    from app.agents.interview.voice import report_stt as rs

    caplog.set_level(logging.INFO, logger="interview-agent")
    monkeypatch.setattr(rs, "REPORT_DRAIN_S", 0.1)
    monkeypatch.setattr(rs, "REPORT_CLOSE_WAIT_S", 0.1)
    client, ctx, session, aai, box = report_setup(monkeypatch)
    task = run(ctx)
    await until(lambda: "candidate_rejoined" in types(client) and box.get("report") is not None)
    box["report"].submit("AJ_job-1-t1", _turn_frames())
    await until(lambda: aai.calls)
    _leave(ctx, session)
    await finish(task)  # never set: AssemblyAI hangs for ever
    await until(lambda: "worker_closed" in types(client))
    assert "transcript_revised" not in types(client)  # the turn keeps the live text
    assert "report stt: drain 0/1" in [r.getMessage() for r in caplog.records]
    assert aai.closed


class SlowCleanups(HangingAssembly):
    """AssemblyAI hangs; the cleanups of the cancelled requests use their whole window; ``left`` stays undeleted."""

    def __init__(self) -> None:
        super().__init__()
        self.left = ["tr1"]
        self.cleanup_wait: list[str] = []
        self.windows: list[float] = []

    async def wait_cleanups(self, timeout_s: float) -> None:
        self.windows.append(timeout_s)
        self.cleanup_wait.append("start")
        await asyncio.sleep(timeout_s)
        self.cleanup_wait.append("end")


def _pending_ids(box) -> list[str]:
    path = box["pending_path"]
    return [json.loads(line)["id"] for line in path.read_text().splitlines()] if path.exists() else []


async def test_the_cleanup_window_never_delays_worker_closed(monkeypatch, caplog):
    from app.agents.interview.voice import report_stt as rs

    caplog.set_level(logging.INFO, logger="interview-agent")
    monkeypatch.setattr(rs, "REPORT_DRAIN_S", 0.1)
    monkeypatch.setattr(rs, "REPORT_CLEANUP_UNTIL_S", 1.0)
    aai = SlowCleanups()
    client, ctx, session, aai, box = report_setup(monkeypatch, aai=aai)
    task = run(ctx)
    await until(lambda: "candidate_rejoined" in types(client) and box.get("report") is not None)
    box["report"].submit("AJ_job-1-t1", _turn_frames())
    await until(lambda: aai.calls)
    _leave(ctx, session)
    await until(lambda: "worker_closed" in types(client))
    assert aai.cleanup_wait == ["start"]  # worker_closed went out while the cleanups still had their window
    await finish(task)
    assert aai.cleanup_wait == ["start", "end"] and aai.closed
    assert _pending_ids(box) == ["tr1"]  # what is still on AssemblyAI is kept for the next sweep
    assert "report stt: pending delete saved 1" in [r.getMessage() for r in caplog.records]


async def test_entrypoint_cancelled_in_the_drain_still_sends_worker_closed(monkeypatch, caplog):
    """(LiveKit started the shutdown: its 15 s ran out during the drain.) The finally still sets proctor_closed, so
    worker_closed goes out; the turns keep the live text; the AssemblyAI ids left are saved; the cancel goes on."""
    from app.agents.interview.voice import report_stt as rs

    caplog.set_level(logging.INFO, logger="interview-agent")
    monkeypatch.setattr(rs, "REPORT_DRAIN_S", 30.0)
    aai = SlowCleanups()
    client, ctx, session, aai, box = report_setup(monkeypatch, aai=aai)
    task = run(ctx)
    await until(lambda: "candidate_rejoined" in types(client) and box.get("report") is not None)
    box["report"].submit("AJ_job-1-t1", _turn_frames())
    await until(lambda: aai.calls)
    _leave(ctx, session)
    await until(lambda: box["report"]._drained_at is not None)  # in the drain
    assert "worker_closed" not in types(client)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, WAIT)
    await until(lambda: "worker_closed" in types(client))
    assert "transcript_revised" not in types(client)
    assert aai.windows == [0.0]  # cancelled: no cleanup window
    assert _pending_ids(box) == ["tr1"] and aai.closed


async def test_a_turn_carries_its_ref_while_assemblyai_hangs(monkeypatch, caplog):
    """The reply path never waits on the report STT: with a request to AssemblyAI hanging, the next turn goes out at
    once with its piece, and is answered."""
    from app.agents.interview.voice import report_stt as rs

    caplog.set_level(logging.INFO, logger="interview-agent")
    monkeypatch.setattr(rs, "REPORT_DRAIN_S", 0.1)
    monkeypatch.setattr(rs, "REPORT_CLOSE_WAIT_S", 0.1)
    client, ctx, session, aai, box = report_setup(monkeypatch, script={
        "candidate_left": [view("disconnected")], "candidate_rejoined": [view("in_qa")], "tick": [view("in_qa")],
        "candidate_spoke": [view("in_qa", [{"say": "Cảm ơn bạn"}])]})
    task = run(ctx)
    await until(lambda: "candidate_rejoined" in types(client) and box.get("voice") is not None)
    box["report"].submit("AJ_job-1-t0", _turn_frames())  # hangs for ever
    await until(lambda: aai.calls)
    box["voice"].deliver_turn("em chào anh")  # no FINAL held before it: no audio, the ref still goes
    await until(lambda: "candidate_spoke" in types(client))
    (spoke,) = [e for e in client.events if e["type"] == "candidate_spoke"]
    assert spoke["text"] == "em chào anh" and spoke["parts"] == [{"ref": "AJ_job-1-t1", "text": "em chào anh"}]
    await until(lambda: "Cảm ơn bạn" in session.said)
    assert "report stt: skipped (no_finals)" in [r.getMessage() for r in caplog.records]
    session.emit("close", None)
    await finish(task)


async def test_report_stt_is_off_by_default_and_turns_carry_no_parts(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="interview-agent")
    box: dict = {}
    real_voice = voice_session.OrchestratorVoiceAgent

    def make_voice(*a, **k):
        box["voice"] = real_voice(*a, **k)
        box["kw"] = k
        return box["voice"]

    monkeypatch.setattr(voice_session, "OrchestratorVoiceAgent", make_voice)
    client, ctx, session = ai_setup(monkeypatch, "in_qa", script={
        "candidate_left": [view("disconnected")], "candidate_rejoined": [view("in_qa")], "tick": [view("in_qa")]})
    ctx.room.remote_participants[CAND] = person(CAND)
    task = run(ctx)
    await until(lambda: "candidate_rejoined" in types(client) and box.get("voice") is not None)
    assert box["kw"]["report_stt"] is None and box["kw"]["turn_refs"] is None
    box["voice"].deliver_turn("em chào anh")
    await until(lambda: "candidate_spoke" in types(client))
    (spoke,) = [e for e in client.events if e["type"] == "candidate_spoke"]
    assert "parts" not in spoke
    session.emit("close", None)
    await finish(task)
    assert not [r for r in caplog.records if r.getMessage().startswith("report stt")]
