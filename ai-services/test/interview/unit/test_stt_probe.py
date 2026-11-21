"""STT probe: one start line and one end line per STT request, numbers and codes only."""

import asyncio
import logging

import pytest
from livekit import rtc
from livekit.agents import stt
from livekit.agents.types import APIConnectOptions

from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.stt_probe import ProbedSTT
from app.agents.interview.voice import agent as voice_agent
from app.agents.interview.voice.agent import _build_orchestrator_session

LOGGER = "interview-agent"
SECRET = "xin chao day la noi dung bi mat"  # must never reach a log line


def _audio(seconds: float = 1.5) -> rtc.AudioFrame:
    n = int(16000 * seconds)
    return rtc.AudioFrame(
        data=bytes(n * 2), sample_rate=16000, num_channels=1, samples_per_channel=n
    )


def _event(*texts: str) -> stt.SpeechEvent:
    return stt.SpeechEvent(
        type=stt.SpeechEventType.FINAL_TRANSCRIPT,
        alternatives=[stt.SpeechData(language="vi", text=t) for t in texts],
    )


class FakeSTT(stt.STT):
    """Inner STT whose outcome the test picks: an event, an exception, or a hang."""

    def __init__(self, result=None, hang: asyncio.Event | None = None) -> None:
        super().__init__(
            capabilities=stt.STTCapabilities(streaming=False, interim_results=False)
        )
        self.result = result
        self.hang = hang
        self.started = asyncio.Event()
        self.calls = 0

    @property
    def model(self) -> str:
        return "fake-model"

    @property
    def provider(self) -> str:
        return "fake-provider"

    async def _recognize_impl(self, buffer, *, language=None, conn_options):
        self.calls += 1
        self.started.set()
        if self.hang is not None:
            await self.hang.wait()
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def _lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == LOGGER]


def _probe_lines(caplog) -> list[str]:
    return [m for m in _lines(caplog) if m.startswith("stt request:")]


@pytest.fixture(autouse=True)
def _info(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)


async def test_ok_logs_start_and_one_end_line(caplog):
    ev = _event(SECRET)
    probe = ProbedSTT(FakeSTT(result=ev))
    out = await probe.recognize(_audio(1.5))
    assert out is ev
    start, end = _probe_lines(caplog)
    assert start == "stt request: start (1.50 s audio)"
    assert end.startswith("stt request: ok after ")
    assert end.endswith(f" ms (1.50 s audio, {len(SECRET)} chars)")
    assert SECRET not in "\n".join(_lines(caplog))


async def test_empty_text_is_logged_as_empty(caplog):
    ev = _event("")
    out = await ProbedSTT(FakeSTT(result=ev)).recognize(_audio(0.5))
    assert out is ev
    end = _probe_lines(caplog)[-1]
    assert len(_probe_lines(caplog)) == 2
    assert end.startswith("stt request: empty after ")
    assert end.endswith(" ms (0.50 s audio, 0 chars)")


async def test_no_alternatives_is_logged_as_empty(caplog):
    ev = _event()
    out = await ProbedSTT(FakeSTT(result=ev)).recognize(_audio(0.5))
    assert out is ev
    assert len(_probe_lines(caplog)) == 2
    assert _probe_lines(caplog)[-1].startswith("stt request: empty after ")


async def test_error_is_logged_with_type_and_reraised_unchanged(caplog):
    boom = ValueError(f"upstream said {SECRET}")
    with pytest.raises(ValueError) as exc:
        await ProbedSTT(FakeSTT(result=boom)).recognize(_audio(2.0))
    assert exc.value is boom
    assert len(_probe_lines(caplog)) == 2
    end = _probe_lines(caplog)[-1]
    assert end.startswith("stt request: error ValueError after ")
    assert end.endswith(" ms (2.00 s audio, 0 chars)")
    assert SECRET not in "\n".join(_lines(caplog))


