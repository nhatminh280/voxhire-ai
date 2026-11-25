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
``AGENT_ECHO_TAIL_S`` after the AI stopped (its echo can still be in the mic); ``answer`` otherwise; a quiet-check
region is ``quiet``.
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
from app.proctor.voice import SegmentKind, VoiceSegment, VoiceSensor
from app.proctor.voice_embed import TARGET_RATE, VoiceEmbedder

logger = logging.getLogger("interview-agent")

AGENT_ECHO_TAIL_S = 1.5  # a segment starting this soon after the AI stopped may hold its echo (Claude chọn)
MAX_EMBED_S = 6.0  # only the first part of a longer segment is embedded; the duration given to the sensor stays real (Claude chọn)
AGENT_REF_S = 12.0  # the AI's reference voice is taken from the first this-much of its TTS audio (Claude chọn)
AGENT_CHUNK_S = 3.0  # ... cut into chunks of this length, one reference each (Claude chọn)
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


class _Job(NamedTuple):
    kind: SegmentKind | None  # None: an AI reference chunk
    start_ts: float
    duration_s: float
    frames: list[rtc.AudioFrame]


def _duration(frame: rtc.AudioFrame) -> float:
    return frame.samples_per_channel / frame.sample_rate


def to_pcm16k(frames: list[rtc.AudioFrame], max_s: float | None = None) -> np.ndarray:
    """Mono int16 PCM at ``TARGET_RATE`` from frames of any rate / channel count (the one rate the embedder ever sees).

    Runs of frames with the same format are resampled with ``rtc.AudioResampler``; a 16 kHz mono run is used as is.
    Raises on no audio. Meant for the executor (it touches no shared state)."""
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
    pcm = np.concatenate(parts)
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
    ) -> None:
        self._embedder = embedder
        self._sensor: VoiceSensor | None = sensor
        self._feed = feed
        self._agent_speaking = agent_speaking
        self._clock = clock
        self._max_queue = max(1, max_queue)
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
        self._seg_total_s = 0.0  # every frame of the open segment
        self._seg_stored_s = 0.0  # ... of which kept (the first MAX_EMBED_S)
        # AI side
        self._agent_buf: list[rtc.AudioFrame] = []
        self._agent_buf_s = 0.0
        self._agent_total_s = 0.0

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

    def quiet_region(self, frames: list[rtc.AudioFrame], start_mono: float, now_mono: float | None = None) -> None:
        """A quiet-check region (sound the VAD missed) that began at ``start_mono``; ``now_mono`` defaults to the last
        frame's time."""
        self._guarded("quiet_region", self._quiet_region, frames, start_mono, now_mono)

    def agent_frame(self, frame: rtc.AudioFrame) -> None:
        """One frame of the AI's own TTS: the first ``AGENT_REF_S`` seconds become voice references."""
        self._guarded("agent_frame", self._agent_frame, frame)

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
        except BaseException:  # noqa: BLE001 - closing: nothing may stop the rest
            pass
        self._jobs.clear()
        self._agent_jobs.clear()
        self._seg_frames, self._agent_buf, self._open = [], [], False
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

    def _push(self, frame: rtc.AudioFrame, now: float) -> None:
        if self._closed:
            return
        self._last_mono = now
        self._poll_agent(now)
        if not self._open:
            return
        dur = _duration(frame)
        self._seg_total_s += dur
        if self._seg_stored_s < MAX_EMBED_S:  # past it the rest would never be embedded: not kept
            self._seg_frames.append(frame)
            self._seg_stored_s += dur

    def _speech_started(self, now: float) -> None:
        if self._closed:
            return
        if self._open:  # a lost END: close the earlier segment at this moment
            self._speech_ended(now)
        self._last_mono = now
        self._poll_agent(now)
        tail = self._agent_seen is not None and now - self._agent_seen < AGENT_ECHO_TAIL_S
        self._open, self._start_mono = True, now
        self._overlap = self._agent_now or tail
        self._seg_frames, self._seg_total_s, self._seg_stored_s = [], 0.0, 0.0

    def _speech_ended(self, now: float) -> None:
        if self._closed or not self._open:
            return
        self._last_mono = now
        self._poll_agent(now)
        frames, total, start, overlap = self._seg_frames, self._seg_total_s, self._start_mono, self._overlap
        self._open, self._seg_frames, self._seg_total_s, self._seg_stored_s = False, [], 0.0, 0.0
        if total <= 0.0 or not frames:
            return
        kind = SegmentKind.agent_speaking if overlap else SegmentKind.answer
        self._submit(kind, self._wall_start(now, start), total, frames)

    def _quiet_region(self, frames: list[rtc.AudioFrame], start: float, now: float | None) -> None:
        if self._closed or not frames:
            return
        now = self._last_mono if now is None else now
        total = sum(_duration(f) for f in frames)
        self._submit(SegmentKind.quiet, self._wall_start(now, start), total, frames)

    def _wall_start(self, now: float | None, start: float) -> float:
        """Wall-clock time of a moment that was ``now - start`` seconds ago."""
        return self._clock() - (0.0 if now is None else now - start)

    def _submit(self, kind: SegmentKind, start_ts: float, total: float, frames: list[rtc.AudioFrame]) -> None:
        sensor = self._sensor
        if sensor is None:
            return
        if total < sensor.min_segment_s:  # the sensor never judges it: no embedding, it is only counted
            self._sensor_add(VoiceSegment(start_ts, total, kind, np.zeros(1, dtype=np.float32)))
            return
        if len(self._jobs) >= self._max_queue:  # the embedder is behind: the oldest check is lost
            self._jobs.popleft()
            self._dropped += 1
            if self._dropped == 1:
                logger.warning("voice check: embedding queue full, dropping the oldest segment (max %d)",
                               self._max_queue)
        self._jobs.append(_Job(kind, start_ts, total, frames))
        self._ensure_worker()

    def _agent_frame(self, frame: rtc.AudioFrame) -> None:
        if self._closed or self._agent_total_s >= AGENT_REF_S:
            return
        dur = _duration(frame)
        self._agent_buf.append(frame)
        self._agent_buf_s += dur
        self._agent_total_s += dur
        if self._agent_buf_s + _EPS >= AGENT_CHUNK_S:
            self._agent_jobs.append(_Job(None, 0.0, self._agent_buf_s, self._agent_buf))
            self._agent_buf, self._agent_buf_s = [], 0.0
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
                vector = await loop.run_in_executor(_embed_pool(), self._embed, job.frames)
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

    def _embed(self, frames: list[rtc.AudioFrame]) -> np.ndarray:
        """Executor thread: 16 kHz int16 PCM (the first ``MAX_EMBED_S`` s) -> vector. Touches nothing shared."""
        return self._embedder.embed(to_pcm16k(frames, MAX_EMBED_S), TARGET_RATE)

    def _sensor_add(self, seg: VoiceSegment) -> None:
        sensor = self._sensor
        if sensor is None or self._closed:
            return
        was_enrolled = bool(self._guarded("enrolled", lambda: sensor.enrolled))
        signals = self._guarded("sensor.add", sensor.add, seg) or []
        if not was_enrolled and not self._enrol_checked and self._guarded("enrolled", lambda: sensor.enrolled):
            self._enrol_checked = True
            stats = self._guarded("stats", sensor.stats) or {}
            if not stats.get("agent_refs", 1):
                logger.warning("voice check: enrolled with no AI reference voice (agent_refs=0, segments=%s)",
                               stats.get("segments"))
        for signal in signals:
            self._guarded("feed.emit", self._feed.emit, "other_voice", signal.ts, signal.level)
