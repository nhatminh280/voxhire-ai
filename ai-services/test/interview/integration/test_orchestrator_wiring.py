"""Wiring of the Orchestrator path into the LiveKit worker (language switch, no real room).

Fakes stand in for the room, the AgentSession, the backend and the driver; events are driven by
hand. Every wait is bounded so a bug in the wiring cannot hang the suite.
"""

import asyncio
import json
import logging
import time
from types import SimpleNamespace

import pytest
from livekit import rtc
from livekit.agents import Agent, AutoSubscribe, stt

from app.agents.interview import agent as agent_mod
from app.agents.interview.agent import uses_orchestrator
from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.legacy import session as legacy_session
from app.agents.interview.domain.transcript_log import TranscriptLog
from app.agents.interview.orchestrator_path import OrchestratorUnavailable
from app.agents.interview.room.publish import _RoomMirror
from app.agents.interview.room.wiring import _wire_end_control, _wire_transcript
from app.agents.interview.voice import agent as voice_agent
from app.agents.interview.voice import session as voice_session
from app.agents.interview.voice import stt as voice_stt
from app.agents.interview.voice.agent import (
    OrchestratorVoiceAgent,
    _build_orchestrator_session,
    _UserBusy,
)
from app.agents.interview.voice.session import _run_orchestrator_session
from app.config import Settings

WAIT = 2.0  # bound for every wait in this file


# ---------- fakes ----------

class _Registry:
    """``.on(event)`` decorator with several handlers per event, like the real emitters."""

    def __init__(self) -> None:
        self.handlers: dict[str, list] = {}

    def on(self, event: str):
        def _decorator(fn):
            self.handlers.setdefault(event, []).append(fn)
            return fn
        return _decorator

    def emit(self, event: str, *args) -> None:
        for fn in list(self.handlers.get(event, [])):
            fn(*args)


class _Room(_Registry):
    def __init__(self, log: list | None = None) -> None:
        super().__init__()
        self.local_participant = SimpleNamespace()
        self.remote_participants: dict = {}
        self.log = log if log is not None else []
        self.disconnect_exc: Exception | None = None

    async def disconnect(self) -> None:
        self.log.append("room.disconnect")
        if self.disconnect_exc:
            raise self.disconnect_exc


class _Session(_Registry):
    def __init__(self, log: list) -> None:
        super().__init__()
        self.log = log
        self.user_state = "listening"
        self.agent_state = "listening"
        self.said: list[str] = []

    async def start(self, *, agent, room, room_options=None) -> None:
        self.log.append("session.start")
        self.agent = agent
        self.room_options = room_options

    def say(self, text: str, allow_interruptions: bool = True):
        self.said.append(text)

        class Handle:
            async def wait_for_playout(self_inner) -> None:
                await asyncio.sleep(30)  # a closing line the candidate never hears to the end

        return Handle()


class _Ctx:
    def __init__(self, log: list) -> None:
        self.room = _Room(log)
        self.log = log

    async def connect(self, **kwargs) -> None:
        self.log.append("connect")
        self.connect_kwargs = kwargs

    def shutdown(self, reason: str = "") -> None:  # plain function, like JobContext.shutdown
        self.log.append("shutdown")


class _Backend:
    def __init__(self) -> None:
        self.turns: list[tuple] = []
        self.ended: list[str] = []

    async def fetch_interview_context(self, interview_id: str) -> dict:
        return {"id": interview_id, "candidate": "x"}

    async def append_transcript_turn(
        self,
        interview_id,
        role,
        content,
        ts=None,
        *,
        phase_id=None,
        question_id=None,
        kind=None,
        by=None,
    ) -> bool:
        # Mirrors BackendClient.append_transcript_turn on main: the question
        # engine (P10b) and skip attribution (P12) added the keyword tags.
        self.turns.append((role, content))
        return True

    async def end_interview(self, interview_id: str) -> bool:
        self.ended.append(interview_id)
        return True


class _Driver:
    def __init__(self, log: list, kwargs: dict, *, start_exc=None, view=None) -> None:
        self.log = log
        self.kwargs = kwargs
        self.start_exc = start_exc
        self.view = view or {"state": "scheduled"}
        self.session = None
        self.ended = False
        self.ticks = 0
        self.tick_delay = 0.0
        self.tick_cancelled = False
        self.expire_delay = 0.0
        self.turns: list[str] = []
        self.mics: list[bool] = []
        self.noted: list[str] = []  # R4: "agent" / "user" speaking, "drop" for a dropped transcript

    def note_agent_speaking(self) -> None:
        self.noted.append("agent")

    def note_user_speaking(self) -> None:
        self.noted.append("user")

    def note_dropped_transcript(self) -> None:
        self.noted.append("drop")

    def note_dropped_turn(self) -> None:
        self.noted.append("drop_turn")

    def note_turn_lost(self) -> None:
        self.noted.append("lost")

    def note_segment_empty(self) -> None:
        self.noted.append("empty")

    def note_user_text(self) -> None:
        self.noted.append("text")

    has_text = False  # what turn_has_text reports

    @property
    def turn_has_text(self) -> bool:
        return self.has_text

    async def start(self, body: dict) -> dict:
        self.log.append("start")
        self.body = body
        if self.start_exc:
            raise self.start_exc
        return self.view

    async def bootstrap(self, view: dict) -> None:
        self.log.append(f"bootstrap:{view['state']}")

    async def on_candidate_turn(self, text: str) -> None:
        self.turns.append(text)

    async def on_mic(self, muted: bool) -> None:
        self.mics.append(muted)

    async def tick_once(self) -> None:
        self.ticks += 1
        if self.tick_delay:
            try:
                await asyncio.sleep(self.tick_delay)
            except asyncio.CancelledError:
                self.tick_cancelled = True
                raise

    async def on_window_expired(self) -> None:
        self.log.append("expired")
        if self.expire_delay:  # I3: the driver keeps ticking for a while
            await asyncio.sleep(self.expire_delay)
        self.log.append("expired.done")

    async def on_dropped(self) -> None:
        self.log.append("dropped")

    async def on_reconnected(self) -> None:
        self.log.append("reconnected")

    async def on_session_closed(self) -> None:
        self.log.append("closed")
        self.ended = True

    def mark_ended(self) -> None:
        self.log.append("mark_ended")
        self.ended = True


class _Rig:
    def __init__(self, monkeypatch, *, start_exc=None, view=None, window: float = 5.0,
                 client=None) -> None:
        self.log: list = []
        self.ctx = _Ctx(self.log)
        self.backend = _Backend()
        self.session = _Session(self.log)
        self.driver: _Driver | None = None
        self.built_sessions = 0
        rig = self
        # the ASR fixer and layer 1 are on by default (Task 12); these rigs test the session wiring around them, so they
        # start with both off and the tests that exercise them switch them on after building the rig
        monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", False)
        monkeypatch.setattr(agent_mod.settings, "asr_fix_whisper_prompt", "off")

        def make_driver(client, backend, interview_id, **kwargs):
            rig.driver = _Driver(rig.log, kwargs, start_exc=start_exc, view=view)
            return rig.driver

        def build_session(config):
            rig.built_sessions += 1
            return rig.session

        if client is None:
            monkeypatch.setattr(voice_session, "OrchestratorDriver", make_driver)
            monkeypatch.setattr(voice_session, "OrchestratorClient", lambda url, **kw: object())
        else:  # the real driver on top of a scripted client
            monkeypatch.setattr(voice_session, "OrchestratorClient", lambda url, **kw: client)
        monkeypatch.setattr(voice_session, "_build_orchestrator_session", build_session)
        monkeypatch.setattr(voice_session, "_ORCH_TICK_S", 0.01)
        monkeypatch.setattr(voice_session, "_REJOIN_GRACE_S", 0.0)
        monkeypatch.setattr(voice_session, "_rejoin_window_s", lambda: window)
        self.metadata = {"interview_id": "iv-1", "config": {"language": "vi"}}

    def run(self) -> asyncio.Task:
        return asyncio.create_task(
            _run_orchestrator_session(self.ctx, self.metadata, self.backend))

    async def until(self, entry: str) -> None:
        async def poll() -> None:
            while entry not in self.log:
                await asyncio.sleep(0.005)
        await asyncio.wait_for(poll(), WAIT)

    async def finish(self, task: asyncio.Task) -> bool:
        return await asyncio.wait_for(task, WAIT)


CLIENT_INITIATED = 1  # rtc.DisconnectReason.CLIENT_INITIATED: a clean leave / reload


def _participant(identity: str, reason=None):
    return SimpleNamespace(identity=identity, disconnect_reason=reason)


def _data(payload: dict):
    return SimpleNamespace(data=json.dumps(payload).encode())


# ---------- switch + pieces ----------

def test_switch_by_language():
    assert uses_orchestrator("vi", ["vi"]) and uses_orchestrator("VI-vn", ["vi"])
    assert not uses_orchestrator("en", ["vi"]) and not uses_orchestrator(None, ["vi"])
    assert not uses_orchestrator("vi", [])


async def test_voice_agent_forwards_final_turn():
    got: list[str] = []

    async def on_turn(text: str) -> None:
        got.append(text)

    voice = OrchestratorVoiceAgent(on_turn)
    await voice.on_user_turn_completed(None, SimpleNamespace(text_content="em chào anh"))
    await voice.on_user_turn_completed(None, SimpleNamespace(text_content=None))
    await asyncio.wait_for(asyncio.gather(*list(voice._tasks)), WAIT)
    assert got == ["em chào anh", ""]


class _FakeInnerSTT(stt.STT):
    """Minimal real STT so the probe wrapper can be built in wiring tests."""

    def __init__(self) -> None:
        super().__init__(
            capabilities=stt.STTCapabilities(streaming=False, interim_results=False)
        )

    async def _recognize_impl(self, buffer, *, language=None, conn_options):
        raise NotImplementedError


def test_orchestrator_session_has_no_llm(monkeypatch):
    seen = {}

    class Fake:
        def __init__(self, **kw) -> None:
            seen.update(kw)

    monkeypatch.setattr(voice_agent, "AgentSession", Fake)
    inner = _FakeInnerSTT()
    monkeypatch.setattr(voice_agent, "build_stt", lambda s, lang: inner)
    monkeypatch.setattr(voice_agent, "build_tts", lambda s, lang: "tts")
    monkeypatch.setattr(voice_agent.silero.VAD, "load", staticmethod(lambda **kw: "vad"))
    _build_orchestrator_session(SessionConfig(interview_id="iv-1", language="vi"))
    assert seen["stt"].wrapped_stt is inner and seen["tts"] == "tts" and seen["vad"] == "vad"
    assert "turn_handling" in seen
    assert "llm" not in seen and "mcp_servers" not in seen


def test_orchestrator_session_vad_drops_short_blips(monkeypatch):
    vad_kwargs: dict = {}

    def fake_load(**kw):
        vad_kwargs.update(kw)
        return "vad"

    monkeypatch.setattr(voice_agent, "AgentSession", lambda **kw: None)
    monkeypatch.setattr(voice_agent, "build_stt", lambda s, lang: _FakeInnerSTT())
    monkeypatch.setattr(voice_agent, "build_tts", lambda s, lang: "tts")
    monkeypatch.setattr(voice_agent.silero.VAD, "load", staticmethod(fake_load))
    _build_orchestrator_session(SessionConfig(interview_id="iv-1", language="vi"))
    assert vad_kwargs == {"min_speech_duration": 0.25}  # S3: 0,25 s giữ "Có" (~0,3 s)


