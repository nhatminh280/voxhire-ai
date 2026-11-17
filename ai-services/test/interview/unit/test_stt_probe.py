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
