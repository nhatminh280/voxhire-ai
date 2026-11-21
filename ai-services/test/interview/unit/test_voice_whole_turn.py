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
from app.agents.interview.voice.turn_client import WholeTurnClient
from app.agents.interview.voice.turn_stt import TurnTranscriber, WholeTurn
from app.asr_fix.dual_stt import DualPromptSTT
from app.asr_fix.fixer import FixResult
from app.config import Settings, settings
from app.contracts import AsrReplacement, AsrSegment
from test.interview.unit.test_turn_stt import ogg_seconds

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
    """Records every call; ``take()`` hands back ``whole`` once (as the real one, it resets), as a turn with no fix."""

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

    def take(self) -> WholeTurn | None:
        self.calls.append("take")
        whole, self.whole = self.whole, None
        return None if whole is None else WholeTurn(whole, whole)

    def reset(self) -> None:
        self.calls.append("reset")

    def discard(self) -> None:
        self.calls.append("discard")

    def use_fix(self, fix) -> None:
        self.calls.append("use_fix")

    async def aclose(self) -> None:
        self.calls.append("aclose")


def _result(raw: str, text: str) -> FixResult:
    reps = [] if text == raw else [AsrReplacement(original="phát a pi", replacement="FastAPI", layer="match",
                                                  score=0.857)]
    return FixResult(text=text, segment=AsrSegment(raw=raw, replacements=reps), suspects=len(reps), llm="off",
                     llm_ms=None, total_ms=7)


