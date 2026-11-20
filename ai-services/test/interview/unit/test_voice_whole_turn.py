"""The whole-turn STT in the Orchestrator voice agent: used only when already done and covering exactly LiveKit's turn.

A fake ``TurnTranscriber`` stands in (no LiveKit, no real STT); ``Agent.default.stt_node`` is scripted.
"""

import asyncio
import inspect
import logging
from types import SimpleNamespace

import pytest
from livekit import rtc
from livekit.agents import Agent, stt

from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.stt_probe import ProbedSTT
from app.agents.interview.voice import agent as voice_agent
from app.agents.interview.voice import stt as voice_stt
from app.agents.interview.voice.agent import OrchestratorVoiceAgent, _build_orchestrator_session
from app.agents.interview.voice.turn_stt import TurnTranscriber
from app.asr_fix.dual_stt import DualPromptSTT
from app.asr_fix.fixer import FixResult
from app.config import Settings, settings
from app.contracts import AsrReplacement, AsrSegment

WAIT = 2.0
LOGGER = "interview-agent"
_F = stt.SpeechEventType.FINAL_TRANSCRIPT
_S, _E = stt.SpeechEventType.START_OF_SPEECH, stt.SpeechEventType.END_OF_SPEECH
SEG1, SEG2 = " em dùng phát a pi", " bằng async"  # the segment STT's words; the fixer turns " phát a pi" into FastAPI
WHOLE = "em dùng phát a pi bằng async ạ"  # the whole-turn STT's words (it heard the trailing "ạ")


def _ev(kind):
    return SimpleNamespace(type=kind, alternatives=[])


def _fin(text: str) -> stt.SpeechEvent:
    return stt.SpeechEvent(type=_F, alternatives=[stt.SpeechData(language="vi", text=text)])


def _seg(text: str) -> list:
    return [_ev(_S), _ev(_E), _fin(text)]


class FakeTurnStt:
    """Records every call; ``take()`` hands back ``whole`` once (as the real one, it resets)."""

    def __init__(self, whole: str | None = None) -> None:
        self.whole = whole
        self.calls: list[str] = []
        self.frames: list = []

    def push(self, frame) -> None:
        self.calls.append("push")
        self.frames.append(frame)

    def speech_started(self) -> None:
        self.calls.append("start")

    def speech_ended(self) -> None:
        self.calls.append("end")

    def take(self) -> str | None:
        self.calls.append("take")
        whole, self.whole = self.whole, None
        return whole

    def reset(self) -> None:
        self.calls.append("reset")

    async def aclose(self) -> None:
        self.calls.append("aclose")


def _result(raw: str, text: str) -> FixResult:
    reps = [] if text == raw else [AsrReplacement(original="phát a pi", replacement="FastAPI", layer="match",
                                                  score=0.857)]
    return FixResult(text=text, segment=AsrSegment(raw=raw, replacements=reps), suspects=len(reps), llm="off",
                     llm_ms=None, total_ms=7)


class FakeFixer:
    """Swaps "phát a pi" for "FastAPI"; ``gate`` (an Event) holds a fix open, ``in_flight`` counts like the real one."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.in_flight = 0
        self.gate: asyncio.Event | None = None

    async def fix(self, text, *, question="", earlier=()):
        self.calls.append((text, question, list(earlier)))
        self.in_flight += 1
        try:
            if self.gate is not None:
                await self.gate.wait()
            return _result(text, text.replace("phát a pi", "FastAPI"))
        finally:
            self.in_flight -= 1


class FakeProbe:
    """The session's segment STT probe as the agent reads it: requests running, results with words returned."""

    def __init__(self, in_flight: int = 0, finals_out: int = 0) -> None:
        self.in_flight, self.finals_out = in_flight, finals_out


def _script(monkeypatch, events) -> None:
    async def fake_stt_node(agent, audio, model_settings):
        for ev in events:
            yield ev

    monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))


