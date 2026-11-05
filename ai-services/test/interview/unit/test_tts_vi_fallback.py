"""Vietnamese TTS: VieNeu first, gTTS fallback (tts_vi_fallback_base_url)."""

import dataclasses

import pytest
from livekit.agents import DEFAULT_API_CONNECT_OPTIONS, tts as lk_tts
from livekit.plugins import openai

from app.config import Settings
from app.infra import tts as tts_mod
from app.infra.tts import VietnameseNormalizingTTS, build_tts


def _settings(**kw) -> Settings:
    base = dict(
        tts_vi_base_url="http://tts-vieneu:8882/v1",
        tts_vi_model="tts-1",
        tts_vi_voice="main",
        tts_vi_en_voice=True,
        tts_response_format="wav",
    )
    base.update(kw)
    return Settings(_env_file=None, **base)


def _url(tts) -> str:
    return str(tts._client.base_url).rstrip("/")


def test_new_settings_defaults():
    s = Settings(_env_file=None)
    assert s.tts_vi_fallback_base_url == ""
    assert s.tts_vi_fallback_model == "tts-1"
    assert s.tts_vi_fallback_voice == ""
    assert s.tts_vi_primary_en_voice is False


def test_configs_yaml_carries_the_new_keys_with_safe_defaults():
    import yaml

    from app.config import _CONFIG_FILE

    data = yaml.safe_load(_CONFIG_FILE.read_text(encoding="utf-8"))
    cfg = {**data.get("interview-agent", {}), **data.get("ai-services", {})}
    assert cfg["tts_vi_fallback_base_url"] == ""  # off unless the env sets it
    assert cfg["tts_vi_fallback_model"] == "tts-1"
    assert cfg["tts_vi_primary_en_voice"] is False
    assert "tts_vi_fallback_voice" in cfg


def test_without_fallback_url_the_object_is_unchanged():
    vi = build_tts(_settings(), "vi")
    assert type(vi) is VietnameseNormalizingTTS
    assert vi._en_voice is True  # tts_vi_en_voice, exactly as before
    assert _url(vi) == "http://tts-vieneu:8882/v1"


def test_with_fallback_url_returns_a_fallback_adapter_primary_first():
    vi = build_tts(
        _settings(
            tts_vi_fallback_base_url="http://tts-vi:8881/v1",
            tts_vi_fallback_model="tts-1",
            tts_vi_fallback_voice="",
        ),
        "vi",
    )
    assert isinstance(vi, lk_tts.FallbackAdapter)
    primary, fallback = vi._tts_instances
    assert isinstance(primary, VietnameseNormalizingTTS)
    assert isinstance(fallback, VietnameseNormalizingTTS)
    assert _url(primary) == "http://tts-vieneu:8882/v1"
    assert _url(fallback) == "http://tts-vi:8881/v1"
    # Both are 24 kHz mono: the adapter never resamples.
    assert (vi.sample_rate, vi.num_channels) == (24000, 1)
    assert all(not st.needs_resampling for st in vi._status)


def test_each_engine_gets_its_own_voice_and_en_voice_flag():
    vi = build_tts(
        _settings(
            tts_vi_fallback_base_url="http://tts-vi:8881/v1",
            tts_vi_fallback_model="tts-1-hd",
            tts_vi_fallback_voice="giong-khac",
            tts_vi_en_voice=True,  # gTTS tags
            tts_vi_primary_en_voice=False,  # VieNeu: no tags
        ),
        "vi",
    )
    primary, fallback = vi._tts_instances
    assert (primary._en_voice, fallback._en_voice) == (False, True)
    assert (primary._opts.model, primary._opts.voice) == ("tts-1", "main")
    assert (fallback._opts.model, fallback._opts.voice) == ("tts-1-hd", "giong-khac")
    assert primary._opts.response_format == fallback._opts.response_format == "wav"


def test_fallback_voice_defaults_to_the_shared_voice():
    vi = build_tts(_settings(tts_vi_fallback_base_url="http://tts-vi:8881/v1"), "vi")
    assert vi._tts_instances[1]._opts.voice == "main"


def test_primary_en_voice_can_be_switched_on():
    vi = build_tts(
        _settings(
            tts_vi_fallback_base_url="http://tts-vi:8881/v1",
            tts_vi_primary_en_voice=True,
            tts_vi_en_voice=False,
        ),
        "vi",
    )
    primary, fallback = vi._tts_instances
    assert (primary._en_voice, fallback._en_voice) == (True, False)