class FakeFixer:
    """Swaps "phát a pi" for "FastAPI"; ``gate`` (an Event) holds a fix open, ``in_flight`` counts like the real one;
    ``whole_gate`` holds only the uncounted fixes (the whole turn's, in the transcriber's background run)."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.counted: list[bool] = []
        self.in_flight = 0
        self.gate: asyncio.Event | None = None
        self.whole_gate: asyncio.Event | None = None

    async def fix(self, text, *, question="", earlier=(), count_in_flight=True):
        self.calls.append((text, question, list(earlier)))
        self.counted.append(count_in_flight)
        self.in_flight += count_in_flight
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.whole_gate is not None and not count_in_flight:
                await self.whole_gate.wait()
            return _result(text, text.replace("phát a pi", "FastAPI"))
        finally:
            self.in_flight -= count_in_flight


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


# ---------- audio-driven scripts (the real TurnTranscriber) ----------

def _frame(seconds: float = 0.1) -> rtc.AudioFrame:
    n = int(16000 * seconds)
    return rtc.AudioFrame(data=bytes(n * 2), sample_rate=16000, num_channels=1, samples_per_channel=n)


async def _audio():
    while True:
        yield _frame()


def _script_audio(monkeypatch, items) -> None:
    """``Agent.default.stt_node`` as StreamAdapter drives it: an int pulls that many 100 ms frames of the audio (each one
    reaches the transcriber), a callable is called (the probe moves), anything else is yielded."""
    async def fake_stt_node(agent, audio, model_settings):
        it = audio.__aiter__()
        try:
            for item in items:
                if isinstance(item, int):
                    for _ in range(item):
                        await it.__anext__()
                elif callable(item):
                    item()
                else:
                    yield item
        finally:
            await it.aclose()

    monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))


def _aseg(text: str | None, frames: int = 5) -> list:
    """One VAD segment with its audio, then its FINAL (none for ``None``: the STT came back empty)."""
    return [_ev(_S), frames, _ev(_E)] + ([] if text is None else [_fin(text)])


async def _run_audio(voice) -> list:
    out = [e async for e in voice.stt_node(_audio(), None)]
    await asyncio.sleep(0.05)  # the whole-turn run (STT, then the fix) finishes in the background
    return out


class WholeClient:
    """The whole-turn client: ``text``, or ``<words> <ms of audio it got>`` (the ogg decoded back, to 0.1 s; the words
    LiveKit's turn has, so the commit's guard lets it through), or ``whole:<ms>`` with no words."""

    def __init__(self, text: str | None = None, *, words: str = "") -> None:
        self.text, self.words = text, words
        self.seconds: list[float] = []

    async def transcribe(self, ogg: bytes) -> str:
        self.seconds.append(ogg_seconds(ogg))
        ms = round(self.seconds[-1] * 1000)
        if self.text is not None:
            return self.text
        return f"{self.words} {ms}" if self.words else f"whole:{ms}"


@pytest.fixture(autouse=True)
def _info(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)


def _no_candidate_text(caplog) -> None:
    for record in caplog.records:
        msg = record.getMessage()
        assert "phát a pi" not in msg and "FastAPI" not in msg and "async" not in msg, msg


# ---------- delivery ----------

async def test_whole_turn_text_replaces_the_joined_segments(monkeypatch, caplog):
    _script_audio(monkeypatch, _aseg(SEG1) + [2] + _aseg(SEG2))
    fixer, got = FakeFixer(), []
    voice = _voice(TurnTranscriber(WholeClient(WHOLE)), got, fixer=fixer)
    await _run_audio(voice)
    fixed = _livekit_text(" em dùng FastAPI", SEG2)  # what LiveKit holds: the segments' fixed words, joined
    await _turn(voice, fixed)
    assert fixer.calls[-1] == (WHOLE, "Bạn dùng framework nào?", [])  # the fixer ran on the whole-turn words
    text, asr = got[0]
    assert text == "em dùng FastAPI bằng async ạ"
    assert len(asr) == 1 and asr[0]["raw"] == WHOLE and asr[0]["replacements"][0]["replacement"] == "FastAPI"
    assert [r.getMessage() for r in caplog.records if r.getMessage().startswith("asr fix turn:")] == [
        "asr fix turn: whole, 1 replaced, llm off, 7 ms"]
    # the whole turn's fix has no "asr fix:" line of its own: those stay one per segment (live-session metrics)
    assert len([r for r in caplog.records if r.getMessage().startswith("asr fix:")]) == 2
    _no_candidate_text(caplog)

    # nothing replaced: no audit trail, as for the joined segments
    _script_audio(monkeypatch, _aseg(" xin chào") + _aseg(" anh"))
    got.clear()
    voice = _voice(TurnTranscriber(WholeClient("xin chào anh ạ")), got, fixer=FakeFixer())
    await _run_audio(voice)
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
    assert got[0][0] == WHOLE  # the fake transcriber fixes nothing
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


async def test_flag_off_builds_no_turn_stt(monkeypatch):
    monkeypatch.setattr(settings, "asr_fix_enabled", True)
    monkeypatch.setattr(settings, "asr_fix_whisper_prompt", "natural")
    assert Settings.model_fields["stt_whole_turn"].default is True
    monkeypatch.setattr(settings, "stt_whole_turn", False)
    assert voice_stt._build_turn_stt("vi") is None

    monkeypatch.setattr(settings, "stt_whole_turn", True)
    # its own client (one request per run) on the session STT's endpoint, never the session's STT
    turn = voice_stt._build_turn_stt("vi")
    assert isinstance(turn, TurnTranscriber) and isinstance(turn.client, WholeTurnClient)
    assert (turn.client.model, turn.client.language) == (settings.stt_vi_model, "vi")
    assert voice_stt._whole_turn_client(turn) is turn.client  # layer 1 on: the prompt goes there
    monkeypatch.setattr(settings, "asr_fix_whisper_prompt", "off")
    assert voice_stt._whole_turn_client(turn) is None  # off: no prompt
    assert voice_stt._whole_turn_client(None) is None
    await turn.client.aclose()


async def test_close_turn_stt_closes_the_transcriber_and_its_client(monkeypatch):
    closed: list = []
    hang = asyncio.Event()

    class Hanging(WholeClient):
        async def transcribe(self, ogg):
            await hang.wait()

        async def aclose(self) -> None:
            closed.append("stt")

    turn = TurnTranscriber(Hanging(), min_segments=1)
    turn.speech_started()
    turn.push(rtc.AudioFrame(data=bytes(320), sample_rate=16000, num_channels=1, samples_per_channel=160))
    turn.speech_ended()
    task = turn._task
    await asyncio.sleep(0)
    await voice_stt._close_turn_stt(turn)
    assert task.cancelled() and closed == ["stt"]
    await voice_stt._close_turn_stt(None)  # nothing built: nothing to do


# ---------- final review C1: a segment that never commits must not lead the next whole turn ----------

ANSWER = [0] + _aseg(" em chào anh") + [2] + _aseg(" em là Minh")  # 1.2 s of answer audio
ANSWER_TEXT = "em chào anh em là Minh"


@pytest.mark.parametrize("probe", [True, False], ids=["probe", "no_probe"])
async def test_a_cough_that_came_back_empty_does_not_lead_the_next_turn(monkeypatch, probe):
    """Cough, its STT returns nothing (no FINAL, no commit), 3 s of silence, then a two-segment answer: the whole turn
    hears the answer and a 1 s lead-in only. With the probe the cough is let go as soon as its result is known; without
    it, at the next START."""
    stt_, got = WholeClient(words=ANSWER_TEXT), []
    _script_audio(monkeypatch, _aseg(None) + [30] + ANSWER)
    voice = _voice(TurnTranscriber(stt_), got, segment_stt=FakeProbe() if probe else None)
    await _run_audio(voice)
    await _turn(voice, ANSWER_TEXT)
    assert stt_.seconds == [2.2]  # 1.0 s lead-in + 1.2 s of answer; 4.7 s with the cough and the silence
    assert got == [(f"{ANSWER_TEXT} 2200", "no-asr")]


async def test_a_dropped_invented_segment_does_not_lead_the_next_turn(monkeypatch, caplog):
    stt_, got = WholeClient(words=ANSWER_TEXT), []
    _script_audio(monkeypatch, _aseg(" Cảm ơn các bạn đã theo dõi.") + [30] + ANSWER)
    voice = _voice(TurnTranscriber(stt_), got, segment_stt=FakeProbe())
    await _run_audio(voice)
    await _turn(voice, ANSWER_TEXT)
    assert any(r.getMessage().startswith("dropped a hallucinated STT transcript") for r in caplog.records)
    assert stt_.seconds == [2.2]
    assert got == [(f"{ANSWER_TEXT} 2200", "no-asr")]


@pytest.mark.parametrize("probe", [True, False], ids=["probe", "no_probe"])
async def test_an_empty_segment_inside_a_turn_with_words_stays(monkeypatch, probe):
    """A cough between two kept segments is part of the open turn: nothing is dropped."""
    stt_, got = WholeClient(words=ANSWER_TEXT), []
    _script_audio(monkeypatch, _aseg(" em chào anh") + [2] + _aseg(None, 3) + [2] + _aseg(" em là Minh"))
    turn = TurnTranscriber(stt_)
    voice = _voice(turn, got, segment_stt=FakeProbe() if probe else None)
    await _run_audio(voice)
    await _turn(voice, ANSWER_TEXT)
    assert stt_.seconds[-1] == 1.7
    assert got == [(f"{ANSWER_TEXT} 1700", "no-asr")]


async def test_an_empty_segment_after_a_reset_drops_nothing_of_the_new_buffer(monkeypatch):
    """The empty segment ended before the take: its audio went with the old buffer, the new one is left alone."""
    fake = FakeTurnStt()
    _script_audio(monkeypatch, _aseg(None) + [2, _ev(_S)])
    voice = _voice(fake, [])
    gen = voice.stt_node(_audio(), None)
    await gen.__anext__()  # START
    await gen.__anext__()  # END: no FINAL will come
    await _turn(voice, "")  # LiveKit commits nothing: take() resets (a new buffer)
    fake.calls.clear()
    _ = [e async for e in gen]  # the next START shows the segment was empty
    assert fake.calls == ["push", "push", "start"]


# ---------- final review I2: the fix runs in the whole-turn run, never on the commit path ----------

async def test_the_whole_turn_fix_runs_before_the_commit(monkeypatch, caplog):
    _script_audio(monkeypatch, _aseg(SEG1) + [2] + _aseg(SEG2))
    fixer, got = FakeFixer(), []
    voice = _voice(TurnTranscriber(WholeClient(WHOLE)), got, fixer=fixer)
    await _run_audio(voice)
    assert fixer.calls[-1][0] == WHOLE and fixer.counted == [True, True, False]  # the whole fix is not "in flight"
    n = len(fixer.calls)
    fixer.gate = asyncio.Event()  # any fix awaited from here on would hang the turn
    await _turn(voice, _livekit_text(" em dùng FastAPI", SEG2))
    assert len(fixer.calls) == n
    assert got[0][0] == "em dùng FastAPI bằng async ạ"


async def test_a_slow_whole_turn_fix_falls_back(monkeypatch, caplog):
    _script_audio(monkeypatch, _aseg(SEG1) + [2] + _aseg(SEG2))
    fixer, got = FakeFixer(), []
    fixer.whole_gate = asyncio.Event()  # the whole turn's fix hangs; the segments' fixes do not
    voice = _voice(TurnTranscriber(WholeClient(WHOLE)), got, fixer=fixer)
    await _run_audio(voice)
    fixed = _livekit_text(" em dùng FastAPI", SEG2)
    await _turn(voice, fixed)
    text, asr = got[0]
    assert text == fixed and len(asr) == 2  # the joined segments, as without the whole turn
    assert any(r.getMessage() == "turn stt: fallback (late_fix)" for r in caplog.records)


# ---------- final review I4: one long segment gets the whole-turn STT too ----------

async def test_one_long_segment_uses_the_whole_turn(monkeypatch, caplog):
    stt_, got = WholeClient(words="em chào anh"), []
    _script_audio(monkeypatch, _aseg(" em chào anh", 50))
    voice = _voice(TurnTranscriber(stt_), got)
    await _run_audio(voice)
    await _turn(voice, "em chào anh")
    assert got == [("em chào anh 5000", "no-asr")]

    _script_audio(monkeypatch, _aseg(" em là Minh", 20))
    await _run_audio(voice)
    await _turn(voice, "em là Minh")
    assert got[-1] == ("em là Minh", "no-asr")
    assert any(r.getMessage() == "turn stt: fallback (single)" for r in caplog.records)


async def test_with_the_probe_an_empty_result_is_let_go_before_the_next_start(monkeypatch):
    """No waiting for the next START (which may come after more than ``MAX_TURN_AUDIO_S`` of silence): the first frame
    after the empty result lets the buffer go; while the request runs, nothing happens."""
    probe, fake = FakeProbe(in_flight=1), FakeTurnStt()
    _script_audio(monkeypatch, _aseg(None, 1) + [1, lambda: setattr(probe, "in_flight", 0), 2, _ev(_S)])
    voice = _voice(fake, [], segment_stt=probe)
    await _run_audio(voice)
    assert fake.calls == ["start", "push", "end", "push", "push", "discard", "push", "start"]


class _Clock:
    """``time.monotonic`` of the voice agent only (the event loop keeps the real one)."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def after(self, seconds: float):
        def step() -> None:
            self.now += seconds
        return step