def _voice(turn_stt, got, *, fixer=None, busy=lambda: False, segment_stt=None, **kw):
    async def on_turn(text, asr="no-asr"):
        got.append((text, asr))

    return OrchestratorVoiceAgent(on_turn, fixer=fixer, last_question=lambda: "Bạn dùng framework nào?",
                                  busy=busy, turn_stt=turn_stt, segment_stt=segment_stt, **kw)


async def _run(voice) -> list:
    return [e async for e in voice.stt_node(None, None)]


async def _turn(voice, text: str) -> None:
    await voice.on_user_turn_completed(None, SimpleNamespace(text_content=text))
    await asyncio.wait_for(asyncio.gather(*list(voice._tasks)), WAIT)


def _livekit_text(*segments: str) -> str:
    return " ".join(s.strip() for s in segments)


@pytest.fixture(autouse=True)
def _info(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)


def _no_candidate_text(caplog) -> None:
    for record in caplog.records:
        msg = record.getMessage()
        assert "phát a pi" not in msg and "FastAPI" not in msg and "async" not in msg, msg


# ---------- delivery ----------

async def test_whole_turn_text_replaces_the_joined_segments(monkeypatch, caplog):
    _script(monkeypatch, _seg(SEG1) + _seg(SEG2))
    fixer, got = FakeFixer(), []
    voice = _voice(FakeTurnStt(WHOLE), got, fixer=fixer)
    await _run(voice)
    fixed = _livekit_text(" em dùng FastAPI", SEG2)  # what LiveKit holds: the segments' fixed words, joined
    await _turn(voice, fixed)
    assert fixer.calls[-1] == (WHOLE, "Bạn dùng framework nào?", [])  # the fixer ran on the whole-turn words
    text, asr = got[0]
    assert text == "em dùng FastAPI bằng async ạ"
    assert len(asr) == 1 and asr[0]["raw"] == WHOLE and asr[0]["replacements"][0]["replacement"] == "FastAPI"
    assert any(r.getMessage().startswith("asr fix turn: whole,") for r in caplog.records)
    _no_candidate_text(caplog)

    # nothing replaced: no audit trail, as for the joined segments
    _script(monkeypatch, _seg(" xin chào") + _seg(" anh"))
    got.clear()
    voice = _voice(FakeTurnStt("xin chào anh ạ"), got, fixer=FakeFixer())
    await _run(voice)
    await _turn(voice, "xin chào anh")
    assert got == [("xin chào anh ạ", None)]

    # no fixer: on_turn gets the text only
    _script(monkeypatch, _seg(SEG1) + _seg(SEG2))
    got.clear()
    voice = _voice(FakeTurnStt(WHOLE), got)
    await _run(voice)
    await _turn(voice, _livekit_text(SEG1, SEG2))
    assert got == [(WHOLE, "no-asr")]


async def test_no_whole_turn_keeps_the_joined_text(monkeypatch):
    _script(monkeypatch, _seg(SEG1) + _seg(SEG2))
    fixer, got = FakeFixer(), []
    turn_stt = FakeTurnStt(None)
    voice = _voice(turn_stt, got, fixer=fixer)
    await _run(voice)
    fixed = _livekit_text(" em dùng FastAPI", SEG2)
    await _turn(voice, fixed)
    assert "take" in turn_stt.calls
    text, asr = got[0]
    assert text == fixed and len(asr) == 2  # today's path: every segment's record, in order
    assert len(fixer.calls) == 2  # only the per-segment fixes

    # no turn_stt at all: exactly as before
    _script(monkeypatch, _seg(SEG1) + _seg(SEG2))
    got.clear()
    voice = _voice(None, got)
    await _run(voice)
    await _turn(voice, _livekit_text(SEG1, SEG2))
    assert got == [(_livekit_text(SEG1, SEG2), "no-asr")]


