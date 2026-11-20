"""Whole-turn STT: re-transcribe the candidate's whole open turn in the background; ``take()`` never waits for it.

VAD cuts the candidate's speech at short pauses and each fragment goes to STT alone, so the model loses context (more
errors, hallucinated fragments). LiveKit only delivers the turn after a longer silence, so there is time to transcribe the
joined audio. This class keeps the open turn's audio, starts that transcription after each segment (from the second on)
and, when the turn is delivered, hands back its text only if it is already done: no reply latency is ever added.
"""
import asyncio
import logging
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from livekit import rtc
from livekit.agents import stt
from livekit.agents.types import NOT_GIVEN

logger = logging.getLogger("interview-agent")

PRE_ROLL_S = 1.0  # audio kept before the turn's first START_OF_SPEECH (lead-in the VAD may have clipped)
MAX_TURN_AUDIO_S = 90.0  # a longer turn is not re-transcribed and its audio is no longer kept
MIN_SEGMENTS = 2  # a one-segment turn has nothing to join: its fragment is already the whole turn
_EPS = 1e-6


@dataclass(frozen=True)
class _Outcome:
    """What a whole-turn run produced: its text (``None`` when it failed) and its own STT time."""

    text: str | None
    ms: int


class TurnTranscriber:
    """Keeps the open candidate turn's audio and re-transcribes all of it after each segment end (second one onward)."""

    def __init__(self, stt: stt.STT, *, language: str | None, clock: Callable[[], float] = time.monotonic,
                 min_segments: int = MIN_SEGMENTS) -> None:
        self._stt = stt
        self._language = language
        self._clock = clock
        self._min_segments = min_segments
        self._frames: deque[rtc.AudioFrame] = deque()
        self._buffered_s = 0.0
        self._open = False  # a START has been seen since the last reset
        self._segments = 0
        self._long = False
        self._stale = False  # a START came after the last whole-turn run was sent
        self._task: asyncio.Task[_Outcome] | None = None

    @property
    def stt(self) -> stt.STT:
        """The whole-turn STT (its own, never the session's): the caller sets its prompt and closes it."""
        return self._stt

    @property
    def buffered_seconds(self) -> float:
        """Seconds of audio currently kept (never above ``MAX_TURN_AUDIO_S``)."""
        return self._buffered_s

    def push(self, frame: rtc.AudioFrame) -> None:
        """Every audio frame of the candidate stream. Before a turn opens only the last ``PRE_ROLL_S`` is kept."""
        if self._long:
            return
        dur = frame.samples_per_channel / frame.sample_rate
        if self._open and self._buffered_s + dur > MAX_TURN_AUDIO_S:
            self._go_long()
            return
        self._frames.append(frame)
        self._buffered_s += dur
        if not self._open:
            while self._frames and self._buffered_s > PRE_ROLL_S + _EPS:
                old = self._frames.popleft()
                self._buffered_s -= old.samples_per_channel / old.sample_rate
            if not self._frames:
                self._buffered_s = 0.0

    def speech_started(self) -> None:
        """VAD START_OF_SPEECH: opens the turn; a run already sent no longer covers the audio, so it is stale."""
        self._open = True
        if self._task is not None:
            self._stale = True

    def speech_ended(self) -> None:
        """VAD END_OF_SPEECH: from the ``min_segments``-th segment, re-transcribe everything kept so far."""
        if not self._open or self._long:
            return
        self._segments += 1
        if self._segments < self._min_segments:
            return
        self._cancel()
        self._stale = False
        self._task = asyncio.get_running_loop().create_task(self._run(list(self._frames)))

    def take(self) -> str | None:
        """The turn was delivered: the whole-turn text if its run is already done and still current, else ``None``.
        Never waits. Always resets for the next turn."""
        text, reason, ms = None, "", 0
        task = self._task
        if self._long:
            reason = "long"
        elif self._segments < self._min_segments or task is None:
            reason = "single"
        elif self._stale:
            reason = "stale"
        elif not task.done() or task.cancelled():
            reason = "late"
        else:
            outcome = task.result()
            ms = outcome.ms
            if outcome.text is None:
                reason = "failed"
            elif not outcome.text.strip():
                reason = "empty"
            else:
                text = outcome.text
        if text is None:
            logger.info("turn stt: fallback (%s)", reason)
        else:
            logger.info("turn stt: whole (%d segments, %d ms)", self._segments, ms)
        self.reset()
        return text

    def reset(self) -> None:
        """Drop the audio, the segment count and the running task (turn delivered, interrupted or discarded)."""
        self._cancel()
        self._frames.clear()
        self._buffered_s = 0.0
        self._open = False
        self._segments = 0
        self._long = False
        self._stale = False

    async def aclose(self) -> None:
        """Cancel the running task and wait until it is gone."""
        task = self._task
        self.reset()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    def _go_long(self) -> None:
        """Past ``MAX_TURN_AUDIO_S``: stop keeping audio, drop any run; ``take()`` will fall back."""
        self._cancel()
        self._frames.clear()
        self._buffered_s = 0.0
        self._long = True

    def _cancel(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    async def _run(self, frames: list[rtc.AudioFrame]) -> _Outcome:
        """One whole-turn STT request over a snapshot of the frames. Errors become a failed outcome, never raised."""
        started = self._clock()
        text: str | None = None
        try:
            language = NOT_GIVEN if self._language is None else self._language
            event = await self._stt.recognize(rtc.combine_audio_frames(frames), language=language)
            text = event.alternatives[0].text if event.alternatives else ""
        except Exception:  # noqa: BLE001 - any failure just means "fall back to the segment text"
            text = None
        return _Outcome(text=text, ms=round((self._clock() - started) * 1000))
