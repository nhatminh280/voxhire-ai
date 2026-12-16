"""STT failover (stt_fallback_* / stt_vi_fallback_*) and the speech description of the worker's /health (issue #81)."""

import logging

import pytest
from livekit import rtc
from livekit.agents import stt
from livekit.agents.types import APIConnectOptions
from livekit.plugins import openai

from app.config import Settings
from app.infra import stt as stt_mod
from app.infra.stt import FailoverSTT, build_stt, describe_stt, stt_fallback_endpoint
from app.infra.tts import build_tts, describe_tts

SECRET = "gsk_not_a_real_key"
OPTS = APIConnectOptions(max_retry=0, retry_interval=0.0, timeout=5.0)


def _settings(**kw) -> Settings:
    base = dict(
        stt_base_url="http://whisper:8000/v1",
        stt_model="deepdml/faster-whisper-large-v3-turbo-ct2",
        stt_api_key="local",
        stt_vi_base_url="http://whisper:8000/v1",
        stt_vi_model="Systran/faster-whisper-large-v3",
        stt_vi_api_key="local",
    )
    base.update(kw)
    return Settings(_env_file=None, **base)


def _audio() -> rtc.AudioFrame:
    n = 16000
    return rtc.AudioFrame(data=bytes(n * 2), sample_rate=16000, num_channels=1, samples_per_channel=n)


def _event(text: str) -> stt.SpeechEvent:
    return stt.SpeechEvent(
        type=stt.SpeechEventType.FINAL_TRANSCRIPT, alternatives=[stt.SpeechData(language="en", text=text)]
    )


class FakeSTT(stt.STT):
    def __init__(self, text: str | None) -> None:
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
        self.text = text  # None: every request fails
        self.calls = 0
        self.timeouts: list[float] = []

    async def _recognize_impl(self, buffer, *, language=None, conn_options):
        self.calls += 1
        self.timeouts.append(conn_options.timeout)
        if self.text is None:
            raise ConnectionError("down")
        return _event(self.text)


def test_new_settings_default_to_no_failover():
    s = Settings(_env_file=None)
    assert (s.stt_fallback_base_url, s.stt_fallback_model, s.stt_fallback_api_key) == ("", "", "")
    assert (s.stt_vi_fallback_base_url, s.stt_vi_fallback_model, s.stt_vi_fallback_api_key) == ("", "", "")


def test_configs_yaml_carries_the_failover_keys_empty():
    import yaml

    from app.config import _CONFIG_FILE

    data = yaml.safe_load(_CONFIG_FILE.read_text(encoding="utf-8"))
    cfg = {**data.get("interview-agent", {}), **data.get("ai-services", {})}
    for key in ("stt_fallback_base_url", "stt_fallback_model", "stt_vi_fallback_base_url", "stt_vi_fallback_model"):
        assert cfg[key] == ""


def test_without_failover_build_stt_is_the_plain_plugin():
    assert type(build_stt(_settings(), "en")) is openai.STT
    assert stt_fallback_endpoint(_settings(), "vi") is None


def test_failover_is_per_language():
    s = _settings(
        stt_fallback_base_url="https://api.groq.com/openai/v1", stt_fallback_model="whisper-large-v3-turbo",
        stt_fallback_api_key=SECRET,
    )
    assert isinstance(build_stt(s, "en"), FailoverSTT)
    assert type(build_stt(s, "vi")) is openai.STT  # the Vietnamese failover is its own setting
    s = _settings(stt_vi_fallback_base_url="https://api.groq.com/openai/v1", stt_vi_fallback_model="whisper-large-v3")
    vi = build_stt(s, "vi")
    assert isinstance(vi, FailoverSTT)
    assert vi.model == "Systran/faster-whisper-large-v3"  # the primary's


async def test_primary_answers_and_the_fallback_is_not_called():
    primary, fallback = FakeSTT("local"), FakeSTT("cloud")
    s = FailoverSTT(primary, fallback, primary_name="p", fallback_name="f")
    event = await s.recognize(_audio(), conn_options=OPTS)
    assert event.alternatives[0].text == "local"
    assert (primary.calls, fallback.calls, s.failovers) == (1, 0, 0)


async def test_a_failed_primary_hands_the_same_segment_to_the_fallback(caplog):
    primary, fallback = FakeSTT(None), FakeSTT("cloud")
    s = FailoverSTT(primary, fallback, primary_name="whisper:8000/m", fallback_name="api.groq.com/m")
    with caplog.at_level(logging.WARNING, logger="interview-agent"):
        event = await s.recognize(_audio(), conn_options=OPTS)
    assert event.alternatives[0].text == "cloud"
    assert (primary.calls, fallback.calls, s.failovers) == (1, 1, 1)
    assert "STT failover: whisper:8000/m failed (ConnectionError), using api.groq.com/m" in caplog.text