async def test_whole_turn_goes_through_the_filters(monkeypatch, caplog):
    # the whole turn is an invented line: LiveKit's text goes instead
    _script(monkeypatch, _seg(" em chào anh") + _seg(" ạ"))
    got: list = []
    voice = _voice(FakeTurnStt(" Cảm ơn các bạn đã theo dõi."), got)
    await _run(voice)
    await _turn(voice, "em chào anh ạ")
    assert got == [("em chào anh ạ", "no-asr")]
    assert any(r.getMessage() == "turn stt: whole not used (hallucination)" for r in caplog.records)

    # LiveKit's turn is an invented line too: dropped as today
    _script(monkeypatch, _seg(" Cảm ơn các bạn") + _seg(" đã theo dõi."))
    got.clear()
    dropped: list = []
    voice = _voice(FakeTurnStt(" Cảm ơn các bạn đã theo dõi."), got, on_drop_turn=lambda: dropped.append(1))
    await _run(voice)
    await _turn(voice, "Cảm ơn các bạn đã theo dõi.")
    assert got == [] and dropped == [1]

    # LiveKit committed no words: the whole-turn words are not used (no phantom answer)
    _script(monkeypatch, [_ev(_S), _ev(_E), _ev(_S), _ev(_E)])
    got.clear()
    voice = _voice(FakeTurnStt("em có"), got)
    await _run(voice)
    await _turn(voice, "")
    assert got == [("", "no-asr")]


async def test_held_finals_are_taken_with_livekit_text(monkeypatch):
    _script(monkeypatch, _seg(SEG1) + _seg(SEG2))
    got: list = []
    voice = _voice(FakeTurnStt(WHOLE), got, fixer=FakeFixer())
    await _run(voice)
    assert voice.undelivered_finals() == 2
    await _turn(voice, _livekit_text(" em dùng FastAPI", SEG2))
    assert got[0][0] == "em dùng FastAPI bằng async ạ"
    assert voice.undelivered_finals() == 0


# ---------- the whole turn must cover exactly LiveKit's turn ----------

async def test_a_final_still_on_its_way_rejects_the_whole_turn(monkeypatch, caplog):
    """Live run g2: LiveKit commits before the last segment's FINAL is out; the whole-turn run already has its words."""
    events = _seg(" em chào anh") + [_ev(_S), _ev(_E), _fin(" em là Minh")]
    _script(monkeypatch, events)
    got: list = []
    probe = FakeProbe(in_flight=1, finals_out=1)  # the last segment's STT request is still running
    voice = _voice(FakeTurnStt("em chào anh em là Minh"), got, segment_stt=probe)
    gen = voice.stt_node(None, None)
    for _ in range(5):  # up to the second END: its FINAL has not come yet
        await gen.__anext__()
    await _turn(voice, "em chào anh")
    assert got == [("em chào anh", "no-asr")]
    assert any(r.getMessage() == "turn stt: whole not used (pending)" for r in caplog.records)
    await gen.__anext__()  # the late FINAL forms the next turn, as today
    await _turn(voice, "em là Minh")
    assert got[-1] == ("em là Minh", "no-asr")
    await gen.aclose()

    # the last segment ended with no FINAL and nothing runs any more (a cough): the whole turn is used
    _script(monkeypatch, _seg(" em chào anh") + _seg(" em là Minh") + [_ev(_S), _ev(_E)])
    got.clear()
    # nothing runs and both results with words were seen
    probe = FakeProbe()
    voice = _voice(FakeTurnStt("em chào anh em là Minh ạ"), got, segment_stt=probe)
    gen = voice.stt_node(None, None)
    for _ in range(8):  # up to the last END: the stream is still open, its FINAL never comes
        await gen.__anext__()
    probe.finals_out = 2  # the third request came back empty
    await _turn(voice, "em chào anh em là Minh")
    assert got == [("em chào anh em là Minh ạ", "no-asr")]
    await gen.aclose()

    # no probe: no telling whether a request still runs, so the whole turn is not used
    _script(monkeypatch, _seg(" em chào anh") + _seg(" em là Minh") + [_ev(_S), _ev(_E)])
    got.clear()
    voice = _voice(FakeTurnStt("em chào anh em là Minh ạ"), got)
    gen = voice.stt_node(None, None)
    for _ in range(8):
        await gen.__anext__()
    await _turn(voice, "em chào anh em là Minh")
    assert got == [("em chào anh em là Minh", "no-asr")]
    await gen.aclose()


