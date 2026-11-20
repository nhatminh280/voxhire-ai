"""TurnTranscriber: re-transcribes the whole open candidate turn; take() never waits, falls back with a counted reason."""

import asyncio
import gc
import io
import logging
import re

import av
import pytest
from livekit import rtc

from livekit.agents import APIConnectionError, APIStatusError

from app.agents.interview.voice.turn_stt import (
    MAX_TURN_AUDIO_S,
    MIN_SINGLE_SEGMENT_S,
    PRE_ROLL_S,
    RATE_LIMIT_PAUSE_S,
    TurnTranscriber,
    WholeTurn,
)
from app.asr_fix.fixer import FixResult
from app.contracts import AsrReplacement, AsrSegment

LOGGER = "interview-agent"
SECRET = "noi dung bi mat cua ung vien"  # must never reach a log line
RATE = 16000


def _frame(seconds: float = 0.1) -> rtc.AudioFrame:
    n = int(RATE * seconds)
    return rtc.AudioFrame(data=bytes(n * 2), sample_rate=RATE, num_channels=1, samples_per_channel=n)


def ogg_seconds(ogg: bytes) -> float:
    """Seconds of audio in an ogg/opus upload, decoded back, to the nearest 0.1 s (opus drops a few ms at the end)."""
    if not ogg:
        return 0.0
    with av.open(io.BytesIO(ogg)) as c:
        samples = sum(frame.samples for frame in c.decode(audio=0))
    return round(samples / 48000, 1)


class FakeClient:
    """The whole-turn client: text derived from the audio it got (``whole:<ms>``), or hangs, raises, or returns blank."""

    def __init__(self, *, hang: asyncio.Event | None = None, error: BaseException | None = None,
                 text: str | None = None) -> None:
        self.hang, self.error, self.text = hang, error, text
        self.uploads: list[bytes] = []
        self.seconds: list[float] = []

    @property
    def calls(self) -> int:
        return len(self.uploads)

    async def transcribe(self, ogg: bytes) -> str:
        self.uploads.append(ogg)
        self.seconds.append(ogg_seconds(ogg))
        if self.hang is not None:
            await self.hang.wait()
        if self.error is not None:
            raise self.error
        return f"whole:{round(self.seconds[-1] * 1000)}" if self.text is None else self.text


def _segment(tt: TurnTranscriber, frames: int = 5) -> None:
    """One VAD segment: START, some frames, END."""
    tt.speech_started()
    for _ in range(frames):
        tt.push(_frame())
    tt.speech_ended()


async def _settle() -> None:
    await asyncio.sleep(0.05)


@pytest.fixture(autouse=True)
def _info(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)


def _lines(caplog) -> list[str]:
    """The per-turn lines (``take``): the per-request ones are checked on their own."""
    return [r.getMessage() for r in caplog.records if r.name == LOGGER and r.getMessage().startswith("turn stt:")
            and not r.getMessage().startswith("turn stt: request")]


async def test_two_segments_done_in_time_gives_the_whole_turn(caplog):
    fake = FakeClient()
    tt = TurnTranscriber(fake)
    _segment(tt, 5)
    tt.push(_frame())  # the pause between segments belongs to the buffer too
    _segment(tt, 5)
    await _settle()
    assert fake.calls == 1
    assert tt.take() == WholeTurn(text="whole:1100", raw="whole:1100")  # 5 + 1 + 5 frames of 100 ms; no fix
    assert fake.uploads[0].startswith(b"OggS")  # the opus buffer, encoded while the candidate spoke
    assert re.fullmatch(r"turn stt: whole \(2 segments, \d+ ms\)", _lines(caplog)[0])
    await tt.aclose()


async def test_whole_turn_runs_again_from_the_third_segment_and_uses_all_the_audio():
    fake = FakeClient()
    tt = TurnTranscriber(fake)
    for _ in range(3):
        _segment(tt, 5)
    await _settle()
    assert fake.calls == 1  # the second segment's run was replaced before it even started
    assert tt.take().text == "whole:1500"
    await tt.aclose()


