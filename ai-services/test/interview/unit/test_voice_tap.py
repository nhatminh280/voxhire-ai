"""The other_voice sensor's tap on the screening ``ai`` voice worker (fake embedder, no model, no network).

The tap is driven two ways: directly (``push`` / ``speech_started`` ... with synthetic frames) and through the real
``OrchestratorVoiceAgent.stt_node`` / ``tts_node`` with scripted VAD events (as ``test_voice_quiet_check``), on a simulated
monotonic clock that also stands in for the wall clock. The hard rule under test: the turns, the events and the timing
of the audio path are the same with the tap off, with a failing embedder and with a slow one.
"""
import asyncio
import logging
import os
import threading
from types import SimpleNamespace

import numpy as np
import pytest
from livekit import rtc
from livekit.agents import Agent, stt

from app.agents.interview.v2.proctor_v2 import LocalProctorFeed
from app.agents.interview.voice import session as voice_session
from app.agents.interview.voice.agent import OrchestratorVoiceAgent
from app.agents.interview.voice import voice_tap as voice_tap_module
from app.agents.interview.voice.session import _run_orchestrator_session
from app.agents.interview.voice.voice_tap import (
    AGENT_ECHO_TAIL_S,
    AGENT_REF_S,
    MAX_EMBED_S,
    VoiceTap,
)
from app.proctor.voice import SegmentKind, VoiceSensor
from test.interview.integration.test_orchestrator_wiring import _Driver, _Rig
from test.interview.unit.test_quiet_check import make_frame
from test.interview.unit.test_voice_quiet_check import (
    CLOCK,
    LOUD,
    QUIET_ANSWER,
    FakeQuiet,
    _audio,
    _quiet_answer_items,
    _script,
    _sim_clock,  # noqa: F401 (autouse fixture: the agent's clock is the simulated one)
)
from test.interview.unit.test_voice_whole_turn import _ev, _fin

LOGGER = "interview-agent"
_S, _E = stt.SpeechEventType.START_OF_SPEECH, stt.SpeechEventType.END_OF_SPEECH
WALL_OFFSET = 4000.0  # the tests' wall clock: simulated monotonic + this
RATE = 16000


def wall() -> float:
    return WALL_OFFSET + CLOCK.t


def unit(*parts: float) -> np.ndarray:
    v = np.zeros(8, dtype=np.float32)
    v[: len(parts)] = parts
    return v / np.linalg.norm(v)


CAND, OTHER, AGENT = unit(1), unit(0, 1), unit(0, 0, 1)


class FakeResampler:
    """Stands in for ``rtc.AudioResampler`` (numpy, linear): the real one starts livekit's native runtime, about 23 threads
    and 1.5 GB of address space, which the per-folder runs (``ulimit -v 4000000``) cannot spare. The real one is checked by
    ``test_real_resampler`` (opt in: ``VOICE_TAP_REAL_RESAMPLER=1``, run alone)."""

    def __init__(self, input_rate: int, output_rate: int, *, num_channels: int = 1, **_kw) -> None:
        self.src, self.dst, self.channels = input_rate, output_rate, num_channels

    def push(self, frame) -> list:
        x = np.frombuffer(frame.data, dtype=np.int16).reshape(-1, self.channels).astype(np.float64)
        n_out = int(len(x) * self.dst / self.src)
        pos = np.arange(n_out) * (self.src / self.dst)
        out = np.stack([np.interp(pos, np.arange(len(x)), x[:, c]) for c in range(self.channels)], axis=1)
        return [rtc.AudioFrame(out.astype(np.int16).tobytes(), self.dst, self.channels, n_out)]

    def flush(self) -> list:
        return []


@pytest.fixture(autouse=True)
def _fake_resampler(monkeypatch):
    if not os.environ.get("VOICE_TAP_REAL_RESAMPLER"):
        monkeypatch.setattr(voice_tap_module.rtc, "AudioResampler", FakeResampler)