async def test_a_final_still_being_fixed_rejects_the_whole_turn(monkeypatch, caplog):
    """The last FINAL is out of the STT but the stt_node still fixes it: LiveKit's turn does not have it yet."""
    _script(monkeypatch, _seg(SEG1) + _seg(SEG2))
    fixer, got = FakeFixer(), []
    # no request runs, both results are out: only the fixer still holds the second FINAL
    probe = FakeProbe()
    voice = _voice(FakeTurnStt(WHOLE), got, fixer=fixer, segment_stt=probe)
    gen = voice.stt_node(None, None)
    for _ in range(5):  # up to the second END
        await gen.__anext__()
    probe.finals_out = 2
    fixer.gate = asyncio.Event()
    fixing = asyncio.create_task(gen.__anext__())  # the second FINAL, held in its fix
    await asyncio.sleep(0.01)
    assert fixer.in_flight == 1
    await _turn(voice, " em dùng FastAPI".strip())
    assert got[0][0] == "em dùng FastAPI"
    assert any(r.getMessage() == "turn stt: whole not used (pending)" for r in caplog.records)
    fixer.gate.set()
    await asyncio.wait_for(fixing, WAIT)
    await gen.aclose()


async def test_a_final_just_out_of_the_stt_rejects_the_whole_turn(monkeypatch, caplog):
    """The probe no longer counts the request but its FINAL has not reached the stt_node (dev dump, channel, tee):
    LiveKit's turn lacks its words. Counting results with words, not requests running, sees it."""
    _script(monkeypatch, _seg(" em chào anh") + _seg(" em là Minh"))
    got: list = []
    probe = FakeProbe()
    voice = _voice(FakeTurnStt("em chào anh em là Minh"), got, segment_stt=probe)
    gen = voice.stt_node(None, None)
    for _ in range(5):  # up to the second END: its FINAL is returned but not seen
        await gen.__anext__()
    probe.finals_out = 2  # both requests returned words, none runs any more
    await _turn(voice, "em chào anh")
    assert got == [("em chào anh", "no-asr")]
    assert any(r.getMessage() == "turn stt: whole not used (pending)" for r in caplog.records)
    await gen.aclose()


async def test_a_reset_while_a_segment_is_on_its_way_refuses_the_next_buffer(monkeypatch, caplog):
    """Review I1: take() resets while seg B's request runs. StreamAdapter holds the next START until it returns, so the
    new buffer (not open, trimmed to the pre-roll) can miss the head of seg C, whose FINAL still gets the new number."""
    turn_stt = FakeTurnStt("em chào anh")
    probe = FakeProbe()
    _script(monkeypatch, _seg(" em chào anh") + [_ev(_S), _ev(_E)] + _seg(" em là Minh") + _seg(" năm nay hai mươi"))
    got: list = []
    voice = _voice(turn_stt, got, segment_stt=probe)
    gen = voice.stt_node(None, None)
    for _ in range(5):  # A done, B ended, its request still running
        await gen.__anext__()
    probe.in_flight, probe.finals_out = 1, 1
    await _turn(voice, "em chào anh")  # the commit lands now: pending, the whole turn is not used
    probe.in_flight = 0  # B came back empty; C and D follow
    probe.finals_out = 3
    rest = [e async for e in gen]
    assert len(rest) == 6
    turn_stt.whole = "năm nay hai mươi"  # what a run over the trimmed buffer could hear: C's words missing
    await _turn(voice, "em là Minh năm nay hai mươi")
    assert got[-1] == ("em là Minh năm nay hai mươi", "no-asr")
    assert any(r.getMessage() == "turn stt: whole not used (late_start)" for r in caplog.records)

    # the buffer after that one is fresh again: the whole turn is used
    _script(monkeypatch, _seg(" xin chào") + _seg(" anh"))
    await _run(voice)
    probe.finals_out = 5
    turn_stt.whole = "xin chào anh ạ"
    await _turn(voice, "xin chào anh")
    assert got[-1] == ("xin chào anh ạ", "no-asr")


