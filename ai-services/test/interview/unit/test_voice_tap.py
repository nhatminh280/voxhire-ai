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
import time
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
    EMBED_DEFER_S,
    MAX_EMBED_S,
    PRE_START_S,
    VAD_END_SILENCE_S,
    VoiceTap,
)
from app.agents.interview.voice.quiet_check import END_QUIET_S, PRE_ROLL_S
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


def cosine_to(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))


def unit(*parts: float) -> np.ndarray:
    v = np.zeros(8, dtype=np.float32)
    v[: len(parts)] = parts
    return v / np.linalg.norm(v)


CAND, OTHER, AGENT = unit(1), unit(0, 1), unit(0, 0, 1)
INTERVIEWER = AGENT  # in the observe tests the interviewer's reference voice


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
    kw.setdefault("embed_defer_s", 0.0)  # the hold-back has its own tests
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


TAIL = VAD_END_SILENCE_S  # the VAD ends a segment this long after the speech stopped


def _speak(tap: VoiceTap, t: float, secs: float, rate: int = 48000) -> float:
    """One VAD segment holding ``secs`` seconds of speech (plus the VAD's trailing silence) starting at mono ``t``
    (frames every 20 ms); returns the END time."""
    tap.speech_started(t)
    for i, f in enumerate(_frames(secs + TAIL, rate), start=1):
        tap.push(f, t + i * 0.02)
    end = t + secs + TAIL
    tap.speech_ended(end)
    return end


def _region(tap: VoiceTap, start: float, speech: float = 1.2) -> float:
    """A quiet-check region holding ``speech`` seconds of sound (with its pre-roll and quiet tail), starting at ``start``."""
    frames = _frames(PRE_ROLL_S + speech + END_QUIET_S)
    tap.quiet_region(frames, None, start + sum(f.samples_per_channel / f.sample_rate for f in frames))
    return start + sum(f.samples_per_channel / f.sample_rate for f in frames)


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
        5, _ev(_S), 205, _ev(_E),  # 1: the AI is silent: answer
        on, 3, _ev(_S), 205, _ev(_E),  # 2: the AI speaks when it starts: agent_speaking
        off, 200, _ev(_S), 205, _ev(_E),  # 3: the AI stopped 2 s before (> the tail): answer
        on, 5, _ev(_S), 50, on, 155, off, _ev(_E),  # 4: the AI starts speaking inside the segment: agent_speaking
        100, _ev(_S), 205, _ev(_E),  # 5: starts 1 s after the AI stopped (< the tail): agent_speaking
        200, _ev(_S), 205, _ev(_E),  # 6: 2 s after: answer
    ]
    assert AGENT_ECHO_TAIL_S == 1.5
    _script(monkeypatch, items)
    await _drive(_voice([], tap), _total(items))
    await _settle(tap)
    A, G = SegmentKind.answer, SegmentKind.agent_speaking
    assert [s.kind for s in sensor.segs] == [A, G, A, G, G, A]
    assert all(s.duration_s >= 1.0 for s in sensor.segs)
    await tap.aclose()


async def test_quiet_region_becomes_quiet_segment(monkeypatch):
    tap, embedder, sensor, _ = _tap()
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
    # the duration is the sound itself, not the region (its pre-roll and quiet tail are not speech) ...
    assert seg.duration_s == pytest.approx(region_s - PRE_ROLL_S - END_QUIET_S)
    assert seg.duration_s < 1.0 and embedder.calls == []  # 0.6 s of sound in a 2 s region: counted, never judged
    # ... and it starts where the sound starts: the region's start plus its pre-roll
    assert seg.start_ts == pytest.approx(WALL_OFFSET + called_at[0] - region_s + PRE_ROLL_S, abs=0.02)
    await tap.aclose()


async def test_quiet_region_with_long_enough_sound_is_judged_on_the_sound_only(monkeypatch):
    tap, embedder, sensor, _ = _tap()
    parts = [(-90.0, 120), (LOUD, 130), (-90.0, 140)]  # 1.3 s of sound: the region holds 1.3 + 0.3 + 1.2 s
    _script(monkeypatch, [sum(n for _, n in parts)])
    voice = _voice([], tap, quiet_stt=FakeQuiet())
    await _drive(voice, 0, parts)
    while voice._tasks:
        await asyncio.wait_for(asyncio.gather(*list(voice._tasks)), 2.0)
    await _settle(tap)
    [seg] = sensor.segs
    assert seg.kind == SegmentKind.quiet and seg.duration_s == pytest.approx(1.3, abs=0.15)
    assert abs(embedder.calls[0][0] - seg.duration_s * RATE) < 0.02 * RATE  # only the sound was embedded
    await tap.aclose()


async def test_wall_time_is_segment_start(monkeypatch):
    tap, _, sensor, _ = _tap()
    marks: list[float] = []
    items = [40, lambda: marks.append(CLOCK.t), _ev(_S), 305, _ev(_E), 30]
    _script(monkeypatch, items)
    await _drive(_voice([], tap), _total(items))
    await _settle(tap)
    [seg] = sensor.segs
    # read when the segment ended, moved back by its length: the START moment (and the PRE_START_S kept before it), not
    # the END or the embedding time
    assert seg.start_ts == pytest.approx(WALL_OFFSET + marks[0] - PRE_START_S, abs=0.02)
    # speech time: the 3.05 s between START and END, 0.3 s kept from before START, minus the VAD's trailing silence
    assert seg.duration_s == pytest.approx(3.05 + PRE_START_S - TAIL, abs=0.03)
    await tap.aclose()


