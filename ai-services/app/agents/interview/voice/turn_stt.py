"""Whole-turn STT: re-transcribe the candidate's whole open turn in the background; ``take()`` never waits for it.

VAD cuts the candidate's speech at short pauses and each fragment goes to STT alone, so the model loses context (more
errors, hallucinated fragments). LiveKit only delivers the turn after a longer silence, so there is time to transcribe the
joined audio. This class keeps the open turn's audio, starts that transcription after each segment (from the second on,
or after one long segment), chains the ASR fix onto it and, when the turn is delivered, hands back the fixed text only if
both are already done: no reply latency is ever added.
"""
import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from livekit import rtc
from livekit.agents import stt
from livekit.agents.types import NOT_GIVEN, APIConnectOptions

from app.asr_fix.fixer import FixResult

logger = logging.getLogger("interview-agent")

PRE_ROLL_S = 1.0  # audio kept before the turn's first START_OF_SPEECH (lead-in the VAD may have clipped)
MAX_TURN_AUDIO_S = 90.0  # a longer turn is not re-transcribed and its audio is no longer kept
MIN_SEGMENTS = 2  # a one-segment turn has nothing to join: its fragment is already the whole turn
# ... unless it is long: the prompted STT then still beats the plain segment STT (controller ruling, final review 20/11)
MIN_SINGLE_SEGMENT_S = 4.0
RATE_LIMIT_PAUSE_S = 60.0  # after a 429 the whole turn stops this long: its requests share the segments' rate limit
_NO_RETRY = APIConnectOptions(max_retry=0)  # a retry would land after the turn was delivered: useless, one more request
_EPS = 1e-6


@dataclass(frozen=True)
class WholeTurn:
    """A finished whole-turn run: ``text`` to deliver (the fixed words when a fix is set), the STT's own words ``raw``
    and the fix's result (``None`` without a fix, or when the fix itself broke)."""

    text: str
    raw: str
    fix: FixResult | None = None


@dataclass(frozen=True)
class _Outcome:
    """What a whole-turn run produced: the turn (``None`` when it failed or came back blank), why not, its STT time."""

    whole: WholeTurn | None
    reason: str
    ms: int