async def test_a_reset_inside_an_open_segment_refuses_the_next_buffer(monkeypatch, caplog):
    """LiveKit commits while the candidate already speaks again (START seen, END not): the reset closes the buffer and
    that segment's audio is trimmed, but its FINAL comes after the take, with the new number."""
    turn_stt = FakeTurnStt("em chào anh ạ")
    probe = FakeProbe()
    _script(monkeypatch, _seg(" em chào anh") + [_ev(_S), _ev(_E), _fin(" em là Minh")] + _seg(" năm nay hai mươi"))
    got: list = []
    voice = _voice(turn_stt, got, segment_stt=probe)
    gen = voice.stt_node(None, None)
    for _ in range(4):  # A done, B open
        await gen.__anext__()
    probe.finals_out = 1
    await _turn(voice, "em chào anh")
    assert got == [("em chào anh ạ", "no-asr")]  # nothing was on its way: this turn's whole text is fine
    probe.finals_out = 3
    _ = [e async for e in gen]
    turn_stt.whole = "năm nay hai mươi"
    await _turn(voice, "em là Minh năm nay hai mươi")
    assert got[-1] == ("em là Minh năm nay hai mươi", "no-asr")
    assert any(r.getMessage() == "turn stt: whole not used (late_start)" for r in caplog.records)


async def test_the_result_count_starts_over_with_each_stt_node(monkeypatch):
    """Results the probe counted for an earlier stream (whose FINALs never reached this stt_node) do not read as
    pending forever."""
    _script(monkeypatch, _seg(" xin chào") + _seg(" anh"))
    got: list = []
    probe = FakeProbe(finals_out=7)
    voice = _voice(FakeTurnStt("xin chào anh ạ"), got, segment_stt=probe)
    gen = voice.stt_node(None, None)
    await gen.__anext__()  # the stream starts: the count is taken as the base
    probe.finals_out = 9
    _ = [e async for e in gen]
    await _turn(voice, "xin chào anh")
    assert got == [("xin chào anh ạ", "no-asr")]


async def test_a_final_of_the_buffer_left_out_of_the_turn_rejects_the_whole_turn(monkeypatch, caplog):
    """A FINAL yielded just after LiveKit's commit is still held (not in this turn) but its audio is in the buffer."""
    _script(monkeypatch, _seg(" em chào anh") + _seg(" em là Minh"))
    got: list = []
    voice = _voice(FakeTurnStt("em chào anh em là Minh"), got)
    await _run(voice)
    await _turn(voice, "em chào anh")
    assert got == [("em chào anh", "no-asr")]
    assert voice.undelivered_finals() == 1
    assert any(r.getMessage() == "turn stt: whole not used (split)" for r in caplog.records)


async def test_an_abandoned_turn_does_not_leak_into_the_next(monkeypatch, caplog):
    """LiveKit dropped turn A without on_user_turn_completed: A's FINAL is stepped over, the whole turn holds A too."""
    _script(monkeypatch, _seg(" chuyện cũ") + _seg(" em chào anh") + _seg(" em là Minh"))
    got: list = []
    voice = _voice(FakeTurnStt("chuyện cũ em chào anh em là Minh"), got)
    await _run(voice)
    await _turn(voice, "em chào anh em là Minh")
    assert got == [("em chào anh em là Minh", "no-asr")]
    assert any(r.getMessage() == "turn stt: whole not used (split)" for r in caplog.records)