async def test_the_primary_is_skipped_during_the_cooldown_then_tried_again(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(stt_mod.time, "monotonic", lambda: now[0])
    primary, fallback = FakeSTT(None), FakeSTT("cloud")
    s = FailoverSTT(primary, fallback, primary_name="p", fallback_name="f")
    await s.recognize(_audio(), conn_options=OPTS)
    await s.recognize(_audio(), conn_options=OPTS)
    assert (primary.calls, fallback.calls) == (1, 2)  # a dead primary costs one try, not one per segment
    now[0] += stt_mod.PRIMARY_COOLDOWN_S
    primary.text = "local again"
    event = await s.recognize(_audio(), conn_options=OPTS)
    assert event.alternatives[0].text == "local again"
    assert (primary.calls, fallback.calls) == (2, 2)


async def test_the_primary_gets_a_short_timeout_and_no_retries():
    primary, fallback = FakeSTT("local"), FakeSTT("cloud")
    s = FailoverSTT(primary, fallback, primary_name="p", fallback_name="f")
    await s.recognize(_audio(), conn_options=APIConnectOptions(max_retry=3, retry_interval=1.0, timeout=30.0))
    assert primary.timeouts == [stt_mod.PRIMARY_TIMEOUT_S]


async def test_a_failed_fallback_reaches_the_caller():
    s = FailoverSTT(FakeSTT(None), FakeSTT(None), primary_name="p", fallback_name="f")
    with pytest.raises(Exception):
        await s.recognize(_audio(), conn_options=OPTS)


def test_build_logs_the_engines_once_and_never_a_key(caplog):
    s = _settings(
        stt_fallback_base_url="https://api.groq.com/openai/v1", stt_fallback_model="whisper-large-v3-turbo",
        stt_fallback_api_key=SECRET,
    )
    with caplog.at_level(logging.INFO, logger="interview-agent"):
        build_stt(s, "en")
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("STT (")]
    assert lines == [
        "STT (en session): whisper:8000/deepdml/faster-whisper-large-v3-turbo-ct2, "
        "failover api.groq.com/whisper-large-v3-turbo"
    ]
    assert SECRET not in caplog.text


def test_describe_speech_for_health_never_holds_a_key():
    s = _settings(
        stt_vi_fallback_base_url="https://api.groq.com/openai/v1", stt_vi_fallback_model="whisper-large-v3",
        stt_vi_fallback_api_key=SECRET, tts_base_url="http://kokoro:8880/v1", tts_model="tts-1", tts_voice="af_bella",
        tts_vi_base_url="http://tts-vieneu:8882/v1", tts_vi_model="tts-1", tts_vi_voice="main",
        tts_vi_fallback_base_url="http://tts-vi:8881/v1", tts_vi_fallback_model="tts-1",
    )
    assert describe_stt(s) == {
        "en": {"primary": "whisper:8000/deepdml/faster-whisper-large-v3-turbo-ct2", "failover": None},
        "vi": {"primary": "whisper:8000/Systran/faster-whisper-large-v3", "failover": "api.groq.com/whisper-large-v3"},
    }
    assert describe_tts(s) == {
        "en": {"primary": "kokoro:8880/tts-1", "voice": "af_bella", "fallback": None},
        "vi": {"primary": "tts-vieneu:8882/tts-1", "voice": "main", "fallback": "tts-vi:8881/tts-1"},
    }
    assert SECRET not in repr(describe_stt(s))


def test_build_tts_logs_engine_voice_and_fallback(caplog):
    s = _settings(
        tts_vi_base_url="http://tts-vieneu:8882/v1", tts_vi_model="tts-1", tts_vi_voice="main",
        tts_vi_fallback_base_url="http://tts-vi:8881/v1", tts_vi_fallback_model="tts-1", tts_response_format="wav",
    )
    with caplog.at_level(logging.INFO, logger="app.infra.tts"):
        build_tts(s, "vi")
    assert "TTS (vi session): tts-vieneu:8882/tts-1 voice=main, fallback tts-vi:8881/tts-1" in caplog.text


def test_vi_fallback_adapter_logs_when_the_primary_drops_out(caplog):
    from livekit.agents import tts as lk_tts

    s = _settings(
        tts_vi_base_url="http://tts-vieneu:8882/v1", tts_vi_model="tts-1", tts_vi_voice="main",
        tts_vi_fallback_base_url="http://tts-vi:8881/v1", tts_vi_fallback_model="tts-1", tts_response_format="wav",
    )
    adapter = build_tts(s, "vi")
    primary = adapter._tts_instances[0]
    with caplog.at_level(logging.INFO, logger="app.infra.tts"):
        adapter.emit("tts_availability_changed", lk_tts.AvailabilityChangedEvent(tts=primary, available=False))
        adapter.emit("tts_availability_changed", lk_tts.AvailabilityChangedEvent(tts=primary, available=True))
    assert "tts-vieneu:8882/tts-1 failed, the session now speaks with the fallback voice" in caplog.text
    assert "tts-vieneu:8882/tts-1 is available again" in caplog.text


def test_worker_health_lists_agent_name_and_speech_engines(monkeypatch):
    import json
    import socket
    import time
    import urllib.request

    from app.agents.interview import agent as worker

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setenv("PORT", str(port))
    s = _settings(agent_name="interview-agent-test", stt_fallback_base_url="https://api.groq.com/openai/v1",
                  stt_fallback_model="whisper-large-v3-turbo", stt_fallback_api_key=SECRET)
    monkeypatch.setattr(worker, "settings", s)
    worker._start_health_server()
    for _ in range(50):
        try:
            raw = urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2).read()
            break
        except OSError:
            time.sleep(0.05)
    body = json.loads(raw)
    assert (body["status"], body["service"], body["agent_name"]) == ("ok", "interview-agent", "interview-agent-test")
    assert body["stt"]["en"]["failover"] == "api.groq.com/whisper-large-v3-turbo"
    assert set(body["tts"]) == {"en", "vi"}
    assert SECRET not in raw.decode()