@pytest.fixture
def gate():
    """A gate for a blocking embedder; always opened at the end (the process shares one embedding thread)."""
    g = threading.Event()
    yield g
    g.set()


# ---------- fakes ----------

class FakeEmbedder:
    """Returns ``vectors`` in call order (the last one repeats); records what it was given. ``gate`` blocks the (executor)
    thread until set; ``exc`` makes every call raise."""

    def __init__(self, vectors=(CAND,), *, gate: threading.Event | None = None, exc: Exception | None = None) -> None:
        self.vectors, self.gate, self.exc = list(vectors), gate, exc
        self.calls: list[tuple[int, int, str]] = []  # (samples, sample rate, dtype)

    def embed(self, pcm, sample_rate):
        self.calls.append((len(pcm), sample_rate, str(pcm.dtype)))
        if self.gate is not None:
            self.gate.wait(10)
        if self.exc is not None:
            raise self.exc
        return self.vectors[min(len(self.calls) - 1, len(self.vectors) - 1)]


class RecSensor:
    """Records what the tap gives it; signals come from ``out`` (one list per ``add``) when set."""

    min_segment_s = 1.0
    enrolled = False

    def __init__(self) -> None:
        self.segs: list = []
        self.refs: list = []

    def add(self, seg):
        self.segs.append(seg)
        return []

    def add_agent(self, vector) -> None:
        self.refs.append(vector)

    def stats(self) -> dict:
        return {"segments": len(self.segs), "agent_refs": len(self.refs)}


class RaisingSensor(RecSensor):
    def add(self, seg):
        raise ValueError("unknown kind")


class FakeFeed:
    def __init__(self, *, fail: bool = False) -> None:
        self.emitted: list[tuple] = []
        self.closed = False
        self.fail = fail

    def emit(self, kind, ts, level=None) -> None:
        if self.fail:
            raise RuntimeError("feed")
        self.emitted.append((kind, ts, level))

    def close(self) -> None:
        self.closed = True


class Agent_:
    """The AI's playback state, flipped by the tests."""

    def __init__(self) -> None:
        self.on = False

    def __call__(self) -> bool:
        return self.on


def _tap(embedder=None, sensor=None, feed=None, speaking=None, **kw) -> tuple[VoiceTap, FakeEmbedder, object, FakeFeed]:
    embedder = embedder or FakeEmbedder()
    sensor = sensor if sensor is not None else RecSensor()
    feed = feed or FakeFeed()
    tap = VoiceTap(embedder, sensor, feed, agent_speaking=speaking or Agent_(), clock=wall, **kw)
    return tap, embedder, sensor, feed


async def _settle(tap: VoiceTap) -> None:
    """Wait until the tap's worker has drained its queues."""
    for _ in range(200):
        task = tap._task
        if task is None or task.done():
            return
        await asyncio.wait_for(asyncio.shield(task), 5.0)
        await asyncio.sleep(0)


def _frames(secs: float, rate: int = 48000, frame_s: float = 0.02) -> list[rtc.AudioFrame]:
    out, phase = [], 0
    for _ in range(round(secs / frame_s)):
        f = make_frame(LOUD, phase, sr=rate, frame_s=frame_s)
        phase += f.samples_per_channel
        out.append(f)
    return out


def _speak(tap: VoiceTap, t: float, secs: float, rate: int = 48000) -> float:
    """One VAD segment of ``secs`` seconds starting at mono ``t`` (frames every 20 ms); returns the END time."""
    tap.speech_started(t)
    for i, f in enumerate(_frames(secs, rate), start=1):
        tap.push(f, t + i * 0.02)
    end = t + secs
    tap.speech_ended(end)
    return end


# ---------- through the stt_node ----------

