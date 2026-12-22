"""ElevenLabs Scribe as the Vietnamese STT: request shape, errors, the failover chain, the whole-turn client."""
import httpx
import pytest
from livekit import rtc
from livekit.agents import APIConnectionError, APIStatusError, APITimeoutError
from livekit.agents.types import APIConnectOptions
from livekit.plugins import openai

from app.agents.interview.voice.turn_client import WholeTurnClient, build_whole_turn_client
from app.config import Settings
from app.infra.stt import FailoverSTT, build_stt, describe_stt
from app.infra.stt.elevenlabs import ElevenLabsError, ElevenLabsSTT, ElevenLabsTurnClient

KEY = "sk_not_a_real_key"
OPTS = APIConnectOptions(max_retry=0, retry_interval=0.0, timeout=5.0)


def _settings(**kw) -> Settings:
    base = dict(stt_vi_base_url="http://whisper:8000/v1", stt_vi_model="m", stt_vi_api_key="local",
                stt_base_url="http://whisper:8000/v1", stt_model="m", stt_api_key="local")
    base.update(kw)
    return Settings(_env_file=None, **base)


def _audio() -> rtc.AudioFrame:
    n = 16000
    return rtc.AudioFrame(data=bytes(n * 2), sample_rate=16000, num_channels=1, samples_per_channel=n)


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_segment_request_has_the_key_header_model_language_and_a_wav_file():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.headers["xi-api-key"]
        seen["body"] = request.content
        return httpx.Response(200, json={"text": " xin chào "})

    s = ElevenLabsSTT(api_key=KEY, http_client=_client(handler))
    event = await s.recognize(_audio(), conn_options=OPTS)
    assert event.alternatives[0].text == "xin chào"
    assert seen["key"] == KEY
    for part in (b'name="model_id"', b"scribe_v2", b'name="language_code"', b'name="file"', b"RIFF"):
        assert part in seen["body"]


async def test_nothing_heard_is_an_empty_text_not_an_error():
    s = ElevenLabsSTT(api_key=KEY, http_client=_client(lambda r: httpx.Response(200, json={"text": ""})))
    assert (await s.recognize(_audio(), conn_options=OPTS)).alternatives[0].text == ""


async def test_errors_map_to_the_livekit_ones_and_never_carry_the_body():
    body = "the candidate said something private"
    s = ElevenLabsSTT(api_key=KEY, http_client=_client(lambda r: httpx.Response(429, text=body)))
    with pytest.raises(APIStatusError) as e:
        await s.recognize(_audio(), conn_options=OPTS)
    assert e.value.status_code == 429 and body not in str(e.value)

    def slow(request):
        raise httpx.ReadTimeout("slow")

    with pytest.raises(APITimeoutError):
        await ElevenLabsSTT(api_key=KEY, http_client=_client(slow)).recognize(_audio(), conn_options=OPTS)

    def down(request):
        raise httpx.ConnectError("down")

    with pytest.raises(APIConnectionError):
        await ElevenLabsSTT(api_key=KEY, http_client=_client(down)).recognize(_audio(), conn_options=OPTS)


async def test_whole_turn_client_uploads_the_ogg_and_ignores_the_prompt():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content
        return httpx.Response(200, json={"text": "ok"})

    c = ElevenLabsTurnClient(api_key=KEY, http_client=_client(handler))
    c.set_prompt("terms: FastAPI")
    assert await c.transcribe(b"OggS-bytes") == "ok"
    assert b"OggS-bytes" in seen["body"] and b"FastAPI" not in seen["body"]


async def test_whole_turn_client_raises_with_the_status_for_a_429():
    c = ElevenLabsTurnClient(api_key=KEY, http_client=_client(lambda r: httpx.Response(429)))
    with pytest.raises(ElevenLabsError) as e:
        await c.transcribe(b"x")
    assert e.value.status_code == 429