@pytest.mark.parametrize("wait_s, used", [(1.6, False), (0.3, True)], ids=["slow_request", "quick_drop"])
async def test_a_late_let_go_of_an_empty_segment_refuses_the_next_buffer(monkeypatch, caplog, wait_s, used):
    """Re-review: StreamAdapter holds the next START until the cough's request returns. When it returns late, the
    answer may have begun more than the kept lead-in earlier: the next buffer misses its onset and is never used. A
    quick empty result (the lead-in still covers any speech since) keeps the whole turn."""
    clock, probe = _Clock(), FakeProbe()
    monkeypatch.setattr(voice_agent, "time", SimpleNamespace(monotonic=clock))
    stt_, got = WholeClient(words=ANSWER_TEXT), []
    _script_audio(monkeypatch, [_ev(_S), 5, lambda: setattr(probe, "in_flight", 1), _ev(_E),
                                clock.after(wait_s), 15, lambda: setattr(probe, "in_flight", 0), 1]
                  + ANSWER[1:])
    voice = _voice(TurnTranscriber(stt_), got, segment_stt=probe)
    await _run_audio(voice)
    await _turn(voice, ANSWER_TEXT)
    if used:
        assert got == [(f"{ANSWER_TEXT} 2200", "no-asr")]
    else:
        assert got == [(ANSWER_TEXT, "no-asr")]  # LiveKit's complete words, not the clipped whole turn
        assert any(r.getMessage() == "turn stt: whole not used (late_start)" for r in caplog.records)