def _voice(got: list, tap: VoiceTap | None, **kw) -> OrchestratorVoiceAgent:
    async def on_turn(text, asr="no-asr"):
        got.append(text)

    return OrchestratorVoiceAgent(on_turn, voice_tap=tap, **kw)


async def _drive(voice: OrchestratorVoiceAgent, frames: int, parts=None) -> list:
    out = []
    async for ev in voice.stt_node(_audio(parts or [(LOUD, frames)]), None):
        out.append(ev)
    return out


def _total(items) -> int:
    return sum(i for i in items if isinstance(i, int))


async def test_segment_kinds_answer_vs_agent_speaking(monkeypatch):
    agent = Agent_()
    tap, _, sensor, _ = _tap(speaking=agent, max_queue=10)
    on, off = (lambda: setattr(agent, "on", True)), (lambda: setattr(agent, "on", False))
    items = [
        5, _ev(_S), 150, _ev(_E),  # 1: the AI is silent: answer
        on, 3, _ev(_S), 150, _ev(_E),  # 2: the AI speaks when it starts: agent_speaking
        off, 200, _ev(_S), 150, _ev(_E),  # 3: the AI stopped 2 s before (> the tail): answer
        on, 5, _ev(_S), 50, on, 100, off, _ev(_E),  # 4: the AI starts speaking inside the segment: agent_speaking
        100, _ev(_S), 150, _ev(_E),  # 5: starts 1 s after the AI stopped (< the tail): agent_speaking
        200, _ev(_S), 150, _ev(_E),  # 6: 2 s after: answer
    ]
    assert AGENT_ECHO_TAIL_S == 1.5
    _script(monkeypatch, items)
    await _drive(_voice([], tap), _total(items))
    await _settle(tap)
    A, G = SegmentKind.answer, SegmentKind.agent_speaking
    assert [s.kind for s in sensor.segs] == [A, G, A, G, G, A]
    assert all(s.duration_s > 1.0 for s in sensor.segs)
    await tap.aclose()


async def test_quiet_region_becomes_quiet_segment(monkeypatch):
    tap, _, sensor, _ = _tap()
    called_at: list[float] = []  # the simulated time the region was handed over (synchronously, inside the frame loop)
    original = tap.quiet_region
    tap.quiet_region = lambda *a, **k: (called_at.append(CLOCK.t), original(*a, **k))[1]
    quiet = FakeQuiet()
    _script(monkeypatch, _quiet_answer_items())
    got: list = []
    voice = _voice(got, tap, quiet_stt=quiet)
    await _drive(voice, 0, QUIET_ANSWER)
    while voice._tasks:
        await asyncio.wait_for(asyncio.gather(*list(voice._tasks)), 2.0)
    await _settle(tap)
    assert got == ["Em không rõ"]  # the turn itself is as without the tap
    [seg] = sensor.segs
    region_s = sum(f.samples_per_channel / f.sample_rate for f in quiet.calls[0])
    assert seg.kind == SegmentKind.quiet
    assert seg.duration_s == pytest.approx(region_s)
    assert seg.start_ts == pytest.approx(WALL_OFFSET + called_at[0] - region_s, abs=0.02)
    await tap.aclose()


async def test_wall_time_is_segment_start(monkeypatch):
    tap, _, sensor, _ = _tap()
    marks: list[float] = []
    items = [7, lambda: marks.append(CLOCK.t), _ev(_S), 250, _ev(_E), 30]
    _script(monkeypatch, items)
    await _drive(_voice([], tap), _total(items))
    await _settle(tap)
    [seg] = sensor.segs
    # read when the segment ended, moved back by its length: the START moment, not the END or the embedding time
    assert seg.start_ts == pytest.approx(WALL_OFFSET + marks[0], abs=1e-6)
    assert seg.duration_s == pytest.approx(2.5, abs=0.03)
    await tap.aclose()