def test_off_by_default_and_without_the_key():
    assert type(build_stt(_settings(), "vi")) is openai.STT
    assert type(build_stt(_settings(stt_vi_provider="elevenlabs"), "vi")) is openai.STT  # no key: off
    assert type(build_stt(_settings(elevenlabs_api_key=KEY), "vi")) is openai.STT  # no provider: off
    assert isinstance(build_whole_turn_client(_settings(), "vi"), WholeTurnClient)


def test_on_for_vietnamese_only_with_the_local_whisper_as_failover():
    s = _settings(stt_vi_provider="elevenlabs", elevenlabs_api_key=KEY)
    vi = build_stt(s, "vi")
    assert isinstance(vi, FailoverSTT) and isinstance(vi._primary, ElevenLabsSTT) and vi.provider == "elevenlabs"
    assert type(vi._fallback) is openai.STT  # the existing engine, untouched
    assert type(build_stt(s, "en")) is openai.STT
    assert isinstance(build_whole_turn_client(s, "vi"), ElevenLabsTurnClient)
    assert isinstance(build_whole_turn_client(s, "en"), WholeTurnClient)


def test_the_failover_chain_keeps_the_existing_groq_failover_behind_whisper():
    s = _settings(stt_vi_provider="elevenlabs", elevenlabs_api_key=KEY,
                  stt_vi_fallback_base_url="https://api.groq.com/openai/v1", stt_vi_fallback_model="whisper-large-v3")
    vi = build_stt(s, "vi")
    assert isinstance(vi._fallback, FailoverSTT)  # Scribe -> (Whisper -> Groq)


def test_health_description_names_scribe_and_never_the_key():
    s = _settings(stt_vi_provider="elevenlabs", elevenlabs_api_key=KEY)
    d = describe_stt(s)
    assert d["vi"]["primary"] == "api.elevenlabs.io/scribe_v2" and d["vi"]["failover"]
    assert KEY not in str(d)
    assert KEY not in repr(s)


async def test_an_answer_that_is_not_json_is_a_failure_not_an_empty_transcript():
    s = ElevenLabsSTT(api_key=KEY, http_client=_client(lambda r: httpx.Response(200, text="<html>gateway</html>")))
    with pytest.raises(APIConnectionError):
        await s.recognize(_audio(), conn_options=OPTS)
    c = ElevenLabsTurnClient(api_key=KEY, http_client=_client(lambda r: httpx.Response(200, json=["no", "text"])))
    with pytest.raises(ElevenLabsError):
        await c.transcribe(b"x")


def test_a_provider_without_a_key_warns_instead_of_silently_using_whisper(caplog):
    import logging
    with caplog.at_level(logging.WARNING, logger="interview-agent"):
        assert type(build_stt(_settings(stt_vi_provider="elevenlabs"), "vi")) is openai.STT
    assert "ELEVENLABS_API_KEY is empty" in caplog.text


async def test_the_failover_warning_names_the_http_status(caplog):
    import logging
    s = _settings(stt_vi_provider="elevenlabs", elevenlabs_api_key=KEY)
    vi = build_stt(s, "vi")
    vi._primary._http = _client(lambda r: httpx.Response(401))

    async def whisper(buffer, *, language=None, conn_options):
        from livekit.agents import stt
        return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                               alternatives=[stt.SpeechData(language="vi", text="whisper")])

    vi._fallback.recognize = whisper
    with caplog.at_level(logging.WARNING, logger="interview-agent"):
        event = await vi.recognize(_audio(), conn_options=OPTS)
    assert event.alternatives[0].text == "whisper"
    assert "APIStatusError 401" in caplog.text and KEY not in caplog.text