# ---------- Task 5: the dual's guard runs at the commit, against LiveKit's own segment words ----------

GUARD_TURN = ["em chào anh", "em là Minh năm nay hai mươi tuổi"]  # 10 words, LiveKit's two segments


@pytest.mark.parametrize("whole, reason", [
    ("Trong buổi phỏng vấn, ứng viên nói về em chào anh em là Minh năm nay", "echo"),  # the prompt read back
    ("em chào anh em là Minh", "short"),  # 6 < 0.8 x 10: words lost
    ("em chào anh em là Minh năm nay hai mươi tuổi " * 2, "long"),  # 20 > 1.5 x 10: words made up
], ids=["echo", "short", "long"])
async def test_a_broken_whole_turn_falls_back_at_the_commit(monkeypatch, caplog, whole, reason):
    _script(monkeypatch, _seg(" " + GUARD_TURN[0]) + _seg(" " + GUARD_TURN[1]))
    got: list = []
    voice = _voice(FakeTurnStt(whole), got)
    await _run(voice)
    await _turn(voice, _livekit_text(*GUARD_TURN))
    assert got == [(_livekit_text(*GUARD_TURN), "no-asr")]
    assert [r.getMessage() for r in caplog.records if r.getMessage().startswith("turn stt: fallback")] == [
        f"turn stt: fallback (guard_{reason})"]
    assert voice.undelivered_finals() == 0
    _no_candidate_text(caplog)
    assert not any("Minh" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("whole", [
    "em chào anh em là Minh năm nay hai mươi tuổi ạ",  # 11 words
    "em chào anh em là Minh năm nay hai",  # 9 words: at 0.8 x 10 not yet short
    " ".join(["từ"] * 15),  # 1.5 x 10: not yet long
])
async def test_a_whole_turn_within_the_guard_is_used(monkeypatch, caplog, whole):
    _script(monkeypatch, _seg(" " + GUARD_TURN[0]) + _seg(" " + GUARD_TURN[1]))
    got: list = []
    voice = _voice(FakeTurnStt(whole), got)
    await _run(voice)
    await _turn(voice, _livekit_text(*GUARD_TURN))
    assert got == [(whole, "no-asr")]
    assert not any("guard" in r.getMessage() for r in caplog.records)


async def test_the_guard_compares_with_the_segments_raw_words_not_the_fixed_ones(monkeypatch, caplog):
    """The fixer turns " phát a pi" (3 words) into "FastAPI" (1): against LiveKit's fixed text (5 words) the whole turn
    (8 words) would read as "long"; against the segments' raw words (7) it is fine."""
    _script(monkeypatch, _seg(SEG1) + _seg(SEG2))
    got: list = []
    voice = _voice(FakeTurnStt(WHOLE), got, fixer=FakeFixer())
    await _run(voice)
    await _turn(voice, _livekit_text(" em dùng FastAPI", SEG2))
    assert got[0][0] == WHOLE
    assert not any("guard" in r.getMessage() for r in caplog.records)


async def test_the_guard_never_awaits(monkeypatch):
    """The guard is plain code on the commit path: on_user_turn_completed hands the turn on without yielding."""
    _script(monkeypatch, _seg(" " + GUARD_TURN[0]) + _seg(" " + GUARD_TURN[1]))
    got: list = []
    voice = _voice(FakeTurnStt("em chào anh"), got)
    await _run(voice)
    coro = voice.on_user_turn_completed(None, SimpleNamespace(text_content=_livekit_text(*GUARD_TURN)))
    with pytest.raises(StopIteration):
        coro.send(None)  # done in one step: nothing awaited
    await asyncio.wait_for(asyncio.gather(*list(voice._tasks)), WAIT)
    assert got == [(_livekit_text(*GUARD_TURN), "no-asr")]


# ---------- report STT: every committed turn gets a ref; its own segments' audio goes to AssemblyAI ----------

def _afr(seconds: float = 0.5, rate: int = 16000) -> rtc.AudioFrame:
    """One segment's audio as the probe keeps it (``combine_audio_frames`` of the request's buffer)."""
    n = round(rate * seconds)
    return rtc.AudioFrame(data=bytes(n * 2), sample_rate=rate, num_channels=1, samples_per_channel=n)


class AudioProbe(FakeProbe):
    """``FakeProbe`` that also hands out each result's audio once, as ``(frame, the text that result returned)``
    (``audios``: result number -> that pair) and records the numbers popped; ``keep_audio`` as the agent sets it."""

    def __init__(self, audios: dict | None = None, **kw) -> None:
        super().__init__(**kw)
        self.audios = dict(audios or {})
        self.keep_audio = False
        self.pops: list[int] = []

    def pop_audio(self, n: int):
        self.pops.append(n)
        return self.audios.pop(n, None)


class FakeReport:
    """The ``ReportTranscriber`` as the agent sees it: ``submit`` records; ``block`` makes it raise (a submit that ran
    on the commit path would then break the turn)."""

    def __init__(self, block: bool = False) -> None:
        self.submitted: list[tuple[str, list]] = []
        self.block = block

    def submit(self, ref: str, frames: list) -> None:
        self.submitted.append((ref, frames))
        if self.block:
            raise AssertionError("submit ran on the commit path")


def _rvoice(turn_stt, got, report, **kw):
    """A voice agent with the report STT on (refs ``job1-t<n>``); ``got`` holds ``(text, asr, ref)``."""
    from app.agents.interview.voice.report_stt import TurnRefs

    async def on_turn(text, asr="no-asr", ref=None):
        got.append((text, asr, ref))

    return OrchestratorVoiceAgent(on_turn, last_question=lambda: "", turn_stt=turn_stt, report_stt=report,
                                  turn_refs=TurnRefs("job1"), **kw)


def _report_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("report stt:")]


