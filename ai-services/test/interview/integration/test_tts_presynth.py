"""TTS pre-synthesis seam (task 3.14): the backend's audio job calls these routes."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import tts_router
from app.config import Settings
from app.infra.tts import speech
from app.main import app

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt "


def _settings(**over) -> Settings:
    return Settings(tts_base_url="http://kokoro/v1", tts_model="tts-1", tts_voice="af_bella",
                    tts_vi_base_url="http://tts-vi/v1", tts_vi_model="tts-1", tts_vi_voice="main",
                    **over)


def test_the_voice_tag_names_language_model_and_voice():
    s = _settings()
    assert speech.voice_tag(s, "vi-VN") == "vi:tts-1:main"
    assert speech.voice_tag(s, "en") == "en:tts-1:af_bella"


async def test_vietnamese_text_is_normalised_and_sent_to_the_vi_server(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=WAV)

    monkeypatch.setattr(speech, "normalize_vietnamese_tts_text", lambda t: f"<{t}>")
    out = await speech.synthesize_wav(_settings(), "RAG là gì?", "vi",
                                      transport=httpx.MockTransport(handler))
    assert out == WAV
    assert seen["url"] == "http://tts-vi/v1/audio/speech"
    assert seen["body"] == {"model": "tts-1", "voice": "main", "input": "<RAG là gì?>",
                            "response_format": "wav"}


async def test_a_non_wav_answer_or_an_error_raises():
    def not_wav(request):
        return httpx.Response(200, content=b"ID3 mp3...")

    def down(request):
        return httpx.Response(503)

    for handler, exc in ((not_wav, ValueError), (down, httpx.HTTPStatusError)):
        with pytest.raises(exc):
            await speech.synthesize_wav(_settings(), "Hi", "en",
                                        transport=httpx.MockTransport(handler))


def test_routes_return_the_voice_and_the_audio(monkeypatch):
    async def fake(settings, text, language):
        return WAV

    monkeypatch.setattr(tts_router, "synthesize_wav", fake)
    client = TestClient(app)
    assert client.get("/api/v1/tts/voice", params={"language": "vi"}).json()["voice"].startswith("vi:")
    resp = client.post("/api/v1/tts/speech", json={"text": "Câu hỏi một", "language": "vi"})
    assert resp.status_code == 200 and resp.content == WAV
    assert resp.headers["content-type"] == "audio/wav"
    assert resp.headers["x-tts-voice"].startswith("vi:")


def test_a_failing_tts_server_is_a_502(monkeypatch):
    async def boom(settings, text, language):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(tts_router, "synthesize_wav", boom)
    resp = TestClient(app).post("/api/v1/tts/speech", json={"text": "x", "language": "en"})
    assert resp.status_code == 502