async def test_a_final_from_before_the_reset_rejects_the_whole_turn(monkeypatch, caplog):
    """A FINAL whose audio went with the previous (empty) turn: the new buffer does not have its words."""
    turn_stt = FakeTurnStt()
    _script(monkeypatch, _seg(" chuyện cũ"))
    got: list = []
    voice = _voice(turn_stt, got)
    await _run(voice)
    await _turn(voice, "")  # LiveKit committed nothing: take() reset the buffer, the FINAL stays held
    assert voice.undelivered_finals() == 1
    _script(monkeypatch, _seg(" em chào anh") + _seg(" em là Minh"))
    await _run(voice)
    turn_stt.whole = "em chào anh em là Minh"
    await _turn(voice, "chuyện cũ em chào anh em là Minh")
    assert got[-1] == ("chuyện cũ em chào anh em là Minh", "no-asr")
    assert any(r.getMessage() == "turn stt: whole not used (other_turn)" for r in caplog.records)


# ---------- the stt_node feeds the transcriber ----------

async def test_stt_node_feeds_frames_and_vad_events(monkeypatch):
    frames = [rtc.AudioFrame(data=bytes(320), sample_rate=16000, num_channels=1, samples_per_channel=160)
              for _ in range(3)]
    passed: list = []

    async def fake_stt_node(agent, audio, model_settings):
        n = 0
        async for frame in audio:
            passed.append(frame)
            n += 1
            if n == 1:
                yield _ev(_S)
            elif n == 3:
                yield _ev(_E)
                yield _fin(" em chào anh")

    async def audio():
        for frame in frames:
            yield frame

    monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))
    turn_stt = FakeTurnStt()
    voice = _voice(turn_stt, [])
    out = [e async for e in voice.stt_node(audio(), None)]
    assert passed == frames and turn_stt.frames == frames  # every frame reaches both, unchanged
    # no reset when the stream ends: a restarted stt_node goes on with the same turn (the session close resets)
    assert turn_stt.calls == ["push", "start", "push", "push", "end"]
    assert len(out) == 3


async def test_a_failing_transcriber_never_breaks_the_audio(monkeypatch, caplog):
    class Broken(FakeTurnStt):
        def push(self, frame) -> None:
            raise RuntimeError("bug")

        def speech_ended(self) -> None:
            raise RuntimeError("bug")

    async def fake_stt_node(agent, audio, model_settings):
        async for _frame in audio:
            yield _ev(_E)

    async def audio():
        for _ in range(3):
            yield rtc.AudioFrame(data=bytes(320), sample_rate=16000, num_channels=1, samples_per_channel=160)

    monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))
    out = [e async for e in _voice(Broken(), []).stt_node(audio(), None)]
    assert len(out) == 3
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings and all(w.startswith("turn stt ") for w in warnings)


async def test_lost_finals_and_the_closed_session_reset_the_transcriber(monkeypatch):
    _script(monkeypatch, _seg(" em chào anh"))
    monkeypatch.setattr(voice_agent, "UNDELIVERED_TTL_S", 0.05)
    turn_stt = FakeTurnStt()
    voice = _voice(turn_stt, [])
    await _run(voice)
    turn_stt.calls.clear()
    await asyncio.sleep(0.1)
    assert voice.undelivered_finals() == 0  # expired: LiveKit lost that turn
    assert turn_stt.calls == ["reset"]  # its audio must not join the next turn
    voice.clear_undelivered()
    assert turn_stt.calls == ["reset", "reset"]


# ---------- the session's STT ----------