async def test_one_segment_turn_falls_back(caplog):
    fake = FakeClient()
    tt = TurnTranscriber(fake)
    _segment(tt)
    await _settle()
    assert tt.take() is None
    assert fake.calls == 0
    assert _lines(caplog) == ["turn stt: fallback (single)"]
    await tt.aclose()


async def test_late_whole_turn_is_not_awaited(caplog):
    hang = asyncio.Event()
    fake = FakeClient(hang=hang)
    tt = TurnTranscriber(fake)
    _segment(tt)
    _segment(tt)
    await _settle()
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    assert tt.take() is None
    assert loop.time() - t0 < 0.05
    assert _lines(caplog) == ["turn stt: fallback (late)"]
    hang.set()
    await tt.aclose()


async def test_new_speech_after_the_run_makes_it_stale(caplog):
    fake = FakeClient()
    tt = TurnTranscriber(fake)
    _segment(tt)
    _segment(tt)
    await _settle()
    tt.speech_started()  # candidate went on talking after the whole-turn run was sent
    assert tt.take() is None
    assert _lines(caplog) == ["turn stt: fallback (stale)"]
    await tt.aclose()


async def test_a_later_segment_replaces_a_stale_run():
    fake = FakeClient()
    tt = TurnTranscriber(fake)
    _segment(tt)
    _segment(tt)
    await _settle()
    _segment(tt)  # START makes the old run stale, END starts a fresh one over everything
    await _settle()
    assert tt.take().text == "whole:1500"
    await tt.aclose()


@pytest.mark.parametrize("kind", ["error", "blank"])
async def test_failure_or_empty_falls_back(kind, caplog):
    fake = {
        "error": FakeClient(error=RuntimeError(SECRET)),
        "blank": FakeClient(text="   "),
    }[kind]
    tt = TurnTranscriber(fake)
    _segment(tt)
    _segment(tt)
    await _settle()
    assert tt.take() is None
    assert _lines(caplog) == [f"turn stt: fallback ({'failed' if kind == 'error' else 'empty'})"]
    await tt.aclose()


async def test_pre_roll_trims_leading_silence():
    fake = FakeClient()
    tt = TurnTranscriber(fake)
    for _ in range(100):  # 10 s of silence / agent speech before the candidate speaks
        tt.push(_frame())
    assert tt.buffered_seconds <= PRE_ROLL_S + 1e-6
    _segment(tt, 5)  # 0.5 s of speech
    _segment(tt, 5)
    await _settle()
    sent = fake.seconds[0]
    assert sent <= PRE_ROLL_S + 1.0 + 1e-6  # lead-in + 1.0 s of speech
    assert sent >= 1.0
    await tt.aclose()


async def test_audio_after_a_take_is_trimmed_again_for_the_next_turn():
    fake = FakeClient()
    tt = TurnTranscriber(fake)
    _segment(tt)
    _segment(tt)
    await _settle()
    assert tt.take() is not None
    assert tt.buffered_seconds == 0
    for _ in range(50):
        tt.push(_frame())
    assert tt.buffered_seconds <= PRE_ROLL_S + 1e-6
    await tt.aclose()


async def test_long_turn_is_skipped_and_buffer_is_bounded(caplog):
    fake = FakeClient()
    tt = TurnTranscriber(fake)
    tt.speech_started()
    for _ in range(int(MAX_TURN_AUDIO_S) + 30):
        tt.push(_frame(1.0))
        assert tt.buffered_seconds <= MAX_TURN_AUDIO_S
    tt.speech_ended()
    _segment(tt)
    await _settle()
    assert fake.calls == 0
    assert tt.take() is None
    assert _lines(caplog) == ["turn stt: fallback (long)"]
    await tt.aclose()


async def test_long_turn_cancels_a_run_already_started():
    hang = asyncio.Event()
    fake = FakeClient(hang=hang)
    tt = TurnTranscriber(fake)
    _segment(tt)
    _segment(tt)
    await _settle()
    assert fake.calls == 1
    tt.speech_started()
    for _ in range(int(MAX_TURN_AUDIO_S) + 5):
        tt.push(_frame(1.0))
    await _settle()
    assert tt.take() is None
    await tt.aclose()