async def test_stream_end_closes_an_open_segment(monkeypatch):
    tap, _, sensor, _ = _tap()
    items = [5, _ev(_S), 250]  # no END: the stream ends (the stt_node's finally)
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
    assert ts == pytest.approx(wall() - (2.0 + TAIL), abs=0.05)  # the segment's start on the wall clock
    await tap.aclose()


# ---------- the audio path never feels it ----------

async def _scenario(monkeypatch, tap: VoiceTap | None, **voice_kw):
    """Three VAD segments, each followed by its FINAL; the turns delivered the way LiveKit commits them."""
    got: list = []
    items = [20, _ev(_S), 205, _ev(_E), _fin("em chào anh"), 20, _ev(_S), 205, _ev(_E), _fin("em làm backend"),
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


async def test_padded_sound_is_not_judged_but_real_speech_is():
    """A 0.5 s sound inside a 1.05 s VAD segment (it ends 0.55 s after the speech) is a short sound: never embedded.
    1.2 s of speech in the same kind of segment is judged on the speech, with a duration of 1.2 s."""
    embedder = FakeEmbedder()
    tap, _, sensor, _ = _tap(embedder, max_queue=10)
    t = _speak(tap, 0.0, 0.5)
    assert embedder.calls == [] and sensor.segs[0].duration_s == pytest.approx(0.5, abs=0.03)
    _speak(tap, t + 1.0, 1.2)
    await _settle(tap)
    assert len(embedder.calls) == 1 and abs(embedder.calls[0][0] - 1.2 * RATE) < 0.03 * RATE  # the silence is cut
    assert sensor.segs[1].duration_s == pytest.approx(1.2, abs=0.03)
    await tap.aclose()


async def test_vad_trailing_silence_comes_from_the_constructor():
    tap, embedder, sensor, _ = _tap(vad_tail_s=0.8)
    tap.speech_started(0.0)
    for i, f in enumerate(_frames(2.0), start=1):
        tap.push(f, i * 0.02)
    tap.speech_ended(2.0)
    await _settle(tap)
    assert sensor.segs[0].duration_s == pytest.approx(1.2, abs=0.03)
    await tap.aclose()


async def test_frames_before_start_are_kept_and_the_start_moves_back():
    tap, embedder, sensor, _ = _tap()
    for i, f in enumerate(_frames(1.0), start=1):  # sound before the START that arrives late
        tap.push(f, i * 0.02)
    tap.speech_started(1.0)
    for i, f in enumerate(_frames(1.0 + TAIL), start=1):
        tap.push(f, 1.0 + i * 0.02)
    end = 1.0 + 1.0 + TAIL
    tap.speech_ended(end)
    await _settle(tap)
    [seg] = sensor.segs
    assert seg.duration_s == pytest.approx(1.0 + PRE_START_S, abs=0.03)  # the ring is PRE_START_S, not the whole second
    assert seg.start_ts == pytest.approx(wall() - (1.0 + TAIL) - PRE_START_S, abs=0.03)
    assert abs(embedder.calls[0][0] - (1.0 + PRE_START_S) * RATE) < 0.03 * RATE
    await tap.aclose()


async def test_quiet_region_near_the_ai_is_agent_speaking():
    agent = Agent_()
    tap, embedder, sensor, _ = _tap(speaking=agent, max_queue=10)
    agent.on = True
    t = 0.0
    for f in _frames(1.0):  # the AI speaks for 1 s
        t += 0.02
        tap.push(f, t)
    agent.on = False
    ai_stopped = t
    for f in _frames(1.0):  # then 1 s of the candidate's silence
        t += 0.02
        tap.push(f, t)
    _region(tap, t)  # a region starting about 1 s after the AI stopped: inside the echo tail
    for f in _frames(2.0):  # 2 s more: past the tail
        t += 0.02
        tap.push(f, t)
    _region(tap, t)
    await _settle(tap)
    assert [s.kind for s in sensor.segs] == [SegmentKind.agent_speaking, SegmentKind.quiet]
    assert t - ai_stopped > AGENT_ECHO_TAIL_S
    await tap.aclose()


async def test_quiet_region_timing_and_ai_heard_during_it():
    agent = Agent_()
    tap, _, sensor, _ = _tap(speaking=agent)
    t = 0.0
    for f in _frames(3.0):
        t += 0.02
        tap.push(f, t)
    frames = _frames(PRE_ROLL_S + 1.2 + END_QUIET_S)
    total = sum(f.samples_per_channel / f.sample_rate for f in frames)
    tap.quiet_region(frames, None, t + total)  # start unknown: the tap works it out inside its guard
    await _settle(tap)
    [seg] = sensor.segs
    assert seg.kind == SegmentKind.quiet and seg.duration_s == pytest.approx(1.2, abs=0.01)
    assert seg.start_ts == pytest.approx(wall() - total + PRE_ROLL_S, abs=1e-6)
    agent.on = True  # the AI is heard while a region is handed over
    tap.push(_frames(0.02)[0], t + 10)
    tap.quiet_region(frames, t + 4.0, t + 4.0 + total)
    await _settle(tap)
    assert sensor.segs[1].kind == SegmentKind.agent_speaking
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
    assert embedder.calls[0][1] == RATE and abs(embedder.calls[0][0] - (2.0 - TAIL) * RATE) < 0.03 * RATE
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
    assert [round(s.start_ts, 2) for s in sensor.segs[1:]] == [round(x - 2.0 - TAIL, 2) for x in starts[-4:]]  # newest four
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


# ---------- the embedding is held back from the reply window (ai path) ----------

async def test_embedding_waits_for_the_ai_or_the_defer_time():
    assert EMBED_DEFER_S == 8.0
    tap, embedder, sensor, _ = _tap(embed_defer_s=0.3)
    start_wall = wall() - 2.0 - TAIL
    _speak(tap, 0.0, 2.0)
    await asyncio.sleep(0.1)
    assert embedder.calls == [] and sensor.segs == [] and len(tap._held) == 1  # still in the reply window
    await asyncio.sleep(0.4)  # EMBED_DEFER_S (here 0.3 s) after the segment ended
    await _settle(tap)
    assert len(embedder.calls) == 1 and len(sensor.segs) == 1
    assert sensor.segs[0].start_ts == pytest.approx(start_wall)  # the mark's time is still the segment start
    assert tap._timer is None and not tap._held
    await tap.aclose()


async def test_embedding_starts_when_the_ai_speaks():
    agent = Agent_()
    tap, embedder, sensor, _ = _tap(speaking=agent, embed_defer_s=30.0)
    t = _speak(tap, 0.0, 2.0)
    tap._clock = lambda: wall() + 50.0  # the test clock does not move: the second segment gets a later wall time
    t = _region(tap, t + 1.0)  # a second hold with no START between (a START would release the first one)
    await asyncio.sleep(0.1)
    assert embedder.calls == [] and len(tap._held) == 2
    agent.on = True  # the AI starts its reply: the hook is seen on the next candidate frame
    tap.push(_frames(0.02)[0], t + 0.02)
    await _settle(tap)
    assert len(embedder.calls) == 2 and len(sensor.segs) == 2 and not tap._held and tap._timer is None
    assert sensor.segs[0].start_ts < sensor.segs[1].start_ts  # in order
    await tap.aclose()


async def test_next_start_releases_the_held_segments_and_the_last_one_stays_held():
    tap, embedder, sensor, _ = _tap(embed_defer_s=0.6)
    _speak(tap, 0.0, 2.0)  # seg1 ends: held, due 0.6 s from now
    await asyncio.sleep(0.2)
    assert embedder.calls == [] and len(tap._held) == 1
    t2 = 10.0
    tap.speech_started(t2)  # the candidate speaks again: the reply window is not open, seg1 goes now
    await _settle(tap)
    assert len(embedder.calls) == 1 and not tap._held and tap._timer is None
    tap._clock = lambda: wall() + 50.0
    for i, f in enumerate(_frames(2.0 + TAIL), start=1):
        tap.push(f, t2 + i * 0.02)
    tap.speech_ended(t2 + 2.0 + TAIL)  # seg2 ends: held, due 0.6 s from now (0.8 s after seg1's end)
    await asyncio.sleep(0.5)  # past seg1's end + defer (0.7 s), before seg2's end + defer (0.8 s)
    await _settle(tap)
    assert len(embedder.calls) == 1 and len(tap._held) == 1  # the newest hold is not cut short by the first one's time
    tap.agent_frame(_frames(0.02)[0])  # the AI speaks
    await _settle(tap)
    assert len(embedder.calls) == 2 and len(sensor.segs) == 2 and not tap._held and tap._timer is None
    await tap.aclose()


async def test_held_segments_share_one_deadline_pushed_back_by_the_newest_hold():
    tap, embedder, sensor, _ = _tap(embed_defer_s=0.3)
    _region(tap, 0.0)  # held, due 0.3 s from now
    await asyncio.sleep(0.2)
    _region(tap, 10.0)  # held, the deadline moves to 0.3 s from now (0.5 s after the first)
    assert len(tap._held) == 2
    await asyncio.sleep(0.15)  # 0.35 s after the first hold: its own time is past, the shared one is not
    assert embedder.calls == [] and sensor.segs == [] and len(tap._held) == 2
    await asyncio.sleep(0.3)
    await _settle(tap)
    assert len(embedder.calls) == 2 and len(sensor.segs) == 2 and not tap._held and tap._timer is None
    await tap.aclose()


async def test_a_long_answer_of_many_segments_loses_none_and_holds_only_the_last():
    tap, embedder, sensor, _ = _tap(embed_defer_s=30.0, max_queue=4)
    t = 0.0
    for _ in range(10):  # START/END pairs, the AI silent: each START frees the one before
        t = _speak(tap, t + 0.5, 1.5)
        await _settle(tap)
    assert tap._dropped == 0
    assert len(embedder.calls) == 9 and len(tap._held) == 1
    tap.agent_frame(_frames(0.02)[0])  # the AI speaks
    await _settle(tap)
    assert len(embedder.calls) == 10 and not tap._held and tap._dropped == 0
    await tap.aclose()


async def test_embedding_starts_at_the_first_tts_frame():
    tap, embedder, sensor, _ = _tap(embed_defer_s=30.0)
    _speak(tap, 0.0, 2.0)
    await asyncio.sleep(0.05)
    assert embedder.calls == []
    tap.agent_frame(_frames(0.02)[0])
    await _settle(tap)
    assert len(embedder.calls) == 1 and len(sensor.segs) == 1
    await tap.aclose()


async def test_segment_ending_while_the_ai_speaks_is_embedded_at_once():
    agent = Agent_()
    agent.on = True
    tap, embedder, sensor, _ = _tap(speaking=agent, embed_defer_s=30.0)
    _speak(tap, 0.0, 2.0)
    await _settle(tap)
    assert len(embedder.calls) == 1 and not tap._held
    await tap.aclose()


async def test_close_drops_the_held_segments(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    sensor = VoiceSensor(min_enroll_s=1.0)  # enrols at once, so a signal after close would reach the feed
    tap, embedder, _, feed = _tap(FakeEmbedder([OTHER]), sensor, embed_defer_s=0.2)
    t = _speak(tap, 1.0, 2.0)
    for _ in range(2):  # more holds with no START between (a START would release the one before)
        t = _region(tap, t + 1.0)
    assert len(tap._held) == 3
    await tap.aclose()
    assert not tap._held and tap._timer is None
    await asyncio.sleep(0.4)  # past the defer time: nothing may start
    assert embedder.calls == [] and feed.emitted == [] and feed.closed
    [line] = [r.getMessage() for r in caplog.records if "session end" in r.getMessage()]
    assert "segments=0" in line


async def test_a_full_queue_made_of_held_segments_releases_them_instead_of_dropping(caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    tap, embedder, sensor, _ = _tap(embed_defer_s=0.5, max_queue=4)
    t = 0.0
    for _ in range(6):  # quiet regions well under the defer apart, no START, the AI silent: the embedder is idle
        t = _region(tap, t + 1.0)
        await asyncio.sleep(0.05)
    assert tap._dropped == 0 and not any("queue full" in r.getMessage() for r in caplog.records)
    await asyncio.sleep(0.7)
    await _settle(tap)
    assert len(embedder.calls) == 6 and len(sensor.segs) == 6 and not tap._held and tap._dropped == 0
    await tap.aclose()


async def test_held_segments_count_toward_the_queue_bound_when_the_embedder_is_behind(gate):
    tap, embedder, sensor, _ = _tap(FakeEmbedder(gate=gate), embed_defer_s=30.0, max_queue=3)
    t = _region(tap, 0.0)
    tap.agent_frame(_frames(0.02)[0])  # the AI speaks: the region goes to the worker and blocks in the embedder
    await asyncio.sleep(0.05)
    assert len(embedder.calls) == 1
    for _ in range(2):
        t = _region(tap, t + 1.0)
    tap.agent_frame(_frames(0.02)[0])  # two more waiting behind the busy embedder
    assert len(tap._jobs) == 2 and not tap._held
    t = _region(tap, t + 1.0)  # held: 2 + 1 = the bound
    assert tap._dropped == 0 and len(tap._held) == 1
    for _ in range(2):  # the embedder is really behind: the oldest queued check is lost, the hold is kept
        t = _region(tap, t + 1.0)
    assert len(tap._jobs) + len(tap._held) == 3 and tap._dropped == 2
    for _ in range(20):  # a blocked / hung embedder: queued + held must stay bounded however many more arrive
        t = _region(tap, t + 1.0)
        assert len(tap._jobs) + len(tap._held) <= 3 + 1  # max_queue, +1 for the one transient job right after a release
    queued = len(tap._jobs) + len(tap._held)
    gate.set()
    tap.agent_frame(_frames(0.02)[0])  # the AI speaks: whatever is held goes to the worker
    await _settle(tap)
    assert not tap._jobs and not tap._held and tap._timer is None
    assert len(embedder.calls) == 1 + queued and len(sensor.segs) == 1 + queued  # everything left is embedded
    assert len(embedder.calls) + tap._dropped == 1 + 2 + 1 + 2 + 20  # every region is either embedded or counted as dropped
    await asyncio.sleep(0.05)
    assert len(embedder.calls) == 1 + queued  # and nothing grows afterwards
    await tap.aclose()


async def test_observe_mode_embeds_at_once():
    tap, embedder, sensor, _ = _tap(embed_defer_s=30.0, expects_agent_refs=False)
    _speak(tap, 0.0, 2.0)
    await _settle(tap)
    assert len(embedder.calls) == 1 and len(sensor.segs) == 1 and not tap._held
    await tap.aclose()


async def test_aclose_does_not_swallow_a_cancel_aimed_at_the_caller():
    tap, _, sensor, feed = _tap()

    async def stubborn():  # a worker that takes a while to give way to its own cancel
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            await asyncio.sleep(0.3)

    tap._task = asyncio.create_task(stubborn())
    await asyncio.sleep(0)
    closing = asyncio.create_task(tap.aclose())
    await asyncio.sleep(0.05)  # aclose is waiting for the worker
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert closing.cancelled()
    assert feed.closed and tap._sensor is None  # the cleanup still ran
    await asyncio.sleep(0.4)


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


async def test_observe_mode_enrolling_without_ai_reference_does_not_warn(caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    tap, _, _, _ = _tap(FakeEmbedder([CAND]), VoiceSensor(), expects_agent_refs=False)
    t = 0.0
    for _ in range(6):
        t = _speak(tap, t + 1.0, 3.0)
    await _settle(tap)
    assert tap._sensor.enrolled and not any("no AI reference" in r.getMessage() for r in caplog.records)
    await tap.aclose()


# ---------- observe modes: another person's voice leaking into the candidate's mic ----------

async def _observe_run(interviewer_intro: bool):
    """A quan_sat-like session on the real sensor: an interviewer's 13.5 s intro leaks into the candidate's mic (voice
    OTHER, three segments), then the candidate answers (CAND, 12 s in four segments), then a prompter (OTHER) speaks
    while nobody else is talking. ``interviewer_intro``: the tap is told the interviewer talks (the guard) or not."""
    talking = Agent_()
    vectors = [OTHER] * 3 + [CAND] * 4 + [OTHER]
    tap, _, _, feed = _tap(FakeEmbedder(vectors), VoiceSensor(), speaking=talking, max_queue=20,
                           expects_agent_refs=False)
    t = 0.0
    for _ in range(3):
        talking.on = interviewer_intro
        t = _speak(tap, t + 1.0, 4.5)
    talking.on = False
    t += 2.0  # more than the echo tail: the next segment is the candidate's own
    for _ in range(4):
        t = _speak(tap, t + 1.0, 3.0)
    _speak(tap, t + 1.0, 3.0)  # the prompter
    await _settle(tap)
    return tap, feed


async def test_interviewer_echo_is_never_learned_as_the_candidate():
    tap, feed = await _observe_run(interviewer_intro=True)
    stats = tap._sensor.stats()
    # the candidate's voice is CAND (the answers), not the interviewer's long intro ...
    assert stats["enrolled"] and cosine_to(tap._sensor._candidate, CAND) > 0.99
    # ... so the candidate's own answers raise no mark and the prompter (nobody else talking) does: one "answer" mark.
    # (The three echo segments are still judged, at enrolment, as agent_speaking; they never taught the voice.)
    assert stats["signals_answer"] == 1 and stats["signals_agent_speaking"] == 3 and stats["candidate_flips"] == 0
    await tap.aclose()


async def test_without_the_guard_the_interviewer_echo_would_be_the_candidate():
    tap, feed = await _observe_run(interviewer_intro=False)  # the hook never says an interviewer talks
    stats = tap._sensor.stats()
    assert cosine_to(tap._sensor._candidate, OTHER) > 0.99  # the wrong voice was learned (what the guard prevents) ...
    assert stats["signals_answer"] == 4  # ... and each of the candidate's own answers was marked
    await tap.aclose()


async def test_a_prompter_while_nobody_else_speaks_is_marked():
    talking = Agent_()
    tap, _, sensor, feed = _tap(FakeEmbedder([CAND] * 5 + [OTHER]), VoiceSensor(), speaking=talking, max_queue=20,
                                expects_agent_refs=False)
    t = 0.0
    for _ in range(5):
        t = _speak(tap, t + 2.0, 3.0)
    t = _speak(tap, t + 2.0, 3.0)
    await _settle(tap)
    assert [kind for kind, _, _ in feed.emitted] == ["other_voice"]
    await tap.aclose()


async def test_interviewer_references_make_their_echo_not_a_mark_but_a_prompter_still_is(caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    talking = Agent_()
    # the interviewer's own audio (3 s) is the reference; echo of it (voice INTERVIEWER) on the candidate's track while
    # they talk; the candidate answers; a prompter (OTHER) speaks while the interviewer talks, then alone
    vectors = [INTERVIEWER] + [INTERVIEWER] * 3 + [CAND] * 4 + [OTHER, OTHER]
    tap, _, _, feed = _tap(FakeEmbedder(vectors), VoiceSensor(), speaking=talking, max_queue=20,
                           expects_agent_refs=False)
    for f in _frames(3.2, rate=24000):
        tap.agent_frame(f, "iv-s1-1")
    await _settle(tap)
    t = 0.0
    for _ in range(3):
        talking.on = True
        t = _speak(tap, t + 1.0, 4.5)
    talking.on = False
    t += 2.0
    for _ in range(4):
        t = _speak(tap, t + 1.0, 3.0)
    talking.on = True  # the prompter speaks at the same time as the interviewer ...
    t = _speak(tap, t + 2.0, 3.0)
    talking.on = False
    t = _speak(tap, t + 2.5, 3.0)  # ... and then alone
    await _settle(tap)
    stats = tap._sensor.stats()
    assert stats["agent_refs"] == 1 and stats["enrolled"] and cosine_to(tap._sensor._candidate, CAND) > 0.99
    # the three echo segments (agent_speaking, like the reference) are judged and let through; both prompter segments
    # are marked: against the candidate and the reference they are a stranger
    assert stats["signals_agent_speaking"] == 1 and stats["signals_answer"] == 1
    assert not any("no AI reference" in r.getMessage() for r in caplog.records)
    await tap.aclose()


async def test_references_are_kept_per_source_and_the_first_12_s_each():
    embedder = FakeEmbedder([AGENT])
    tap, _, sensor, _ = _tap(embedder, VoiceSensor(), max_queue=20)
    for source in ("iv-s1-1", "hr-s1-1"):
        for f in _frames(14.0, rate=24000):
            tap.agent_frame(f, source)
    await _settle(tap)
    assert sensor.stats()["agent_refs"] == 8  # 4 chunks of 3 s from each of the two interviewers
    await tap.aclose()


async def test_reference_sources_are_capped():
    tap, _, sensor, _ = _tap(FakeEmbedder([AGENT]), VoiceSensor(), max_queue=20)
    for n in range(7):
        for f in _frames(3.2, rate=24000):
            tap.agent_frame(f, f"iv-s1-{n}")
    await _settle(tap)
    assert sensor.stats()["agent_refs"] == voice_tap_module.MAX_REF_SOURCES
    await tap.aclose()


async def test_observe_mode_warns_about_missing_references_only_once_an_interviewer_spoke(caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)

    class FirstFails(FakeEmbedder):
        def embed(self, pcm, sample_rate):
            if not self.calls:
                self.calls.append((len(pcm), sample_rate, "int16"))
                raise ValueError("bad first")
            return super().embed(pcm, sample_rate)

    async def session(spoken_s: float):
        tap, _, _, _ = _tap(FirstFails([CAND]), VoiceSensor(), max_queue=20, expects_agent_refs=False)
        for f in _frames(spoken_s, rate=24000):
            tap.agent_frame(f, "iv-s1-1")
        await _settle(tap)
        t = 0.0
        for _ in range(6):
            t = _speak(tap, t + 1.0, 3.0)
        await _settle(tap)
        await tap.aclose()

    await session(0.0)  # no interviewer ever spoke: no warning
    assert not any("no AI reference" in r.getMessage() for r in caplog.records)
    await session(1.0)  # less than one chunk: no reference could exist yet
    assert not any("no AI reference" in r.getMessage() for r in caplog.records)
    await session(3.2)  # a chunk came in but its embedding failed: now it is worth one warning
    assert sum("no AI reference" in r.getMessage() for r in caplog.records) == 1


# ---------- session wiring ----------

def _v2():
    return SimpleNamespace(view={"mode": "ai"}, job_id="job-1")


def _fake_load(monkeypatch, sink: list) -> None:
    """``VoiceEmbedder.load`` records its path in ``sink`` and answers a ``FakeEmbedder``."""
    load = staticmethod(lambda path: sink.append(path) or FakeEmbedder())
    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", load)


def _start(v2, embedder=None):
    """What the session does before its ``try``: decide, then begin the load. Returns ``(load, feed)``."""
    source, feed = voice_session._start_voice_load(v2, embedder)
    return voice_session._begin_voice_load(source), feed


@pytest.fixture
def model_file(tmp_path, monkeypatch):
    """A model path that exists (the load itself is faked) and the switch on."""
    path = tmp_path / "model.onnx"
    path.write_bytes(b"x")
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", True)
    monkeypatch.setattr(voice_session.settings, "proctor_voice_model", str(path))
    return str(path)


async def test_no_load_when_the_model_is_missing(monkeypatch):
    seen: list = []
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", True)
    monkeypatch.setattr(voice_session.settings, "proctor_voice_model", "")
    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(lambda path: seen.append(path) or None))
    assert _start(_v2()) == (None, None)
    monkeypatch.setattr(voice_session.settings, "proctor_voice_model", "/no/such/model.onnx")
    assert _start(_v2()) == (None, None)
    assert seen == ["", "/no/such/model.onnx"]  # ``load`` is asked synchronously (it only logs one line)


async def test_tap_off_for_v1_and_when_switched_off(monkeypatch, model_file):
    loaded: list = []
    _fake_load(monkeypatch, loaded)
    assert _start(None) == (None, None)  # v1 / legacy: unchanged
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", False)
    assert _start(_v2()) == (None, None)
    assert loaded == []  # the model is not even loaded


async def test_tap_on_when_the_model_loads(monkeypatch, model_file):
    seen: list = []
    _fake_load(monkeypatch, seen)
    load, feed = _start(_v2())
    assert isinstance(feed, LocalProctorFeed)
    session = SimpleNamespace(vad=SimpleNamespace(min_silence_duration=0.8))
    tap = await voice_session._finish_voice_tap(load, feed, lambda: False, session)
    assert isinstance(tap, VoiceTap) and seen == [model_file]
    assert tap._vad_tail_s == 0.8  # read from the session's VAD
    await tap.aclose()
    assert feed.emit("other_voice", 1.0, "cao") is None  # closed with the tap


def test_vad_tail_comes_from_the_session_vad():
    assert voice_session._vad_tail_s(SimpleNamespace(vad=SimpleNamespace(min_silence_duration=0.7))) == 0.7
    assert voice_session._vad_tail_s(SimpleNamespace(vad=None)) == VAD_END_SILENCE_S
    assert voice_session._vad_tail_s(SimpleNamespace()) == VAD_END_SILENCE_S
    assert voice_session._vad_tail_s(SimpleNamespace(vad=SimpleNamespace(min_silence_duration=None))) == VAD_END_SILENCE_S


async def test_slow_or_failing_load_means_sensor_off(monkeypatch, model_file, caplog, gate):
    caplog.set_level(logging.INFO, logger=LOGGER)
    monkeypatch.setattr(voice_session, "VOICE_MODEL_LOAD_TIMEOUT_S", 0.1)
    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(lambda path: gate.wait(5) and FakeEmbedder()))
    load, feed = _start(_v2())
    assert await voice_session._finish_voice_tap(load, feed, lambda: False, SimpleNamespace()) is None
    assert load.cancelled() or load.done()
    assert any("not ready" in r.getMessage() for r in caplog.records)
    assert feed.emit("other_voice", 1.0, "cao") is None  # the unused feed was closed
    gate.set()

    def boom(path):
        raise RuntimeError("loader")

    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(boom))
    load, feed = _start(_v2())
    assert await voice_session._finish_voice_tap(load, feed, lambda: False, SimpleNamespace()) is None
    assert any("load failed (RuntimeError)" in r.getMessage() for r in caplog.records)


async def test_cancel_while_waiting_for_the_model_cancels_the_load(monkeypatch, model_file, gate):
    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(lambda path: gate.wait(5) and FakeEmbedder()))
    load, feed = _start(_v2())
    waiting = asyncio.create_task(voice_session._finish_voice_tap(load, feed, lambda: False, SimpleNamespace()))
    await asyncio.sleep(0.05)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert load.cancelled()  # nothing left waiting
    gate.set()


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


def _v2_rig(monkeypatch, *, loader, view=None):
    """A v2 session on fakes; returns ``(rig, wired kwargs, agents built, closed quiet clients, start of the run)``."""
    rig = _Rig(monkeypatch)
    wired: dict = {}
    agents: list = []
    closed_quiet: list = []
    monkeypatch.setattr(voice_session, "OrchestratorDriver",
                        lambda client, backend, iid, **kw: setattr(rig, "driver", _V2Driver(rig.log, kw)) or rig.driver)
    monkeypatch.setattr(voice_session, "wire_proctoring_v2", lambda *a, **kw: wired.update(kw) or (lambda: 1.0))
    monkeypatch.setattr(voice_session, "wire_voice_reports", lambda *a, **k: None)
    monkeypatch.setattr(voice_session, "HrMirrorV2", lambda room, sid: SimpleNamespace(on_view=None, republish=lambda: None))
    monkeypatch.setattr(voice_session, "wire_interviewer_presence", lambda *a, **k: None)
    monkeypatch.setattr(voice_session, "candidate_present", lambda room, sid: True)
    monkeypatch.setattr(voice_session, "_build_quiet_stt", lambda language: "quiet-client")

    async def close_quiet(client):
        closed_quiet.append(client)

    monkeypatch.setattr(voice_session, "_close_quiet_stt", close_quiet)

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
    run = lambda: asyncio.create_task(_run_orchestrator_session(rig.ctx, rig.metadata, None, v2))  # noqa: E731
    return rig, wired, agents, closed_quiet, run


async def _run_v2_session(monkeypatch, *, loader) -> tuple[dict, list]:
    """One v2 session that ends at once; returns the keyword args ``wire_proctoring_v2`` got and the voice agent."""
    _, wired, agents, _, run = _v2_rig(monkeypatch, loader=loader)
    assert await asyncio.wait_for(run(), 5.0) is True
    return wired, agents


async def test_tap_off_when_model_missing_wire_proctoring_gets_no_local_feed(monkeypatch):
    wired, agents = await _run_v2_session(monkeypatch, loader=lambda path: None)  # the model path is empty here
    assert "local" not in wired
    assert agents[0]._voice_tap is None


async def test_tap_on_wires_the_feed_and_closes_it_with_the_session(monkeypatch, model_file):
    wired, agents = await _run_v2_session(monkeypatch, loader=lambda path: FakeEmbedder())
    tap = agents[0]._voice_tap
    assert isinstance(tap, VoiceTap) and isinstance(wired["local"], LocalProctorFeed)
    assert tap._closed and tap._sensor is None  # closed on the way out: the vectors are gone


async def test_slow_model_load_leaves_the_session_unchanged(monkeypatch, model_file, gate):
    monkeypatch.setattr(voice_session, "VOICE_MODEL_LOAD_TIMEOUT_S", 0.1)
    started = asyncio.get_running_loop().time()
    wired, agents = await _run_v2_session(monkeypatch, loader=lambda path: gate.wait(5) and FakeEmbedder())
    assert asyncio.get_running_loop().time() - started < 2.0  # it did not wait for the load
    assert agents[0]._voice_tap is None  # sensor off; the feed given to the wiring is idle and closed
    wired["local"].emit("other_voice", 1.0, "cao")
    gate.set()


async def test_exit_through_an_error_closes_the_tap_and_the_clients(monkeypatch, model_file):
    rig, wired, agents, closed_quiet, run = _v2_rig(monkeypatch, loader=lambda path: FakeEmbedder())

    async def broken(*a, **k):
        raise RuntimeError("the view failed")

    monkeypatch.setattr(voice_session, "await_candidate_view", broken)
    with pytest.raises(RuntimeError):
        await asyncio.wait_for(run(), 5.0)
    tap = agents[0]._voice_tap
    assert isinstance(tap, VoiceTap) and tap._closed and tap._sensor is None
    assert closed_quiet == ["quiet-client"]


async def test_cancel_during_the_model_load_leaks_nothing(monkeypatch, model_file, gate):
    monkeypatch.setattr(voice_session, "VOICE_MODEL_LOAD_TIMEOUT_S", 30.0)
    rig, wired, agents, closed_quiet, run = _v2_rig(monkeypatch, loader=lambda path: gate.wait(5) and FakeEmbedder())
    loads: list = []
    original = voice_session._begin_voice_load
    monkeypatch.setattr(voice_session, "_begin_voice_load", lambda src: (loads.append(original(src)), loads[-1])[1])
    task = run()
    for _ in range(100):  # the session waits for the model, after the connect
        await asyncio.sleep(0.02)
        if "connect" in rig.log:
            break
    await asyncio.sleep(0.1)
    assert not task.done() and not loads[0].done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert loads[0].cancelled()  # the load task is gone with the session
    assert closed_quiet == ["quiet-client"]  # the STT client was closed on the way out
    gate.set()


# ---------- prewarm: the model is loaded once per worker process ----------

def _proc():
    return SimpleNamespace(userdata={})


def test_prewarm_stores_the_embedder_in_the_process(monkeypatch, model_file, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    emb, seen = FakeEmbedder(), []
    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(lambda path: seen.append(path) or emb))
    proc = _proc()
    voice_session.prewarm_voice_embedder(proc)
    assert proc.userdata == {voice_session.VOICE_EMBEDDER_KEY: emb} and seen == [model_file]
    assert voice_session._prewarmed_embedder(SimpleNamespace(proc=proc)) is emb


def test_prewarm_does_nothing_when_off_or_without_a_path(monkeypatch, model_file):
    seen: list = []
    _fake_load(monkeypatch, seen)
    proc = _proc()
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", False)
    voice_session.prewarm_voice_embedder(proc)
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", True)
    monkeypatch.setattr(voice_session.settings, "proctor_voice_model", "")
    voice_session.prewarm_voice_embedder(proc)
    assert proc.userdata == {} and seen == []  # the model is not even loaded


def test_prewarm_failure_logs_one_info_line_and_leaves_none(monkeypatch, model_file, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)

    def boom(path):
        raise RuntimeError("loader")

    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(boom))
    proc = _proc()
    voice_session.prewarm_voice_embedder(proc)  # never raises: it must not stop the worker
    assert proc.userdata == {}
    lines = [r for r in caplog.records if "voice check" in r.getMessage()]
    assert len(lines) == 1 and lines[0].levelno == logging.INFO and "RuntimeError" in lines[0].getMessage()
    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(lambda path: None))  # an unusable model
    voice_session.prewarm_voice_embedder(proc)
    assert proc.userdata == {}


