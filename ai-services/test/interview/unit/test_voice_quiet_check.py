"""The quiet check in the Orchestrator voice agent: a region of sound the VAD missed is transcribed once and delivered.

``QuietTranscriber`` is a fake (no network); ``Agent.default.stt_node`` is scripted like in ``test_voice_whole_turn``.
Frames carry real energy (``make_frame``), the QuietCheck is the real one; time is ``time.monotonic`` (frames arrive at
once, so only the energy logic is exercised).
"""
import asyncio
import logging
from types import SimpleNamespace

from livekit import rtc
from livekit.agents import Agent, stt

from app.agents.interview.voice.agent import OrchestratorVoiceAgent
from app.agents.interview.voice.quiet_stt import QuietResult, QuietTranscriber
from app.config import Settings
from test.interview.unit.test_quiet_check import make_frame
from test.interview.unit.test_voice_whole_turn import FakeProbe, FakeTurnStt, _ev, _fin

LOGGER = "interview-agent"
_S, _E = stt.SpeechEventType.START_OF_SPEECH, stt.SpeechEventType.END_OF_SPEECH
SILENT, LOUD = -90.0, -30.0
GOOD = QuietResult("Em không rõ", -0.4, 0.1)
# 1.2 s of listening (the floor), 0.6 s of sound, 1.4 s of quiet (> END_QUIET_S): one region comes back at the end
QUIET_ANSWER = [(SILENT, 120), (LOUD, 60), (SILENT, 140)]


class FakeQuiet:
    """Stands in for ``QuietTranscriber``: records its calls; ``gate`` holds the request open; ``on_call`` runs first."""

    def __init__(self, result: QuietResult | Exception = GOOD, *, gate: asyncio.Event | None = None,
                 on_call=None) -> None:
        self.result, self.gate, self.on_call = result, gate, on_call
        self.calls: list[list[rtc.AudioFrame]] = []

    async def transcribe(self, frames):
        self.calls.append(frames)
        if self.on_call is not None:
            self.on_call()
        if self.gate is not None:
            await self.gate.wait()
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    async def aclose(self) -> None:
        pass


async def _audio(parts):
    phase = 0
    for db, n in parts:
        for _ in range(n):
            frame = make_frame(db, phase, sr=48000)
            phase += frame.samples_per_channel
            yield frame


def _script(monkeypatch, items) -> None:
    """``Agent.default.stt_node`` as StreamAdapter drives it: an int pulls that many frames, a callable is called,
    anything else is yielded."""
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


def _voice(got, quiet, **kw) -> OrchestratorVoiceAgent:
    async def on_turn(text, asr="no-asr"):
        got.append(text)

    return OrchestratorVoiceAgent(on_turn, quiet_stt=quiet, **kw)


async def _run(voice, parts, items) -> None:
    async for _ in voice.stt_node(_audio(parts), None):
        pass
    await asyncio.sleep(0.05)  # the quiet check runs in its own task
    while voice._tasks:
        await asyncio.wait_for(asyncio.gather(*list(voice._tasks)), 2.0)


def _outcomes(caplog) -> list[str]:
    """The ``quiet check: <outcome> after ...`` lines' outcomes."""
    out = []
    for r in caplog.records:
        msg = r.getMessage()
        if msg.startswith("quiet check: ") and " after " in msg:
            out.append(msg.split()[2])
    return out


def _quiet_answer_items() -> list:
    return [sum(n for _, n in QUIET_ANSWER)]