async def test_reset_and_aclose_cancel_the_task():
    errors: list = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _loop, ctx: errors.append(ctx))
    try:
        hang = asyncio.Event()
        fake = FakeClient(hang=hang)
        before = len(asyncio.all_tasks())
        tt = TurnTranscriber(fake)
        _segment(tt)
        _segment(tt)
        await _settle()
        assert len(asyncio.all_tasks()) == before + 1
        tt.reset()
        await _settle()
        assert len(asyncio.all_tasks()) == before
        assert tt.buffered_seconds == 0
        assert tt.take() is None  # nothing left of the cancelled turn

        _segment(tt)
        _segment(tt)
        await _settle()
        assert len(asyncio.all_tasks()) == before + 1
        await tt.aclose()
        assert len(asyncio.all_tasks()) == before

        failing = TurnTranscriber(FakeClient(error=RuntimeError("boom")))
        _segment(failing)
        _segment(failing)
        await _settle()
        failing.reset()  # the failed task was never take()n
        await failing.aclose()
        gc.collect()
        await _settle()
        assert errors == []
    finally:
        loop.set_exception_handler(None)


async def test_take_logs_counts_only(caplog):
    fake = FakeClient(text=SECRET)
    tt = TurnTranscriber(fake)
    _segment(tt)
    _segment(tt)
    await _settle()
    assert tt.take().text == SECRET
    failing = TurnTranscriber(FakeClient(error=RuntimeError(SECRET)))
    _segment(failing)
    _segment(failing)
    await _settle()
    assert failing.take() is None
    everything = "\n".join(r.getMessage() for r in caplog.records)
    assert SECRET not in everything
    assert len(_lines(caplog)) == 2
    await tt.aclose()
    await failing.aclose()


# ---------- final review: one-segment turns, no retries, stale runs cancelled, the 429 breaker ----------

async def test_one_long_segment_is_transcribed_whole(caplog):
    fake = FakeClient()
    tt = TurnTranscriber(fake)
    _segment(tt, 50)  # 5 s: long enough for the prompted STT to matter
    await _settle()
    assert fake.calls == 1
    assert tt.take().text == "whole:5000"
    assert re.fullmatch(r"turn stt: whole \(1 segments, \d+ ms\)", _lines(caplog)[0])
    assert MIN_SINGLE_SEGMENT_S == 4.0

    _segment(tt, 20)  # 2 s: the plain segment text is as good
    await _settle()
    assert fake.calls == 1
    assert tt.take() is None
    assert _lines(caplog)[-1] == "turn stt: fallback (single)"
    await tt.aclose()


async def test_each_request_logs_its_time_size_and_audio_length(caplog):
    tt = TurnTranscriber(FakeClient())
    _segment(tt, 30)
    _segment(tt, 30)
    await _settle()
    assert tt.take() is not None
    failing = TurnTranscriber(FakeClient(error=RuntimeError(SECRET)))
    _segment(failing)
    _segment(failing)
    await _settle()
    assert failing.take() is None
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("turn stt: request")]
    assert re.fullmatch(r"turn stt: request \d+ ms, \d+ KB, 6\.0 s audio", lines[0]), lines
    assert re.fullmatch(r"turn stt: request failed \(RuntimeError\), \d+ ms, \d+ KB, 1\.0 s audio", lines[1]), lines
    assert len(lines) == 2 and SECRET not in "\n".join(lines)
    await tt.aclose()
    await failing.aclose()