def test_prewarm_gives_up_after_the_timeout(monkeypatch, model_file, caplog, gate):
    caplog.set_level(logging.INFO, logger=LOGGER)
    monkeypatch.setattr(voice_session, "PREWARM_LOAD_TIMEOUT_S", 0.1)
    monkeypatch.setattr(voice_session.VoiceEmbedder, "load", staticmethod(lambda path: gate.wait(5) and FakeEmbedder()))
    proc = _proc()
    started = time.monotonic()
    voice_session.prewarm_voice_embedder(proc)
    assert time.monotonic() - started < 2.0  # it did not wait for the load
    assert proc.userdata == {}
    lines = [r for r in caplog.records if "voice check" in r.getMessage()]
    assert len(lines) == 1 and lines[0].levelno == logging.INFO and "not loaded in" in lines[0].getMessage()
    gate.set()
    time.sleep(0.1)  # the late result is dropped
    assert proc.userdata == {}


def test_prewarmed_embedder_lookup_never_raises():
    assert voice_session._prewarmed_embedder(SimpleNamespace()) is None
    assert voice_session._prewarmed_embedder(SimpleNamespace(proc=SimpleNamespace(userdata=None))) is None
    assert voice_session._prewarmed_embedder(SimpleNamespace(proc=_proc())) is None