@pytest.mark.parametrize("answer", [{}, {"detail": "quota"}, {"text": None}, {"transcripts": [{"text": "a"}]}])
async def test_a_200_without_a_text_string_is_a_failure_and_reaches_the_fallback(answer):
    from livekit.agents import stt

    primary = ElevenLabsSTT(api_key=KEY, http_client=_client(lambda r: httpx.Response(200, json=answer)))

    class Whisper(stt.STT):
        def __init__(self):
            super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))

        async def _recognize_impl(self, buffer, *, language=None, conn_options):
            return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                                   alternatives=[stt.SpeechData(language="vi", text="whisper")])

    chain = FailoverSTT(primary, Whisper(), primary_name="scribe", fallback_name="whisper")
    event = await chain.recognize(_audio(), conn_options=OPTS)
    assert event.alternatives[0].text == "whisper" and chain.failovers == 1


async def test_a_slow_primary_is_cut_at_the_failover_timeout_not_at_30_s():
    import asyncio
    import time

    from livekit.agents import stt

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(2.0)
        return httpx.Response(200, json={"text": "late"})

    primary = ElevenLabsSTT(api_key=KEY, http_client=_client(slow))

    class Whisper(stt.STT):
        def __init__(self):
            super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))

        async def _recognize_impl(self, buffer, *, language=None, conn_options):
            return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                                   alternatives=[stt.SpeechData(language="vi", text="whisper")])

    chain = FailoverSTT(primary, Whisper(), primary_name="scribe", fallback_name="whisper")
    started = time.monotonic()
    event = await chain.recognize(_audio(), conn_options=APIConnectOptions(max_retry=0, retry_interval=0.0, timeout=0.3))
    assert event.alternatives[0].text == "whisper" and chain.failovers == 1
    assert time.monotonic() - started < 1.5


async def test_whole_turn_warns_once_on_a_persistent_4xx_but_not_on_a_429(caplog):
    import logging

    c = ElevenLabsTurnClient(api_key=KEY, http_client=_client(lambda r: httpx.Response(401)))
    with caplog.at_level(logging.WARNING, logger="interview-agent"):
        for _ in range(3):
            with pytest.raises(ElevenLabsError):
                await c.transcribe(b"x")
    assert caplog.text.count("HTTP 401") == 1 and KEY not in caplog.text
    caplog.clear()
    c = ElevenLabsTurnClient(api_key=KEY, http_client=_client(lambda r: httpx.Response(429)))
    with caplog.at_level(logging.WARNING, logger="interview-agent"):
        with pytest.raises(ElevenLabsError):
            await c.transcribe(b"x")
    assert "ElevenLabs whole-turn" not in caplog.text


def test_the_ignored_vocabulary_is_said_once(caplog):
    import logging

    c = ElevenLabsTurnClient(api_key=KEY)
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        c.set_prompt("")
        c.set_prompt("terms: FastAPI")
        c.set_prompt("terms: Docker")
    assert caplog.text.count("vocabulary prompt is not sent") == 1


async def test_closing_a_chain_that_used_its_fallback_says_how_many(caplog):
    import logging

    chain = build_stt(_settings(stt_vi_provider="elevenlabs", elevenlabs_api_key=KEY), "vi")
    chain.failovers, chain.requests = 2, 5
    with caplog.at_level(logging.WARNING, logger="interview-agent"):
        await chain.aclose()
    assert "2 of 5 segments" in caplog.text


def test_only_the_ai_voice_session_gets_scribe():
    s = _settings(stt_vi_provider="elevenlabs", elevenlabs_api_key=KEY)
    assert isinstance(build_stt(s, "vi"), FailoverSTT)  # the default is what voice/agent.py asks for
    assert type(build_stt(s, "vi", scribe=False)) is openai.STT  # the human-interviewer path and the legacy sessions


def test_the_other_callers_ask_for_whisper():
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[3] / "app" / "agents" / "interview"
    for rel in ("v2/worker_v2.py", "legacy/session.py"):
        for line in (root / rel).read_text().splitlines():
            if "build_stt(" in line and "import" not in line and "def " not in line:
                assert "scribe=False" in line, f"{rel}: {line.strip()}"
    assert "build_stt(settings, config.language)" in (root / "voice" / "agent.py").read_text()