async def test_new_speech_cancels_the_running_run(caplog):
    hang = asyncio.Event()
    fake = FakeClient(hang=hang)
    tt = TurnTranscriber(fake)
    _segment(tt)
    _segment(tt)
    await _settle()
    running = tt._task
    tt.speech_started()  # the run no longer covers the turn: useless, not only stale
    await _settle()
    assert running.cancelled()
    assert tt.take() is None
    assert _lines(caplog) == ["turn stt: fallback (stale)"]
    await tt.aclose()


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize("error", [
    APIStatusError("rate limited", status_code=429),
    "chained",
])
async def test_a_429_pauses_the_whole_turn_for_60_s(error, caplog):
    if error == "chained":  # what STT.recognize raises after its own retries: the 429 is the cause
        try:
            try:
                raise APIStatusError("rate limited", status_code=429)
            except APIStatusError as inner:
                raise APIConnectionError("failed to recognize speech after 1 attempts") from inner
        except APIConnectionError as outer:
            error = outer
    clock = _Clock()
    fake = FakeClient(error=error)
    tt = TurnTranscriber(fake, clock=clock)
    _segment(tt)
    _segment(tt)
    await _settle()
    assert tt.take() is None  # this turn: the segment text
    paused = [r for r in caplog.records if r.getMessage() == "turn stt: paused 60 s after 429"]
    assert len(paused) == 1 and RATE_LIMIT_PAUSE_S == 60.0

    fake.error = None
    for wait in (0.0, 59.0):  # inside the pause: no request at all, the segment text is used
        clock.now += wait
        _segment(tt)
        _segment(tt)
        await _settle()
        assert fake.calls == 1
        assert tt.take() is None
        assert _lines(caplog)[-1] == "turn stt: fallback (paused)"

    clock.now += 1.5  # 60.5 s after the 429: whole turns again
    _segment(tt)
    _segment(tt)
    await _settle()
    assert fake.calls == 2
    assert tt.take() is not None
    assert len([r for r in caplog.records if "paused" in r.getMessage() and "after" in r.getMessage()]) == 1
    await tt.aclose()


async def test_other_errors_do_not_pause(caplog):
    fake = FakeClient(error=APIStatusError("server", status_code=500))
    tt = TurnTranscriber(fake, clock=_Clock())
    _segment(tt)
    _segment(tt)
    await _settle()
    assert tt.take() is None
    fake.error = None
    _segment(tt)
    _segment(tt)
    await _settle()
    assert fake.calls == 2 and tt.take() is not None
    assert not any("paused" in r.getMessage() for r in caplog.records)
    await tt.aclose()


async def test_aclose_waits_for_runs_cancelled_earlier():
    """A run cancelled by a reset may still be unwinding (an HTTP request being torn down): aclose waits for it too, so
    no "Task was destroyed but it is pending" at shutdown."""
    unwound = asyncio.Event()

    class SlowCancel(FakeClient):
        async def transcribe(self, ogg):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await asyncio.sleep(0.05)  # cleanup on cancel takes a moment
                unwound.set()
                raise

    tt = TurnTranscriber(SlowCancel())
    _segment(tt)
    _segment(tt)
    await asyncio.sleep(0)
    old = tt._task
    tt.reset()
    await tt.aclose()
    assert old.done() and unwound.is_set()


# ---------- final review: the ASR fix runs inside the whole-turn run ----------

def _fix_result(raw: str) -> FixResult:
    fixed = raw.replace("whole", "fixed")
    reps = [AsrReplacement(original="whole", replacement="fixed", layer="match", score=0.9)]
    return FixResult(text=fixed, segment=AsrSegment(raw=raw, replacements=reps), suspects=1, llm="off", llm_ms=None,
                     total_ms=12)


async def test_take_returns_the_fixed_words_when_stt_and_fix_are_done():
    seen: list[str] = []

    async def fix(text):
        seen.append(text)
        return _fix_result(text)

    fake = FakeClient()
    tt = TurnTranscriber(fake)
    tt.use_fix(fix)
    _segment(tt)
    _segment(tt)
    await _settle()
    whole = tt.take()
    assert seen == ["whole:1000"]
    assert whole.text == "fixed:1000" and whole.raw == "whole:1000" and whole.fix.total_ms == 12
    await tt.aclose()


async def test_a_fix_still_running_falls_back_and_is_cancelled(caplog):
    gate, cancelled = asyncio.Event(), []

    async def fix(text):
        try:
            await gate.wait()
        except asyncio.CancelledError:
            cancelled.append(1)
            raise
        return _fix_result(text)

    tt = TurnTranscriber(FakeClient())
    tt.use_fix(fix)
    _segment(tt)
    _segment(tt)
    await _settle()  # the STT is done, the fix is not
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    assert tt.take() is None
    assert loop.time() - t0 < 0.05
    assert _lines(caplog) == ["turn stt: fallback (late_fix)"]
    await _settle()
    assert cancelled == [1]
    await tt.aclose()