def test_the_worker_registers_the_prewarm():
    from app.agents.interview.agent import build_worker_options

    assert build_worker_options().prewarm_fnc is voice_session.prewarm_voice_embedder


async def test_prewarmed_embedder_is_taken_at_once_without_an_await(monkeypatch, model_file):
    loaded: list = []
    _fake_load(monkeypatch, loaded)
    emb = FakeEmbedder()
    source, feed = voice_session._start_voice_load(_v2(), emb)
    assert source is emb and isinstance(feed, LocalProctorFeed)
    assert voice_session._begin_voice_load(source) is emb  # no task
    coro = voice_session._finish_voice_tap(emb, feed, lambda: False, SimpleNamespace(), vad_tail_s=1.2)
    with pytest.raises(StopIteration) as done:  # it finished at the first step: nothing was awaited
        coro.send(None)
    tap = done.value.value
    assert isinstance(tap, VoiceTap) and tap._embedder is emb and tap._vad_tail_s == 1.2
    assert loaded == []  # no load at all
    await tap.aclose()


async def test_prewarmed_embedder_still_needs_the_switch_and_a_v2_job(monkeypatch, model_file):
    emb = FakeEmbedder()
    assert voice_session._start_voice_load(None, emb) == (None, None)
    monkeypatch.setattr(voice_session.settings, "proctor_voice_check", False)
    assert voice_session._start_voice_load(_v2(), emb) == (None, None)


