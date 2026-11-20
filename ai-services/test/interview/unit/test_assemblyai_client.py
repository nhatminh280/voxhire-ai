"""AssemblyAIClient: upload, create, poll, read the text, delete the transcript (fake transport, no network)."""
import json
import logging

import httpx
import pytest

from app.infra.stt.assemblyai import AssemblyAIClient, ReportSttError

AUDIO = b"OggS\x00fake-opus-bytes"


class Api:
    """Records every request; the poll answers come from ``polls`` in order (the last one repeats)."""

    def __init__(self, polls: list[dict] | None = None, status: int = 200, on: str | None = None) -> None:
        self.polls = polls if polls is not None else [{"status": "completed", "text": "xin chào"}]
        self.status, self.on = status, on
        self.requests: list[httpx.Request] = []
        self.n_polls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if self.on and self.on == path:
            return httpx.Response(self.status, json={"error": "nope"})
        if request.method == "POST" and path == "/v2/upload":
            return httpx.Response(200, json={"upload_url": "u"})
        if request.method == "POST" and path == "/v2/transcript":
            return httpx.Response(200, json={"id": "t1", "status": "queued"})
        if request.method == "GET":
            poll = self.polls[min(self.n_polls, len(self.polls) - 1)]
            self.n_polls += 1
            return httpx.Response(200, json={"id": "t1", **poll})
        return httpx.Response(200, json={"id": "t1", "status": "deleted"})

    def created(self) -> dict:
        (req,) = [r for r in self.requests if r.method == "POST" and r.url.path == "/v2/transcript"]
        return json.loads(req.read())


def _client(api: Api, **kw) -> AssemblyAIClient:
    kw.setdefault("poll_s", 0.0)
    return AssemblyAIClient("key", transport=httpx.MockTransport(api), **kw)


async def test_transcribe_uploads_then_creates_then_polls_then_deletes():
    api = Api(polls=[{"status": "processing"}, {"status": "completed", "text": " xin chào "}])
    client = _client(api)
    assert await client.transcribe(AUDIO, ["FastAPI", "Redis"]) == "xin chào"
    assert [(r.method, r.url.path) for r in api.requests] == [
        ("POST", "/v2/upload"), ("POST", "/v2/transcript"),
        ("GET", "/v2/transcript/t1"), ("GET", "/v2/transcript/t1"), ("DELETE", "/v2/transcript/t1")]
    upload = api.requests[0]
    assert upload.read() == AUDIO and upload.headers["authorization"] == "key"
    assert api.created() == {"audio_url": "u", "language_code": "vi", "keyterms_prompt": ["FastAPI", "Redis"],
                             "speech_models": ["assemblyai-stt-3-7", "universal-2"]}
    assert all(r.headers["authorization"] == "key" for r in api.requests)
    await client.aclose()


async def test_no_keyterms_omits_the_field():
    api = Api()
    client = _client(api)
    await client.transcribe(AUDIO, [])
    assert "keyterms_prompt" not in api.created()
    await client.aclose()


async def test_keyterms_capped_at_200():
    api = Api()
    client = _client(api)
    await client.transcribe(AUDIO, [f"t{i}" for i in range(250)])
    assert api.created()["keyterms_prompt"] == [f"t{i}" for i in range(200)]
    await client.aclose()


async def test_429_raises_rate_limited():
    api = Api(status=429, on="/v2/upload")
    client = _client(api)
    with pytest.raises(ReportSttError) as caught:
        await client.transcribe(AUDIO, [])
    assert caught.value.code == "rate_limited" and len(api.requests) == 1
    await client.aclose()


async def test_other_http_status_is_reported_in_the_code():
    api = Api(status=503, on="/v2/transcript")
    client = _client(api)
    with pytest.raises(ReportSttError) as caught:
        await client.transcribe(AUDIO, [])
    assert caught.value.code == "http_503"
    await client.aclose()


async def test_status_error_raises_error_and_still_deletes():
    api = Api(polls=[{"status": "error", "error": "secret words must not leak"}])
    client = _client(api)
    with pytest.raises(ReportSttError) as caught:
        await client.transcribe(AUDIO, [])
    assert caught.value.code == "error" and "secret" not in str(caught.value)
    assert api.requests[-1].method == "DELETE"
    await client.aclose()


async def test_poll_timeout_raises_timeout_and_still_deletes():
    api = Api(polls=[{"status": "processing"}])
    client = _client(api, poll_s=0.01, timeout_s=0.05)
    with pytest.raises(ReportSttError) as caught:
        await client.transcribe(AUDIO, [])
    assert caught.value.code == "timeout"
    assert api.requests[-1].method == "DELETE"
    await client.aclose()


async def test_a_failed_delete_does_not_fail_the_transcription():
    api = Api()
    inner = api.__call__

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            raise httpx.ConnectError("down")
        return inner(request)

    client = AssemblyAIClient("key", poll_s=0.0, transport=httpx.MockTransport(handler))
    assert await client.transcribe(AUDIO, []) == "xin chào"
    await client.aclose()


def test_report_settings_default_off_and_the_key_is_hidden():
    from app.config import Settings

    s = Settings(_env_file=None, assemblyai_api_key="FAKE-AAI-KEY")
    assert s.stt_report_batch is False
    assert "FAKE-AAI-KEY" not in repr(s) and s.assemblyai_api_key == "FAKE-AAI-KEY"


async def test_a_refused_delete_logs_its_status_only(caplog):
    caplog.set_level(logging.WARNING)
    api = Api()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            return httpx.Response(500, json={"error": "candidate words could be here"})
        return api(request)

    client = AssemblyAIClient("key", poll_s=0.0, transport=httpx.MockTransport(handler))
    assert await client.transcribe(AUDIO, []) == "xin chào"  # the text is kept: the delete is best effort
    lines = [r.getMessage() for r in caplog.records]
    assert lines == ["assemblyai delete failed: http_500"]
    await client.aclose()