async def test_stream_end_closes_an_open_segment(monkeypatch):
    tap, _, sensor, _ = _tap()
    items = [5, _ev(_S), 150]  # no END: the stream ends (the stt_node's finally)
    _script(monkeypatch, items)
    await _drive(_voice([], tap), _total(items))
    await _settle(tap)
    assert len(sensor.segs) == 1
    await tap.aclose()


async def test_tts_frames_feed_agent_reference(monkeypatch):
    embedder = FakeEmbedder([AGENT])
    tap, _, sensor, _ = _tap(embedder)
    frames = _frames(13.0, rate=24000)  # 13 s of TTS: the first 12 s become references, 3 s each

    async def fake_tts(agent, text, settings):
        for f in frames:
            yield f

    monkeypatch.setattr(Agent, "default", SimpleNamespace(tts_node=fake_tts))
    voice = _voice([], tap)
    out = [f async for f in voice.tts_node(None, None)]
    assert len(out) == len(frames) and all(a is b for a, b in zip(out, frames))  # the audio is untouched
    await _settle(tap)
    assert len(sensor.refs) == int(AGENT_REF_S / 3.0) == 4
    assert all(r is AGENT for r in sensor.refs)
    assert [c[1] for c in embedder.calls] == [RATE] * 4  # 24 kHz TTS reached the embedder at 16 kHz
    assert all(abs(c[0] - 3 * RATE) < 0.05 * RATE for c in embedder.calls)
    await tap.aclose()