async def test_cancelled_while_awaiting_is_logged_and_reraised(caplog):
    inner = FakeSTT(hang=asyncio.Event())
    task = asyncio.create_task(ProbedSTT(inner).recognize(_audio(1.0)))
    await asyncio.wait_for(inner.started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(_probe_lines(caplog)) == 2
    end = _probe_lines(caplog)[-1]
    assert end.startswith("stt request: cancelled after ")
    assert end.endswith(" ms (1.00 s audio, 0 chars)")


async def test_retries_and_metrics_stay_with_the_inner_stt():
    """One inner call per request, one metrics event reaching the probe's listeners."""
    inner = FakeSTT(result=_event("ok"))
    probe = ProbedSTT(inner)
    metrics = []
    probe.on("metrics_collected", metrics.append)
    await probe.recognize(_audio(), conn_options=APIConnectOptions(max_retry=0))
    assert inner.calls == 1
    assert len(metrics) == 1


def test_probe_mirrors_the_inner_stt():
    inner = FakeSTT(result=_event("x"))
    probe = ProbedSTT(inner)
    assert probe.wrapped_stt is inner
    assert probe.capabilities.streaming is False
    assert (probe.model, probe.provider, probe.label) == (
        "fake-model",
        "fake-provider",
        inner.label,
    )


def test_stream_adapter_accepts_the_probe_and_reaches_the_inner_stt():
    inner = FakeSTT(result=_event("x"))
    probe = ProbedSTT(inner)
    adapter = stt.StreamAdapter(stt=probe, vad=object())
    assert adapter.wrapped_stt is probe
    assert adapter.capabilities.streaming is True


def test_session_stt_is_probe_wrapped(monkeypatch):
    """The session hands its STT to the framework, which builds the StreamAdapter
    over exactly this object, so it must be the probe around the real STT."""
    seen = {}
    inner = FakeSTT()

    class Fake:
        def __init__(self, **kw) -> None:
            seen.update(kw)

    monkeypatch.setattr(voice_agent, "AgentSession", Fake)
    monkeypatch.setattr(voice_agent, "build_stt", lambda s, lang: inner)
    monkeypatch.setattr(voice_agent, "build_tts", lambda s, lang: "tts")
    monkeypatch.setattr(voice_agent.silero.VAD, "load", staticmethod(lambda **kw: "vad"))
    _build_orchestrator_session(SessionConfig(interview_id="iv-1", language="vi"))
    assert isinstance(seen["stt"], ProbedSTT)
    assert seen["stt"].wrapped_stt is inner
    adapter = stt.StreamAdapter(stt=seen["stt"], vad=object())
    assert adapter.wrapped_stt.wrapped_stt is inner


async def test_in_flight_count_goes_up_on_start_and_back_to_zero_after_ok():
    hang = asyncio.Event()
    probe = ProbedSTT(FakeSTT(result=_event("x"), hang=hang))
    assert probe.in_flight == 0
    task = asyncio.create_task(probe.recognize(_audio()))
    await asyncio.sleep(0)
    assert probe.in_flight == 1
    hang.set()
    await task
    assert probe.in_flight == 0


async def test_in_flight_count_back_to_zero_after_empty_error_and_cancel():
    probe = ProbedSTT(FakeSTT(result=_event("")))
    await probe.recognize(_audio())
    assert probe.in_flight == 0
    probe = ProbedSTT(FakeSTT(result=ValueError("boom")))
    with pytest.raises(ValueError):
        await probe.recognize(_audio())
    assert probe.in_flight == 0
    inner = FakeSTT(hang=asyncio.Event())
    probe = ProbedSTT(inner)
    task = asyncio.create_task(probe.recognize(_audio()))
    await asyncio.wait_for(inner.started.wait(), 2)
    assert probe.in_flight == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert probe.in_flight == 0


async def test_in_flight_counts_concurrent_requests():
    hang = asyncio.Event()
    probe = ProbedSTT(FakeSTT(result=_event("x"), hang=hang))
    tasks = [asyncio.create_task(probe.recognize(_audio())) for _ in range(2)]
    await asyncio.sleep(0)
    assert probe.in_flight == 2
    hang.set()
    await asyncio.gather(*tasks)
    assert probe.in_flight == 0


# ----- dev-only audio dump (STT_AUDIO_DUMP_DIR): the exact segment sent to STT, to replay offline ---------------------


async def test_dump_writes_each_segment_as_wav_with_its_result(tmp_path):
    import json
    import os
    import wave

    probe = ProbedSTT(FakeSTT(result=_event("xin chao")), dump_dir=tmp_path / "dump")
    await probe.recognize(_audio(0.5))
    await probe.recognize(_audio(1.0))
    wavs = sorted((tmp_path / "dump").glob("*.wav"))
    assert len(wavs) == 2
    assert oct(os.stat(tmp_path / "dump").st_mode & 0o777) == "0o700"
    assert all(oct(os.stat(w).st_mode & 0o777) == "0o600" for w in wavs)
    with wave.open(str(wavs[0])) as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        assert w.getnframes() == 8000  # 0.5 s at 16 kHz: the buffer as STT got it
    rows = [json.loads(line) for line in (tmp_path / "dump" / "segments.jsonl").read_text().splitlines()]
    assert [r["file"] for r in rows] == [w.name for w in wavs]
    assert rows[0]["audio_s"] == pytest.approx(0.5) and rows[0]["outcome"] == "ok" and rows[0]["text"] == "xin chao"


async def test_dump_keeps_empty_and_failed_segments(tmp_path):
    import json

    await ProbedSTT(FakeSTT(result=_event("")), dump_dir=tmp_path).recognize(_audio(0.3))
    with pytest.raises(RuntimeError):
        await ProbedSTT(FakeSTT(result=RuntimeError("boom")), dump_dir=tmp_path).recognize(_audio(0.3))
    rows = [json.loads(line) for line in (tmp_path / "segments.jsonl").read_text().splitlines()]
    assert [r["outcome"] for r in rows] == ["empty", "error RuntimeError"]
    assert len(list(tmp_path.glob("*.wav"))) == 2


async def test_no_dump_without_a_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    await ProbedSTT(FakeSTT(result=_event("abc"))).recognize(_audio(0.5))
    assert list(tmp_path.rglob("*")) == []


async def test_a_dump_failure_never_breaks_stt(tmp_path, caplog):
    blocker = tmp_path / "file"
    blocker.write_text("x")  # a file where the dump dir should be: makedirs fails
    out = await ProbedSTT(FakeSTT(result=_event(SECRET)), dump_dir=blocker / "dump").recognize(_audio(0.5))
    assert out.alternatives[0].text == SECRET
    assert any("stt audio dump failed" in m for m in _lines(caplog))
    assert all(SECRET not in m for m in _lines(caplog))


# ----- what the voice agent reads to know a segment's words may still be on their way (whole-turn STT) -------------

async def test_finals_out_counts_only_results_with_words():
    probe = ProbedSTT(FakeSTT(result=_event("xin chao")))
    await probe.recognize(_audio())
    empty = ProbedSTT(FakeSTT(result=_event("")))
    await empty.recognize(_audio())
    assert probe.finals_out == 1 and empty.finals_out == 0


async def test_a_request_counts_in_flight_until_it_returns_dump_included(tmp_path, monkeypatch):
    """The dev dump runs after the request: until it returns StreamAdapter has neither the FINAL nor the next START."""
    import threading

    from app.agents.interview import stt_probe

    writing, release = threading.Event(), threading.Event()

    def slow_dump(folder, buffer, row) -> None:
        writing.set()
        release.wait(2.0)

    monkeypatch.setattr(stt_probe, "_write_dump", slow_dump)
    probe = ProbedSTT(FakeSTT(result=_event("xin chao")), dump_dir=tmp_path)
    task = asyncio.create_task(probe.recognize(_audio()))
    await asyncio.wait_for(asyncio.to_thread(writing.wait, 2.0), 2.0)
    assert probe.in_flight == 1 and probe.finals_out == 1  # the words are out of Groq, not yet in StreamAdapter
    release.set()
    await asyncio.wait_for(task, 2.0)
    assert probe.in_flight == 0


# ----- the report STT: each result with words keeps its audio until the voice agent's FINAL takes it ------------------

class SeqSTT(FakeSTT):
    """Answers the texts in order, one per request."""

    def __init__(self, *texts: str) -> None:
        super().__init__()
        self.texts = list(texts)

    async def _recognize_impl(self, buffer, *, language=None, conn_options):
        return _event(self.texts.pop(0))


async def test_probe_keeps_no_audio_by_default():
    probe = ProbedSTT(SeqSTT("xin chao", "anh"))
    assert probe.keep_audio is False
    await probe.recognize(_audio(0.5))
    await probe.recognize(_audio(0.5))
    assert probe.pop_audio(1) is None and probe.pop_audio(2) is None


async def test_probe_keeps_audio_per_nonempty_result_keyed_by_finals_out():
    probe = ProbedSTT(SeqSTT("xin chao", "", "anh"), keep_audio=True)
    await probe.recognize(_audio(0.5))
    await probe.recognize(_audio(0.2))  # empty: StreamAdapter drops it, nothing is kept
    await probe.recognize([_audio(0.3), _audio(0.4)])  # a buffer of several frames: one frame
    assert probe.finals_out == 2
    (first, chars1), (second, chars2) = probe.pop_audio(1), probe.pop_audio(2)
    assert isinstance(first, rtc.AudioFrame) and first.samples_per_channel == 8000
    assert second.samples_per_channel == 4800 + 6400  # 0.3 s + 0.4 s at 16 kHz
    assert (chars1, chars2) == (len("xin chao"), len("anh"))  # the length of the text it returned, for the FINAL
    assert probe.pop_audio(2) is None  # taken once


async def test_keep_audio_can_be_turned_on_after_construction():
    probe = ProbedSTT(SeqSTT("xin chao", "anh"))
    await probe.recognize(_audio(0.5))
    probe.keep_audio = True
    await probe.recognize(_audio(0.5))
    assert probe.pop_audio(1) is None and probe.pop_audio(2) is not None


async def test_pop_audio_drops_older_entries():
    probe = ProbedSTT(SeqSTT("a", "b", "c"), keep_audio=True)
    for _ in range(3):
        await probe.recognize(_audio(0.1))
    assert probe.pop_audio(2) is not None
    assert probe.pop_audio(1) is None  # older than the one taken: never coming
    assert probe.pop_audio(3) is not None


async def test_keep_audio_cap_drops_oldest():
    from app.agents.interview.stt_probe import KEEP_AUDIO_MAX

    assert KEEP_AUDIO_MAX == 32
    probe = ProbedSTT(SeqSTT(*["x"] * 33), keep_audio=True)
    for _ in range(33):
        await probe.recognize(_audio(0.05))
    assert probe.pop_audio(1) is None  # the oldest went first
    assert probe.pop_audio(2) is not None and probe.pop_audio(33) is not None