class _PromptSTT(stt.STT):
    def __init__(self) -> None:
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
        self.prompts: list = []

    def update_options(self, *, prompt=None, **_kw) -> None:
        self.prompts.append(prompt)

    async def _recognize_impl(self, buffer, *, language=None, conn_options):
        raise NotImplementedError


def test_segment_stt_has_no_prompt(monkeypatch):
    seen: dict = {}
    inner = _PromptSTT()

    class Fake:
        def __init__(self, **kw) -> None:
            seen.update(kw)

    monkeypatch.setattr(settings, "asr_fix_enabled", True)
    monkeypatch.setattr(settings, "asr_fix_whisper_prompt", "natural")
    monkeypatch.setattr(voice_agent, "AgentSession", Fake)
    monkeypatch.setattr(voice_agent, "build_stt", lambda s, lang: inner)
    monkeypatch.setattr(voice_agent, "build_tts", lambda s, lang: "tts")
    monkeypatch.setattr(voice_agent.silero.VAD, "load", staticmethod(lambda **kw: "vad"))
    _build_orchestrator_session(SessionConfig(interview_id="iv-1", language="vi"))
    assert isinstance(seen["stt"], ProbedSTT) and seen["stt"].wrapped_stt is inner
    assert not isinstance(seen["stt"].wrapped_stt, DualPromptSTT)
    assert list(inspect.signature(_build_orchestrator_session).parameters) == ["config"]


def test_flag_off_builds_no_turn_stt(monkeypatch):
    built: list = []

    def fake_build_stt(s, language=None):
        built.append(_PromptSTT())
        return built[-1]

    monkeypatch.setattr(voice_stt, "build_stt", fake_build_stt)
    monkeypatch.setattr(settings, "asr_fix_enabled", True)
    monkeypatch.setattr(settings, "asr_fix_whisper_prompt", "natural")
    assert Settings.model_fields["stt_whole_turn"].default is True
    monkeypatch.setattr(settings, "stt_whole_turn", False)
    assert voice_stt._build_turn_stt("vi", voice_stt._build_asr_fixer("vi")) is None and built == []

    monkeypatch.setattr(settings, "stt_whole_turn", True)
    # with a fixer and a prompt style: the dual STT (prompt + guard), its own clients, not the session's
    turn = voice_stt._build_turn_stt("vi", voice_stt._build_asr_fixer("vi"), 2.05)
    assert isinstance(turn, TurnTranscriber) and isinstance(turn.stt, DualPromptSTT) and len(built) == 2
    assert abs(turn.stt._window_s - 1.5) < 1e-9  # the session's silence threshold, as the segment dual had
    # no fixer: the plain STT
    turn = voice_stt._build_turn_stt("vi", None)
    assert isinstance(turn, TurnTranscriber) and turn.stt is built[-1] and len(built) == 3
    monkeypatch.setattr(settings, "asr_fix_whisper_prompt", "off")
    turn = voice_stt._build_turn_stt("vi", voice_stt._build_asr_fixer("vi"))
    assert turn.stt is built[-1] and not isinstance(turn.stt, DualPromptSTT)


async def test_close_turn_stt_closes_the_transcriber_and_its_stt(monkeypatch):
    closed: list = []

    class Closing(_PromptSTT):
        async def aclose(self) -> None:
            closed.append("stt")

    hang = asyncio.Event()

    class Hanging(Closing):
        async def _recognize_impl(self, buffer, *, language=None, conn_options):
            await hang.wait()

    turn = TurnTranscriber(Hanging(), language=None, min_segments=1)
    turn.speech_started()
    turn.push(rtc.AudioFrame(data=bytes(320), sample_rate=16000, num_channels=1, samples_per_channel=160))
    turn.speech_ended()
    task = turn._task
    await asyncio.sleep(0)
    await voice_stt._close_turn_stt(turn)
    assert task.cancelled() and closed == ["stt"]
    await voice_stt._close_turn_stt(None)  # nothing built: nothing to do
