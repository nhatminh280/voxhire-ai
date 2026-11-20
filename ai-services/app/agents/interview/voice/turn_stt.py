"""Whole-turn STT: re-transcribe the candidate's whole open turn in the background; ``take()`` never waits for it.

VAD cuts the candidate's speech at short pauses and each fragment goes to STT alone, so the model loses context (more
errors, hallucinated fragments). LiveKit only delivers the turn after a longer silence, so there is time to transcribe the
joined audio. This class keeps the open turn's audio (as opus, encoded while the candidate speaks: ``turn_audio``),
starts that transcription after each segment (from the second on, or after one long segment) as ONE prompted request
(``turn_client``), chains the ASR fix onto it and, when the turn is delivered, hands back the fixed text only if both
are already done: no reply latency is ever added.
"""
import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from livekit import rtc

from app.agents.interview.voice.turn_audio import PRE_ROLL_S, OpusTurnAudio  # noqa: F401 - PRE_ROLL_S re-exported
from app.agents.interview.voice.turn_client import WholeTurnClient
from app.asr_fix.fixer import FixResult

logger = logging.getLogger("interview-agent")

MAX_TURN_AUDIO_S = 90.0  # a longer turn is not re-transcribed and its audio is no longer kept
MIN_SEGMENTS = 2  # a one-segment turn has nothing to join: its fragment is already the whole turn
# ... unless it is long: the prompted STT then still beats the plain segment STT (controller ruling, final review 20/11)
MIN_SINGLE_SEGMENT_S = 4.0
RATE_LIMIT_PAUSE_S = 60.0  # after a 429 the whole turn stops this long: its requests share the segments' rate limit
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
    """A 429 anywhere in the error chain (the openai SDK's ``RateLimitError``, or a wrapped one)."""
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

    def __init__(self, client: WholeTurnClient, *, clock: Callable[[], float] = time.monotonic,
                 min_segments: int = MIN_SEGMENTS, keep_audio: bool = False) -> None:
        self._client = client
        # report STT (``report_stt``): each take keeps the delivered turn's audio for one ``take_audio``
        self._keep_audio = keep_audio
        self._kept: OpusTurnAudio | None = None
        self._clock = clock
        self._min_segments = min_segments
        self._fix: Callable[[str], Awaitable[FixResult]] | None = None
        self._paused_until = float("-inf")  # the 429 breaker: no run before this (``clock`` time)
        self._skipped = False  # the last segment end started no run: the breaker was open
        self._audio = OpusTurnAudio()  # open once a START has been seen since the last reset
        self._segments = 0
        self._long = False
        self._stale = False  # a START came after the last whole-turn run was sent (the run was cancelled)
        self._task: asyncio.Task[_Outcome] | None = None
        self._phase = [""]  # what the current run awaits: "stt", then "fix"
        self._cancelled: set[asyncio.Task] = set()  # cancelled runs still unwinding: ``aclose`` waits for them

    @property
    def client(self) -> WholeTurnClient:
        """The whole-turn STT client (its own, never the session's STT): the caller sets its prompt and closes it."""
        return self._client

    @property
    def buffered_seconds(self) -> float:
        """Seconds of audio currently kept (never above ``MAX_TURN_AUDIO_S``)."""
        return self._audio.audio_s

    def use_fix(self, fix: Callable[[str], Awaitable[FixResult]]) -> None:
        """The ASR fix chained onto every run (the caller's fixer, with its question): ``take()`` then hands back the
        fixed words, and only once the fix is done too, so the commit never awaits it."""
        self._fix = fix

    def push(self, frame: rtc.AudioFrame) -> None:
        """Every audio frame of the candidate stream. Before a turn opens only the last ``PRE_ROLL_S`` is kept; once
        open, each frame is encoded at once (~0.15 ms per 20 ms frame, on the event loop)."""
        if self._long:
            return
        dur = frame.samples_per_channel / frame.sample_rate
        if self._audio.is_open and self._audio.audio_s + dur > MAX_TURN_AUDIO_S:
            self._go_long()
            return
        self._audio.push(frame)

    def speech_started(self) -> None:
        """VAD START_OF_SPEECH: opens the turn (the pre-roll goes to a fresh encoder); a run already sent no longer covers
        the audio: stale, so cancelled."""
        if not self._long:
            self._audio.open()
        if self._task is not None:
            self._cancel()
            self._stale = True

    def speech_ended(self) -> None:
        """VAD END_OF_SPEECH: from the ``min_segments``-th segment (or with ``MIN_SINGLE_SEGMENT_S`` kept), re-transcribe
        everything kept so far (the ogg of the packets encoded up to now: nothing is encoded here); not while the 429
        breaker is open."""
        if not self._audio.is_open or self._long:
            return
        self._segments += 1
        if self._segments < self._min_segments and self._audio.audio_s + _EPS < MIN_SINGLE_SEGMENT_S:
            return
        self._cancel()
        self._stale = False
        self._skipped = self._clock() < self._paused_until
        if self._skipped:
            return
        self._phase = ["stt"]
        audio = self._audio.ogg_bytes()
        self._task = asyncio.get_running_loop().create_task(self._run(audio, self._audio.audio_s, self._phase))

    def take(self) -> WholeTurn | None:
        """The turn was delivered: the whole turn if its run (STT and fix) is already done and still current, else
        ``None``. Never waits. Always resets for the next turn."""
        self._kept = None  # never an earlier turn's audio, whatever happens below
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
        if self._keep_audio:
            # the turn's buffer is kept as it is (no mux here, on the commit path) and a fresh one takes its place:
            # the reset below then acts on the fresh one, as it would have on the old one (it drops the pre-roll too)
            self._kept = None if self._long or not self._audio.is_open else self._audio
            self._audio = OpusTurnAudio()
        self.reset()
        return whole

    def take_audio(self) -> bytes | None:
        """The ogg of the turn the last ``take()`` delivered (muxed now), once: ``None`` after the first read, without
        ``keep_audio``, for a turn past ``MAX_TURN_AUDIO_S`` (its audio was dropped) or one with no audio."""
        kept, self._kept = self._kept, None
        if kept is None:
            return None
        return kept.ogg_bytes() or None

    def reset(self) -> None:
        """Drop the audio, the segment count and the running task (turn delivered, interrupted or discarded)."""
        self._cancel()
        self._audio.reset()
        self._clear_turn()

    def discard(self) -> None:
        """The open turn never reached LiveKit (its segments came back empty or invented): forget it like ``reset`` but
        keep the last ``PRE_ROLL_S`` as the lead-in, as if it had never opened (the next segment may have begun in it)."""
        self._cancel()
        self._audio.discard()
        self._clear_turn()

    def _clear_turn(self) -> None:
        self._segments = 0
        self._long = False
        self._stale = False
        self._skipped = False

    async def aclose(self) -> None:
        """Cancel the running task and wait until it and every run cancelled before are gone."""
        self.reset()
        if self._cancelled:
            await asyncio.gather(*self._cancelled, return_exceptions=True)

    def _go_long(self) -> None:
        """Past ``MAX_TURN_AUDIO_S``: stop keeping audio, drop any run; ``take()`` will fall back."""
        self._cancel()
        self._audio.reset()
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

    async def _run(self, audio: bytes, audio_s: float, phase: list[str]) -> _Outcome:
        """One whole-turn STT request (no retry) over a snapshot of the turn (its ogg), then the fix (if any) on its
        words. Errors become a failed outcome, never raised; a broken fix keeps the STT's words. One line per request
        that came back: its time, upload size and audio length (counts only)."""
        started = self._clock()
        kb = round(len(audio) / 1024)
        try:
            raw = await self._client.transcribe(audio) or ""
        except Exception as exc:  # noqa: BLE001 - any failure just means "fall back to the segment text"
            ms = round((self._clock() - started) * 1000)
            logger.info("turn stt: request failed (%s), %d ms, %d KB, %.1f s audio", type(exc).__name__, ms, kb,
                        audio_s)
            if _rate_limited(exc):
                self._pause()
            return _Outcome(None, "failed", ms)
        ms = round((self._clock() - started) * 1000)
        logger.info("turn stt: request %d ms, %d KB, %.1f s audio", ms, kb, audio_s)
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
