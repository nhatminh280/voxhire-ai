"""Tap of the other_voice sensor on the screening ``ai`` voice worker.

It watches the candidate's frames (cut into segments by the stt_node's VAD events, or handed over as a quiet-check
region) and the AI's own TTS frames, embeds them in a thread executor, and passes the vectors to the ``VoiceSensor``;
its signals go to the worker-local proctoring feed. Silent and passive: nothing here changes a frame, a turn, a
transcript or a delay.

Hard rules (the audio path and every turn must be identical with the sensor off or failing):
- Every public call is cheap and synchronous (list appends, a clock read); the embedding runs in the process's
  one-thread executor behind a bounded queue (``max_queue``, the oldest dropped, the count logged); nothing waits for it.
- Every call into the embedder, the sensor and the feed is caught: one warning per call name (type only), then that
  check is simply lost. An exception never reaches the audio path or a turn.
- Event loop only: the sensor and the feed are not thread-safe, so they are touched only on the loop, after the
  executor's ``await``; the executor function only converts audio and embeds it.
- Voiceprints are biometric data: vectors live in memory only, are dropped at ``aclose`` and are never logged. Logs
  carry counts and durations only.

Segment kinds (a ruling): ``agent_speaking`` when the segment overlaps the AI's playback at any time or starts within
``AGENT_ECHO_TAIL_S`` after the AI stopped (its echo can still be in the mic); ``answer`` otherwise. A quiet-check
region is ``quiet``, unless the AI was heard during it or within ``AGENT_ECHO_TAIL_S`` before it (then ``agent_speaking``:
low-level sound right after the AI is most likely its echo; such segments are judged the same but never teach the voice).

Durations are SPEECH time, not the window the VAD / quiet check hands over: a VAD segment ends ``vad_tail_s`` after the
speech stopped (silero ``min_silence_duration``) and its START comes late, so ``PRE_START_S`` of frames before START are
kept and the trailing silence is cut; a quiet-check region carries ``PRE_ROLL_S`` before and ``END_QUIET_S`` after the
sound, both cut. The 1 s rule and the embedded audio use that speech time only.

The reply-latency window: a finished candidate segment is the moment the AI is about to answer (an answer is often several
VAD segments, and the reply comes after the last), so on the ``ai`` path its embedding (about 200 ms of one core) is held
back, together with every other held segment, until the first of: the AI starts speaking (the speaking hook, or its first
TTS frame); the candidate's next VAD START (they speak again, so no reply is pending); ``EMBED_DEFER_S`` after the LATEST
hold (one shared deadline, each new hold pushes it back). The mark's time stays the segment's start. The observe modes
(``expects_agent_refs=False``: nobody replies there) embed at once. Held segments count toward ``max_queue`` and are
dropped at ``aclose`` like queued ones, so segments still held at an abrupt end (the job ends before the AI speaks again)
are not judged.
"""
import asyncio
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import NamedTuple

import numpy as np
from livekit import rtc

from app.agents.interview.v2.proctor_v2 import LocalProctorFeed
from app.agents.interview.voice.quiet_check import END_QUIET_S, PRE_ROLL_S
from app.proctor.voice import SegmentKind, VoiceSegment, VoiceSensor
from app.proctor.voice_embed import TARGET_RATE, VoiceEmbedder

logger = logging.getLogger("interview-agent")

AGENT_ECHO_TAIL_S = 1.5  # a segment starting this soon after the AI stopped may hold its echo (Claude chọn)
MAX_EMBED_S = 6.0  # only the first part of a longer segment is embedded; the duration given to the sensor stays real (Claude chọn)
AGENT_REF_S = 12.0  # the AI's reference voice is taken from the first this-much of its TTS audio (Claude chọn)
AGENT_CHUNK_S = 3.0  # ... cut into chunks of this length, one reference each (Claude chọn)
MAX_REF_SOURCES = 4  # observe modes: at most this many interviewers give reference voices (Claude chọn)
PRE_START_S = 0.3  # frames kept from before a VAD START (it comes late: min_speech_duration, a running STT request) (Claude chọn)
EMBED_DEFER_S = 8.0  # ai path fallback only (turns the AI does not answer): held segments go this long after the latest hold (Claude chọn)
VAD_END_SILENCE_S = 0.55  # the VAD's trailing silence when the session's VAD does not say (silero min_silence_duration)
_EPS = 1e-6


_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()


def _embed_pool() -> ThreadPoolExecutor:
    """The process's one embedding thread, made at the first use and shared by every tap: the embedder serialises its
    callers anyway, and a tap per thread would pile up threads (and their memory) for nothing. It idles between jobs."""
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voice-embed")
        return _pool


