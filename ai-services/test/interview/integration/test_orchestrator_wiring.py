"""Wiring of the Orchestrator path into the LiveKit worker (language switch, no real room).

Fakes stand in for the room, the AgentSession, the backend and the driver; events are driven by
hand. Every wait is bounded so a bug in the wiring cannot hang the suite.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from livekit.agents import Agent, AutoSubscribe, stt

from app.agents.interview import agent as agent_mod
from app.agents.interview.agent import (
    OrchestratorVoiceAgent,
    _build_orchestrator_session,
    _run_orchestrator_session,
    _UserBusy,
    _wire_end_control,
    _wire_proctoring,
    _wire_transcript,
    uses_orchestrator,
)
from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.domain.transcript_log import TranscriptLog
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
        self.start_hangs = False  # the Orchestrator never answers: start() waits until the close
        self.session = None
        self.ended = False
        self.ticks = 0
        self.tick_delay = 0.0
        self.tick_cancelled = False
        self.expire_delay = 0.0
        self.turns: list[str] = []

    async def start(self, body: dict) -> dict:
        self.log.append("start")
        self.body = body
        if self.start_exc:
            raise self.start_exc
        if self.start_hangs:
            await asyncio.Event().wait()  # cancelled by the worker when the call closes
        return self.view

    async def bootstrap(self, view: dict) -> None:
        self.log.append(f"bootstrap:{view['state']}")

    async def on_candidate_turn(self, text: str) -> None:
        self.turns.append(text)

    async def tick_once(self) -> None:
        self.ticks += 1
        if self.tick_delay:
            try:
                await asyncio.sleep(self.tick_delay)
            except asyncio.CancelledError:
                self.tick_cancelled = True
                raise

    async def on_away_timeout(self) -> None:
        self.log.append("expired")
        if self.expire_delay:  # the HR-notice tick takes a while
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

    def note_stt_error(self) -> None:
        self.log.append("stt_error")

    def note_tts_error(self) -> None:
        self.log.append("tts_error")


class _Rig:
    def __init__(self, monkeypatch, *, start_exc=None, view=None, window: float = 5.0,
                 client=None, start_hangs: bool = False) -> None:
        self.log: list = []
        self.ctx = _Ctx(self.log)
        self.backend = _Backend()
        self.session = _Session(self.log)
        self.driver: _Driver | None = None
        self.built_sessions = 0
        rig = self

        def make_driver(client, backend, interview_id, **kwargs):
            rig.driver = _Driver(rig.log, kwargs, start_exc=start_exc, view=view)
            rig.driver.start_hangs = start_hangs
            return rig.driver

        def build_session(config):
            rig.built_sessions += 1
            return rig.session

        if client is None:
            monkeypatch.setattr(agent_mod, "OrchestratorDriver", make_driver)
            monkeypatch.setattr(agent_mod, "OrchestratorClient", lambda url, **kw: object())
        else:  # the real driver on top of a scripted client
            monkeypatch.setattr(agent_mod, "OrchestratorClient", lambda url, **kw: client)
        monkeypatch.setattr(agent_mod, "_build_orchestrator_session", build_session)
        monkeypatch.setattr(agent_mod, "_ORCH_TICK_S", 0.01)
        monkeypatch.setattr(agent_mod, "_AWAY_GRACE_S", 0.0)
        monkeypatch.setattr(agent_mod, "_away_leave_s", lambda: window)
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


def test_orchestrator_session_has_no_llm(monkeypatch):
    seen = {}

    class Fake:
        def __init__(self, **kw) -> None:
            seen.update(kw)

    monkeypatch.setattr(agent_mod, "AgentSession", Fake)
    monkeypatch.setattr(agent_mod, "build_stt", lambda s, lang: "stt")
    monkeypatch.setattr(agent_mod, "build_tts", lambda s, lang: "tts")
    monkeypatch.setattr(agent_mod.silero.VAD, "load", staticmethod(lambda **kw: "vad"))
    _build_orchestrator_session(SessionConfig(interview_id="iv-1", language="vi"))
    assert seen["stt"] == "stt" and seen["tts"] == "tts" and seen["vad"] == "vad"
    assert "turn_handling" in seen
    assert "llm" not in seen and "mcp_servers" not in seen


def test_orchestrator_session_vad_drops_short_blips(monkeypatch):
    vad_kwargs: dict = {}

    def fake_load(**kw):
        vad_kwargs.update(kw)
        return "vad"

    monkeypatch.setattr(agent_mod, "AgentSession", lambda **kw: None)
    monkeypatch.setattr(agent_mod, "build_stt", lambda s, lang: "stt")
    monkeypatch.setattr(agent_mod, "build_tts", lambda s, lang: "tts")
    monkeypatch.setattr(agent_mod.silero.VAD, "load", staticmethod(fake_load))
    _build_orchestrator_session(SessionConfig(interview_id="iv-1", language="vi"))
    assert vad_kwargs == {"min_speech_duration": 0.4}  # R1: tiếng động 0,22-0,32 s không tới STT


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

    monkeypatch.setattr(agent_mod, "PacingClock", boom)
    monkeypatch.setattr(agent_mod, "_build_clock", boom)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_the_worker_joins_the_room_before_the_orchestrator_answers(monkeypatch):
    """SOW-08 (X6): no fallback — the worker is in the room while it retries the Orchestrator."""
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    assert rig.log.index("connect") < rig.log.index("session.start") < rig.log.index("start")
    assert rig.driver.body["interview_id"] == "iv-1"
    assert rig.driver.body["voxhire_detail"] == {"id": "iv-1", "candidate": "x"}
    assert "default_level" in rig.driver.body
    assert "max_failures" not in rig.driver.kwargs  # nothing counts failures towards an end
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_unrecoverable_speech_errors_reach_the_driver(monkeypatch):
    """SOW-08 §3: TTS → the line is shown as text; STT → the answer is marked for batch STT."""
    from livekit.agents import stt as lk_stt
    from livekit.agents import tts as lk_tts

    class _Stt(lk_stt.STT):
        async def _recognize_impl(self, *a, **kw):
            raise NotImplementedError

    class _Tts(lk_tts.TTS):
        def synthesize(self, *a, **kw):
            raise NotImplementedError

    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    fatal, passing = SimpleNamespace(recoverable=False), SimpleNamespace(recoverable=True)
    rig.session.emit("error", SimpleNamespace(source=object.__new__(_Stt), error=fatal))
    rig.session.emit("error", SimpleNamespace(source=object.__new__(_Tts), error=fatal))
    rig.session.emit("error", SimpleNamespace(source=object.__new__(_Stt), error=passing))
    assert rig.log.count("stt_error") == 1 and rig.log.count("tts_error") == 1
    rig.session.emit("close", None)
    await rig.finish(task)


async def test_a_close_while_the_orchestrator_is_unreachable_just_leaves(monkeypatch):
    rig = _Rig(monkeypatch, start_hangs=True)
    task = rig.run()
    await rig.until("start")
    rig.session.emit("close", None)
    await rig.finish(task)
    assert not any(e.startswith("bootstrap") for e in rig.log)
    assert rig.backend.ended == []  # never ended
    assert rig.log.index("room.disconnect") < rig.log.index("closed") < rig.log.index("shutdown")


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
    await rig.finish(task)
    # R13a: leave the room, then left, then the job ends
    assert rig.log.index("room.disconnect") < rig.log.index("closed") < rig.log.index("shutdown")


async def test_clean_leave_is_left_by_the_close_path_only(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    # LiveKit fires participant_disconnected BEFORE the session closes on a clean leave
    rig.ctx.room.emit("participant_disconnected", _participant("candidate-iv-1", CLIENT_INITIATED))
    rig.session.emit("close", None)
    await rig.finish(task)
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
    await rig.finish(task)
    assert "closed" in rig.log and "shutdown" in rig.log


async def test_slow_tick_does_not_delay_leaving(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.driver.tick_delay = 30.0  # the next tick hangs
    await asyncio.sleep(0.1)
    rig.session.emit("close", None)
    await rig.finish(task)  # bounded by WAIT, not by the tick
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


async def test_candidate_away_too_long_leaves_without_ending(monkeypatch):
    rig = _Rig(monkeypatch, window=0.1)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.ctx.room.emit("participant_disconnected", _participant("candidate-iv-1"))
    await rig.finish(task)  # away too long: the worker leaves the room
    assert rig.backend.ended == []  # SOW-08: the session stays open (disconnected)
    order = ["dropped", "expired", "room.disconnect", "closed", "shutdown"]
    assert [rig.log.index(e) for e in order] == sorted(rig.log.index(e) for e in order)


async def test_worker_sends_the_away_tick_before_leaving(monkeypatch):
    rig = _Rig(monkeypatch, window=0.05)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    rig.driver.expire_delay = 0.2  # the HR-notice tick is slow
    rig.ctx.room.emit("participant_disconnected", _participant("candidate-iv-1"))
    await rig.finish(task)
    order = ["dropped", "expired", "expired.done", "room.disconnect", "closed", "shutdown"]
    assert [rig.log.index(e) for e in order] == sorted(rig.log.index(e) for e in order)


async def test_reconnect_in_time_cancels_the_away_timer(monkeypatch):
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
    await rig.finish(task)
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


async def test_proctoring_never_ends_the_session(monkeypatch):
    """SOW-04 D7: however many violations arrive, the session goes on."""
    class Participant:
        async def publish_data(self, *a, **kw) -> None: ...

    monkeypatch.setattr(agent_mod, "_PROCTOR_COUNT_COOLDOWN", 0.0)
    room = _Room()
    room.local_participant = Participant()
    closed = asyncio.Event()
    _wire_proctoring(SimpleNamespace(room=room), closed)
    for _ in range(20):
        room.emit("data_received", _data({"type": "proctor:violation", "kind": "tab_switch",
                                          "severity": "high"}))
    await asyncio.sleep(0.05)
    assert not closed.is_set()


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


async def test_driver_gets_a_user_busy_bound_to_the_session(monkeypatch):
    rig = _Rig(monkeypatch)
    task = rig.run()
    await rig.until("bootstrap:scheduled")
    busy = rig.driver.kwargs["user_busy"]
    rig.session.user_state = "speaking"
    assert busy() is True
    assert rig.driver.session is rig.session
    assert isinstance(rig.driver.kwargs["reminding"], asyncio.Event)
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
    assert s.orchestrator_languages == ["vi", "en"]  # task 3.17: every session language
    assert s.orchestrator_default_level == "junior"
    assert s.orchestrator_unreachable_s == 60
    assert not hasattr(s, "orchestrator_fallback_legacy")  # X6: no legacy fallback
    assert not hasattr(s, "orchestrator_max_failures")  # SOW-08: failures never end a session


# ---------- entrypoint branches ----------

class _Stop(Exception):
    """Raised by the fake prepare_session so the legacy path stops right there."""


class _EntryBackend(_Backend):
    instances: list = []

    def __init__(self, url, service_key: str = "") -> None:
        # service_key: main's BackendClient takes it for the P14 hr-turn gate.
        super().__init__()
        _EntryBackend.instances.append(self)


def _entry(monkeypatch, language):
    calls = {"prepare": 0, "run": 0}

    async def prepare(metadata, fetch):
        calls["prepare"] += 1
        raise _Stop

    async def run(ctx, metadata, backend):
        calls["run"] += 1

    _EntryBackend.instances = []
    monkeypatch.setattr(agent_mod, "BackendClient", _EntryBackend)
    monkeypatch.setattr(agent_mod, "prepare_session", prepare)
    monkeypatch.setattr(agent_mod, "_run_orchestrator_session", run)
    config = {"language": language} if language else {}
    ctx = SimpleNamespace(job=SimpleNamespace(
        metadata=json.dumps({"interview_id": "iv-1", "config": config})))
    return ctx, calls


async def test_entrypoint_english_runs_through_the_orchestrator(monkeypatch):
    """Task 3.17 (D5): one path for every language."""
    ctx, calls = _entry(monkeypatch, "en")
    await agent_mod.entrypoint(ctx)
    assert calls == {"prepare": 0, "run": 1}


async def test_a_language_left_out_of_the_list_still_runs_the_legacy_path(monkeypatch):
    monkeypatch.setattr(agent_mod.settings, "orchestrator_languages", ["vi"])
    ctx, calls = _entry(monkeypatch, "en")
    with pytest.raises(_Stop):
        await agent_mod.entrypoint(ctx)
    assert calls == {"prepare": 1, "run": 0}


async def test_entrypoint_vi_handled_returns_without_legacy(monkeypatch):
    ctx, calls = _entry(monkeypatch, "vi")
    await agent_mod.entrypoint(ctx)
    assert calls == {"prepare": 0, "run": 1}


def _legacy_records(caplog) -> list:
    return [r for r in caplog.records if getattr(r, "event", None) == "legacy_path_used"]


async def test_entrypoint_logs_legacy_use_for_a_language_left_out(monkeypatch, caplog):
    """Task 1.3: every legacy run is logged, so it can be deleted once unused."""
    caplog.set_level("INFO", logger=agent_mod.logger.name)
    monkeypatch.setattr(agent_mod.settings, "orchestrator_languages", ["vi"])
    ctx, _calls = _entry(monkeypatch, "en")
    with pytest.raises(_Stop):
        await agent_mod.entrypoint(ctx)
    [rec] = _legacy_records(caplog)
    assert rec.language == "en" and rec.reason == "language"


@pytest.mark.parametrize("language", ["vi", "en"])
async def test_entrypoint_orchestrator_session_logs_no_legacy_use(monkeypatch, caplog, language):
    caplog.set_level("INFO", logger=agent_mod.logger.name)
    ctx, _calls = _entry(monkeypatch, language)
    await agent_mod.entrypoint(ctx)
    assert _legacy_records(caplog) == []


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
    await rig.finish(task)
    assert rig.backend.ended == ["iv-1"]  # ended exactly once, by VoxHire
    assert "candidate_left" not in client.events


def test_settings_route_any_language_to_the_orchestrator():
    # Task 3.17: the vi-only guard is gone; the scripted lines exist in both languages.
    assert Settings(orchestrator_languages=["vi", "en"]).orchestrator_languages == ["vi", "en"]
    from app.orchestrator.session_lines import LINES
    assert set(LINES["vi"]) == set(LINES["en"])


# ---------- the room mirror (ui:progress to all, ui:hr_questions to HR only) ----------

class _PubRoom:
    def __init__(self) -> None:
        self.sent: list[tuple[dict, list | None]] = []
        self.local_participant = self

    async def publish_data(self, payload, *, reliable, destination_identities=None) -> None:
        self.sent.append((json.loads(payload), destination_identities))


async def test_room_mirror_publishes_changes_only_and_hr_text_to_hr_only():
    room = _PubRoom()
    mirror = agent_mod._RoomMirror(room, "hr-iv")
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