async def test_stt_node_drops_only_the_hallucinated_final(monkeypatch):
    texts = [" K", " Hãy subscribe cho kênh Ghiền Mì Gõ", " Bạn có thể lặp lại câu hỏi cho tôi"]

    async def fake_stt_node(agent, audio, model_settings):
        yield SimpleNamespace(type=stt.SpeechEventType.START_OF_SPEECH, alternatives=[])
        for t in texts:
            yield stt.SpeechEvent(
                type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                alternatives=[stt.SpeechData(language="vi", text=t)],
            )

    monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))

    async def on_turn(text: str) -> None:
        pass

    out = [e async for e in OrchestratorVoiceAgent(on_turn).stt_node(None, None)]
    finals = [e.alternatives[0].text for e in out if e.type == stt.SpeechEventType.FINAL_TRANSCRIPT]
    assert finals == [" K", " Bạn có thể lặp lại câu hỏi cho tôi"]
    assert out[0].type == stt.SpeechEventType.START_OF_SPEECH  # non-final events pass through


async def test_stt_node_logs_lengths_not_text(monkeypatch, caplog):
    async def fake_stt_node(agent, audio, model_settings):
        yield SimpleNamespace(type=stt.SpeechEventType.START_OF_SPEECH, alternatives=[])
        yield SimpleNamespace(type=stt.SpeechEventType.END_OF_SPEECH, alternatives=[])
        yield stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="vi", text=" Có")],
        )
        yield SimpleNamespace(type=stt.SpeechEventType.START_OF_SPEECH, alternatives=[])
        yield SimpleNamespace(type=stt.SpeechEventType.END_OF_SPEECH, alternatives=[])

    monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))
    caplog.set_level(logging.INFO, logger="interview-agent")
    out = [e async for e in OrchestratorVoiceAgent(None).stt_node(None, None)]
    msgs = [r.getMessage() for r in caplog.records]
    assert any(m.startswith("stt final: 3 chars") for m in msgs)
    assert any(m.startswith("stt empty: no transcript for a") for m in msgs)
    assert sum(m.startswith("vad segment: ") for m in msgs) == 2
    assert not any("Có" in m for m in msgs) and len(out) == 5


async def test_stt_node_drops_a_hallucinated_str_item(monkeypatch):
    async def fake_stt_node(agent, audio, model_settings):
        yield " Hãy subscribe cho kênh Ghiền Mì Gõ"
        yield " Bạn có thể lặp lại câu hỏi cho tôi"

    monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))
    out = [e async for e in OrchestratorVoiceAgent(None).stt_node(None, None)]
    assert out == [" Bạn có thể lặp lại câu hỏi cho tôi"]


async def test_stt_node_passes_non_final_events_even_with_hallucinated_text(monkeypatch):
    interim = stt.SpeechEvent(
        type=stt.SpeechEventType.INTERIM_TRANSCRIPT,
        alternatives=[stt.SpeechData(language="vi", text=" Hãy subscribe cho kênh")],
    )

    async def fake_stt_node(agent, audio, model_settings):
        yield interim

    monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))
    out = [e async for e in OrchestratorVoiceAgent(None).stt_node(None, None)]
    assert out == [interim]  # chỉ FINAL bị lọc ở đây; lớp C ở on_user_turn_completed chặn turn cuối


async def test_voice_agent_drops_blocklisted_turn():
    got: list[str] = []

    async def on_turn(text: str) -> None:
        got.append(text)

    voice = OrchestratorVoiceAgent(on_turn)
    await voice.on_user_turn_completed(None, SimpleNamespace(text_content=" Cảm ơn các bạn đã theo dõi."))
    await voice.on_user_turn_completed(None, SimpleNamespace(text_content="em chào anh"))
    await asyncio.wait_for(asyncio.gather(*list(voice._tasks)), WAIT)
    assert got == ["em chào anh"]


async def test_orchestrator_path_never_builds_pacing_clock(monkeypatch):
    rig = _Rig(monkeypatch)

    def boom(*a, **kw):
        raise AssertionError("the pacing clock belongs to the legacy path")

    monkeypatch.setattr(legacy_session, "PacingClock", boom)
    monkeypatch.setattr(legacy_session, "_build_clock", boom)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.session.emit("close", None)
    assert await rig.finish(task) is True


async def test_bootstrap_failure_falls_back_to_legacy(monkeypatch):
    rig = _Rig(monkeypatch, start_exc=OrchestratorUnavailable("down"))
    assert await rig.finish(rig.run()) is False  # R12
    assert rig.built_sessions == 0  # no AgentSession built
    assert rig.log == ["start"]  # no connect, no shutdown
    assert rig.driver.body["interview_id"] == "iv-1"
    assert rig.driver.body["voxhire_detail"] == {"id": "iv-1", "candidate": "x"}
    assert "default_level" in rig.driver.body