class _RefBuf:
    """One reference-voice source's audio waiting to fill a chunk."""

    __slots__ = ("frames", "buf_s", "total_s")

    def __init__(self) -> None:
        self.frames: list[rtc.AudioFrame] = []
        self.buf_s = 0.0
        self.total_s = 0.0


class _Job(NamedTuple):
    kind: SegmentKind | None  # None: an AI reference chunk
    start_ts: float
    duration_s: float  # speech time (what the sensor gets)
    frames: list[rtc.AudioFrame]
    skip_s: float = 0.0  # audio cut from the start of ``frames`` before embedding
    embed_s: float | None = None  # at most this much is embedded


def _duration(frame: rtc.AudioFrame) -> float:
    return frame.samples_per_channel / frame.sample_rate


def to_pcm16k(frames: list[rtc.AudioFrame], max_s: float | None = None, skip_s: float = 0.0) -> np.ndarray:
    """Mono int16 PCM at ``TARGET_RATE`` from frames of any rate / channel count (the one rate the embedder ever sees).

    Runs of frames with the same format are resampled with ``rtc.AudioResampler``; a 16 kHz mono run is used as is.
    ``skip_s`` seconds are cut from the start, then at most ``max_s`` are kept. Raises on no audio. Meant for the
    executor (it touches no shared state)."""
    parts: list[np.ndarray] = []
    run: list[rtc.AudioFrame] = []

    def flush_run() -> None:
        if not run:
            return
        rate, channels = run[0].sample_rate, run[0].num_channels
        if rate == TARGET_RATE:
            chunks = [np.frombuffer(f.data, dtype=np.int16) for f in run]
        else:
            resampler = rtc.AudioResampler(rate, TARGET_RATE, num_channels=channels)
            out: list[rtc.AudioFrame] = []
            for f in run:
                out.extend(resampler.push(f))
            out.extend(resampler.flush())
            chunks = [np.frombuffer(o.data, dtype=np.int16) for o in out]
        if chunks:
            arr = np.concatenate(chunks)
            if channels > 1:
                arr = arr[: len(arr) // channels * channels].reshape(-1, channels).mean(axis=1).astype(np.int16)
            parts.append(arr)
        run.clear()

    for frame in frames:
        if run and (frame.sample_rate, frame.num_channels) != (run[0].sample_rate, run[0].num_channels):
            flush_run()
        run.append(frame)
    flush_run()
    if not parts:
        raise ValueError("no audio")
    pcm = np.concatenate(parts)[int(skip_s * TARGET_RATE):]
    return pcm if max_s is None else pcm[: int(max_s * TARGET_RATE)]


class VoiceTap:
    """Cuts the candidate's audio into voice segments and the AI's TTS into reference chunks; embeds them off the loop.

    Callers (all on the event loop, all cheap, none raises): ``push`` every candidate frame, ``speech_started`` /
    ``speech_ended`` on the VAD's START / END, ``quiet_region`` for a region of sound the VAD missed, ``agent_frame``
    for every frame of the AI's TTS, ``aclose`` when the session ends. Times with ``_mono`` are ``time.monotonic``
    values the caller read (the tap has no mono clock of its own); ``clock`` is the wall clock (``time.time``) the
    marks use, read when a segment ends and moved back to the segment's start.
    """

    def __init__(
        self,
        embedder: VoiceEmbedder,
        sensor: VoiceSensor,
        feed: LocalProctorFeed,
        *,
        agent_speaking: Callable[[], bool],
        clock: Callable[[], float] = time.time,
        max_queue: int = 4,
        vad_tail_s: float = VAD_END_SILENCE_S,
        expects_agent_refs: bool = True,
        embed_defer_s: float = EMBED_DEFER_S,
    ) -> None:
        self._embedder = embedder
        self._sensor: VoiceSensor | None = sensor
        self._feed = feed
        self._agent_speaking = agent_speaking
        self._clock = clock
        self._max_queue = max(1, max_queue)
        # False in the observe modes: no TTS there, so no AI references to warn about
        self._expects_agent_refs = expects_agent_refs
        self._vad_tail_s = max(0.0, vad_tail_s)  # a VAD segment's trailing silence (cut from its speech time)
        # the ai path holds a finished segment back from the reply window; the observe modes embed at once
        self._defer_s = max(0.0, embed_defer_s) if expects_agent_refs else 0.0
        self._held: deque[_Job] = deque()  # ended segments waiting for the AI, the next START or the shared deadline
        self._deadline = 0.0  # loop time the held segments are released at: the newest hold + defer
        self._timer: asyncio.TimerHandle | None = None
        self._jobs: deque[_Job] = deque()  # candidate segments waiting to be embedded (bounded)
        self._agent_jobs: deque[_Job] = deque()  # the AI's reference chunks (at most AGENT_REF_S / AGENT_CHUNK_S)
        self._task: asyncio.Task | None = None
        self._closed = False
        self._failed: set[str] = set()  # call names that raised once (one warning each)
        self._dropped = 0  # candidate segments dropped from a full queue
        self._embed_failures = 0
        self._enrol_checked = False
        # candidate side
        self._last_mono: float | None = None
        self._agent_now = False
        self._agent_seen: float | None = None  # mono time the AI was last seen speaking
        self._open = False
        self._start_mono = 0.0
        self._overlap = False
        self._seg_frames: list[rtc.AudioFrame] = []
        self._seg_total_s = 0.0  # every frame of the open segment (the pre-START ring included)
        self._seg_stored_s = 0.0  # ... of which kept (enough for the first MAX_EMBED_S of speech)
        self._ring: deque[tuple[rtc.AudioFrame, float]] = deque()  # the last PRE_START_S before a START (by reference)
        self._ring_s = 0.0
        self._seg_pre_s = 0.0  # ... of the open segment's frames, those from before its START
        # AI side
        self._agent_bufs: dict[object, _RefBuf] = {}  # per voice source (None: the AI's TTS; else an interviewer)
        self._agent_heard_s = 0.0  # reference audio taken from every source together

    # ----- calls from the stt_node / tts_node (event loop) -----

    def push(self, frame: rtc.AudioFrame, now_mono: float) -> None:
        """One candidate frame that arrived at ``now_mono``."""
        self._guarded("push", self._push, frame, now_mono)

    def speech_started(self, now_mono: float) -> None:
        """The VAD opened a segment."""
        self._guarded("speech_started", self._speech_started, now_mono)

    def speech_ended(self, now_mono: float) -> None:
        """The VAD closed its segment (or the stream ended): the segment goes to the embedding queue."""
        self._guarded("speech_ended", self._speech_ended, now_mono)

    def quiet_region(
        self, frames: list[rtc.AudioFrame], start_mono: float | None, now_mono: float | None = None
    ) -> None:
        """A quiet-check region (sound the VAD missed) that began at ``start_mono`` (None: ``now_mono`` minus its
        length); ``now_mono`` defaults to the last frame's time."""
        self._guarded("quiet_region", self._quiet_region, frames, start_mono, now_mono)

    def agent_frame(self, frame: rtc.AudioFrame, source: object = None) -> None:
        """One frame of the AI's own TTS (``source`` None) or of an interviewer's speech (observe modes: ``source`` is
        that interviewer's identity): the first ``AGENT_REF_S`` seconds of each source become voice references."""
        self._guarded("agent_frame", self._agent_frame, frame, source)

    async def aclose(self) -> None:
        """Cancel the pending embeddings, log the counts once, drop every vector and close the feed. Never raises;
        nothing is emitted after it."""
        if self._closed:
            return
        self._closed = True
        try:
            task = self._task
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        finally:  # also when the caller itself is cancelled here: the cleanup is synchronous, the cancel goes on
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._held.clear()
            self._jobs.clear()
            self._agent_jobs.clear()
            self._seg_frames, self._open = [], False
            self._agent_bufs.clear()
            self._ring.clear()
            sensor, self._sensor = self._sensor, None
            if sensor is not None:
                stats = self._guarded("stats", sensor.stats) or {}
                stats = {**stats, "queue_dropped": self._dropped, "embed_failed": self._embed_failures}
                logger.info("voice check: session end, %s", " ".join(f"{k}={v}" for k, v in stats.items()))
            self._guarded("feed.close", self._feed.close)

    # ----- internals -----

    def _guarded(self, name: str, fn: Callable, *args):  # noqa: ANN202
        """``fn(*args)``; an exception is logged once per ``name`` (its type only) and counts as nothing happened."""
        try:
            return fn(*args)
        except Exception as exc:  # noqa: BLE001 - the voice check must never break the audio or a turn
            if name not in self._failed:
                self._failed.add(name)
                logger.warning("voice check %s failed: %s", name, type(exc).__name__)
            return None

    def _poll_agent(self, now: float) -> None:
        try:
            speaking = bool(self._agent_speaking())
        except Exception:  # noqa: BLE001 - a hook must never break the audio
            speaking = False
        self._agent_now = speaking
        if speaking:
            self._agent_seen = now
            if self._open:
                self._overlap = True
            if self._held:  # the AI is speaking: the reply window is over, embed what was held back
                self._release_held()

    def _push(self, frame: rtc.AudioFrame, now: float) -> None:
        if self._closed:
            return
        self._last_mono = now
        self._poll_agent(now)
        dur = _duration(frame)
        if not self._open:  # the last PRE_START_S, by reference: a START comes late and would lose the head
            self._ring.append((frame, dur))
            self._ring_s += dur
            while len(self._ring) > 1 and self._ring_s - self._ring[0][1] >= PRE_START_S:
                self._ring_s -= self._ring.popleft()[1]
            return
        self._seg_total_s += dur
        if self._seg_stored_s < MAX_EMBED_S + self._vad_tail_s:  # past it the rest is never embedded: not kept
            self._seg_frames.append(frame)
            self._seg_stored_s += dur

    def _speech_started(self, now: float) -> None:
        if self._closed:
            return
        if self._open:  # a lost END: close the earlier segment at this moment
            self._speech_ended(now)
        self._last_mono = now
        self._poll_agent(now)
        if self._held:  # the candidate speaks again: no reply is pending, so the reply window is not open
            self._release_held()
        tail = self._agent_seen is not None and now - self._agent_seen < AGENT_ECHO_TAIL_S
        self._open, self._start_mono = True, now
        self._overlap = self._agent_now or tail
        self._seg_frames = [f for f, _ in self._ring]
        self._seg_total_s = self._seg_stored_s = self._seg_pre_s = self._ring_s
        self._ring.clear()
        self._ring_s = 0.0

    def _speech_ended(self, now: float) -> None:
        if self._closed or not self._open:
            return
        self._last_mono = now
        self._poll_agent(now)
        frames, total, start, overlap = self._seg_frames, self._seg_total_s, self._start_mono, self._overlap
        pre_s = self._seg_pre_s
        self._open, self._seg_frames, self._seg_total_s, self._seg_stored_s = False, [], 0.0, 0.0
        if total <= 0.0 or not frames:
            return
        kind = SegmentKind.agent_speaking if overlap else SegmentKind.answer
        speech_s = total - self._vad_tail_s  # the VAD ends its segment this long after the speech stopped
        self._submit(kind, self._wall_start(now, start) - pre_s, speech_s, frames)

    def _quiet_region(self, frames: list[rtc.AudioFrame], start: float | None, now: float | None) -> None:
        if self._closed or not frames:
            return
        now = self._last_mono if now is None else now
        total = sum(_duration(f) for f in frames)
        if start is None:
            start = 0.0 if now is None else now - total
        # the region carries PRE_ROLL_S before the sound and END_QUIET_S of quiet after it: neither is speech
        speech_s = total - PRE_ROLL_S - END_QUIET_S
        seen = self._agent_seen
        near_ai = self._agent_now or (seen is not None and seen > start - AGENT_ECHO_TAIL_S)
        kind = SegmentKind.agent_speaking if near_ai else SegmentKind.quiet
        self._submit(kind, self._wall_start(now, start) + PRE_ROLL_S, speech_s, frames, skip_s=PRE_ROLL_S)

    def _wall_start(self, now: float | None, start: float) -> float:
        """Wall-clock time of a moment that was ``now - start`` seconds ago."""
        return self._clock() - (0.0 if now is None else now - start)

    def _submit(
        self, kind: SegmentKind, start_ts: float, speech_s: float, frames: list[rtc.AudioFrame], skip_s: float = 0.0
    ) -> None:
        sensor = self._sensor
        if sensor is None:
            return
        speech_s = max(0.0, speech_s)
        if speech_s < sensor.min_segment_s:  # the sensor never judges it: no embedding, it is only counted
            self._sensor_add(VoiceSegment(start_ts, speech_s, kind, np.zeros(1, dtype=np.float32)))
            return
        job = _Job(kind, start_ts, speech_s, frames, skip_s, min(speech_s, MAX_EMBED_S))
        while self._jobs and len(self._jobs) + len(self._held) >= self._max_queue:  # the embedder is behind: oldest lost
            self._jobs.popleft()
            self._dropped += 1
            if self._dropped == 1:
                logger.warning("voice check: embedding queue full, dropping the oldest segment (max %d)",
                               self._max_queue)
        if len(self._held) >= self._max_queue:  # only the hold fills it, the embedder is idle: release, never drop
            self._release_held()  # (at most max_queue jobs plus the new one below: the next submit trims it)
        if self._defer_s > 0.0 and not self._agent_now:
            self._held.append(job)
            self._deadline = asyncio.get_running_loop().time() + self._defer_s  # the newest hold pushes it back for all
            self._arm_timer()
        else:
            self._jobs.append(job)
            self._ensure_worker()

    def _arm_timer(self) -> None:
        """(Re)arm the one timer at the shared deadline; the old handle is cancelled."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self._held or self._closed:
            return
        loop = asyncio.get_running_loop()
        self._timer = loop.call_later(max(0.0, self._deadline - loop.time()), self._on_timer)

    def _on_timer(self) -> None:
        self._timer = None
        self._guarded("release_held", self._release_held)

    def _release_held(self) -> None:
        """Hand every held segment to the embedding queue, in order, and stop the timer."""
        if self._closed:
            return
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        while self._held:
            self._jobs.append(self._held.popleft())
        if self._jobs:
            self._ensure_worker()

    def _agent_frame(self, frame: rtc.AudioFrame, source: object) -> None:
        if self._closed:
            return
        if self._held:  # the AI's voice is playing: nothing is waiting for a reply any more
            self._release_held()
        buf = self._agent_bufs.get(source)
        if buf is None:
            if len(self._agent_bufs) >= MAX_REF_SOURCES:
                return
            buf = self._agent_bufs[source] = _RefBuf()
        if buf.total_s >= AGENT_REF_S:
            return
        dur = _duration(frame)
        buf.frames.append(frame)
        buf.buf_s += dur
        buf.total_s += dur
        self._agent_heard_s += dur
        if buf.buf_s + _EPS >= AGENT_CHUNK_S:
            self._agent_jobs.append(_Job(None, 0.0, buf.buf_s, buf.frames))
            buf.frames, buf.buf_s = [], 0.0
            self._ensure_worker()

    def _ensure_worker(self) -> None:
        if self._closed or (self._task is not None and not self._task.done()):
            return
        self._task = asyncio.get_running_loop().create_task(self._drain())

    async def _drain(self) -> None:
        """Embed the queued audio one job at a time, the AI's references first; the sensor and the feed are used here,
        on the loop, after each ``await``."""
        loop = asyncio.get_running_loop()
        while not self._closed:
            if self._agent_jobs:
                job = self._agent_jobs.popleft()
            elif self._jobs:
                job = self._jobs.popleft()
            else:
                return
            try:
                vector = await loop.run_in_executor(_embed_pool(), self._embed, job)
            except Exception as exc:  # noqa: BLE001 - a failing embedder only loses this check
                self._embed_failures += 1
                if "embed" not in self._failed:
                    self._failed.add("embed")
                    logger.warning("voice check embed failed: %s", type(exc).__name__)
                continue
            if self._closed:
                return
            if job.kind is None:
                sensor = self._sensor
                if sensor is not None:
                    self._guarded("add_agent", sensor.add_agent, vector)
            else:
                self._sensor_add(VoiceSegment(job.start_ts, job.duration_s, job.kind, vector))

    def _embed(self, job: _Job) -> np.ndarray:
        """Executor thread: 16 kHz int16 PCM of the job's speech (at most ``MAX_EMBED_S``) -> vector. Touches nothing
        shared."""
        return self._embedder.embed(to_pcm16k(job.frames, job.embed_s, job.skip_s), TARGET_RATE)

    def _sensor_add(self, seg: VoiceSegment) -> None:
        sensor = self._sensor
        if sensor is None or self._closed:
            return
        was_enrolled = bool(self._guarded("enrolled", lambda: sensor.enrolled))
        signals = self._guarded("sensor.add", sensor.add, seg) or []
        if not was_enrolled and not self._enrol_checked and self._guarded("enrolled", lambda: sensor.enrolled):
            self._enrol_checked = True
            stats = self._guarded("stats", sensor.stats) or {}
            # warn when references are expected (the AI path) or once enough reference audio came in (observe modes: an
            # interviewer spoke at least one chunk) and still none exists; no interviewer ever spoke: no warning
            expected = self._expects_agent_refs or self._agent_heard_s >= AGENT_CHUNK_S
            if expected and not stats.get("agent_refs", 1):
                logger.warning("voice check: enrolled with no AI reference voice (agent_refs=0, segments=%s)",
                               stats.get("segments"))
        for signal in signals:
            self._guarded("feed.emit", self._feed.emit, "other_voice", signal.ts, signal.level)