A1, A2, A3 = _afr(0.5), _afr(0.7), _afr(0.9)
HALLU = " Hãy đăng ký kênh để ủng hộ mình nhé!"  # a FINAL the stt_node drops as invented


async def test_turn_submits_its_finals_audio_in_order(monkeypatch, caplog):
    _script(monkeypatch, _seg(SEG1) + _seg(SEG2))
    got, report = [], FakeReport()
    probe = AudioProbe({1: (A1, SEG1), 2: (A2, SEG2)})
    turn_stt = FakeTurnStt(WHOLE)
    voice = _rvoice(turn_stt, got, report, segment_stt=probe)
    assert probe.keep_audio is True  # the report STT is on: the probe keeps each segment's audio
    await _run(voice)
    await _turn(voice, _livekit_text(SEG1, SEG2))
    assert got == [(WHOLE, "no-asr", "job1-t1")]  # the whole-turn words go on, with the turn's ref
    assert report.submitted == [("job1-t1", [A1, A2])]  # the audio of the turn's own FINALs, in order
    # the next turn: the next ref, its own audio
    _script(monkeypatch, _seg(" xin chào") + _seg(" anh"))
    probe.audios, probe.finals_out = {3: (A3, " xin chào"), 4: (A1, " anh")}, 2  # the probe counted the first stream's two results
    turn_stt.whole = "xin chào anh ạ"
    await _run(voice)
    await _turn(voice, "xin chào anh")
    assert got[-1] == ("xin chào anh ạ", "no-asr", "job1-t2")
    assert report.submitted[-1] == ("job1-t2", [A3, A1])
    assert probe.pops == [1, 2, 3, 4]
    assert _report_lines(caplog) == []  # a submitted turn logs nothing here (the transcriber logs its outcome)


async def test_with_the_fixer_the_ref_goes_with_the_asr_trail(monkeypatch):
    _script(monkeypatch, _seg(SEG1) + _seg(SEG2))
    got, report = [], FakeReport()
    voice = _rvoice(FakeTurnStt(None), got, report, fixer=FakeFixer(), segment_stt=AudioProbe({1: (A1, SEG1), 2: (A2, SEG2)}))
    await _run(voice)
    fixed = _livekit_text(" em dùng FastAPI", SEG2)
    await _turn(voice, fixed)
    text, asr, ref = got[0]
    assert text == fixed and len(asr) == 2 and ref == "job1-t1"
    assert report.submitted == [("job1-t1", [A1, A2])]


async def test_the_finals_number_is_taken_before_its_fix(monkeypatch):
    """The FINAL's number is read before the fix is awaited: a FINAL of a later stream counted meanwhile (the probe
    moves on) does not shift it."""
    _script(monkeypatch, _seg(SEG1))
    got, report = [], FakeReport()
    fixer = FakeFixer()
    fixer.gate = asyncio.Event()
    probe = AudioProbe({1: (A1, SEG1), 2: (A2, " x")})
    voice = _rvoice(FakeTurnStt(None), got, report, fixer=fixer, segment_stt=probe)
    run = asyncio.create_task(_run(voice))
    await asyncio.sleep(0.01)
    assert probe.pops == [1]  # popped as the FINAL arrived, before its fix
    fixer.gate.set()
    await asyncio.wait_for(run, WAIT)
    await _turn(voice, "em dùng FastAPI")
    assert report.submitted == [("job1-t1", [A1])]