def _rate_limited(exc: BaseException | None) -> bool:
    """A 429 anywhere in the error chain (``STT.recognize`` may wrap the provider's error)."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if getattr(exc, "status_code", None) == 429:
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


class TurnTranscriber:
    """Keeps the open candidate turn's audio and re-transcribes all of it after each segment end (second one onward,
    or a first one of ``MIN_SINGLE_SEGMENT_S``)."""

    def __init__(self, stt: stt.STT, *, language: str | None, clock: Callable[[], float] = time.monotonic,
                 min_segments: int = MIN_SEGMENTS) -> None:
        self._stt = stt
        self._language = language
        self._clock = clock
        self._min_segments = min_segments
        self._fix: Callable[[str], Awaitable[FixResult]] | None = None
        self._paused_until = float("-inf")  # the 429 breaker: no run before this (``clock`` time)
        self._skipped = False  # the last segment end started no run: the breaker was open
        self._frames: deque[rtc.AudioFrame] = deque()
        self._buffered_s = 0.0
        self._open = False  # a START has been seen since the last reset
        self._segments = 0
        self._long = False
        self._stale = False  # a START came after the last whole-turn run was sent (the run was cancelled)
        self._task: asyncio.Task[_Outcome] | None = None
        self._phase = [""]  # what the current run awaits: "stt", then "fix"
        self._cancelled: set[asyncio.Task] = set()  # cancelled runs still unwinding: ``aclose`` waits for them

    @property
    def stt(self) -> stt.STT:
        """The whole-turn STT (its own, never the session's): the caller sets its prompt and closes it."""
        return self._stt

    @property
    def buffered_seconds(self) -> float:
        """Seconds of audio currently kept (never above ``MAX_TURN_AUDIO_S``)."""
        return self._buffered_s

    def use_fix(self, fix: Callable[[str], Awaitable[FixResult]]) -> None:
        """The ASR fix chained onto every run (the caller's fixer, with its question): ``take()`` then hands back the
        fixed words, and only once the fix is done too, so the commit never awaits it."""
        self._fix = fix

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
        """VAD START_OF_SPEECH: opens the turn; a run already sent no longer covers the audio: stale, so cancelled."""
        self._open = True
        if self._task is not None:
            self._cancel()
            self._stale = True

    def speech_ended(self) -> None:
        """VAD END_OF_SPEECH: from the ``min_segments``-th segment (or with ``MIN_SINGLE_SEGMENT_S`` kept), re-transcribe
        everything kept so far; not while the 429 breaker is open."""
        if not self._open or self._long:
            return
        self._segments += 1
        if self._segments < self._min_segments and self._buffered_s + _EPS < MIN_SINGLE_SEGMENT_S:
            return
        self._cancel()
        self._stale = False
        self._skipped = self._clock() < self._paused_until
        if self._skipped:
            return
        self._phase = ["stt"]
        self._task = asyncio.get_running_loop().create_task(self._run(list(self._frames), self._phase))

    def take(self) -> WholeTurn | None:
        """The turn was delivered: the whole turn if its run (STT and fix) is already done and still current, else
        ``None``. Never waits. Always resets for the next turn."""
        whole, reason, ms = None, "", 0
        task = self._task
        if self._long:
            reason = "long"
        elif self._stale:
            reason = "stale"
        elif task is None:
            reason = "paused" if self._skipped else "single"
        elif not task.done() or task.cancelled():
            reason = "late_fix" if self._phase[0] == "fix" else "late"
        else:
            outcome = task.result()
            whole, reason, ms = outcome.whole, outcome.reason, outcome.ms
        if whole is None:
            logger.info("turn stt: fallback (%s)", reason)
        else:
            logger.info("turn stt: whole (%d segments, %d ms)", self._segments, ms)
        self.reset()
        return whole

    def reset(self) -> None:
        """Drop the audio, the segment count and the running task (turn delivered, interrupted or discarded)."""
        self._cancel()
        self._frames.clear()
        self._buffered_s = 0.0
        self._open = False
        self._segments = 0
        self._long = False
        self._stale = False
        self._skipped = False

    def discard(self) -> None:
        """The open turn never reached LiveKit (its segments came back empty or invented): forget it like ``reset`` but
        keep the last ``PRE_ROLL_S`` as the lead-in, as if it had never opened (the next segment may have begun in it)."""
        tail: deque[rtc.AudioFrame] = deque()
        kept = 0.0
        for frame in reversed(self._frames):
            dur = frame.samples_per_channel / frame.sample_rate
            if kept + dur > PRE_ROLL_S + _EPS:
                break
            tail.appendleft(frame)
            kept += dur
        self.reset()
        self._frames, self._buffered_s = tail, kept

    async def aclose(self) -> None:
        """Cancel the running task and wait until it and every run cancelled before are gone."""
        self.reset()
        if self._cancelled:
            await asyncio.gather(*self._cancelled, return_exceptions=True)

    def _go_long(self) -> None:
        """Past ``MAX_TURN_AUDIO_S``: stop keeping audio, drop any run; ``take()`` will fall back."""
        self._cancel()
        self._frames.clear()
        self._buffered_s = 0.0
        self._long = True

    def _cancel(self) -> None:
        """Cancel the current run; it is kept until it has unwound so ``aclose`` can wait for it."""
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            self._cancelled.add(task)
            task.add_done_callback(self._cancelled.discard)

    def _pause(self) -> None:
        """A 429: no whole-turn run for ``RATE_LIMIT_PAUSE_S`` (the segments share the rate limit). One log line."""
        if self._clock() < self._paused_until:
            return
        self._paused_until = self._clock() + RATE_LIMIT_PAUSE_S
        logger.warning("turn stt: paused %d s after 429", RATE_LIMIT_PAUSE_S)

    async def _run(self, frames: list[rtc.AudioFrame], phase: list[str]) -> _Outcome:
        """One whole-turn STT request (no retry) over a snapshot of the frames, then the fix (if any) on its words.
        Errors become a failed outcome, never raised; a broken fix keeps the STT's words."""
        started = self._clock()
        try:
            language = NOT_GIVEN if self._language is None else self._language
            event = await self._stt.recognize(rtc.combine_audio_frames(frames), language=language,
                                              conn_options=_NO_RETRY)
            raw = event.alternatives[0].text if event.alternatives else ""
        except Exception as exc:  # noqa: BLE001 - any failure just means "fall back to the segment text"
            if _rate_limited(exc):
                self._pause()
            return _Outcome(None, "failed", round((self._clock() - started) * 1000))
        ms = round((self._clock() - started) * 1000)
        if not raw.strip():
            return _Outcome(None, "empty", ms)
        if self._fix is None:
            return _Outcome(WholeTurn(raw, raw), "", ms)
        phase[0] = "fix"
        try:
            result = await self._fix(raw)
        except Exception as exc:  # noqa: BLE001 - the fixer never raises except on cancel; a bug keeps the words
            logger.warning("turn stt fix failed: %s", type(exc).__name__)  # the type only, no text
            return _Outcome(WholeTurn(raw, raw), "", ms)
        return _Outcome(WholeTurn(result.text, raw, result), "", ms)
