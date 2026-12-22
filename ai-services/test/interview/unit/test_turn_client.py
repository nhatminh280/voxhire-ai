"""WholeTurnClient: one prompted ogg/opus request per whole turn, no retry, on a kept-alive client (fake transport)."""

from types import SimpleNamespace

import httpx
import pytest

from app.agents.interview.voice.turn_client import WholeTurnClient, build_whole_turn_client
from app.agents.interview.voice.turn_stt import _rate_limited

OGG = b"OggS\x00fake-opus-bytes"


class Recorder:
    def __init__(self, status: int = 200, text: str = "em dùng FastAPI") -> None:
        self.status, self.text = status, text
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "nope"}})
        return httpx.Response(200, json={"text": self.text})


def _client(rec: Recorder, language: str = "vi") -> WholeTurnClient:
    return WholeTurnClient(base_url="https://stt.test/v1", api_key="k", model="whisper-large-v3", language=language,
                           http_client=httpx.AsyncClient(transport=httpx.MockTransport(rec)))


def _fields(request: httpx.Request) -> tuple[bytes, str]:
    return request.read(), request.headers["content-type"]


async def test_sends_the_ogg_with_the_prompt_and_returns_the_text():
    rec = Recorder()
    client = _client(rec)
    client.set_prompt("  Thuật ngữ: FastAPI, Redis.  ")
    assert await client.transcribe(OGG) == "em dùng FastAPI"
    (req,) = rec.requests
    body, ctype = _fields(req)
    assert req.method == "POST" and str(req.url) == "https://stt.test/v1/audio/transcriptions"
    assert ctype.startswith("multipart/form-data")
    assert b'filename="turn.ogg"' in body and b"Content-Type: audio/ogg" in body and OGG in body
    for name, value in [("model", "whisper-large-v3"), ("language", "vi"), ("response_format", "json"),
                        ("prompt", "Thuật ngữ: FastAPI, Redis.")]:
        assert f'name="{name}"\r\n\r\n{value}\r\n'.encode() in body, name
    timeout = req.extensions["timeout"]
    assert timeout["connect"] == 10.0 and timeout["read"] == 30.0  # as the plugin's request with max_retry=0
    await client.aclose()


@pytest.mark.parametrize("prompt", [None, "", "   "])
async def test_no_prompt_sends_none(prompt):
    rec = Recorder()
    client = _client(rec)
    client.set_prompt("Thuật ngữ: Redis.")
    client.set_prompt(prompt)
    await client.transcribe(OGG)
    assert b'name="prompt"' not in _fields(rec.requests[0])[0]
    await client.aclose()


async def test_a_429_is_raised_after_one_request_and_trips_the_breaker():
    rec = Recorder(status=429)
    client = _client(rec)
    with pytest.raises(Exception) as caught:
        await client.transcribe(OGG)
    assert len(rec.requests) == 1  # no retry: it would land after the turn was delivered anyway
    assert _rate_limited(caught.value)
    await client.aclose()


@pytest.mark.parametrize("status", [400, 500, 503])
async def test_other_errors_are_raised_once_and_do_not_trip_the_breaker(status):
    rec = Recorder(status=status)
    client = _client(rec)
    with pytest.raises(Exception) as caught:
        await client.transcribe(OGG)
    assert len(rec.requests) == 1 and not _rate_limited(caught.value)
    await client.aclose()


async def test_one_http_client_for_every_request_and_aclose_closes_it():
    rec = Recorder()
    http = httpx.AsyncClient(transport=httpx.MockTransport(rec))
    client = WholeTurnClient(base_url="https://stt.test/v1", api_key="k", model="m", language="en", http_client=http)
    await client.transcribe(OGG)
    await client.transcribe(OGG)
    assert len(rec.requests) == 2 and not http.is_closed
    assert b'name="language"\r\n\r\nen\r\n' in _fields(rec.requests[0])[0]
    await client.aclose()
    assert http.is_closed


def test_the_default_http_client_keeps_connections_alive():
    client = WholeTurnClient(base_url="https://stt.test/v1", api_key="k", model="m", language="vi")
    pool = client._client._client._transport._pool  # httpx -> httpcore pool
    assert pool._keepalive_expiry == 120
    assert client._client.max_retries == 0


def test_builder_picks_the_session_stt_endpoint():
    s = SimpleNamespace(language="vi", stt_vi_base_url="https://vi.test/v1", stt_vi_api_key="", stt_vi_model="vi-m",
                        stt_base_url="https://en.test/v1", stt_api_key="en-k", stt_model="en-m",
                        stt_vi_provider="", elevenlabs_api_key="")
    vi = build_whole_turn_client(s, "vi")
    assert (str(vi._client.base_url), vi._client.api_key, vi.model, vi.language) == (
        "https://vi.test/v1/", "local", "vi-m", "vi")
    en = build_whole_turn_client(s, "EN")
    assert (str(en._client.base_url), en._client.api_key, en.model, en.language) == (
        "https://en.test/v1/", "en-k", "en-m", "en")
    assert build_whole_turn_client(s, None).language == "vi"  # the settings' language, as build_stt