async def test_a_whole_session_uses_the_prewarmed_embedder_and_loads_nothing(monkeypatch, model_file):
    loaded: list = []
    rig, wired, agents, _, run = _v2_rig(monkeypatch, loader=lambda path: loaded.append(path) or FakeEmbedder())
    emb = FakeEmbedder()
    rig.ctx.proc = SimpleNamespace(userdata={voice_session.VOICE_EMBEDDER_KEY: emb})
    begun: list = []
    original = voice_session._begin_voice_load
    monkeypatch.setattr(voice_session, "_begin_voice_load", lambda src: (begun.append(src), original(src))[1])
    assert await asyncio.wait_for(run(), 5.0) is True
    tap = agents[0]._voice_tap
    assert isinstance(tap, VoiceTap) and tap._embedder is emb and isinstance(wired["local"], LocalProctorFeed)
    assert loaded == [] and begun == [emb]  # no load task was ever made
    assert tap._closed  # and it closes with the session as before


async def test_without_a_prewarmed_embedder_the_session_falls_back_to_the_bounded_load(monkeypatch, model_file):
    loaded: list = []
    rig, wired, agents, _, run = _v2_rig(monkeypatch, loader=lambda path: loaded.append(path) or FakeEmbedder())
    assert await asyncio.wait_for(run(), 5.0) is True  # ``ctx.proc`` is absent in this rig
    assert loaded == [model_file] and isinstance(agents[0]._voice_tap, VoiceTap)