async def test_turn_committed_while_next_words_on_way_still_submitted(monkeypatch, caplog):
    """Live m-stt5b: the candidate paused mid-answer, LiveKit committed the turn while the next segment's request was
    still running (formerly ``pending``, skipped). Each turn now sends the audio of its own FINALs."""
    _script(monkeypatch, _seg(" em chào anh") + [_ev(_S), _ev(_E), _fin(" em là Minh")])
    got, report = [], FakeReport()
    probe = AudioProbe({1: (A1, " em chào anh"), 2: (A2, " em là Minh")})
    voice = _rvoice(FakeTurnStt("em chào anh em là Minh"), got, report, segment_stt=probe)
    gen = voice.stt_node(None, None)
    for _ in range(5):
        await gen.__anext__()
    probe.in_flight = 1  # the last segment's words are on their way
    await _turn(voice, "em chào anh")
    assert got == [("em chào anh", "no-asr", "job1-t1")]
    assert report.submitted == [("job1-t1", [A1])]
    assert "turn stt: whole not used (pending)" in [r.getMessage() for r in caplog.records]  # unchanged
    probe.in_flight, probe.finals_out = 0, 2
    _ = [e async for e in gen]  # segment 2's FINAL arrives: the next turn
    await _turn(voice, "em là Minh")
    assert got[-1] == ("em là Minh", "no-asr", "job1-t2")
    assert report.submitted[-1] == ("job1-t2", [A2])
    assert _report_lines(caplog) == []


async def test_late_start_buffer_turn_still_submitted(monkeypatch, caplog):
    turn_stt = FakeTurnStt("em chào anh")
    probe = AudioProbe({1: (A1, " em chào anh"), 2: (A2, " em là Minh"), 3: (A3, " năm nay hai mươi")})
    _script(monkeypatch, _seg(" em chào anh") + [_ev(_S), _ev(_E)] + _seg(" em là Minh") + _seg(" năm nay hai mươi"))
    got, report = [], FakeReport()
    voice = _rvoice(turn_stt, got, report, segment_stt=probe)
    gen = voice.stt_node(None, None)
    for _ in range(5):
        await gen.__anext__()
    probe.in_flight, probe.finals_out = 1, 1
    await _turn(voice, "em chào anh")  # pending
    probe.in_flight, probe.finals_out = 0, 3  # the empty segment counted nothing
    _ = [e async for e in gen]
    turn_stt.whole = "em là Minh năm nay hai mươi"
    await _turn(voice, "em là Minh năm nay hai mươi")  # its whole-turn buffer began while words were on their way
    assert [g[2] for g in got] == ["job1-t1", "job1-t2"]
    assert report.submitted == [("job1-t1", [A1]), ("job1-t2", [A2, A3])]
    assert "turn stt: whole not used (late_start)" in [r.getMessage() for r in caplog.records]  # unchanged
    assert _report_lines(caplog) == []


async def test_a_turn_taken_while_the_candidate_speaks_again_is_submitted(monkeypatch, caplog):
    """A VAD segment is open as the turn is taken (formerly ``speaking``): the next utterance's audio is not in the
    turn's own segments, so its audio goes."""
    _script(monkeypatch, _seg(" em chào anh") + [_ev(_S)])
    got, report = [], FakeReport()
    voice = _rvoice(FakeTurnStt(None), got, report, segment_stt=AudioProbe({1: (A1, " em chào anh")}))
    gen = voice.stt_node(None, None)
    for _ in range(4):  # START, END, FINAL, then the next START: a segment is open
        await gen.__anext__()
    assert voice._speech_open_at is not None
    await _turn(voice, "em chào anh")
    assert got == [("em chào anh", "no-asr", "job1-t1")] and report.submitted == [("job1-t1", [A1])]
    assert _report_lines(caplog) == []
    await gen.aclose()


async def test_a_final_held_for_the_next_turn_goes_with_it(monkeypatch, caplog):
    """Formerly ``split`` (the second FINAL's audio was in this turn's buffer): each turn now has its own audio."""
    _script(monkeypatch, _seg(" em chào anh") + _seg(" em là Minh"))
    got, report = [], FakeReport()
    voice = _rvoice(FakeTurnStt(None), got, report, segment_stt=AudioProbe({1: (A1, " em chào anh"), 2: (A2, " em là Minh")}))
    await _run(voice)
    await _turn(voice, "em chào anh")
    await _turn(voice, "em là Minh")
    assert report.submitted == [("job1-t1", [A1]), ("job1-t2", [A2])]
    assert _report_lines(caplog) == []


async def test_a_turn_with_a_final_from_an_earlier_buffer_is_submitted(monkeypatch, caplog):
    """Formerly ``other_turn`` (one FINAL's audio went to an earlier whole-turn buffer): the FINALs carry their own."""
    _script(monkeypatch, _seg(" chuyện cũ"))
    got, report = [], FakeReport()
    voice = _rvoice(FakeTurnStt(None), got, report, segment_stt=AudioProbe({1: (A1, " chuyện cũ"), 2: (A2, " em chào anh"), 3: (A3, " em là Minh")}))
    await _run(voice)
    await _turn(voice, "")  # LiveKit committed nothing: no ref, nothing to send
    assert got == [("", "no-asr", None)] and report.submitted == []
    _script(monkeypatch, _seg(" em chào anh") + _seg(" em là Minh"))
    voice._segment_stt.finals_out = 1
    await _run(voice)
    await _turn(voice, "chuyện cũ em chào anh em là Minh")
    assert got[-1] == ("chuyện cũ em chào anh em là Minh", "no-asr", "job1-t1")
    assert report.submitted == [("job1-t1", [A1, A2, A3])]
    assert _report_lines(caplog) == []