async def test_tts_node_without_a_tap_is_the_default(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(Agent, "default", SimpleNamespace(tts_node=lambda agent, text, settings: sentinel))
    assert _voice([], None).tts_node(None, None) is sentinel


async def test_echo_of_the_ai_is_not_a_signal_but_a_stranger_is(monkeypatch):
    # references first (4 chunks of the AI), then the candidate's 4 answers, then an echo of the AI and a stranger
    embedder = FakeEmbedder([AGENT] * 4 + [CAND] * 4 + [AGENT, OTHER])
    agent = Agent_()
    tap, _, _, feed = _tap(embedder, VoiceSensor(), speaking=agent)

    async def fake_tts(a, text, settings):
        for f in _frames(12.5, rate=24000):
            yield f

    monkeypatch.setattr(Agent, "default", SimpleNamespace(tts_node=fake_tts))
    _ = [f async for f in _voice([], tap).tts_node(None, None)]
    await _settle(tap)
    t = 0.0
    for _ in range(4):
        t = _speak(tap, t + 0.5, 3.0)
    await _settle(tap)
    assert tap._sensor.enrolled and feed.emitted == []
    agent.on = True
    tap.push(_frames(0.02)[0], t + 0.5)  # the tap sees the AI speaking
    t = _speak(tap, t + 1.0, 2.0)  # the AI's voice in the candidate's mic
    t = _speak(tap, t + 0.5, 2.0)  # a stranger, while the AI speaks
    await _settle(tap)
    assert [(k, lvl) for k, _, lvl in feed.emitted] == [("other_voice", "cao")]
    await tap.aclose()


async def test_signal_emitted_to_feed():
    embedder = FakeEmbedder([CAND] * 4 + [OTHER])
    tap, _, _, feed = _tap(embedder, VoiceSensor(), max_queue=10)
    t = 100.0
    for _ in range(4):
        t = _speak(tap, t + 1.0, 3.0)
    start = t + 1.0
    _speak(tap, start, 2.0)
    await _settle(tap)
    [(kind, ts, level)] = feed.emitted
    assert (kind, level) == ("other_voice", "cao")
    assert ts == pytest.approx(wall() - 2.0, abs=0.05)  # the segment's start on the wall clock
    await tap.aclose()


# ---------- the audio path never feels it ----------

async def _scenario(monkeypatch, tap: VoiceTap | None, **voice_kw):
    """Three VAD segments, each followed by its FINAL; the turns delivered the way LiveKit commits them."""
    got: list = []
    items = [20, _ev(_S), 150, _ev(_E), _fin("em chào anh"), 20, _ev(_S), 150, _ev(_E), _fin("em làm backend"),
             20, _ev(_S), 90, _ev(_E), _fin("dạ")]
    _script(monkeypatch, items)
    CLOCK.t = 1000.0
    voice = _voice(got, tap, **voice_kw)
    events = await _drive(voice, _total(items))
    for text in ["em chào anh em làm backend", "dạ"]:
        await voice.on_user_turn_completed(None, SimpleNamespace(text_content=text))
    while voice._tasks:
        await asyncio.wait_for(asyncio.gather(*list(voice._tasks)), 2.0)
    summary = [(getattr(e, "type", None), [a.text for a in getattr(e, "alternatives", [])]) for e in events]
    return summary, got, voice.undelivered_finals(), voice.speech_open(), CLOCK.t


async def test_turns_identical_with_failing_embedder(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    base = await _scenario(monkeypatch, None)
    failing = FakeEmbedder(exc=RuntimeError("onnx"))
    tap, _, _, feed = _tap(failing, max_queue=10)
    assert await _scenario(monkeypatch, tap) == base
    await _settle(tap)
    await tap.aclose()
    assert feed.emitted == []
    warned = [r.getMessage() for r in caplog.records if "embed failed" in r.getMessage()]
    assert warned == ["voice check embed failed: RuntimeError"]  # once, the type only


async def test_turns_identical_with_failing_sensor_feed_and_hooks(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    base = await _scenario(monkeypatch, None)

    class Boom:  # a tap whose every method raises: the agent's own net
        def __getattr__(self, name):
            def call(*a, **k):
                raise RuntimeError(name)
            return call

    assert await _scenario(monkeypatch, Boom()) == base
    tap, _, _, _ = _tap(sensor=RaisingSensor(), feed=FakeFeed(fail=True), max_queue=10)
    assert await _scenario(monkeypatch, tap) == base
    await _settle(tap)
    await tap.aclose()
    messages = [r.getMessage() for r in caplog.records]
    assert sum("sensor.add failed" in m for m in messages) == 1  # one warning per call name, not per segment
    assert sum("voice tap push failed" in m for m in messages) == 1


async def test_turns_identical_with_slow_embedder(monkeypatch, gate):
    base = await _scenario(monkeypatch, None)
    tap, embedder, sensor, _ = _tap(FakeEmbedder(gate=gate), max_queue=10)
    try:
        assert await _scenario(monkeypatch, tap) == base  # the embedder is still blocked: nothing waited for it
        assert len(sensor.segs) == 1  # only the 0.9 s one (never embedded) is counted so far
    finally:
        gate.set()
    await _settle(tap)
    assert len(sensor.segs) == 3  # the two segments of at least 1 s came after the release
    await tap.aclose()


async def test_speaking_hook_raising_does_not_break_the_audio(monkeypatch):
    def boom() -> bool:
        raise RuntimeError("state")

    base = await _scenario(monkeypatch, None)
    tap, _, _, _ = _tap(speaking=boom, max_queue=10)
    assert await _scenario(monkeypatch, tap) == base
    await tap.aclose()


# ---------- the embedder's input ----------

async def test_embedder_always_gets_16k_int16_and_at_most_the_first_6_s():
    embedder = FakeEmbedder()
    tap, _, sensor, _ = _tap(embedder, max_queue=10)
    t = _speak(tap, 0.0, 2.0, rate=48000)
    t = _speak(tap, t + 1, 2.0, rate=24000)
    t = _speak(tap, t + 1, 2.0, rate=16000)
    _speak(tap, t + 1, 9.0, rate=48000)  # longer than MAX_EMBED_S
    await _settle(tap)
    assert {c[1] for c in embedder.calls} == {RATE} and {c[2] for c in embedder.calls} == {"int16"}
    lengths = [c[0] for c in embedder.calls]
    assert all(abs(n - 2 * RATE) < 0.03 * RATE for n in lengths[:3])
    assert abs(lengths[3] - MAX_EMBED_S * RATE) < 0.03 * RATE  # cut ...
    assert sensor.segs[3].duration_s == pytest.approx(9.0, abs=0.05)  # ... but the real length is what the sensor gets
    await tap.aclose()


async def test_short_segment_is_not_embedded_only_counted():
    embedder = FakeEmbedder()
    tap, _, sensor, _ = _tap(embedder)
    _speak(tap, 0.0, 0.6)
    assert embedder.calls == [] and len(sensor.segs) == 1 and sensor.segs[0].duration_s == pytest.approx(0.6, abs=0.03)
    await tap.aclose()


async def test_multichannel_frames_are_downmixed():
    embedder = FakeEmbedder()
    tap, _, _, _ = _tap(embedder)
    tap.speech_started(0.0)
    for i in range(100):
        f = make_frame(LOUD, i * 960, sr=48000, frame_s=0.02, channels=2)
        tap.push(f, (i + 1) * 0.02)
    tap.speech_ended(2.0)
    await _settle(tap)
    assert embedder.calls[0][1] == RATE and abs(embedder.calls[0][0] - 2 * RATE) < 0.03 * RATE
    await tap.aclose()


# ---------- bounded, closing ----------

async def test_embed_queue_bounded(caplog, gate):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    tap, embedder, sensor, _ = _tap(FakeEmbedder(gate=gate), max_queue=4)
    t = _speak(tap, 0.0, 2.0)  # the first one is taken by the worker and blocks in the embedder
    await asyncio.sleep(0.1)
    assert len(embedder.calls) == 1
    starts = []
    for _ in range(10):
        starts.append(wall() + 1000 + len(starts))  # distinct wall start per segment (the test clock does not move)
        tap._clock = lambda s=starts[-1]: s
        t = _speak(tap, t + 1.0, 2.0)
    assert len(tap._jobs) == 4  # bounded: the oldest were dropped
    gate.set()
    await _settle(tap)
    assert len(sensor.segs) == 1 + 4
    assert [round(s.start_ts) for s in sensor.segs[1:]] == [round(x) - 2 for x in starts[-4:]]  # the newest four
    assert sum("queue full" in r.getMessage() for r in caplog.records) == 1  # one warning, the count at the end
    caplog.set_level(logging.INFO, logger=LOGGER)
    await tap.aclose()
    assert any("queue_dropped=6" in r.getMessage() for r in caplog.records)


async def test_close_with_pending_embeddings(caplog, gate):
    caplog.set_level(logging.INFO, logger=LOGGER)
    embedder = FakeEmbedder([OTHER], gate=gate)
    sensor = VoiceSensor(min_enroll_s=1.0)  # enrols at once, so any signal after close would reach the feed
    tap, _, _, feed = _tap(embedder, sensor)
    t = 0.0
    for _ in range(3):
        t = _speak(tap, t + 1.0, 2.0)
    await asyncio.sleep(0.05)  # one embedding is running in the executor, two wait
    assert len(embedder.calls) == 1 and len(tap._jobs) == 2
    await asyncio.wait_for(tap.aclose(), 2.0)
    assert feed.closed and tap._task.done()
    gate.set()
    await asyncio.sleep(0.1)  # the blocked embedding finishes now: nothing may come of it
    assert feed.emitted == [] and len(embedder.calls) == 1
    # counts only in the log, no vector
    [line] = [r.getMessage() for r in caplog.records if "session end" in r.getMessage()]
    assert "segments=0" in line and "queue_dropped=0" in line and "[" not in line and "array" not in line
    await tap.aclose()  # twice is fine
    tap.push(_frames(0.02)[0], 99.0)
    tap.speech_started(99.0)
    tap.agent_frame(_frames(0.02)[0])
    assert tap._jobs == type(tap._jobs)() and tap._sensor is None  # nothing kept, the sensor (and its vectors) dropped


async def test_close_cancels_the_worker_waiting_in_the_executor(gate):
    tap, _, _, _ = _tap(FakeEmbedder(gate=gate))
    _speak(tap, 0.0, 2.0)
    await asyncio.sleep(0.05)
    task = tap._task
    await asyncio.wait_for(tap.aclose(), 2.0)
    assert task.done()
    gate.set()


async def test_enrolling_without_ai_reference_warns_once(caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    tap, _, _, _ = _tap(FakeEmbedder([CAND]), VoiceSensor())
    t = 0.0
    for _ in range(6):
        t = _speak(tap, t + 1.0, 3.0)
    await _settle(tap)
    assert sum("no AI reference" in r.getMessage() for r in caplog.records) == 1
    await tap.aclose()
    caplog.clear()
    # with a reference at hand, no warning
    tap, _, _, _ = _tap(FakeEmbedder([AGENT] + [CAND] * 6), VoiceSensor())
    for f in _frames(3.2, rate=24000):
        tap.agent_frame(f)
    await _settle(tap)
    t = 0.0
    for _ in range(5):
        t = _speak(tap, t + 1.0, 3.0)
    await _settle(tap)
    assert tap._sensor.enrolled and not any("no AI reference" in r.getMessage() for r in caplog.records)
    await tap.aclose()


# ---------- session wiring ----------

def _v2():
    return SimpleNamespace(view={"mode": "ai"}, job_id="job-1")


async def test_tap_off_when_model_missing(monkeypatch):
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", True)
    monkeypatch.setattr(voice_session.settings, "proctor_voice_model", "")
    assert await voice_session._build_voice_tap(_v2(), lambda: False) == (None, None)
    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(lambda path: None))
    assert await voice_session._build_voice_tap(_v2(), lambda: False) == (None, None)


async def test_tap_off_for_v1_and_when_switched_off(monkeypatch):
    loaded: list = []
    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(lambda path: loaded.append(path) or FakeEmbedder()))
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", True)
    assert await voice_session._build_voice_tap(None, lambda: False) == (None, None)  # v1 / legacy: unchanged
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", False)
    assert await voice_session._build_voice_tap(_v2(), lambda: False) == (None, None)
    assert loaded == []  # the model is not even loaded


async def test_tap_on_when_the_model_loads(monkeypatch, tmp_path):
    model = tmp_path / "model.onnx"
    model.write_bytes(b"x")  # a file that exists: the load goes to a thread
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", True)
    monkeypatch.setattr(voice_session.settings, "proctor_voice_model", str(model))
    seen: list = []
    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(lambda path: seen.append(path) or FakeEmbedder()))
    tap, feed = await voice_session._build_voice_tap(_v2(), lambda: False)
    assert isinstance(tap, VoiceTap) and isinstance(feed, LocalProctorFeed) and seen == [str(model)]
    await tap.aclose()
    assert feed.emit("other_voice", 1.0, "cao") is None  # closed with the tap


async def test_tap_setup_error_leaves_the_session_alone(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", True)

    def boom(path):
        raise RuntimeError("loader")

    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(boom))
    assert await voice_session._build_voice_tap(_v2(), lambda: False) == (None, None)
    assert any("setup failed (RuntimeError)" in r.getMessage() for r in caplog.records)


async def test_close_voice_tap_never_raises(caplog):
    class Bad:
        async def aclose(self):
            raise RuntimeError("x")

    await voice_session._close_voice_tap(None)
    await voice_session._close_voice_tap(Bad())


# ---------- a whole v2 session: what reaches ``wire_proctoring_v2`` ----------

class _V2Driver(_Driver):
    """The fake driver with the few v2-only calls ``_run_orchestrator_session`` makes."""

    def set_mode(self, view) -> None:
        pass

    def start_keepalive(self) -> None:
        pass

    async def send_event(self, event) -> bool:
        return True

    async def fetch_view(self) -> dict:
        return self.view

    async def on_candidate_absent(self) -> bool:
        return False

    def note_agent_speaking(self) -> None:
        pass

    async def on_session_closed(self, *, candidate_gone=None) -> None:
        self.ended = True


async def _run_v2_session(monkeypatch, *, loader) -> tuple[dict, list]:
    """One v2 session that ends at once; returns the keyword args ``wire_proctoring_v2`` got and the voice agent."""
    rig = _Rig(monkeypatch)
    wired: dict = {}
    agents: list = []
    monkeypatch.setattr(voice_session, "OrchestratorDriver",
                        lambda client, backend, iid, **kw: setattr(rig, "driver", _V2Driver(rig.log, kw)) or rig.driver)
    monkeypatch.setattr(voice_session, "wire_proctoring_v2", lambda *a, **kw: wired.update(kw) or (lambda: 1.0))
    monkeypatch.setattr(voice_session, "wire_voice_reports", lambda *a, **k: None)
    monkeypatch.setattr(voice_session, "HrMirrorV2", lambda room, sid: SimpleNamespace(on_view=None, republish=lambda: None))
    monkeypatch.setattr(voice_session, "wire_interviewer_presence", lambda *a, **k: None)
    monkeypatch.setattr(voice_session, "candidate_present", lambda room, sid: True)

    async def view_now(room, sid, view, fetch, closed, on_absent=None):
        closed.set()  # nothing to run: the session ends right after the start
        return None

    monkeypatch.setattr(voice_session, "await_candidate_view", view_now)
    monkeypatch.setattr(voice_session.settings, "stt_report_batch", False)
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", True)
    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(loader))
    original = voice_session.OrchestratorVoiceAgent
    monkeypatch.setattr(voice_session, "OrchestratorVoiceAgent",
                        lambda *a, **kw: agents.append(original(*a, **kw)) or agents[-1])
    v2 = SimpleNamespace(view={"state": "scheduled", "mode": "ai"}, client=object(), event_ids=object(), job_id="job-1")
    task = asyncio.create_task(_run_orchestrator_session(rig.ctx, rig.metadata, None, v2))
    assert await asyncio.wait_for(task, 5.0) is True
    return wired, agents