async def test_bootstrap_is_called_even_when_the_view_is_precheck(monkeypatch):
    rig = _Rig(monkeypatch, view={"state": "precheck"})
    task = rig.run()
    await rig.until("bootstrap:precheck")  # the driver gates candidate turns on it
    assert rig.log.index("connect") < rig.log.index("session.start") < rig.log.index("bootstrap:precheck")
    # The candidate's camera is for the HR observer only: the worker never pulls video.
    assert rig.ctx.connect_kwargs == {"auto_subscribe": AutoSubscribe.AUDIO_ONLY}
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_session_links_the_candidate_identity(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    assert rig.session.room_options.participant_identity == "candidate-iv-1"
    rig.session.emit("close", None)
    await rig.finish(task)


# ---------- disconnects ----------

async def test_close_leaves_room_then_sends_left(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.session.emit("close", None)  # reload / leave
    assert await rig.finish(task) is True
    # R13a: leave the room, then left, then the job ends
    assert rig.log.index("room.disconnect") < rig.log.index("closed") < rig.log.index("shutdown")


async def test_clean_leave_is_left_by_the_close_path_only(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    # LiveKit fires participant_disconnected BEFORE the session closes on a clean leave
    rig.ctx.room.emit("participant_disconnected", _participant("candidate-iv-1", CLIENT_INITIATED))
    rig.session.emit("close", None)
    assert await rig.finish(task) is True
    assert "dropped" not in rig.log and rig.log.count("closed") == 1
    assert rig.log.index("room.disconnect") < rig.log.index("closed") < rig.log.index("shutdown")


async def test_only_the_candidate_counts(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.ctx.room.emit("participant_disconnected", _participant("hr-iv-1"))
    rig.ctx.room.emit("participant_connected", _participant("hr-iv-1"))
    await asyncio.sleep(0.05)
    assert "dropped" not in rig.log and "reconnected" not in rig.log
    # a real drop, then HR connecting must not count as the rejoin
    rig.ctx.room.emit("participant_disconnected", _participant("candidate-iv-1"))
    await rig.until("dropped")
    rig.ctx.room.emit("participant_connected", _participant("hr-iv-1"))
    await asyncio.sleep(0.05)
    assert "reconnected" not in rig.log
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_leave_survives_a_failing_room_disconnect(monkeypatch):
    rig = _Rig(monkeypatch)
    rig.ctx.room.disconnect_exc = RuntimeError("boom")
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.session.emit("close", None)
    assert await rig.finish(task) is True
    assert "closed" in rig.log and "shutdown" in rig.log


async def test_slow_tick_does_not_delay_leaving(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.driver.tick_delay = 30.0  # the next tick hangs
    await asyncio.sleep(0.1)
    rig.session.emit("close", None)
    assert await rig.finish(task) is True  # bounded by WAIT, not by the tick
    assert rig.driver.tick_cancelled


async def test_network_drop_keeps_job_and_rejoins(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.ctx.room.emit("participant_disconnected", _participant("agent-other"))  # not the candidate
    rig.ctx.room.emit("participant_disconnected", _participant("candidate-iv-1"))
    await rig.until("dropped")
    await asyncio.sleep(0.05)  # (pausing ticks while away is the driver's job: see its unit tests)
    rig.ctx.room.emit("participant_connected", _participant("candidate-iv-1"))
    await rig.until("reconnected")
    assert "shutdown" not in rig.log and "closed" not in rig.log and not task.done()
    rig.session.emit("close", None)
    await rig.finish(task)
    assert rig.log.count("dropped") == 1 and rig.log.count("reconnected") == 1


async def test_network_drop_window_expires_leaves(monkeypatch):
    rig = _Rig(monkeypatch, window=0.1)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.ctx.room.emit("participant_disconnected", _participant("candidate-iv-1"))
    assert await rig.finish(task) is True  # R13: the window ran out, no reconnect
    order = ["dropped", "expired", "room.disconnect", "closed", "shutdown"]
    assert [rig.log.index(e) for e in order] == sorted(rig.log.index(e) for e in order)


async def test_worker_waits_for_window_expiry_to_finish_before_leaving(monkeypatch):
    rig = _Rig(monkeypatch, window=0.05)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.driver.expire_delay = 0.2  # I3: still ticking (server still disconnected)
    rig.ctx.room.emit("participant_disconnected", _participant("candidate-iv-1"))
    assert await rig.finish(task) is True
    order = ["dropped", "expired", "expired.done", "room.disconnect", "closed", "shutdown"]
    assert [rig.log.index(e) for e in order] == sorted(rig.log.index(e) for e in order)


async def test_reconnect_in_window_cancels_the_timer(monkeypatch):
    rig = _Rig(monkeypatch, window=0.2)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.ctx.room.emit("participant_disconnected", _participant("candidate-iv-1"))
    rig.ctx.room.emit("participant_connected", _participant("candidate-iv-1"))
    await asyncio.sleep(0.4)  # well past the window
    assert not task.done() and "shutdown" not in rig.log
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_disconnect_after_close_is_ignored(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.session.emit("close", None)
    rig.ctx.room.emit("participant_disconnected", _participant("candidate-iv-1"))
    await rig.finish(task)
    assert "dropped" not in rig.log


# ---------- end control (R14) ----------

async def test_control_end_marks_driver_ended(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.ctx.room.emit("data_received", _data({"type": "control:end"}))
    assert await rig.finish(task) is True
    assert "mark_ended" in rig.log
    assert rig.log.index("mark_ended") < rig.log.index("shutdown")


def test_end_control_calls_on_end():
    room, closed, calls = _Room(), asyncio.Event(), []
    _wire_end_control(SimpleNamespace(room=room), closed, on_end=lambda: calls.append("end"))
    room.emit("data_received", _data({"type": "control:end"}))
    assert closed.is_set() and calls == ["end"]


def test_end_control_default_keeps_legacy_behaviour():
    room, closed = _Room(), asyncio.Event()
    _wire_end_control(SimpleNamespace(room=room), closed)
    room.emit("data_received", _data({"type": "control:end"}))
    assert closed.is_set()


async def test_orchestrator_session_wires_silent_proctoring(monkeypatch):
    rig = _Rig(monkeypatch)
    seen: dict = {}
    monkeypatch.setattr(voice_session, "_wire_proctoring", lambda *a, **kw: seen.update(args=a, kwargs=kw))
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    assert seen["args"][2] is rig.backend and len(seen["args"]) == 4
    assert seen["kwargs"] == {}  # silent proctoring: nothing but the room, the close event, the backend and the id
    rig.session.emit("close", None)
    await rig.finish(task)


# ---------- R7: user_busy ----------

def test_user_busy_while_speaking_and_shortly_after():
    now = [100.0]
    session = _Session([])
    busy = _UserBusy(clock=lambda: now[0])
    assert busy() is False  # no session yet
    busy.attach(session)
    assert busy() is False
    session.user_state = "speaking"
    assert busy() is True
    session.user_state = "listening"
    session.emit("user_state_changed", SimpleNamespace(old_state="speaking", new_state="listening"))
    assert busy() is True  # stopped just now
    now[0] += 2.9
    assert busy() is True
    now[0] += 0.2
    assert busy() is False  # over 3 s ago


def test_user_busy_exposes_speaking_now_and_the_stop_time():
    """G2: speaking_now reads the live state with no quiet window; the stop time feeds only ``__call__``."""
    now = [100.0]
    session = _Session([])
    busy = _UserBusy(clock=lambda: now[0])
    assert busy.speaking_now() is False
    busy.attach(session)
    session.user_state = "speaking"
    assert busy.speaking_now() is True
    session.user_state = "listening"
    now[0] = 105.0
    session.emit("user_state_changed", SimpleNamespace(old_state="speaking", new_state="listening"))
    assert busy.speaking_now() is False


async def test_driver_gets_a_user_busy_bound_to_the_session(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    busy = rig.driver.kwargs["user_busy"]
    rig.session.user_state = "speaking"
    assert busy() is True
    assert rig.driver.session is rig.session
    assert "reminding" not in rig.driver.kwargs and "reminder_due" not in rig.driver.kwargs
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_speaking_states_reach_the_driver_for_the_merge_window(monkeypatch):
    # R4: only the turn to "speaking" counts, for the agent and for the candidate
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    state = lambda old, new: SimpleNamespace(old_state=old, new_state=new)  # noqa: E731
    rig.session.emit("agent_state_changed", state("thinking", "speaking"))
    rig.session.emit("agent_state_changed", state("speaking", "listening"))
    rig.session.emit("user_state_changed", state("listening", "speaking"))
    rig.session.emit("user_state_changed", state("speaking", "listening"))
    assert rig.driver.noted == ["agent", "user"]
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_voice_agent_tells_the_driver_when_it_drops_a_hallucination(monkeypatch):
    drops: list[int] = []
    turns: list[int] = []
    voice = OrchestratorVoiceAgent(None, on_drop=lambda: drops.append(1), on_drop_turn=lambda: turns.append(1))
    await voice.on_user_turn_completed(None, SimpleNamespace(text_content=" Cảm ơn các bạn đã theo dõi."))
    assert drops == [] and turns == [1]  # a whole turn goes to its own hook

    async def fake_stt_node(agent, audio, model_settings):
        yield " Hãy subscribe cho kênh Ghiền Mì Gõ"

    monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))
    assert [e async for e in voice.stt_node(None, None)] == [] and drops == [1] and turns == [1]


async def test_a_failing_drop_hook_does_not_break_the_agent(monkeypatch, caplog):
    def boom() -> None:
        raise RuntimeError("hook")

    voice = OrchestratorVoiceAgent(None, on_drop=boom, on_drop_turn=boom)
    with caplog.at_level(logging.WARNING):
        await voice.on_user_turn_completed(None, SimpleNamespace(text_content=" Cảm ơn các bạn đã theo dõi."))

        async def fake_stt_node(agent, audio, model_settings):
            yield " Hãy subscribe cho kênh Ghiền Mì Gõ"
            yield " Chào"

        monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))
        out = [e async for e in voice.stt_node(None, None)]
    assert out == [" Chào"]  # the stream went on after the failing hook
    assert sum("hook failed" in r.getMessage() for r in caplog.records) == 2


async def test_hallucination_filter_is_wired_to_note_dropped_transcript(monkeypatch):
    # R4b: a filtered transcript must not wipe the continuation: the agent gets the soft hook
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    voice = rig.session.agent
    assert voice._on_drop == rig.driver.note_dropped_transcript
    assert voice._on_drop_turn == rig.driver.note_dropped_turn
    assert voice._on_lost == rig.driver.note_turn_lost  # R4c: FINALs LiveKit lost release a held reply
    speech_open = rig.driver.kwargs["speech_open"]  # R4c: the driver reads the agent's open VAD segment
    assert speech_open() is False
    voice._speech_open_at = time.monotonic()
    assert speech_open() is True
    voice._speech_open_at = None

    async def fake_stt_node(agent, audio, model_settings):
        yield " Hãy subscribe cho kênh Ghiền Mì Gõ"

    monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))
    assert [e async for e in voice.stt_node(None, None)] == []
    assert rig.driver.noted == ["drop"]  # the per-FINAL hook only
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_agent_busy_reads_speaking_state(monkeypatch):
    # I1: ticks pause while the agent itself is speaking
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    busy = rig.driver.kwargs["agent_busy"]
    assert busy() is False
    rig.session.agent_state = "speaking"
    assert busy() is True
    rig.session.agent_state = "thinking"
    assert busy() is False
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_orchestrator_path_reports_playout(monkeypatch):
    # R6: the real worker asks the driver to send agent_spoke after the agent finishes speaking
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    assert rig.driver.kwargs["report_playout"] is True
    rig.session.emit("close", None)
    await rig.finish(task)


# ---------- transcript ----------

async def test_transcript_record_posts_each_turn_once():
    session, backend = _Session([]), _Backend()
    record = _wire_transcript(session, backend, "iv-1", TranscriptLog(), None, record_candidate=False)
    record("candidate", "em chào anh")
    # the session's own events: the agent line is recorded, the candidate one is not (no duplicate)
    session.emit("conversation_item_added", SimpleNamespace(
        item=SimpleNamespace(role="user", text_content="em chào anh")))
    session.emit("conversation_item_added", SimpleNamespace(
        item=SimpleNamespace(role="assistant", text_content="chào bạn")))

    async def poll() -> None:
        while len(backend.turns) < 2:
            await asyncio.sleep(0.005)
    await asyncio.wait_for(poll(), WAIT)
    await asyncio.sleep(0.05)
    assert sorted(backend.turns) == [("agent", "chào bạn"), ("candidate", "em chào anh")]


async def test_legacy_transcript_still_records_candidate_and_notes_activity():
    session, backend, noted = _Session([]), _Backend(), []
    clock = SimpleNamespace(note_activity=lambda: noted.append(1))
    _wire_transcript(session, backend, "iv-1", TranscriptLog(), clock)
    session.emit("conversation_item_added", SimpleNamespace(
        item=SimpleNamespace(role="user", text_content="hi")))

    async def poll() -> None:
        while not backend.turns:
            await asyncio.sleep(0.005)
    await asyncio.wait_for(poll(), WAIT)
    assert backend.turns == [("candidate", "hi")] and noted == [1]


# ---------- settings ----------

def test_settings_defaults():
    s = Settings()
    assert s.orchestrator_url == "http://localhost:8002"
    assert s.orchestrator_languages == ["vi"]
    assert s.orchestrator_default_level == "junior"
    assert s.orchestrator_max_failures == 3
    assert s.orchestrator_unreachable_s == 60
    assert s.orchestrator_fallback_legacy is True


# ---------- entrypoint branches ----------

class _Stop(Exception):
    """Raised by the fake prepare_session so the legacy path stops right there."""


class _EntryBackend(_Backend):
    instances: list = []

    def __init__(self, url, service_key: str = "") -> None:
        # service_key: main's BackendClient takes it for the P14 hr-turn gate.
        super().__init__()
        _EntryBackend.instances.append(self)


def _entry(monkeypatch, language, *, handled=None, fallback=True):
    calls = {"prepare": 0, "run": 0}

    async def prepare(metadata, fetch):
        calls["prepare"] += 1
        raise _Stop

    async def run(ctx, metadata, backend):
        calls["run"] += 1
        return handled

    _EntryBackend.instances = []
    monkeypatch.setattr(agent_mod, "BackendClient", _EntryBackend)
    monkeypatch.setattr(agent_mod, "prepare_session", prepare)
    monkeypatch.setattr(agent_mod, "_run_orchestrator_session", run)
    monkeypatch.setattr(agent_mod.settings, "orchestrator_fallback_legacy", fallback)
    config = {"language": language} if language else {}
    ctx = SimpleNamespace(job=SimpleNamespace(
        metadata=json.dumps({"interview_id": "iv-1", "config": config})))
    return ctx, calls


async def test_entrypoint_english_uses_the_legacy_path(monkeypatch):
    ctx, calls = _entry(monkeypatch, "en", handled=True)
    with pytest.raises(_Stop):
        await agent_mod.entrypoint(ctx)
    assert calls == {"prepare": 1, "run": 0}


async def test_entrypoint_english_uses_the_orchestrator_when_configured(monkeypatch):
    # R2: the validator accepts "en"; a deployment that lists it routes English v1 dispatches to the Orchestrator
    monkeypatch.setattr(agent_mod.settings, "orchestrator_languages", ["vi", "en"])
    ctx, calls = _entry(monkeypatch, "en", handled=True)
    await agent_mod.entrypoint(ctx)
    assert calls == {"prepare": 0, "run": 1}


async def test_entrypoint_vi_handled_returns_without_legacy(monkeypatch):
    ctx, calls = _entry(monkeypatch, "vi", handled=True)
    await agent_mod.entrypoint(ctx)
    assert calls == {"prepare": 0, "run": 1}


async def test_entrypoint_vi_unavailable_falls_back_to_legacy(monkeypatch):
    ctx, calls = _entry(monkeypatch, "vi", handled=False)
    with pytest.raises(_Stop):
        await agent_mod.entrypoint(ctx)
    assert calls == {"prepare": 1, "run": 1}


async def test_entrypoint_vi_unavailable_without_fallback_ends_the_interview(monkeypatch):
    ctx, calls = _entry(monkeypatch, "vi", handled=False, fallback=False)
    await agent_mod.entrypoint(ctx)
    assert calls == {"prepare": 0, "run": 1}
    assert _EntryBackend.instances[0].ended == ["iv-1"]


# ---------- the server-driven end survives a close mid-goodbye (R21) ----------

class _ScriptedClient:
    """create_session / send for the REAL driver: a terminal reply with a closing line on tick."""

    def __init__(self) -> None:
        self.events: list[str] = []

    async def create_session(self, body: dict) -> dict:
        return {"state": "scheduled", "actions": []}

    async def send(self, interview_id: str, event: dict) -> dict:
        self.events.append(event["type"])
        if event["type"] == "tick":
            return {"state": "completed", "actions": [{"say": "Cảm ơn bạn"}, {"end": True}]}
        return {"state": "in_qa", "actions": []}


async def test_close_mid_goodbye_ends_the_interview_once_without_left(monkeypatch):
    client = _ScriptedClient()
    rig = _Rig(monkeypatch, client=client)
    task = rig.run()

    async def said() -> None:
        while not rig.session.said:
            await asyncio.sleep(0.005)
    await asyncio.wait_for(said(), WAIT)  # the tick's closing line is playing
    rig.session.emit("close", None)  # the candidate closes the tab during it
    assert await rig.finish(task) is True
    assert rig.backend.ended == ["iv-1"]  # ended exactly once, by VoxHire
    assert "candidate_left" not in client.events


# ---------- S2: the candidate's own mic ----------

def _pub(source=rtc.TrackSource.SOURCE_MICROPHONE, muted=False):
    return SimpleNamespace(source=source, muted=muted)


def _cand(*pubs):
    return SimpleNamespace(identity="candidate-iv-1", disconnect_reason=None,
                           track_publications={f"TR_{i}": p for i, p in enumerate(pubs)})


async def _until_mics(rig: _Rig, expected: list[bool]) -> None:
    async def poll() -> None:
        while rig.driver.mics != expected:
            await asyncio.sleep(0.005)
    await asyncio.wait_for(poll(), WAIT)
    await asyncio.sleep(0.03)  # let a (wrong) extra report show up
    assert rig.driver.mics == expected


async def test_candidate_mic_mute_reaches_driver(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    room, cand = rig.ctx.room, _cand()
    room.emit("track_muted", cand, _pub())
    await _until_mics(rig, [True])
    room.emit("track_muted", _participant("hr-1"), _pub())  # HR is not the candidate
    room.emit("track_muted", cand, _pub(rtc.TrackSource.SOURCE_CAMERA))  # a camera is not the mic
    room.emit("track_unmuted", cand, _pub(rtc.TrackSource.SOURCE_CAMERA))
    await _until_mics(rig, [True])
    room.emit("track_unmuted", cand, _pub())
    await _until_mics(rig, [True, False])
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_published_muted_mic_is_reported_but_unmuted_is_not(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    room, cand = rig.ctx.room, _cand()
    room.emit("track_published", _pub(muted=False), cand)  # NB: (publication, participant)
    room.emit("track_published", _pub(rtc.TrackSource.SOURCE_CAMERA, muted=True), cand)
    await _until_mics(rig, [])
    room.emit("track_published", _pub(muted=True), cand)
    await _until_mics(rig, [True])
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_mic_changes_are_logged(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="interview-agent")
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    room, cand = rig.ctx.room, _cand()
    room.emit("track_muted", cand, _pub())
    await _until_mics(rig, [True])
    room.emit("track_unmuted", cand, _pub())
    await _until_mics(rig, [True, False])
    rig.session.emit("close", None)
    await rig.finish(task)
    msgs = [r.getMessage() for r in caplog.records if r.name == "interview-agent"]
    assert msgs.count("candidate mic muted reported") == 1
    assert msgs.count("candidate mic unmuted reported") == 1
    assert "candidate mic event ignored (proctoring lock)" not in msgs  # no worker mute exists any more
    order = [m for m in msgs if m.startswith("candidate mic")]
    assert order[-2:] == ["candidate mic muted reported", "candidate mic unmuted reported"]


async def test_muted_mic_at_join_is_reported(monkeypatch):
    rig = _Rig(monkeypatch)
    rig.ctx.room.remote_participants = {
        "hr-1": SimpleNamespace(identity="hr-1", track_publications={"a": _pub(muted=True)}),
        "candidate-iv-1": _cand(_pub(rtc.TrackSource.SOURCE_CAMERA, muted=True), _pub(muted=True)),
    }
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    await _until_mics(rig, [True])
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_unmuted_mic_at_join_reports_nothing(monkeypatch):
    rig = _Rig(monkeypatch)
    rig.ctx.room.remote_participants = {"candidate-iv-1": _cand(_pub(muted=False))}
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    await _until_mics(rig, [])
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_mic_is_read_again_after_a_network_drop(monkeypatch):
    rig = _Rig(monkeypatch)
    cand = _cand(_pub(muted=True))
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    room = rig.ctx.room
    room.emit("track_muted", cand, _pub())
    await _until_mics(rig, [True])
    room.emit("participant_disconnected", cand)  # network drop: MicWatch forgets, the server cleared it too
    await rig.until("dropped")
    room.remote_participants = {"candidate-iv-1": cand}
    room.emit("participant_connected", cand)
    await rig.until("reconnected")
    await _until_mics(rig, [True, True])  # the muted mic is reported again after the rejoin
    rig.session.emit("close", None)
    await rig.finish(task)


def test_return_events_flag_is_off_by_default():
    assert Settings.model_fields["proctoring_tab_return_events"].default is False


async def test_stt_node_reports_an_empty_segment_once_and_kept_text(monkeypatch):
    """START, END, START: the first segment ended with no FINAL -> on_empty once; a kept FINAL -> on_text;
    a hallucinated FINAL -> neither; a hook that raises never breaks the stream."""
    S, E, F = (stt.SpeechEventType.START_OF_SPEECH, stt.SpeechEventType.END_OF_SPEECH,
               stt.SpeechEventType.FINAL_TRANSCRIPT)

    async def fake_stt_node(agent, audio, model_settings):
        yield SimpleNamespace(type=S, alternatives=[])
        yield SimpleNamespace(type=E, alternatives=[])
        yield SimpleNamespace(type=S, alternatives=[])
        yield SimpleNamespace(type=E, alternatives=[])
        yield stt.SpeechEvent(type=F, alternatives=[stt.SpeechData(language="vi", text=" Xin chào")])
        yield stt.SpeechEvent(type=F, alternatives=[stt.SpeechData(language="vi", text=" Hãy subscribe cho kênh Ghiền Mì Gõ")])

    monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))
    empties, texts = [], []

    def on_text() -> None:
        texts.append(1)
        raise RuntimeError("hook failure")

    voice = OrchestratorVoiceAgent(None, on_empty=lambda: empties.append(1), on_text=on_text)
    out = [e async for e in voice.stt_node(None, None)]
    assert empties == [1] and texts == [1]
    assert len(out) == 5  # all but the hallucinated final still pass


def test_settings_refuse_routing_a_language_the_orchestrator_does_not_speak():
    # R2: the Orchestrator speaks vi and en; any other language must never reach it.
    with pytest.raises(ValueError, match="orchestrator_languages"):
        Settings(orchestrator_languages=["vi", "fr"])
    assert Settings(orchestrator_languages=["vi", "vi-VN"]).orchestrator_languages == ["vi", "vi-VN"]
    assert Settings(orchestrator_languages=["vi", "en"]).orchestrator_languages == ["vi", "en"]


# ---------- the room mirror (ui:progress to all, ui:hr_questions to HR only) ----------

class _PubRoom:
    def __init__(self) -> None:
        self.sent: list[tuple[dict, list | None]] = []
        self.local_participant = self

    async def publish_data(self, payload, *, reliable, destination_identities=None) -> None:
        self.sent.append((json.loads(payload), destination_identities))


async def test_room_mirror_publishes_changes_only_and_hr_text_to_hr_only():
    room = _PubRoom()
    mirror = _RoomMirror(room, "hr-iv")
    progress = {"phase": "qa", "parts": [], "accepts_hr_questions": True}
    hr = [{"id": "hr-1", "text": "Câu HR?", "phase": "qa", "status": "queued"}]
    mirror.on_view({"state": "in_qa", "progress": progress, "hr_questions": hr})
    mirror.on_view({"state": "in_qa", "progress": progress, "hr_questions": hr})  # no change
    await asyncio.sleep(0)
    assert room.sent == [
        ({"type": "ui:progress", **progress}, None),
        ({"type": "ui:hr_questions", "items": hr}, ["hr-iv"]),
    ]
    mirror.republish()  # someone (re)joined
    await asyncio.sleep(0)
    assert [m["type"] for m, _ in room.sent[2:]] == ["ui:progress", "ui:hr_questions"]
    assert all("Câu HR?" not in json.dumps(m) for m, to in room.sent if to is None)


# ---------- the candidate's pending turn ----------

class _CommitSess:
    """Records commit / clear / interrupt / say / playout in order. ``commit_user_turn`` returns a
    future: resolved at once with ``auto_text`` when set, else left for the test to resolve.
    ``gate`` holds every playout open until set. The driver's own says go through ``say`` too."""

    def __init__(self) -> None:
        self.log: list[str] = []
        self.commits: list[asyncio.Future] = []
        self.auto_text: str | None = None
        self.final_text = "em dùng chỉ mục cho cột đó"
        self.final_after: float | None = None  # a FINAL arrives this many (virtual) s after the commit
        self.gate: asyncio.Event | None = None
        self.said: list[str] = []

    def commit_user_turn(self, *, transcript_timeout: float = 2.0, stt_flush_duration: float = 2.0,
                         skip_reply: bool = False) -> asyncio.Future:
        self.log.append(f"commit:{transcript_timeout}:{skip_reply}")
        if self.commits and not self.commits[-1].done():
            self.commits[-1].cancel()  # like LiveKit (audio_recognition): a new commit cancels the previous
        fut = asyncio.get_running_loop().create_future()
        if self.auto_text is not None:
            fut.set_result(self.auto_text)
        elif self.final_after is not None:
            # like LiveKit (audio_recognition): wait up to transcript_timeout for the FINAL, else ""
            text = self.final_text if self.final_after <= transcript_timeout else ""
            asyncio.get_running_loop().call_later(
                0.05, lambda: fut.done() or fut.set_result(text))  # virtual seconds, short real wait
        self.commits.append(fut)
        return fut

    def clear_user_turn(self) -> None:
        self.log.append("clear")

    async def interrupt(self, *, force: bool = False) -> None:
        self.log.append(f"interrupt:{force}")

    def say(self, line, *, allow_interruptions=True):
        self.said.append(line)
        self.log.append(f"say:{line}")
        sess = self

        class Handle:
            interrupted = False

            async def wait_for_playout(self_inner) -> None:
                if sess.gate is not None:
                    await sess.gate.wait()
                sess.log.append("playout")

        return Handle()


# ---------- G2 fix 2: the commit of speech still going on waits long enough for its FINAL ----------


def test_g2_deliver_turn_forwards_a_real_turn_and_filters_a_hallucination():
    got: list[str] = []
    dropped: list[int] = []

    async def on_turn(text: str) -> None:
        got.append(text)

    async def run() -> None:
        voice = OrchestratorVoiceAgent(on_turn, on_drop_turn=lambda: dropped.append(1))
        voice.deliver_turn("em chào anh")
        voice.deliver_turn(" Cảm ơn các bạn đã theo dõi.")  # RF5: the whole-turn filter still runs
        await asyncio.wait_for(asyncio.gather(*list(voice._tasks)), WAIT)

    asyncio.run(run())
    assert got == ["em chào anh"] and dropped == [1]


async def test_entrypoint_installs_the_log_redaction_first(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(agent_mod, "install_log_redaction", lambda: calls.append("installed"))
    ctx = SimpleNamespace(job=SimpleNamespace(metadata="{not json"))  # stops right after the install
    with pytest.raises(json.JSONDecodeError):
        await agent_mod.entrypoint(ctx)
    assert calls == ["installed"]


# ---------- ASR fixer in stt_node / deliver_turn / the session wiring (Task 8; the flag is off by default) ----------

from app.asr_fix.fixer import AsrFixer, FixResult  # noqa: E402
from app.contracts import AsrReplacement, AsrSegment  # noqa: E402

_F = stt.SpeechEventType.FINAL_TRANSCRIPT
_S, _E = stt.SpeechEventType.START_OF_SPEECH, stt.SpeechEventType.END_OF_SPEECH
RAW_API = " em dùng phát a pi"  # the STT's words; the fixer changes " phát a pi" into " FastAPI"
FIXED_API = " em dùng FastAPI"


def _fin(text: str) -> stt.SpeechEvent:
    return stt.SpeechEvent(type=_F, alternatives=[stt.SpeechData(language="vi", text=text)])


def _result(raw: str, text: str, *, failed: bool = False, ms: int = 7) -> FixResult:
    reps = [] if text == raw else [AsrReplacement(original="phát a pi", replacement="FastAPI", layer="match",
                                                  score=0.857)]
    return FixResult(text=text, segment=AsrSegment(raw=raw, replacements=reps), suspects=len(reps), llm="off",
                     llm_ms=None, total_ms=ms, failed=failed)


class _FakeFixer:
    """``fix`` swaps " phát a pi" for " FastAPI". ``gate`` (an Event) holds the fix open; ``events`` takes the
    order of fix_start / fix_end; ``in_flight`` counts like the real AsrFixer."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.in_flight = 0
        self.gate: asyncio.Event | None = None
        self.events: list[str] | None = None
        self.failed = False
        self.vocabulary: list[str] | None = None

    async def set_vocabulary(self, terms) -> None:
        self.vocabulary = list(terms)

    async def fix(self, text, *, question="", earlier=()):
        self.calls.append((text, question, list(earlier)))
        self.in_flight += 1
        try:
            if self.events is not None:
                self.events.append("fix_start")
            if self.gate is not None:
                await self.gate.wait()
            if self.events is not None:
                self.events.append("fix_end")
            if self.failed:
                return _result(text, text, failed=True)
            return _result(text, text.replace(" phát a pi", " FastAPI"))
        finally:
            self.in_flight -= 1


def _script_stt(monkeypatch, events) -> None:
    async def fake_stt_node(agent, audio, model_settings):
        for ev in events:
            yield ev

    monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))


def _voice(fixer, got=None, **hooks):
    async def on_turn(text, asr=None):
        if got is not None:
            got.append((text, asr))

    return OrchestratorVoiceAgent(on_turn, fixer=fixer, last_question=lambda: "Bạn dùng framework nào?", **hooks)


async def _settled(voice) -> None:
    await asyncio.wait_for(asyncio.gather(*list(voice._tasks)), WAIT)


def _finals(out) -> list[str]:
    return [e.alternatives[0].text for e in out if not isinstance(e, str) and e.type == _F]


async def test_stt_node_without_fixer_is_unchanged(monkeypatch):
    """No fixer: the raw FINAL passes untouched, on_turn is called with the text only (one-parameter fakes)."""
    _script_stt(monkeypatch, [_fin(RAW_API)])
    got: list[str] = []

    async def on_turn(text: str) -> None:  # one parameter, like every fake that existed before the fixer
        got.append(text)

    voice = OrchestratorVoiceAgent(on_turn)
    out = [e async for e in voice.stt_node(None, None)]
    assert _finals(out) == [RAW_API] and voice._segments == []
    voice.deliver_turn(RAW_API.strip())
    await _settled(voice)
    assert got == [RAW_API.strip()]


async def test_stt_node_drops_hallucination_before_fixing(monkeypatch):
    _script_stt(monkeypatch, [_fin(" Hãy subscribe cho kênh Ghiền Mì Gõ"), _fin(RAW_API)])
    fixer, dropped = _FakeFixer(), []
    voice = _voice(fixer, on_drop=lambda: dropped.append(1))
    out = [e async for e in voice.stt_node(None, None)]
    assert [c[0] for c in fixer.calls] == [RAW_API]  # the invented line never reached the fixer
    assert dropped == [1] and _finals(out) == [FIXED_API]


async def test_stt_node_yields_fixed_text_and_logs_counts_only(monkeypatch, caplog):
    _script_stt(monkeypatch, [_fin(RAW_API)])
    fixer = _FakeFixer()
    with caplog.at_level(logging.DEBUG):
        out = [e async for e in _voice(fixer).stt_node(None, None)]
    assert _finals(out) == [FIXED_API]
    msgs = [r.getMessage() for r in caplog.records]
    assert any(m.startswith("asr fix:") for m in msgs)
    assert not any(w in r.getMessage() or w in str(r.args) for r in caplog.records for w in ("FastAPI", "phát", "em dùng"))
    assert fixer.calls == [(RAW_API, "Bạn dùng framework nào?", [])]  # the question and no earlier segment


async def test_stt_node_replaces_a_str_item_too(monkeypatch):
    _script_stt(monkeypatch, [RAW_API])
    out = [e async for e in _voice(_FakeFixer()).stt_node(None, None)]
    assert out == [FIXED_API]


async def test_meter_final_logged_before_fix(monkeypatch, caplog):
    _script_stt(monkeypatch, [_fin(RAW_API)])
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        [e async for e in _voice(_FakeFixer()).stt_node(None, None)]
    msgs = [r.getMessage() for r in caplog.records]
    first_final = next(i for i, m in enumerate(msgs) if m.startswith("stt final"))
    assert first_final < next(i for i, m in enumerate(msgs) if m.startswith("asr fix:"))


async def test_the_next_segment_events_come_after_the_fix_of_the_previous_final(monkeypatch):
    """The generator is sequential: the event order of the stream is kept (no FINAL overtakes another)."""
    _script_stt(monkeypatch, [_fin(RAW_API), SimpleNamespace(type=_S, alternatives=[]), _fin(" ờ cache")])
    fixer = _FakeFixer()
    out = [e async for e in _voice(fixer).stt_node(None, None)]
    assert [getattr(e, "type", None) for e in out] == [_F, _S, _F]
    assert [c[0] for c in fixer.calls] == [RAW_API, " ờ cache"]
    assert fixer.calls[1][2] == [FIXED_API]  # the second fix sees the first segment's corrected words


async def test_on_text_fires_after_the_fix(monkeypatch):
    _script_stt(monkeypatch, [_fin(RAW_API)])
    fixer = _FakeFixer()
    order: list[str] = []
    fixer.events = order
    voice = _voice(fixer, on_text=lambda: order.append("on_text"))
    async for _ in voice.stt_node(None, None):
        order.append("yield")
    assert order == ["fix_start", "fix_end", "on_text", "yield"]


async def test_fixer_failure_passes_raw_text(monkeypatch):
    _script_stt(monkeypatch, [_fin(RAW_API), _fin(" tiếp theo")])
    fixer = _FakeFixer()
    fixer.failed = True
    got: list = []
    voice = _voice(fixer, got)
    out = [e async for e in voice.stt_node(None, None)]
    assert _finals(out) == [RAW_API, " tiếp theo"]  # raw words, the stream goes on
    voice.deliver_turn("em dùng phát a pi tiếp theo")
    await _settled(voice)
    assert got == [("em dùng phát a pi tiếp theo", None)]  # nothing replaced: no asr


async def test_an_unexpected_fix_error_passes_raw_text_and_keeps_the_raw_segment(monkeypatch):
    class Boom(_FakeFixer):
        async def fix(self, text, **kw):
            raise RuntimeError("bug")

    _script_stt(monkeypatch, [_fin(RAW_API)])
    voice = _voice(Boom())
    out = [e async for e in voice.stt_node(None, None)]
    assert _finals(out) == [RAW_API]
    assert [s.segment.raw for s in voice._segments] == [RAW_API]


# ---------- the fix counts as an STT request in flight (G2 / G2-C / R4b) ----------

async def test_fix_counts_as_stt_in_flight(monkeypatch):
    fixer = _FakeFixer()
    fixer.gate = asyncio.Event()
    monkeypatch.setattr(voice_session, "_build_asr_fixer", lambda language: fixer)
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    in_flight = rig.driver.kwargs["stt_in_flight"]
    rig.driver.last_said = ""  # the real driver has it; the fake does not
    assert in_flight() == 0
    _script_stt(monkeypatch, [_fin(RAW_API)])
    consumer = asyncio.create_task(_drain_stt(rig.session.agent))
    await asyncio.sleep(0.02)
    assert fixer.in_flight == 1 and in_flight() == 1  # the fix is waiting
    fixer.gate.set()
    await asyncio.wait_for(consumer, WAIT)
    assert in_flight() == 0
    # a cancelled consumer (the session closes mid-fix) leaves 0 behind
    fixer.gate = asyncio.Event()
    consumer = asyncio.create_task(_drain_stt(rig.session.agent))
    await asyncio.sleep(0.02)
    assert in_flight() == 1
    consumer.cancel()
    await asyncio.gather(consumer, return_exceptions=True)
    assert in_flight() == 0
    rig.session.emit("close", None)
    await rig.finish(task)


async def _drain_stt(voice) -> None:
    async for _ in voice.stt_node(None, None):
        pass


def _quiet_driver(fixer, sent: list):
    """A real driver, the candidate quiet (``user_busy`` False), the STT probe idle: only the
    fixer's ``in_flight`` can say a turn is on its way."""
    from app.agents.interview.orchestrator_path import OrchestratorDriver

    class Client:
        async def send(self, interview_id, event):
            sent.append(event)
            return {"state": "in_qa", "actions": [], "rejected": []}

    driver = OrchestratorDriver(
        Client(), _Backend(), "iv-1", max_failures=3, unreachable_s=60.0,
        user_busy=lambda: False,  # outside the quiet window
        stt_in_flight=lambda: fixer.in_flight)
    driver._ready.set()
    return driver


async def test_pending_turn_stays_true_while_fixing(monkeypatch):
    fixer = _FakeFixer()
    fixer.gate = asyncio.Event()
    sent: list = []
    driver = _quiet_driver(fixer, sent)
    _script_stt(monkeypatch, [_fin(RAW_API)])

    async def on_turn(text, asr=None):
        await driver.on_candidate_turn(text, asr)

    voice = OrchestratorVoiceAgent(on_turn, on_text=driver.note_user_text, fixer=fixer,
                                   last_question=lambda: driver.last_said)
    assert driver.turn_has_text is False and driver._stt_busy() is False  # nothing yet
    seen: list[bool] = []

    async def consume() -> None:
        async for _ in voice.stt_node(None, None):
            seen.append(driver.turn_has_text)  # right after the yield (on_text already ran)

    consumer = asyncio.create_task(consume())
    await asyncio.sleep(0.02)
    assert fixer.in_flight == 1 and driver._stt_busy() is True  # during the fix
    fixer.gate.set()
    await asyncio.wait_for(consumer, WAIT)
    assert seen == [True] and driver.turn_has_text  # after the yield: the kept FINAL is unsent
    voice.deliver_turn(FIXED_API.strip())
    await _settled(voice)
    assert driver._stt_busy() is False and driver.turn_has_text is False  # delivered
    assert sent[0]["text"] == FIXED_API.strip() and sent[0]["asr"][0]["raw"] == RAW_API


# ---------- the segments of a turn: taken in deliver_turn, stale ones filtered ----------

async def test_deliver_turn_carries_asr_only_when_something_changed(monkeypatch, caplog):
    _script_stt(monkeypatch, [_fin(RAW_API), _fin(" bằng async")])
    got: list = []
    voice = _voice(_FakeFixer(), got)
    [e async for e in voice.stt_node(None, None)]
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        voice.deliver_turn("em dùng FastAPI bằng async")
    await _settled(voice)
    text, asr = got[0]
    assert text == "em dùng FastAPI bằng async"
    assert [s["raw"] for s in asr] == [RAW_API, " bằng async"]  # every segment, in order, raw words
    assert asr[0]["replacements"][0]["replacement"] == "FastAPI" and asr[1]["replacements"] == []
    assert "asr fix turn: 2 segments, last 7 ms" in caplog.text
    assert voice._segments == []  # taken
    _script_stt(monkeypatch, [_fin(" dạ vâng")])
    [e async for e in voice.stt_node(None, None)]
    voice.deliver_turn("dạ vâng")
    await _settled(voice)
    assert got[1] == ("dạ vâng", None)  # nothing replaced: no asr key at all


async def test_stale_segments_of_a_cleared_turn_are_not_sent(monkeypatch):
    """Segment A was yielded, then LiveKit cleared the turn (no callback). The next turn is B: asr has only B."""
    _script_stt(monkeypatch, [_fin(RAW_API)])
    got: list = []
    voice = _voice(_FakeFixer(), got)
    [e async for e in voice.stt_node(None, None)]  # A yielded, never delivered
    _script_stt(monkeypatch, [_fin(" cho dự án phát a pi khác")])
    [e async for e in voice.stt_node(None, None)]
    voice.deliver_turn("cho dự án FastAPI khác")  # only B's words: A (" em dùng FastAPI") is not inside
    await _settled(voice)
    asr = got[0][1]
    assert [s["raw"] for s in asr] == [" cho dự án phát a pi khác"]


async def test_hallucinated_turn_clears_segments(monkeypatch):
    _script_stt(monkeypatch, [_fin(" FastAPI phát a pi")])
    got: list = []
    dropped: list = []
    voice = _voice(_FakeFixer(), got, on_drop_turn=lambda: dropped.append(1))
    [e async for e in voice.stt_node(None, None)]
    assert len(voice._segments) == 1
    voice.deliver_turn(" Cảm ơn các bạn đã theo dõi.")  # the whole turn is an invented line: dropped
    assert dropped == [1] and voice._segments == []
    _script_stt(monkeypatch, [_fin(" em dùng FastAPI")])  # unchanged by the fixer
    [e async for e in voice.stt_node(None, None)]
    voice.deliver_turn("em dùng FastAPI")  # the earlier segment's words are inside this text, but it was cleared
    await _settled(voice)
    assert got == [("em dùng FastAPI", None)]


# ---------- the session wiring ----------

def test_asr_fixer_only_for_vi_with_flag_on(monkeypatch):
    monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", False)
    assert voice_stt._build_asr_fixer("vi") is None
    monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", True)
    assert isinstance(voice_stt._build_asr_fixer("vi"), AsrFixer)
    assert isinstance(voice_stt._build_asr_fixer(" VI "), AsrFixer)
    for language in ("en", "vi-VN", None, ""):
        assert voice_stt._build_asr_fixer(language) is None


def test_asr_fixer_gets_a_layer_3_corrector_only_with_a_model(monkeypatch):
    from app.asr_fix.llm_fix import LlmCorrector

    monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", True)
    monkeypatch.setattr(agent_mod.settings, "asr_fix_llm_model", "")
    assert voice_stt._build_asr_fixer("vi")._corrector is None  # the default: layer 3 off
    monkeypatch.setattr("app.llm.client.load_dotenv", lambda *a, **k: False)  # LlmClient would copy .env into os.environ
    monkeypatch.setattr(agent_mod.settings, "asr_fix_llm_model", "some-model")
    monkeypatch.setattr(agent_mod.settings, "asr_fix_llm_timeout_s", 0.6)
    fixer = voice_stt._build_asr_fixer("vi")
    assert isinstance(fixer._corrector, LlmCorrector) and fixer._llm_timeout_s == 0.6
    monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", False)
    assert voice_stt._build_asr_fixer("vi") is None  # the flag off beats the model


async def test_orchestrator_path_without_the_flag_has_no_fixer(monkeypatch):
    monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", False)
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    assert rig.session.agent._fixer is None
    assert "on_vocabulary" not in rig.driver.kwargs  # the driver is built as before
    assert rig.driver.kwargs["stt_in_flight"]() == 0
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_orchestrator_path_wires_the_fixer(monkeypatch):
    rig = _Rig(monkeypatch)
    monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", True)  # after the rig, which switches the flag off
    monkeypatch.setattr(voice_session.phonetic, "keys", lambda texts: rig.log.append("g2p") or ["k"] * len(texts))
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    voice, fixer = rig.session.agent, rig.session.agent._fixer
    assert isinstance(fixer, AsrFixer)
    assert rig.driver.kwargs["on_vocabulary"] == fixer.set_vocabulary
    assert rig.log.index("g2p") < rig.log.index("session.start")  # G2P warmed up before the session starts
    fixer.in_flight = 2
    assert rig.driver.kwargs["stt_in_flight"]() == 2  # the session's probe (none here) + the fixer
    fixer.in_flight = 0
    rig.driver.last_said = "Câu hỏi vừa rồi"
    assert voice._last_question() == "Câu hỏi vừa rồi"
    # on_turn: the transcript gets the corrected words, the driver gets the text and the asr
    sent: list = []

    async def on_candidate_turn(text, asr=None):
        sent.append((text, asr))

    rig.driver.on_candidate_turn = on_candidate_turn
    seg = {"raw": RAW_API, "replacements": []}
    await voice._on_turn("em dùng FastAPI", [seg])
    await voice._on_turn("dạ", None)
    await asyncio.sleep(0.02)
    assert sent == [("em dùng FastAPI", [seg]), ("dạ", None)]
    assert ("candidate", "em dùng FastAPI") in rig.backend.turns
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_a_failing_g2p_warmup_does_not_stop_the_session(monkeypatch, caplog):
    monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", True)
    rig = _Rig(monkeypatch)

    def boom(texts):
        raise RuntimeError("no g2p")

    monkeypatch.setattr(voice_session.phonetic, "keys", boom)
    task = rig.run()
    await rig.until("bootstrap:scheduled")  # the interview still runs
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_real_fixer_end_to_end_through_stt_node_and_deliver_turn(monkeypatch, caplog):
    """The real AsrFixer (matcher, no LLM, no network): the vocabulary arrives late, the words are corrected."""
    fixer = AsrFixer()
    _script_stt(monkeypatch, [_fin(RAW_API), _fin(" bằng async")])
    got: list = []
    voice = _voice(fixer, got)
    out = [e async for e in voice.stt_node(None, None)]
    assert _finals(out) == [RAW_API, " bằng async"]  # no vocabulary yet: the words pass through untouched
    voice.deliver_turn("em dùng phát a pi bằng async")
    await _settled(voice)
    assert got == [("em dùng phát a pi bằng async", None)]
    await fixer.set_vocabulary(["FastAPI", "PostgreSQL"])
    _script_stt(monkeypatch, [_fin(RAW_API), _fin(" bằng async")])
    with caplog.at_level(logging.DEBUG):
        out = [e async for e in voice.stt_node(None, None)]
    assert _finals(out) == [FIXED_API, " bằng async"] and fixer.in_flight == 0
    voice.deliver_turn("em dùng FastAPI bằng async")
    await _settled(voice)
    text, asr = got[1]
    assert text == "em dùng FastAPI bằng async" and asr[0]["replacements"][0]["replacement"] == "FastAPI"
    assert not any("FastAPI" in r.getMessage() or "phát" in r.getMessage() for r in caplog.records)


async def test_next_turn_segments_are_kept_when_a_turn_is_delivered_late(monkeypatch):
    """A FINAL yielded after LiveKit committed turn 1 but before its deliver_turn belongs to turn 2."""
    _script_stt(monkeypatch, [_fin(RAW_API), _fin(" cho dự án phát a pi khác")])
    got: list = []
    voice = _voice(_FakeFixer(), got)
    [e async for e in voice.stt_node(None, None)]
    voice.deliver_turn("em dùng FastAPI")  # turn 1 only holds the first segment
    assert [s.fixed for s in voice._segments] == [" cho dự án FastAPI khác"]  # the newer one is put back
    voice.deliver_turn("cho dự án FastAPI khác")
    await _settled(voice)
    assert [s["raw"] for s in got[0][1]] == [RAW_API]
    assert [s["raw"] for s in got[1][1]] == [" cho dự án phát a pi khác"]


async def test_the_wiring_hands_the_driver_the_fixers_count_only_with_a_fixer(monkeypatch):
    monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", False)
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    assert "asr_in_flight" not in rig.driver.kwargs
    rig.session.emit("close", None)
    await rig.finish(task)
    rig = _Rig(monkeypatch)
    monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", True)  # after the rig, which switches the flag off
    monkeypatch.setattr(voice_session.phonetic, "keys", lambda texts: ["k"] * len(texts))
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    fixer = rig.session.agent._fixer
    fixer.in_flight = 1
    assert rig.driver.kwargs["asr_in_flight"]() == 1  # the fixer's own count, not the probe's
    fixer.in_flight = 0
    rig.session.emit("close", None)
    await rig.finish(task)


# ---------- layer 1 in the worker: the whole-turn request's vocabulary prompt (Task 9b; one request since 20/11) ----------

class _FakeTurnClient:
    """Built by the faked ``build_whole_turn_client``: remembers the prompts it was given and its close."""

    def __init__(self, language) -> None:
        self.language = language
        self.prompts: list = []
        self.closed = 0

    def set_prompt(self, text) -> None:
        self.prompts.append(text)

    async def transcribe(self, ogg: bytes) -> str:
        raise NotImplementedError

    async def aclose(self) -> None:
        self.closed += 1


def _layer1_rig(monkeypatch, *, style: str, fixer_on: bool = True, start_exc: BaseException | None = None):
    built: list[_FakeTurnClient] = []

    def fake_client(settings, language):
        built.append(_FakeTurnClient(language))
        return built[-1]

    monkeypatch.setattr(voice_stt, "build_whole_turn_client", fake_client)
    monkeypatch.setattr(voice_session.phonetic, "keys", lambda texts: ["k"] * len(texts))
    rig = _Rig(monkeypatch, start_exc=start_exc)
    monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", fixer_on)  # after the rig, which switches both off
    monkeypatch.setattr(agent_mod.settings, "asr_fix_whisper_prompt", style)
    seen: dict = {}

    def build_session(config, **kw):
        seen.update(kw)
        return rig.session

    monkeypatch.setattr(voice_session, "_build_orchestrator_session", build_session)
    return rig, built, seen


async def test_vocabulary_updates_prompt_only_when_enabled(monkeypatch):
    from app.asr_fix.prompt import build_whisper_prompt

    # "natural": the fixer gets the terms, then the whole-turn client gets the prompt built from the same terms (once);
    # the session's segment STT gets nothing (it is built with the config only)
    rig, built, seen = _layer1_rig(monkeypatch, style="natural")
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    fixer, client = rig.session.agent._fixer, rig.session.agent._turn_stt.client
    assert client is built[0] and len(built) == 1 and seen == {}
    on_vocabulary = rig.driver.kwargs["on_vocabulary"]
    assert on_vocabulary != fixer.set_vocabulary
    await on_vocabulary(["FastAPI", "Redis"])
    assert list(fixer.terms) == ["FastAPI", "Redis"]
    assert client.prompts == [build_whisper_prompt(["FastAPI", "Redis"], "natural")]
    assert client.prompts[0].startswith("Trong buổi phỏng vấn")
    rig.session.emit("close", None)
    await rig.finish(task)

    # "list" builds the list prompt
    rig, built, seen = _layer1_rig(monkeypatch, style="list")
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    await rig.driver.kwargs["on_vocabulary"](["Redis"])
    assert built[0].prompts == ["Phỏng vấn tuyển dụng IT. Thuật ngữ: Redis."]
    rig.session.emit("close", None)
    await rig.finish(task)

    # "off": the vocabulary goes to the fixer only; the whole-turn client still runs, with no prompt
    rig, built, seen = _layer1_rig(monkeypatch, style="off")
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    fixer = rig.session.agent._fixer
    assert rig.driver.kwargs["on_vocabulary"] == fixer.set_vocabulary
    await rig.driver.kwargs["on_vocabulary"](["Redis"])
    assert seen == {} and len(built) == 1 and rig.session.agent._turn_stt.client is built[0] and built[0].prompts == []
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_layer1_needs_a_fixer(monkeypatch):
    rig, built, seen = _layer1_rig(monkeypatch, style="natural", fixer_on=False)  # asr_fix_enabled off: no fixer
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    assert "on_vocabulary" not in rig.driver.kwargs and seen == {}
    assert len(built) == 1 and rig.session.agent._turn_stt.client is built[0]  # the whole turn, never a prompt
    rig.session.emit("close", None)
    await rig.finish(task)


def test_layer1_not_for_other_languages(monkeypatch):
    monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", True)
    monkeypatch.setattr(agent_mod.settings, "asr_fix_whisper_prompt", "natural")
    assert voice_stt._build_asr_fixer("en") is None  # no fixer: no on_vocabulary, so no prompt reaches the client


def test_whisper_prompt_setting_defaults_natural():  # on since Task 12 (live gate passed 13/11); "off" is still accepted
    assert Settings.model_fields["asr_fix_whisper_prompt"].default == "natural"


async def test_the_whole_turn_client_is_never_the_sessions_stt(monkeypatch):
    """Since 20/11 the segments get no prompt: the prompt goes only to the whole-turn client (not in the probe, not in
    flight), built for the session's language."""
    rig, built, seen = _layer1_rig(monkeypatch, style="natural")
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    assert seen == {}  # _build_orchestrator_session(config): no inner STT handed over
    assert rig.session.agent._turn_stt.client is built[0] and built[0].language == "vi"
    rig.session.emit("close", None)
    await rig.finish(task)

    monkeypatch.setattr(agent_mod.settings, "stt_whole_turn", False)  # off: no whole-turn STT, nothing built for it
    rig, built, seen = _layer1_rig(monkeypatch, style="natural")
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    assert rig.session.agent._turn_stt is None and built == []
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_whole_turn_client_is_closed_when_the_driver_fails_to_start(monkeypatch):
    rig, built, _seen = _layer1_rig(monkeypatch, style="natural", start_exc=RuntimeError("boom"))
    task = rig.run()
    with pytest.raises(RuntimeError):
        await rig.finish(task)
    assert [c.closed for c in built] == [1]


async def test_whole_turn_stt_is_closed_with_the_session(monkeypatch):
    rig, built, _seen = _layer1_rig(monkeypatch, style="natural")
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    assert built[0].closed == 0
    rig.session.emit("close", None)
    assert await rig.finish(task) is True
    assert built[0].closed == 1  # once, after the leave


# ---------- live run g2: a FINAL yielded after LiveKit's commit must keep the turn pending ----------

SEG1 = " em dùng chỉ mục cho cột đó"
SEG2 = " và em đo lại bằng explain"


def _lost_rig(sess: _CommitSess, *, fixer=None):
    """A real driver and a real voice agent sharing the undelivered-FINAL view, as the worker wires them.
    The candidate is quiet, STT idle, so only a FINAL waiting inside LiveKit can say a turn is on its way."""
    from app.agents.interview.orchestrator_path import OrchestratorDriver

    class Client:
        async def send(self, interview_id, event):
            return {"state": "in_qa", "actions": [], "rejected": []}

    voice_box: list = []
    driver = OrchestratorDriver(
        Client(), _Backend(), "iv-1", max_failures=3, unreachable_s=60.0,
        user_busy=lambda: False, stt_in_flight=lambda: 0,
        undelivered_finals=lambda: voice_box[0].undelivered_finals())
    driver.session = sess
    driver._ready.set()

    async def on_turn(text, asr=None):
        await (driver.on_candidate_turn(text) if asr is None else driver.on_candidate_turn(text, asr))

    voice = OrchestratorVoiceAgent(on_turn, on_text=driver.note_user_text, fixer=fixer,
                                   last_question=lambda: "Bạn tối ưu truy vấn thế nào?")
    voice_box.append(voice)
    return driver, voice


def _lost_warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.levelno == logging.WARNING and r.getMessage().startswith("candidate text not delivered")]


async def _yield_final(monkeypatch, voice, text: str) -> None:
    _script_stt(monkeypatch, [_fin(text)])
    await _drain_stt(voice)


@pytest.mark.parametrize("yielded_before_delivery", [True, False])
async def test_yielded_final_after_commit_keeps_the_turn_pending(monkeypatch, yielded_before_delivery):
    """LiveKit committed the turn with seg1 only; seg2's FINAL came right after. No fixer (flag OFF).
    Live run g2: seg2 reached the stt_node (``note_user_text``) BEFORE ``deliver_turn(seg1)`` ran, which then closed
    the driver's turn speech; the other order (seg2 after the delivery) must hold too."""
    driver, voice = _lost_rig(_CommitSess())
    await _yield_final(monkeypatch, voice, SEG1)
    if yielded_before_delivery:
        await _yield_final(monkeypatch, voice, SEG2)
    voice.deliver_turn(SEG1.strip())  # turn 1: LiveKit's commit, seg1 only
    await _settled(voice)
    if not yielded_before_delivery:
        assert driver._stt_busy() is False and voice.undelivered_finals() == 0
        await _yield_final(monkeypatch, voice, SEG2)
    assert voice.undelivered_finals() == 1  # seg2 forms LiveKit's turn 2
    assert driver._stt_busy() is True and driver.turn_has_text is True
    voice.deliver_turn(SEG2.strip())  # turn 2 delivered the normal way
    await _settled(voice)
    assert voice.undelivered_finals() == 0 and driver._stt_busy() is False


async def test_hallucinated_turn_clears_tracked_finals(monkeypatch):
    """Each FINAL passed the stt_node, the merged turn is an invented line: dropped, nothing left tracked."""
    monkeypatch.setattr(voice_agent, "is_hallucination", lambda t: t.strip() == "ẢO ẢO")
    dropped: list[int] = []
    driver, voice = _lost_rig(_CommitSess())
    voice._on_drop_turn = lambda: (dropped.append(1), driver.note_dropped_turn())  # as the worker wires it
    await _yield_final(monkeypatch, voice, " ẢO")
    await _yield_final(monkeypatch, voice, " ẢO")
    assert voice.undelivered_finals() == 2
    voice.deliver_turn("ẢO ẢO")
    assert dropped == [1] and voice.undelivered_finals() == 0 and driver._stt_busy() is False


async def test_undelivered_final_expires_and_logs_counts_only(monkeypatch, caplog):
    """A turn LiveKit silently dropped must not keep the session pending: after the TTL one warning, counts only."""
    monkeypatch.setattr(voice_agent, "UNDELIVERED_TTL_S", 0.05)
    voice = OrchestratorVoiceAgent(lambda text: asyncio.sleep(0))
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        await _yield_final(monkeypatch, voice, SEG1)
        await _yield_final(monkeypatch, voice, SEG2)
        assert voice.undelivered_finals() == 2
        await asyncio.sleep(0.2)  # nobody polls: the agent's own timer expires them
        assert voice.undelivered_finals() == 0
        voice.deliver_turn("chuyện khác")  # a late delivery does not log it a second time
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in warnings] == [
        f"candidate text not delivered: 2 segments, {len(SEG1) + len(SEG2)} chars"]
    assert not any("chỉ mục" in r.getMessage() or "explain" in r.getMessage() for r in caplog.records)


async def test_expired_finals_call_on_lost_once_after_the_read(monkeypatch):
    """R4c: the expiry tells the driver the turn is lost. The driver's own read can expire them (inside its checks),
    so the hook runs on the next loop step, never inside that read."""
    monkeypatch.setattr(voice_agent, "UNDELIVERED_TTL_S", 0.05)
    lost: list[int] = []
    voice = OrchestratorVoiceAgent(lambda text: asyncio.sleep(0), on_lost=lambda: lost.append(1))
    await _yield_final(monkeypatch, voice, SEG1)
    voice._undelivered_handle.cancel()  # no timer: the read expires them
    await asyncio.sleep(0.1)
    assert voice.undelivered_finals() == 0 and lost == []
    await asyncio.sleep(0)
    assert lost == [1]
    await _yield_final(monkeypatch, voice, SEG2)
    await asyncio.sleep(0.2)  # the timer path
    assert lost == [1, 1]


async def test_on_lost_not_called_when_finals_are_delivered_stepped_over_or_cleared(monkeypatch):
    monkeypatch.setattr(voice_agent, "UNDELIVERED_TTL_S", 0.05)
    lost: list[int] = []
    voice = OrchestratorVoiceAgent(lambda text: asyncio.sleep(0), on_lost=lambda: lost.append(1))
    await _yield_final(monkeypatch, voice, SEG1)
    voice.deliver_turn(SEG1.strip())
    await _yield_final(monkeypatch, voice, " một câu cũ bị bỏ")
    await _yield_final(monkeypatch, voice, SEG2)
    voice.deliver_turn(SEG2.strip())  # steps over the old one (reported), not an expiry
    await _yield_final(monkeypatch, voice, SEG1)
    voice.clear_undelivered()
    await asyncio.sleep(0.2)
    assert lost == []


async def test_speech_open_follows_the_stt_stream_segment(monkeypatch):
    """R4c (final review I2): open from the stream's START to its END; a lost END stops counting after
    _OPEN_SPEECH_MAX_S."""
    voice = OrchestratorVoiceAgent(lambda text: asyncio.sleep(0))
    assert voice.speech_open() is False
    _script_stt(monkeypatch, [stt.SpeechEvent(type=_S)])
    agen = voice.stt_node(None, None)
    await agen.__anext__()
    assert voice.speech_open() is True
    voice._speech_open_at -= voice_agent._OPEN_SPEECH_MAX_S + 1
    assert voice.speech_open() is False
    await agen.aclose()
    assert voice.speech_open() is False


async def test_undelivered_finals_is_checked_on_every_read(monkeypatch):
    monkeypatch.setattr(voice_agent, "UNDELIVERED_TTL_S", 0.05)
    voice = OrchestratorVoiceAgent(lambda text: asyncio.sleep(0))
    await _yield_final(monkeypatch, voice, SEG1)
    voice._undelivered_handle.cancel()  # no timer: only the read can expire it
    await asyncio.sleep(0.1)
    assert voice.undelivered_finals() == 0


async def test_session_close_clears_tracked_finals_silently(monkeypatch, caplog):
    voice = OrchestratorVoiceAgent(lambda text: asyncio.sleep(0))
    await _yield_final(monkeypatch, voice, SEG1)
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        voice.clear_undelivered()
    assert voice.undelivered_finals() == 0 and not caplog.records


async def test_deliver_turn_takes_only_the_finals_inside_the_turn(monkeypatch):
    voice = OrchestratorVoiceAgent(lambda text: asyncio.sleep(0))
    for text in (" xin chào anh", SEG1, SEG2):
        await _yield_final(monkeypatch, voice, text)
    voice.deliver_turn(SEG1.strip())  # turn 1 holds seg 2 only: the stale greeting before it goes too
    assert voice.undelivered_finals() == 1  # SEG2 (newer than the turn) stays for the next turn
    voice.deliver_turn(SEG2.strip())
    assert voice.undelivered_finals() == 0


async def test_a_turn_with_no_tracked_text_drops_the_rest_but_an_empty_one_keeps_it(monkeypatch):
    voice = OrchestratorVoiceAgent(lambda text: asyncio.sleep(0))
    await _yield_final(monkeypatch, voice, SEG1)
    voice.deliver_turn("")  # LiveKit committed nothing: the FINAL is still on its way
    assert voice.undelivered_finals() == 1
    voice.deliver_turn("một câu từ nguồn khác")  # no match: nothing says which turn it belongs to
    assert voice.undelivered_finals() == 0


async def test_hallucinated_finals_are_not_tracked(monkeypatch):
    voice = OrchestratorVoiceAgent(lambda text: asyncio.sleep(0))
    await _yield_final(monkeypatch, voice, " Hãy subscribe cho kênh Ghiền Mì Gõ")
    assert voice.undelivered_finals() == 0


async def test_tracking_follows_the_fixed_words(monkeypatch):
    """With the fixer on, the yielded (corrected) words are what LiveKit's turn carries."""
    voice = _voice(_FakeFixer())
    await _yield_final(monkeypatch, voice, RAW_API)
    assert voice.undelivered_finals() == 1
    voice.deliver_turn(FIXED_API.strip())
    await _settled(voice)
    assert voice.undelivered_finals() == 0


# ---------- lost-seg2 review, fix round 1 ----------

async def test_a_long_answer_of_several_finals_is_not_reported_lost(monkeypatch, caplog):
    """I1: the expiry runs from the NEWEST FINAL. Three FINALs spread over more than the TTL, delivered as one turn
    (LiveKit commits 1.5 s after the last segment), are no loss."""
    monkeypatch.setattr(voice_agent, "UNDELIVERED_TTL_S", 0.2)
    voice = OrchestratorVoiceAgent(lambda text: asyncio.sleep(0))
    parts = [" phần một của câu trả lời dài", " phần hai tiếp theo", " phần ba cuối cùng"]
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        for part in parts:
            await _yield_final(monkeypatch, voice, part)
            await asyncio.sleep(0.12)  # the first FINAL is older than the TTL by the third
        assert voice.undelivered_finals() == 3
        voice.deliver_turn(" ".join(p.strip() for p in parts))
        await asyncio.sleep(0.05)
    assert _lost_warnings(caplog) == [] and voice.undelivered_finals() == 0


async def test_no_expiry_while_the_candidate_speaks_or_a_request_is_in_flight(monkeypatch, caplog):
    monkeypatch.setattr(voice_agent, "UNDELIVERED_TTL_S", 0.05)
    busy = {"on": True}
    voice = OrchestratorVoiceAgent(lambda text: asyncio.sleep(0), busy=lambda: busy["on"])
    await _yield_final(monkeypatch, voice, SEG1)
    # a VAD segment is open (START seen, END not): the stt_node generator stays suspended
    _script_stt(monkeypatch, [stt.SpeechEvent(type=_S)])
    agen = voice.stt_node(None, None)
    await agen.__anext__()
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        busy["on"] = False
        await asyncio.sleep(0.2)
        assert voice.undelivered_finals() == 1 and _lost_warnings(caplog) == []  # still speaking
        _script_stt(monkeypatch, [stt.SpeechEvent(type=_E)])
        await agen.aclose()  # the stream ends: no segment is open any more
        await asyncio.sleep(0.2)
        assert voice.undelivered_finals() == 0 and len(_lost_warnings(caplog)) == 1
    # the hook says an STT request / fix is running: the same
    caplog.clear()
    await _yield_final(monkeypatch, voice, SEG2)
    busy["on"] = True
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        await asyncio.sleep(0.2)
        assert voice.undelivered_finals() == 1 and _lost_warnings(caplog) == []
        busy["on"] = False
        await asyncio.sleep(1.3)  # the busy re-check runs about once a second
        assert voice.undelivered_finals() == 0 and len(_lost_warnings(caplog)) == 1
    voice.clear_undelivered()


async def test_a_turn_joined_from_whitespace_different_finals_matches_in_order(monkeypatch):
    voice = OrchestratorVoiceAgent(lambda text: asyncio.sleep(0))
    await _yield_final(monkeypatch, voice, "  em dùng\n chỉ mục")
    await _yield_final(monkeypatch, voice, " cho cột đó ")
    await _yield_final(monkeypatch, voice, " tiếp theo")
    voice.deliver_turn("em dùng chỉ mục cho cột đó")
    assert voice.undelivered_finals() == 1


async def test_entries_a_turn_steps_over_are_reported(monkeypatch, caplog):
    """I3(b): FINALs older than the run a turn holds never reached deliver_turn; they are logged, counts only."""
    voice = OrchestratorVoiceAgent(lambda text: asyncio.sleep(0))
    await _yield_final(monkeypatch, voice, " một câu cũ bị bỏ")
    await _yield_final(monkeypatch, voice, SEG1)
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        voice.deliver_turn(SEG1.strip())
        assert _lost_warnings(caplog) == [f"candidate text not delivered: 1 segments, {len(' một câu cũ bị bỏ')} chars"]
        caplog.clear()
        await _yield_final(monkeypatch, voice, SEG2)
        voice.deliver_turn("một câu từ nguồn khác")  # no match: everything tracked is stepped over
        assert _lost_warnings(caplog) == [f"candidate text not delivered: 1 segments, {len(SEG2)} chars"]
    assert voice.undelivered_finals() == 0


async def test_one_list_holds_the_text_and_the_fixer_record(monkeypatch):
    """The fixer's segments and the tracked FINALs are one structure: a clear or an empty turn treats both alike,
    and the next fix is not given a cleared turn's words as context."""
    fixer = _FakeFixer()
    voice = _voice(fixer)
    await _yield_final(monkeypatch, voice, RAW_API)
    assert len(voice._segments) == 1 and voice.undelivered_finals() == 1
    voice.deliver_turn("")  # LiveKit committed nothing: both stay
    assert len(voice._segments) == 1 and voice.undelivered_finals() == 1
    voice.clear_undelivered()  # the session closed
    assert voice._segments == [] and voice.undelivered_finals() == 0
    await _yield_final(monkeypatch, voice, " bằng async")
    assert fixer.calls[-1][2] == []  # ``earlier``: the cleared turn's words are not context any more


# ---------- undelivered-FINAL tracking: coverage kept after the reminder machinery was removed (I1 / I2) ----------

async def test_worker_wires_the_undelivered_view_and_clears_it_on_close(monkeypatch, caplog):
    """I1: the worker hands the driver the voice agent's undelivered-FINAL view (it gates the R4b cut-reply replay
    through ``_stt_busy``), and the session close clears what is still tracked, silently."""
    caplog.set_level(logging.INFO, logger="interview-agent")
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    voice = rig.session.agent
    view = rig.driver.kwargs["undelivered_finals"]
    assert view() == 0
    _script_stt(monkeypatch, [_fin(SEG1)])
    await _drain_stt(voice)
    assert view() == 1 and voice.undelivered_finals() == 1
    rig.session.emit("close", None)
    await rig.finish(task)
    assert voice.undelivered_finals() == 0  # the session close clears it ...
    assert _lost_warnings(caplog) == []  # ... without reporting it as a lost turn


@pytest.mark.parametrize("tail", [" Dạ.", " Vâng."])
async def test_a_short_follow_up_contained_in_the_turn_text_stays_tracked(monkeypatch, caplog, tail):
    """I2: tracked [A + 'Dạ.', 'Dạ.']; turn 1 is exactly A + 'Dạ.'. Plain containment would consume the follow-up
    too (it is a substring of turn 1) and the driver would think nothing is on its way while LiveKit still holds a
    second turn. The ordered run takes only the first FINAL."""
    first = " em dùng chỉ mục cho cột đó." + tail
    sess = _CommitSess()
    driver, voice = _lost_rig(sess)
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        await _yield_final(monkeypatch, voice, first)
        await _yield_final(monkeypatch, voice, tail)
        assert voice.undelivered_finals() == 2
        voice.deliver_turn(first.strip())
        await _settled(voice)
        assert voice.undelivered_finals() == 1  # the follow-up is LiveKit's next turn, still on its way
        # driver view of the same fact: a turn is pending, so the cut-reply replay (R4b) keeps waiting
        assert driver.turn_has_text is True and driver._stt_busy() is True
        voice.deliver_turn(tail.strip())
        await _settled(voice)
    assert voice.undelivered_finals() == 0 and _lost_warnings(caplog) == []
    assert sess.commits == []


# ---------- silent proctoring through the real wiring ----------

async def test_proctoring_through_the_real_orchestrator_wiring_is_silent_and_pushes(monkeypatch):
    """Signals sent through the real ``_run_orchestrator_session`` wiring (the ``_Rig``): HR is told and the backend
    gets the checkpoints; the candidate hears nothing, the session is not ended, nothing is muted.

    6 high ``tab_switch`` signals (more than the old limit of 5 that used to end the interview), one ``info`` signal
    and one high signal from a candidate identity (spoofed, dropped). The legacy ``entrypoint`` path is pinned
    by the signature and source check in ``test_proctoring_silent.py`` and by the wiring having no session
    parameter; a full legacy rig (prepare_session, agent, AgentSession) is not worth its cost here.
    """
    rig = _Rig(monkeypatch)
    rig.ctx.job = SimpleNamespace(
        room=SimpleNamespace(name="room-1", metadata=json.dumps({"proctor_t0": 1000.0})))
    published: list[tuple] = []

    async def publish_data(payload, *, reliable, destination_identities=None):
        published.append((json.loads(payload), destination_identities))

    rig.ctx.room.local_participant = SimpleNamespace(publish_data=publish_data)
    upserts: list[tuple] = []

    async def upsert_proctor_checkpoints(interview_id, cps):
        upserts.append((interview_id, list(cps)))
        return True

    rig.backend.upsert_proctor_checkpoints = upsert_proctor_checkpoints

    task = rig.run()
    await rig.until("bootstrap:scheduled")
    said = list(rig.session.said)

    def send(payload: dict, participant=None) -> None:
        rig.ctx.room.emit(
            "data_received", SimpleNamespace(data=json.dumps(payload).encode(), participant=participant))

    for i in range(6):
        send({"type": "proctor:violation", "kind": "tab_switch", "severity": "high", "ts": 1012.0 + 20.0 * i})
    send({"type": "proctor:violation", "kind": "detection_unsupported", "severity": "info", "ts": 1500.0})
    send({"type": "proctor:violation", "kind": "phone_detected", "severity": "high", "ts": 1600.0},
         participant=SimpleNamespace(identity="candidate-iv-1"))

    async def until(cond, bound: float = WAIT) -> None:
        async def poll() -> None:
            while not cond():
                await asyncio.sleep(0.01)
        await asyncio.wait_for(poll(), bound)

    await until(lambda: upserts)
    assert rig.session.said == said  # nothing said to the candidate
    assert rig.backend.ended == []
    assert "shutdown" not in rig.log and not task.done()
    await until(lambda: any(m.get("type") == "ui:proctor_count" and m["count"] == 6 for m, _ in published))
    hr_messages = [(m, dest) for m, dest in published if str(m.get("type", "")).startswith("ui:proctor_")]
    assert hr_messages and all(dest == ["hr-iv-1"] for _, dest in hr_messages)
    assert not any(str(m.get("type", "")).startswith("control:mic") for m, _ in published)
    first = upserts[0][1][0]
    assert first.start_s == 12.0  # t0 came from the job snapshot, before connect
    assert all(iv == "iv-1" for iv, _ in upserts)

    rig.session.emit("close", None)
    await rig.finish(task)
    await until(lambda: len(upserts[-1][1]) == 6, bound=5.0)
    assert {cp.kind for cp in upserts[-1][1]} == {"tab_switch"}
    assert rig.backend.ended == []  # the close did not end the interview either


async def test_only_a_probed_session_stt_counts_segment_words(monkeypatch):
    """The voice agent reads ``in_flight`` / ``finals_out`` of the session's STT: anything but the probe goes as None
    (final review minor 4), and the agent then falls back to its own "a FINAL is due" view."""
    from app.agents.interview.stt_probe import ProbedSTT

    for kind in ("plain", "none", "probe"):
        rig = _Rig(monkeypatch)
        stt_ = {"plain": _PromptLessSTT(), "none": None, "probe": ProbedSTT(_PromptLessSTT())}[kind]
        probed = kind == "probe"
        if stt_ is not None:
            rig.session.stt = stt_
        task = rig.run()
        await rig.until("bootstrap:scheduled")
        voice = rig.session.agent
        assert (voice._segment_stt is stt_) if probed else voice._segment_stt is None
        assert voice._segment_words_on_way() is False
        rig.session.emit("close", None)
        await rig.finish(task)


class _PromptLessSTT(stt.STT):
    def __init__(self) -> None:
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))

    async def _recognize_impl(self, buffer, *, language=None, conn_options):
        raise NotImplementedError