def test_a_dead_primary_fails_over_without_retries_or_long_connects():
    vi = build_tts(_settings(tts_vi_fallback_base_url="http://tts-vi:8881/v1"), "vi")
    assert vi._max_retry_per_tts == 0
    assert tts_mod.PRIMARY_CONNECT_TIMEOUT_S <= 1.5


class _Recorder:
    """Stands in for the primary's stream class and for openai.TTS.synthesize."""

    def __init__(self):
        self.calls = []

    def stream(self, **kw):
        self.calls.append(("primary", kw))
        return object()

    def plugin(self, tts_self, text, *, conn_options):
        self.calls.append(("plugin", {"input_text": text, "conn_options": conn_options}))
        return object()


@pytest.fixture
def recorder(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(tts_mod, "_ShortReadAudioStream", rec.stream)
    monkeypatch.setattr(
        openai.TTS,
        "synthesize",
        lambda self, text, *, conn_options: rec.plugin(self, text, conn_options=conn_options),
    )
    return rec


def test_primary_clamps_the_connect_timeout_fallback_does_not(recorder):
    vi = build_tts(_settings(tts_vi_fallback_base_url="http://tts-vi:8881/v1"), "vi")
    primary, fallback = vi._tts_instances
    slow = dataclasses.replace(DEFAULT_API_CONNECT_OPTIONS, timeout=10.0)
    primary.synthesize("Xin chào", conn_options=slow)
    fallback.synthesize("Xin chào", conn_options=slow)
    assert [(who, kw["conn_options"].timeout) for who, kw in recorder.calls] == [
        ("primary", tts_mod.PRIMARY_CONNECT_TIMEOUT_S),
        ("plugin", 10.0),
    ]


def test_a_timeout_already_shorter_is_kept(recorder):
    vi = build_tts(_settings(tts_vi_fallback_base_url="http://tts-vi:8881/v1"), "vi")
    primary = vi._tts_instances[0]
    primary.synthesize(
        "Xin chào", conn_options=dataclasses.replace(DEFAULT_API_CONNECT_OPTIONS, timeout=0.5)
    )
    assert recorder.calls[0][1]["conn_options"].timeout == 0.5


def test_each_engine_normalizes_with_its_own_flag(monkeypatch, recorder):
    seen = []
    monkeypatch.setattr(
        tts_mod,
        "normalize_vietnamese_tts_text",
        lambda text, en_voice=False: seen.append(en_voice) or text,
    )
    vi = build_tts(_settings(tts_vi_fallback_base_url="http://tts-vi:8881/v1"), "vi")
    primary, fallback = vi._tts_instances
    primary.synthesize("Xin chào")
    fallback.synthesize("Xin chào")
    assert seen == [False, True]  # VieNeu: spelled acronyms; gTTS: <en> tags


def test_primary_has_its_own_read_timeout_and_the_fallback_keeps_the_plugin_default(recorder):
    vi = build_tts(_settings(tts_vi_fallback_base_url="http://tts-vi:8881/v1"), "vi")
    primary, fallback = vi._tts_instances
    assert primary._read_timeout == tts_mod.PRIMARY_READ_TIMEOUT_S == 4.0
    assert fallback._read_timeout is None
    primary.synthesize("Xin chào")
    fallback.synthesize("Xin chào")
    assert [who for who, _ in recorder.calls] == ["primary", "plugin"]
    assert recorder.calls[0][1]["read_timeout"] == 4.0
    # Single engine (no fallback URL): exactly the old behaviour, plugin stream.
    single = build_tts(_settings(), "vi")
    assert single._read_timeout is None


def test_primary_stream_sends_the_short_read_timeout_to_the_http_client():
    import asyncio

    import httpx

    vi = build_tts(_settings(tts_vi_fallback_base_url="http://tts-vi:8881/v1"), "vi")
    primary = vi._tts_instances[0]
    seen = {}

    def fake_create(**kw):
        seen.update(kw)
        raise RuntimeError("stop here")  # the request itself is not needed

    primary._client.audio.speech.with_streaming_response.create = fake_create
    options = dataclasses.replace(DEFAULT_API_CONNECT_OPTIONS, max_retry=0)

    async def run():
        stream = primary.synthesize("Xin chào", conn_options=options)
        with pytest.raises(Exception):
            async with stream:
                async for _ in stream:
                    pass

    asyncio.run(run())
    timeout = seen["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    assert (timeout.read, timeout.connect) == (4.0, 1.5)
    assert seen["stream_format"] == "audio" and seen["response_format"] == "wav"


# --- failover, end to end through the real FallbackAdapter -------------------


class _SpeakingFallback(lk_tts.TTS):
    """A fake gTTS: emits 0.1 s of 24 kHz PCM immediately."""

    def __init__(self):
        super().__init__(
            capabilities=lk_tts.TTSCapabilities(streaming=False),
            sample_rate=24000,
            num_channels=1,
        )

    def synthesize(self, text, *, conn_options=DEFAULT_API_CONNECT_OPTIONS):
        return _SpeakingStream(tts=self, input_text=text, conn_options=conn_options)


class _SpeakingStream(lk_tts.ChunkedStream):
    async def _run(self, output_emitter):
        output_emitter.initialize(
            request_id="fallback", sample_rate=24000, num_channels=1, mime_type="audio/pcm"
        )
        output_emitter.push(bytes(2 * 2400))
        output_emitter.flush()


def _failover(primary_url, monkeypatch, read_timeout=0.3):
    import asyncio
    import time

    monkeypatch.setattr(tts_mod, "PRIMARY_READ_TIMEOUT_S", read_timeout)
    primary = VietnameseNormalizingTTS(
        model="tts-1", voice="main", base_url=primary_url, api_key="local",
        response_format="wav", en_voice=False,
        connect_timeout=tts_mod.PRIMARY_CONNECT_TIMEOUT_S,
        read_timeout=read_timeout,
    )
    adapter = lk_tts.FallbackAdapter([primary, _SpeakingFallback()], max_retry_per_tts=0)

    async def run():
        t0 = time.perf_counter()
        first = None
        seconds = 0.0
        async with adapter.synthesize("Xin chào") as stream:
            async for ev in stream:
                first = first if first is not None else time.perf_counter() - t0
                seconds += ev.frame.samples_per_channel / ev.frame.sample_rate
        status = [st.available for st in adapter._status]
        await adapter.aclose()
        await primary.aclose()
        return first, seconds, status

    return asyncio.run(run())


def test_a_refused_primary_falls_back_at_once(monkeypatch):
    first, seconds, status = _failover("http://127.0.0.1:9/v1", monkeypatch)
    assert first < 1.5
    assert seconds == pytest.approx(0.1, abs=0.01)  # the fallback spoke
    assert status == [False, True]


def test_a_hung_primary_falls_back_within_the_read_timeout(monkeypatch):
    import asyncio
    import time

    async def serve():
        async def handler(reader, writer):  # accepts, reads, never answers
            try:
                await reader.read(65536)
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                pass
            finally:
                writer.close()

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        return server, server.sockets[0].getsockname()[1]

    monkeypatch.setattr(tts_mod, "PRIMARY_READ_TIMEOUT_S", 0.3)

    async def main():
        server, port = await serve()
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(
                None, lambda: _failover(f"http://127.0.0.1:{port}/v1", monkeypatch)
            )
        finally:
            server.close()

    t0 = time.perf_counter()
    first, seconds, status = asyncio.run(main())
    assert first < 1.5  # 0.3 s read timeout, not the plugin's 30 s
    assert time.perf_counter() - t0 < 3
    assert seconds == pytest.approx(0.1, abs=0.01)
    assert status == [False, True]


def test_english_ignores_the_vietnamese_fallback():
    en = build_tts(
        _settings(
            tts_base_url="http://kokoro:8880/v1",
            tts_model="tts-1",
            tts_voice="af_bella",
            tts_vi_fallback_base_url="http://tts-vi:8881/v1",
        ),
        "en",
    )
    assert type(en) is openai.TTS


def test_fallback_adapter_is_not_a_normalizing_tts():
    # Callers that isinstance-check VietnameseNormalizingTTS only ever saw the
    # worker's own builder; the adapter is a plain livekit TTS.
    vi = build_tts(_settings(tts_vi_fallback_base_url="http://tts-vi:8881/v1"), "vi")
    assert isinstance(vi, lk_tts.TTS)