async def test_a_sync_error_before_the_try_starts_no_load(monkeypatch, model_file):
    """R2: the load task is made as the last statement before the ``try`` that cancels it, so an exception raised by the
    code in between (here the keepalive start) cannot leave a load task behind."""
    rig, wired, agents, closed_quiet, run = _v2_rig(monkeypatch, loader=lambda path: FakeEmbedder())
    begun: list = []
    original = voice_session._begin_voice_load
    monkeypatch.setattr(voice_session, "_begin_voice_load", lambda src: begun.append(src) or original(src))

    def boom(self) -> None:
        raise RuntimeError("keepalive")

    monkeypatch.setattr(_V2Driver, "start_keepalive", boom)
    with pytest.raises(RuntimeError, match="keepalive"):
        await asyncio.wait_for(run(), 5.0)
    assert begun == []  # the load never started


@pytest.mark.skipif(not os.environ.get("VOICE_TAP_REAL_RESAMPLER"), reason="starts livekit's native runtime (see FakeResampler)")
def test_real_resampler():
    pcm = voice_tap_module.to_pcm16k(_frames(2.0, rate=48000) + _frames(1.0, rate=24000) + _frames(1.0, rate=16000))
    assert pcm.dtype == np.int16 and abs(len(pcm) - 4 * RATE) < 0.02 * RATE
    assert len(voice_tap_module.to_pcm16k(_frames(9.0), 6.0)) == 6 * RATE
    stereo = [make_frame(LOUD, 0, sr=48000, frame_s=0.5, channels=2)]
    assert abs(len(voice_tap_module.to_pcm16k(stereo)) - 0.5 * RATE) < 0.02 * RATE
