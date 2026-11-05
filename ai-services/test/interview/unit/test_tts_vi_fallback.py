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


def test_primary_clamps_the_connect_timeout_fallback_does_not(monkeypatch):
    seen = []
    monkeypatch.setattr(
        openai.TTS,
        "synthesize",
        lambda self, text, *, conn_options: seen.append(conn_options.timeout),
    )
    vi = build_tts(_settings(tts_vi_fallback_base_url="http://tts-vi:8881/v1"), "vi")
    primary, fallback = vi._tts_instances
    slow = dataclasses.replace(DEFAULT_API_CONNECT_OPTIONS, timeout=10.0)
    primary.synthesize("Xin chào", conn_options=slow)
    fallback.synthesize("Xin chào", conn_options=slow)
    assert seen == [tts_mod.PRIMARY_CONNECT_TIMEOUT_S, 10.0]


def test_a_timeout_already_shorter_is_kept(monkeypatch):
    seen = []
    monkeypatch.setattr(
        openai.TTS,
        "synthesize",
        lambda self, text, *, conn_options: seen.append(conn_options.timeout),
    )
    vi = build_tts(_settings(tts_vi_fallback_base_url="http://tts-vi:8881/v1"), "vi")
    primary = vi._tts_instances[0]
    primary.synthesize(
        "Xin chào", conn_options=dataclasses.replace(DEFAULT_API_CONNECT_OPTIONS, timeout=0.5)
    )
    assert seen == [0.5]


def test_each_engine_normalizes_with_its_own_flag(monkeypatch):
    seen = []
    monkeypatch.setattr(
        tts_mod,
        "normalize_vietnamese_tts_text",
        lambda text, en_voice=False: seen.append(en_voice) or text,
    )
    monkeypatch.setattr(
        openai.TTS, "synthesize", lambda self, text, *, conn_options: None
    )
    vi = build_tts(_settings(tts_vi_fallback_base_url="http://tts-vi:8881/v1"), "vi")
    primary, fallback = vi._tts_instances
    primary.synthesize("Xin chào")
    fallback.synthesize("Xin chào")
    assert seen == [False, True]  # VieNeu: spelled acronyms; gTTS: <en> tags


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