async def test_quiet_region_delivers_turn(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    got, quiet = [], FakeQuiet()
    _script(monkeypatch, _quiet_answer_items())
    await _run(_voice(got, quiet), QUIET_ANSWER, None)
    assert got == ["Em không rõ"]
    assert len(quiet.calls) == 1 and quiet.calls[0]
    assert _outcomes(caplog) == ["ok"]
    assert not any("không rõ" in r.getMessage() for r in caplog.records)  # no words in the log


async def test_normal_turn_no_quiet_stt_call(monkeypatch):
    got, quiet = [], FakeQuiet()
    _script(monkeypatch, [120, _ev(_S), 60, _ev(_E), 140])
    await _run(_voice(got, quiet), QUIET_ANSWER, None)
    assert quiet.calls == [] and got == []


async def test_hallucinated_quiet_result_dropped(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    got, quiet = [], FakeQuiet(QuietResult("Hãy đăng ký kênh để ủng hộ", -0.3, 0.1))
    _script(monkeypatch, _quiet_answer_items())
    await _run(_voice(got, quiet), QUIET_ANSWER, None)
    assert got == [] and len(quiet.calls) == 1
    assert _outcomes(caplog) == ["hallucination"]


async def test_unsure_quiet_result_dropped(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    for result in (QuietResult("Em không rõ", -1.0, 0.1), QuietResult("Em không rõ", -0.3, 0.7)):
        caplog.clear()
        got, quiet = [], FakeQuiet(result)
        _script(monkeypatch, _quiet_answer_items())
        await _run(_voice(got, quiet), QUIET_ANSWER, None)
        assert got == [] and _outcomes(caplog) == ["unsure"]


async def test_filler_quiet_result_dropped(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    got, quiet = [], FakeQuiet(QuietResult("à à", -0.3, 0.1))
    _script(monkeypatch, _quiet_answer_items())
    await _run(_voice(got, quiet), QUIET_ANSWER, None)
    assert got == [] and _outcomes(caplog) == ["filler"]


async def test_empty_and_error_outcomes(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    for result, outcome in ((QuietResult("", 0.0, 1.0), "empty"), (RuntimeError("boom"), "error")):
        caplog.clear()
        got, quiet = [], FakeQuiet(result)
        _script(monkeypatch, _quiet_answer_items())
        await _run(_voice(got, quiet), QUIET_ANSWER, None)
        assert got == [] and _outcomes(caplog) == [outcome]


async def test_stale_result_dropped_when_agent_speaks(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    speaking = {"now": False}
    got = []
    quiet = FakeQuiet(on_call=lambda: speaking.update(now=True))  # the AI starts talking while the request runs
    _script(monkeypatch, _quiet_answer_items())
    await _run(_voice(got, quiet, agent_speaking=lambda: speaking["now"]), QUIET_ANSWER, None)
    assert len(quiet.calls) == 1 and got == [] and _outcomes(caplog) == ["stale"]


async def test_stale_result_dropped_when_segment_opens(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    got, gate = [], asyncio.Event()
    quiet = FakeQuiet(gate=gate)
    voice = _voice(got, quiet)
    # the region comes back at the last frame; a VAD segment opens (START) while the request is held
    _script(monkeypatch, _quiet_answer_items() + [_ev(_S)])
    async for _ in voice.stt_node(_audio(QUIET_ANSWER), None):
        pass
    gate.set()
    await asyncio.sleep(0.05)
    while voice._tasks:
        await asyncio.wait_for(asyncio.gather(*list(voice._tasks)), 2.0)
    assert len(quiet.calls) == 1 and got == [] and _outcomes(caplog) == ["stale"]


async def test_busy_while_request_runs(monkeypatch):
    got, gate = [], asyncio.Event()
    quiet = FakeQuiet(gate=gate)
    voice = _voice(got, quiet)
    _script(monkeypatch, _quiet_answer_items())
    async for _ in voice.stt_node(_audio(QUIET_ANSWER), None):
        pass
    await asyncio.sleep(0.05)
    assert len(quiet.calls) == 1 and voice._busy_now()
    gate.set()
    while voice._tasks:
        await asyncio.wait_for(asyncio.gather(*list(voice._tasks)), 2.0)
    assert not voice._busy_now() and got == ["Em không rõ"]


async def test_not_checked_when_a_final_is_held(monkeypatch):
    got, quiet = [], FakeQuiet()
    # a FINAL is held for LiveKit's turn: the quiet region is not ours to answer
    _script(monkeypatch, [120, _ev(_S), _ev(_E), _fin("xin chào"), 60, 140])
    await _run(_voice(got, quiet), QUIET_ANSWER, None)
    assert quiet.calls == []


async def test_disabled_without_quiet_stt(monkeypatch):
    got = []
    voice = _voice(got, None)
    assert voice._quiet is None
    _script(monkeypatch, _quiet_answer_items())
    await _run(voice, QUIET_ANSWER, None)
    assert got == []


async def test_composes_with_turn_stt(monkeypatch):
    got, quiet, turn = [], FakeQuiet(), FakeTurnStt()
    _script(monkeypatch, _quiet_answer_items())
    await _run(_voice(got, quiet, turn_stt=turn), QUIET_ANSWER, None)
    assert turn.calls.count("push") == 320  # the whole-turn tap still sees every frame
    assert got == ["Em không rõ"]


async def test_session_probe_not_used(monkeypatch):
    got, quiet, probe = [], FakeQuiet(), FakeProbe()
    _script(monkeypatch, _quiet_answer_items())
    await _run(_voice(got, quiet, segment_stt=probe), QUIET_ANSWER, None)
    assert got == ["Em không rõ"] and probe.finals_out == 0 and probe.in_flight == 0


async def test_not_checked_while_probe_has_a_request(monkeypatch):
    got, quiet = [], FakeQuiet()
    _script(monkeypatch, _quiet_answer_items())
    await _run(_voice(got, quiet, segment_stt=FakeProbe(in_flight=1)), QUIET_ANSWER, None)
    assert quiet.calls == []


# ---------- QuietTranscriber ----------

class FakeOpenAI:
    """Records the request; ``audio.transcriptions.create`` returns ``resp``."""

    def __init__(self, resp) -> None:
        self.kwargs: dict = {}
        self.closed = False
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self._create))
        self._resp = resp

    async def _create(self, **kwargs):
        self.kwargs = kwargs
        return self._resp

    async def close(self) -> None:
        self.closed = True


def _seg(text, logprob, no_speech):
    return SimpleNamespace(text=text, avg_logprob=logprob, no_speech_prob=no_speech)


async def test_quiet_transcriber_parses_verbose_json():
    client = FakeOpenAI(SimpleNamespace(text="x", segments=[_seg(" em nghĩ ", -0.2, 0.05), _seg(" là đúng", -0.6, 0.3)]))
    tr = QuietTranscriber(Settings(), "vi", client=client)
    frames = [make_frame(-30, 0, sr=16000, frame_s=0.1)]
    result = await tr.transcribe(frames)
    assert result == QuietResult("em nghĩ là đúng", -0.6, 0.3)
    assert client.kwargs["response_format"] == "verbose_json" and client.kwargs["language"] == "vi"
    name, wav, mime = client.kwargs["file"]
    assert wav[:4] == b"RIFF" and mime == "audio/wav"
    await tr.aclose()
    assert client.closed


async def test_quiet_transcriber_no_segments():
    client = FakeOpenAI(SimpleNamespace(text="", segments=[]))
    result = await QuietTranscriber(Settings(), "vi", client=client).transcribe([make_frame(-30, 0, sr=16000)])
    assert result == QuietResult("", 0.0, 1.0)


async def test_build_and_close_quiet_stt(monkeypatch):
    from app.agents.interview.voice import stt as voice_stt

    monkeypatch.setattr(voice_stt.settings, "orchestrator_quiet_check", False)
    assert voice_stt._build_quiet_stt("vi") is None
    await voice_stt._close_quiet_stt(None)
    monkeypatch.setattr(voice_stt.settings, "orchestrator_quiet_check", True)
    built = voice_stt._build_quiet_stt("vi")
    assert isinstance(built, QuietTranscriber)

    class Broken:
        async def aclose(self):
            raise RuntimeError("boom")

    await voice_stt._close_quiet_stt(Broken())  # swallowed (a warning), never raised
    await voice_stt._close_quiet_stt(built)
