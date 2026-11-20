"""TurnTranscriber: re-transcribes the whole open candidate turn; take() never waits, falls back with a counted reason."""

import asyncio
import gc
import logging
import re

import pytest
from livekit import rtc
from livekit.agents import stt
from livekit.agents.types import NOT_GIVEN

from app.agents.interview.voice.turn_stt import MAX_TURN_AUDIO_S, PRE_ROLL_S, TurnTranscriber

LOGGER = "interview-agent"
SECRET = "noi dung bi mat cua ung vien"  # must never reach a log line
RATE = 16000


def _frame(seconds: float = 0.1) -> rtc.AudioFrame:
    n = int(RATE * seconds)
    return rtc.AudioFrame(data=bytes(n * 2), sample_rate=RATE, num_channels=1, samples_per_channel=n)


def _seconds(buffer) -> float:
    return buffer.samples_per_channel / buffer.sample_rate


class FakeSTT(stt.STT):
    """Returns text derived from the audio it got (``whole:<ms>``), or hangs, raises, or returns blank text."""

    def __init__(self, *, hang: asyncio.Event | None = None, error: BaseException | None = None,
                 text: str | None = None, no_alternatives: bool = False) -> None:
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
        self.hang, self.error, self.text, self.no_alternatives = hang, error, text, no_alternatives
        self.buffers: list = []
        self.languages: list = []

    @property
    def model(self) -> str:
        return "fake-model"

    @property
    def provider(self) -> str:
        return "fake-provider"

    @property
    def calls(self) -> int:
        return len(self.buffers)

    async def _recognize_impl(self, buffer, *, language=None, conn_options):
        self.buffers.append(buffer)
        self.languages.append(language)
        if self.hang is not None:
            await self.hang.wait()
        if self.error is not None:
            raise self.error
        text = f"whole:{round(_seconds(buffer) * 1000)}" if self.text is None else self.text
        alts = [] if self.no_alternatives else [stt.SpeechData(language="vi", text=text)]
        return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT, alternatives=alts)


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
    return [r.getMessage() for r in caplog.records if r.name == LOGGER and r.getMessage().startswith("turn stt:")]


async def test_two_segments_done_in_time_gives_the_whole_turn(caplog):
    fake = FakeSTT()
    tt = TurnTranscriber(fake, language="vi")
    _segment(tt, 5)
    tt.push(_frame())  # the pause between segments belongs to the buffer too
    _segment(tt, 5)
    await _settle()
    assert fake.calls == 1
    assert tt.take() == "whole:1100"  # 5 + 1 + 5 frames of 100 ms
    assert fake.languages == ["vi"]
    assert re.fullmatch(r"turn stt: whole \(2 segments, \d+ ms\)", _lines(caplog)[0])
    await tt.aclose()


async def test_whole_turn_runs_again_from_the_third_segment_and_uses_all_the_audio():
    fake = FakeSTT()
    tt = TurnTranscriber(fake, language=None)
    for _ in range(3):
        _segment(tt, 5)
    await _settle()
    assert fake.calls == 1  # the second segment's run was replaced before it even started
    assert tt.take() == "whole:1500"
    assert fake.languages == [NOT_GIVEN]  # no language: not passed on
    await tt.aclose()


async def test_one_segment_turn_falls_back(caplog):
    fake = FakeSTT()
    tt = TurnTranscriber(fake, language="vi")
    _segment(tt)
    await _settle()
    assert tt.take() is None
    assert fake.calls == 0
    assert _lines(caplog) == ["turn stt: fallback (single)"]
    await tt.aclose()


async def test_late_whole_turn_is_not_awaited(caplog):
    hang = asyncio.Event()
    fake = FakeSTT(hang=hang)
    tt = TurnTranscriber(fake, language="vi")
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
    fake = FakeSTT()
    tt = TurnTranscriber(fake, language="vi")
    _segment(tt)
    _segment(tt)
    await _settle()
    tt.speech_started()  # candidate went on talking after the whole-turn run was sent
    assert tt.take() is None
    assert _lines(caplog) == ["turn stt: fallback (stale)"]
    await tt.aclose()


async def test_a_later_segment_replaces_a_stale_run():
    fake = FakeSTT()
    tt = TurnTranscriber(fake, language="vi")
    _segment(tt)
    _segment(tt)
    await _settle()
    _segment(tt)  # START makes the old run stale, END starts a fresh one over everything
    await _settle()
    assert tt.take() == "whole:1500"
    await tt.aclose()


@pytest.mark.parametrize("kind", ["error", "blank", "no_alternatives"])
async def test_failure_or_empty_falls_back(kind, caplog):
    fake = {
        "error": FakeSTT(error=RuntimeError(SECRET)),
        "blank": FakeSTT(text="   "),
        "no_alternatives": FakeSTT(no_alternatives=True),
    }[kind]
    tt = TurnTranscriber(fake, language="vi")
    _segment(tt)
    _segment(tt)
    await _settle()
    assert tt.take() is None
    assert _lines(caplog) == [f"turn stt: fallback ({'failed' if kind == 'error' else 'empty'})"]
    await tt.aclose()


async def test_pre_roll_trims_leading_silence():
    fake = FakeSTT()
    tt = TurnTranscriber(fake, language="vi")
    for _ in range(100):  # 10 s of silence / agent speech before the candidate speaks
        tt.push(_frame())
    assert tt.buffered_seconds <= PRE_ROLL_S + 1e-6
    _segment(tt, 5)  # 0.5 s of speech
    _segment(tt, 5)
    await _settle()
    sent = _seconds(fake.buffers[0])
    assert sent <= PRE_ROLL_S + 1.0 + 1e-6  # lead-in + 1.0 s of speech
    assert sent >= 1.0
    await tt.aclose()


async def test_audio_after_a_take_is_trimmed_again_for_the_next_turn():
    fake = FakeSTT()
    tt = TurnTranscriber(fake, language="vi")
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
    fake = FakeSTT()
    tt = TurnTranscriber(fake, language="vi")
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
    fake = FakeSTT(hang=hang)
    tt = TurnTranscriber(fake, language="vi")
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
        fake = FakeSTT(hang=hang)
        before = len(asyncio.all_tasks())
        tt = TurnTranscriber(fake, language="vi")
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

        failing = TurnTranscriber(FakeSTT(error=RuntimeError("boom")), language="vi")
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
    fake = FakeSTT(text=SECRET)
    tt = TurnTranscriber(fake, language="vi")
    _segment(tt)
    _segment(tt)
    await _settle()
    assert tt.take() == SECRET
    failing = TurnTranscriber(FakeSTT(error=RuntimeError(SECRET)), language="vi")
    _segment(failing)
    _segment(failing)
    await _settle()
    assert failing.take() is None
    everything = "\n".join(r.getMessage() for r in caplog.records)
    assert SECRET not in everything
    assert len(_lines(caplog)) == 2
    await tt.aclose()
    await failing.aclose()
