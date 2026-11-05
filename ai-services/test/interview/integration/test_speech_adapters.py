"""The speech adapters construct the right LiveKit plugin objects.

Construction is offline (no network until used), so we just assert the factory
wires our settings into the openai plugin objects.
"""

import pytest

from livekit.plugins import openai

from app.config import Settings
from app.infra.llm import LLMProviderError, build_llm
from app.infra.stt import build_stt
from app.infra.tts import (
    VietnameseNormalizingTTS,
    build_tts,
    normalize_vietnamese_tts_text,
)


def _settings() -> Settings:
    # The endpoint is pinned (init kwargs beat the yml): it is branch-
    # specific (main's yml defaults it, glm-api empties it to env-only and
    # the factory fails fast on a blank one) — these tests only care about
    # the plugin wiring, never the endpoint seam.
    return Settings(
        _env_file=None,
        openai_api_key="k",
        openai_model="my-llm",
        openai_base_url="http://test:8100/v1",
        stt_model="my-stt",
        tts_voice="af_sky",
    )


def test_build_llm_returns_openai_llm():
    assert isinstance(build_llm(_settings()), openai.LLM)


def test_build_llm_model_and_base_url():
    # The voice LLM wires model/endpoint/sampling from settings: livekit's
    # openai plugin stores constructor args on _LLMOptions (_opts) and the
    # SDK client on _client (same private layout as STT/TTS below).
    llm = build_llm(
        Settings(
            _env_file=None,
            openai_api_key="k",
            openai_model="my-llm",
            openai_base_url="http://voice:8100/v1",
            interview_temperature=0.5,
            interview_max_tokens=222,
        )
    )
    assert llm._opts.model == "my-llm"
    assert llm._opts.temperature == 0.5
    assert llm._opts.max_completion_tokens == 222
    assert str(llm._client.base_url).rstrip("/") == "http://voice:8100/v1"


def test_build_llm_delegates_to_active_provider():
    # build_llm is a real delegation to the provider registry, not a copy of
    # the old body: the delegation reaches the ACTIVE spec's livekit row —
    # under mock (P4) that row intentionally refuses (mock serves canned
    # runners, never voice LLM clients), proving the call went through the
    # registry and not some local default.
    s = Settings(_env_file=None, llm_provider="mock")
    with pytest.raises(LLMProviderError, match="no LLM clients"):
        build_llm(s)


def test_build_llm_glm_api_carries_the_extras(monkeypatch):
    # The delegation reaches the glm spec's livekit row: the GLM quirks ride
    # as extra_body on the plugin options (max_tokens re-ridden inside it —
    # the plugin only ever sends max_completion_tokens). llm_request_extras
    # is the one asserted-derived field not pinned by init kwargs, and the
    # real env outranks the yml — clear it so an exported deploy override
    # (the documented way to run ai-services bare) cannot break this test.
    monkeypatch.delenv("LLM_REQUEST_EXTRAS", raising=False)
    llm = build_llm(
        Settings(
            _env_file=None,
            llm_provider="glm-api",
            openai_api_key="k",
            openai_base_url="http://voice:8100/v1",
            openai_model="my-llm",
            interview_temperature=0.5,
            interview_max_tokens=222,
        )
    )
    assert isinstance(llm, openai.LLM)
    assert llm._opts.model == "my-llm"
    assert llm._opts.extra_body == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "low",
        "max_tokens": 222,
    }


def test_build_stt_returns_openai_stt():
    assert isinstance(build_stt(_settings()), openai.STT)


def test_build_tts_returns_openai_tts():
    assert isinstance(build_tts(_settings()), openai.TTS)


def test_kokoro_routes_through_raw_audio_path():
    # Importing app.infra.tts registers "kokoro" onto the openai plugin's
    # raw-audio model set. Without it the plugin uses the SSE path, which
    # kokoro-fastapi doesn't speak, so the agent produces no audio (silence).
    from livekit.plugins.openai import tts as openai_tts

    assert "kokoro" in openai_tts.AUDIO_STREAM_MODELS


def test_build_stt_uses_session_language():
    stt = build_stt(_settings(), "vi")
    # livekit-plugins-openai stores the language as a list (`languages`)
    # on its private _STTOptions.
    assert stt._opts.languages == ["vi"]


def test_build_tts_routes_vietnamese_to_vieneu():
    settings = Settings(
        _env_file=None,
        tts_base_url="http://en-kokoro:8880/v1",
        tts_model="tts-1",
        tts_voice="af_heart",
        tts_response_format="wav",
        tts_vi_base_url="http://vi-vieneu:8881/v1",
        tts_vi_voice="trucly",
    )
    en = build_tts(settings, "en")
    vi = build_tts(settings, "vi")

    # Vietnamese routes to the VieNeu group; English keeps the Kokoro endpoint.
    assert str(vi._client.base_url).rstrip("/") == "http://vi-vieneu:8881/v1"
    assert vi._opts.voice == "trucly"
    assert str(en._client.base_url).rstrip("/") == "http://en-kokoro:8880/v1"
    assert en._opts.voice == "af_heart"
    # Both keep the tts-1 audio-stream wire path (never SSE) with WAV framing.
    assert en._opts.model == "tts-1"
    assert vi._opts.model == "tts-1"
    assert en._opts.response_format == "wav"
    assert vi._opts.response_format == "wav"


def test_build_tts_vi_uses_normalizing_subclass():
    # Vietnamese gets the normalizing TTS so acronyms are spelled before
    # synthesis; English keeps the plain plugin.
    settings = Settings(_env_file=None, tts_voice="af_sky")
    assert isinstance(build_tts(settings, "vi"), VietnameseNormalizingTTS)
    assert not isinstance(build_tts(settings, "en"), VietnameseNormalizingTTS)


def test_vietnamese_tts_spells_acronyms_with_english_letter_names():
    text = normalize_vietnamese_tts_text("Tôi dùng API, RAG, LLM và GPU.")

    # Each acronym letter is voiced as its English letter name, transcribed for
    # the Vietnamese TTS voice (R -> "a", A -> "ây", G -> "gi", ...).
    assert text == "tôi dùng ây pi ai, a ây gi, eo eo em và gi pi diu."
    assert "<en>" not in text and "</en>" not in text


def test_vietnamese_tts_keeps_pronounceable_acronyms_as_words():
    # sea_g2p keeps RAM/NASA as whole words (not letter-split); we must not
    # spell them out letter-by-letter.
    text = normalize_vietnamese_tts_text("RAM và NASA là gì?")

    assert text == "ram và nasa là gì?"


@pytest.mark.parametrize(
    ("en_voice", "expected"),
    [
        (False, "hãy giải thích a ây gi trong hệ thống tuyển dụng."),
        (True, "hãy giải thích <en>RAG</en> trong hệ thống tuyển dụng."),
    ],
)
def test_vietnamese_tts_normalizes_before_synthesis(monkeypatch, en_voice, expected):
    captured = {}

    def fake_synthesize(self, text, *, conn_options):
        captured["text"] = text
        return object()

    monkeypatch.setattr(openai.TTS, "synthesize", fake_synthesize)

    vi = build_tts(
        Settings(
            _env_file=None,
            tts_vi_base_url="http://vi-f5:8881/v1",
            tts_vi_voice="main",
            tts_vi_en_voice=en_voice,
        ),
        "vi",
    )

    vi.synthesize("Hãy giải thích RAG trong hệ thống tuyển dụng.")

    assert captured["text"] == expected