async def test_hallucinated_final_audio_not_attached_to_next(monkeypatch, caplog):
    _script(monkeypatch, _seg(HALLU) + _seg(" em chào anh"))
    got, report = [], FakeReport()
    probe = AudioProbe({1: (A1, HALLU), 2: (A2, " em chào anh")})
    voice = _rvoice(FakeTurnStt(None), got, report, segment_stt=probe)
    await _run(voice)
    await _turn(voice, "em chào anh")
    assert probe.pops == [1, 2]  # the dropped FINAL's audio was taken and discarded
    assert report.submitted == [("job1-t1", [A2])]



async def test_pop_with_mismatched_text_gives_no_audio(monkeypatch, caplog):
    """The numbering drifted (the probe's result 1 is another segment's): its text differs from the FINAL's, even at
    the same length, so the FINAL gets no audio and the turn is skipped, never sent with another segment's audio."""
    _script(monkeypatch, _seg(" em chào anh") + _seg(" em là Minh"))
    got, report = [], FakeReport()
    other = " em chào chị"  # another segment's words, exactly as long
    assert len(other) == len(" em chào anh")
    probe = AudioProbe({1: (A1, other), 2: (A2, " em là Minh")})
    voice = _rvoice(FakeTurnStt(None), got, report, segment_stt=probe)
    await _run(voice)
    assert [h.audio for h in voice._held] == [None, A2]
    await _turn(voice, "em chào anh em là Minh")
    assert got == [("em chào anh em là Minh", "no-asr", "job1-t1")] and report.submitted == []
    assert _report_lines(caplog) == ["report stt: audio mismatch", "report stt: skipped (no_audio)"]
    _no_candidate_text(caplog)
    assert not any("Minh" in r.getMessage() or "chị" in r.getMessage() for r in caplog.records)


async def test_real_probe_numbering_matches_agent(monkeypatch):
    """Contract: a real ``ProbedSTT`` (scripted inner STT, an empty result and an invented one among them), driven as
    StreamAdapter drives it (one ``recognize`` per segment, only results with words forwarded as FINALs), over two
    streams: each kept FINAL carries its own segment's audio, numbered by the agent's ``_results_base +
    _finals_seen + 1``."""
    from test.interview.unit.test_stt_probe import SeqSTT

    def stream(probe, segments):
        async def fake_stt_node(agent, audio, model_settings):
            for _text, seconds in segments:
                yield _ev(_S)
                yield _ev(_E)
                ev = await probe.recognize(_afr(seconds))
                if ev.alternatives and ev.alternatives[0].text:  # StreamAdapter drops an empty result
                    yield ev

        monkeypatch.setattr(Agent, "default", SimpleNamespace(stt_node=fake_stt_node))

    first = [(" em chào anh", 0.5), ("", 0.3), (HALLU, 0.4), (" em là Minh", 0.7)]
    second = [("", 0.2), (" năm nay", 0.9), (" hai mươi", 1.1)]
    probe = ProbedSTT(SeqSTT(*[t for t, _ in first + second]))
    got, report = [], FakeReport()
    voice = _rvoice(FakeTurnStt(None), got, report, segment_stt=probe)
    assert probe.keep_audio is True
    stream(probe, first)
    await _run(voice)
    assert [h.audio.samples_per_channel for h in voice._held] == [8000, 11200]  # 0.5 s and 0.7 s, not the 0.4 s
    await _turn(voice, "em chào anh em là Minh")
    stream(probe, second)  # a new stream: _results_base lines the counts up again
    await _run(voice)
    await _turn(voice, "năm nay hai mươi")
    assert [(ref, [f.samples_per_channel for f in frames]) for ref, frames in report.submitted] == [
        ("job1-t1", [8000, 11200]), ("job1-t2", [14400, 17600])]

async def test_not_exact_run_skipped_split(monkeypatch, caplog):
    """LiveKit's text is not an ordered run of the FINALs (a G2 commit with interim words): the turn may hold words
    whose audio is not among the FINALs taken."""
    _script(monkeypatch, _seg(" em chào anh") + _seg(" em là Minh"))
    got, report = [], FakeReport()
    voice = _rvoice(FakeTurnStt(None), got, report, segment_stt=AudioProbe({1: (A1, " em chào anh"), 2: (A2, " em là Minh")}))
    await _run(voice)
    await _turn(voice, "em chào anh à em là Minh")
    assert got == [("em chào anh à em là Minh", "no-asr", "job1-t1")] and report.submitted == []
    assert _report_lines(caplog) == ["report stt: skipped (split)"]


async def test_final_without_audio_skipped_no_audio(monkeypatch, caplog):
    _script(monkeypatch, _seg(" em chào anh") + _seg(" em là Minh"))
    got, report = [], FakeReport()
    voice = _rvoice(FakeTurnStt(None), got, report, segment_stt=AudioProbe({1: (A1, " em chào anh")}))  # none kept for result 2
    await _run(voice)
    await _turn(voice, "em chào anh em là Minh")
    assert got == [("em chào anh em là Minh", "no-asr", "job1-t1")] and report.submitted == []
    assert _report_lines(caplog) == ["report stt: skipped (no_audio)"]