async def test_tap_off_when_model_missing_wire_proctoring_gets_no_local_feed(monkeypatch):
    wired, agents = await _run_v2_session(monkeypatch, loader=lambda path: None)
    assert "local" not in wired
    assert agents[0]._voice_tap is None


async def test_tap_on_wires_the_feed_and_closes_it_with_the_session(monkeypatch):
    wired, agents = await _run_v2_session(monkeypatch, loader=lambda path: FakeEmbedder())
    tap = agents[0]._voice_tap
    assert isinstance(tap, VoiceTap) and isinstance(wired["local"], LocalProctorFeed)
    assert tap._closed and tap._sensor is None  # closed on the way out: the vectors are gone


@pytest.mark.skipif(not os.environ.get("VOICE_TAP_REAL_RESAMPLER"), reason="starts livekit's native runtime (see FakeResampler)")
def test_real_resampler():
    pcm = voice_tap_module.to_pcm16k(_frames(2.0, rate=48000) + _frames(1.0, rate=24000) + _frames(1.0, rate=16000))
    assert pcm.dtype == np.int16 and abs(len(pcm) - 4 * RATE) < 0.02 * RATE
    assert len(voice_tap_module.to_pcm16k(_frames(9.0), 6.0)) == 6 * RATE
    stereo = [make_frame(LOUD, 0, sr=48000, frame_s=0.5, channels=2)]
    assert abs(len(voice_tap_module.to_pcm16k(stereo)) - 0.5 * RATE) < 0.02 * RATE