async def test_no_fix_for_empty_words_and_a_broken_fix_keeps_the_raw_words(caplog):
    calls: list = []

    async def fix(text):
        calls.append(text)
        raise RuntimeError(SECRET)

    tt = TurnTranscriber(FakeClient(text="  "))
    tt.use_fix(fix)
    _segment(tt)
    _segment(tt)
    await _settle()
    assert tt.take() is None and calls == []  # nothing to fix

    tt = TurnTranscriber(FakeClient())
    tt.use_fix(fix)
    _segment(tt)
    _segment(tt)
    await _settle()
    assert tt.take() == WholeTurn(text="whole:1000", raw="whole:1000")  # a bug in the fix never costs the words
    assert any(r.getMessage() == "turn stt fix failed: RuntimeError" for r in caplog.records)
    assert SECRET not in "\n".join(r.getMessage() for r in caplog.records)
    await tt.aclose()


async def test_discard_keeps_only_the_lead_in():
    hang = asyncio.Event()
    fake = FakeClient(hang=hang)
    tt = TurnTranscriber(fake, min_segments=1)
    _segment(tt, 30)  # 3 s that never reached LiveKit, its run started
    await _settle()
    running = tt._task
    tt.discard()
    await _settle()
    assert running.cancelled()
    assert abs(tt.buffered_seconds - PRE_ROLL_S) < 1e-6  # the tail stays as the lead-in of the next segment
    _segment(tt, 5)
    hang.set()
    await _settle()
    assert tt.take().text == "whole:1500"  # the lead-in + the new segment, as if the first had never opened
    await tt.aclose()


# ---------- the turn's audio for the report STT (keep_audio) ----------

async def test_take_keeps_turn_audio_for_one_read(caplog):
    fake = FakeClient()
    tt = TurnTranscriber(fake, keep_audio=True)
    assert tt.take_audio() is None  # no take yet
    _segment(tt, 5)
    tt.push(_frame())
    _segment(tt, 5)
    await _settle()
    assert tt.take().text == "whole:1100"  # take() returns and logs what it always did
    assert re.fullmatch(r"turn stt: whole \(2 segments, \d+ ms\)", _lines(caplog)[-1])
    assert tt.buffered_seconds == 0.0  # reset for the next turn as before
    audio = tt.take_audio()
    assert audio.startswith(b"OggS") and ogg_seconds(audio) == 1.1  # the same audio the whole-turn run heard
    assert tt.take_audio() is None  # cleared on read
    # the next turn's take keeps its own audio, never the previous one's
    _segment(tt, 3)
    assert tt.take() is None  # one segment: no whole-turn text, the audio is still the turn's
    assert ogg_seconds(tt.take_audio()) == 0.3
    # a take with no audio at all (no START since the reset) keeps none
    tt.take()
    assert tt.take_audio() is None
    await tt.aclose()


async def test_long_turn_has_no_audio():
    tt = TurnTranscriber(FakeClient(), keep_audio=True)
    tt.speech_started()
    for _ in range(int(MAX_TURN_AUDIO_S) + 5):
        tt.push(_frame(1.0))
    tt.speech_ended()
    assert tt.take() is None
    assert tt.take_audio() is None  # past MAX_TURN_AUDIO_S the audio was dropped: nothing to send
    await tt.aclose()


async def test_without_keep_audio_take_keeps_nothing():
    tt = TurnTranscriber(FakeClient())
    _segment(tt, 5)
    _segment(tt, 5)
    await _settle()
    assert tt.take() is not None
    assert tt.take_audio() is None
    await tt.aclose()


async def test_take_keeps_the_audio_without_muxing_it():
    """The commit path only swaps the buffer: the ogg is muxed later, by ``take_audio`` (off the reply path)."""
    tt = TurnTranscriber(FakeClient(), keep_audio=True)
    _segment(tt, 5)
    calls: list[int] = []
    kept = tt._audio
    real = kept.ogg_bytes
    kept.ogg_bytes = lambda: calls.append(1) or real()
    tt.take()
    assert calls == []
    assert ogg_seconds(tt.take_audio()) == 0.5 and calls == [1]
    await tt.aclose()