async def test_turn_over_90s_skipped_long(monkeypatch, caplog):
    from app.agents.interview.voice.report_stt import MAX_REPORT_AUDIO_S

    assert MAX_REPORT_AUDIO_S == 90.0
    _script(monkeypatch, _seg(" em chào anh") + _seg(" em là Minh"))
    got, report = [], FakeReport()
    long1, long2 = _afr(50.0, 8000), _afr(40.5, 8000)
    voice = _rvoice(FakeTurnStt(None), got, report, segment_stt=AudioProbe({1: (long1, " em chào anh"), 2: (long2, " em là Minh")}))
    await _run(voice)
    await _turn(voice, "em chào anh em là Minh")
    assert got == [("em chào anh em là Minh", "no-asr", "job1-t1")] and report.submitted == []
    assert _report_lines(caplog) == ["report stt: skipped (long)"]
    # exactly 90 s still goes
    _script(monkeypatch, _seg(" xin chào") + _seg(" anh"))
    voice._segment_stt.audios = {3: (_afr(50.0, 8000), " xin chào"), 4: (_afr(40.0, 8000), " anh")}
    voice._segment_stt.finals_out = 2
    await _run(voice)
    await _turn(voice, "xin chào anh")
    assert [r for r, _ in report.submitted] == ["job1-t2"]


async def test_turn_without_finals_skipped_no_finals(monkeypatch, caplog):
    """LiveKit commits words the agent holds no FINAL for (they expired, were cleared): no audio is tied to them."""
    _script(monkeypatch, _seg(" em chào anh"))
    got, report = [], FakeReport()
    voice = _rvoice(FakeTurnStt(None), got, report, segment_stt=AudioProbe({1: (A1, " em chào anh")}))
    await _run(voice)
    voice.clear_undelivered()  # the held FINAL is forgotten
    await _turn(voice, "em chào anh")
    assert got == [("em chào anh", "no-asr", "job1-t1")] and report.submitted == []
    assert _report_lines(caplog) == ["report stt: skipped (no_finals)"]


async def test_hallucinated_turn_has_no_ref_and_submits_nothing(monkeypatch, caplog):
    _script(monkeypatch, _seg(" Cảm ơn các bạn") + _seg(" đã theo dõi."))
    got, report = [], FakeReport()
    voice = _rvoice(FakeTurnStt(None), got, report, segment_stt=AudioProbe({1: (A1, " Cảm ơn các bạn"), 2: (A2, " đã theo dõi.")}))
    await _run(voice)
    await _turn(voice, "Cảm ơn các bạn đã theo dõi.")
    assert got == [] and report.submitted == []  # a dropped (invented) turn reaches nobody


async def test_turn_commit_does_not_await_report_stt(monkeypatch):
    """The submit runs after the turn has been handed on: a submit that would break the commit is never reached inside
    on_user_turn_completed, which finishes in one step."""
    _script(monkeypatch, _seg(" " + GUARD_TURN[0]) + _seg(" " + GUARD_TURN[1]))
    got, report = [], FakeReport(block=True)
    voice = _rvoice(FakeTurnStt(None), got, report, segment_stt=AudioProbe({1: (A1, " " + GUARD_TURN[0]), 2: (A2, " " + GUARD_TURN[1])}))
    await _run(voice)
    coro = voice.on_user_turn_completed(None, SimpleNamespace(text_content=_livekit_text(*GUARD_TURN)))
    with pytest.raises(StopIteration):
        coro.send(None)  # done in one step: nothing awaited
    assert report.submitted == []  # not on the commit path
    await asyncio.sleep(0)  # the turn's own task runs first, then the submit
    await asyncio.wait_for(asyncio.gather(*list(voice._tasks)), WAIT)
    assert got == [(_livekit_text(*GUARD_TURN), "no-asr", "job1-t1")]
    assert report.submitted == [("job1-t1", [A1, A2])]  # the blocking submit raised: caught


async def test_report_off_sends_no_ref(monkeypatch):
    """Without the report STT the agent is exactly as before: no ref, ``on_turn`` with its old arguments."""
    _script(monkeypatch, _seg(SEG1) + _seg(SEG2))
    got: list = []
    voice = _voice(FakeTurnStt(WHOLE), got)
    await _run(voice)
    await _turn(voice, _livekit_text(SEG1, SEG2))
    assert got == [(WHOLE, "no-asr")]


async def test_report_off_probe_keeps_nothing(monkeypatch):
    _script(monkeypatch, _seg(SEG1) + _seg(SEG2))
    got: list = []
    probe = AudioProbe({1: (A1, SEG1), 2: (A2, SEG2)})
    voice = _voice(FakeTurnStt(None), got, segment_stt=probe)
    await _run(voice)
    assert probe.keep_audio is False and probe.pops == []
    assert [h.audio for h in voice._held] == [None, None]
    await _turn(voice, _livekit_text(SEG1, SEG2))
    assert got == [(_livekit_text(SEG1, SEG2), "no-asr")] and probe.pops == []
