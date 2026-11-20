"""AssemblyAIClient: upload, create, poll, read the text, delete the transcript (fake transport, no network)."""
import asyncio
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

    def polls_seen(self) -> list[str]:
        return [self.polls[min(i, len(self.polls) - 1)]["status"] for i in range(self.n_polls)]

    def created(self) -> dict:
        (req,) = [r for r in self.requests if r.method == "POST" and r.url.path == "/v2/transcript"]
        return json.loads(req.read())


def _client(api: Api, **kw) -> AssemblyAIClient:
    kw.setdefault("poll_s", 0.0)
    return AssemblyAIClient("key", transport=httpx.MockTransport(api), **kw)


LOGGER = "app.infra.stt.assemblyai"


def methods(api: Api) -> list[str]:
    return [r.method for r in api.requests]


def lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records]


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


async def test_poll_timeout_raises_timeout_and_hands_the_id_to_a_cleanup(caplog):
    """No DELETE while AssemblyAI still processes (it would answer 400 and delete nothing): the cleanup polls on, then
    deletes once the transcript is final."""
    caplog.set_level(logging.INFO, logger=LOGGER)
    api = Api(polls=[{"status": "processing"}] * 8 + [{"status": "completed", "text": "xin chào"}])
    client = _client(api, poll_s=0.01, timeout_s=0.03)
    with pytest.raises(ReportSttError) as caught:
        await client.transcribe(AUDIO, [])
    assert caught.value.code == "timeout"
    assert "DELETE" not in methods(api) and client.undeleted() == ["t1"]
    await client.wait_cleanups(2.0)
    assert methods(api)[-2:] == ["GET", "DELETE"] and methods(api).count("DELETE") == 1
    assert api.polls_seen()[-1] == "completed"  # deleted only after the final status
    assert client.undeleted() == []
    assert "report stt: cleanup (deleted)" in lines(caplog)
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


# ---------- AssemblyAI's copy: never abandoned (cleanup), DELETE semantics, no id ----------

class Aai:
    """A stateful AssemblyAI: each created transcript is ``processing`` until ``finish(id)``; a DELETE answers 400 while
    it is not final (as the real API: nothing deleted), 200 once final (then it is gone: GET and DELETE answer 400).
    ``hold_create`` keeps the create POST open; ``delete_status`` forces a DELETE answer."""

    def __init__(self) -> None:
        self.status: dict[str, str] = {}
        self.requests: list[tuple[str, str]] = []
        self.n = 0
        self.hold_create: asyncio.Event | None = None
        self.delete_status: int | None = None

    def finish(self, tid: str, status: str = "completed") -> None:
        self.status[tid] = status

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append((request.method, path))
        if request.method == "POST" and path == "/v2/upload":
            return httpx.Response(200, json={"upload_url": "u"})
        if request.method == "POST" and path == "/v2/transcript":
            if self.hold_create is not None:
                await self.hold_create.wait()
            self.n += 1
            tid = f"tr{self.n}"
            self.status[tid] = "processing"
            return httpx.Response(200, json={"id": tid, "status": "queued"})
        tid = path.rsplit("/", 1)[-1]
        if tid not in self.status:
            return httpx.Response(400, json={"error": "Transcript id not found"})
        if request.method == "GET":
            return httpx.Response(200, json={"id": tid, "status": self.status[tid], "text": "lời bí mật"})
        if self.delete_status is not None:
            return httpx.Response(self.delete_status, json={"error": "x"})
        if self.status[tid] not in ("completed", "error"):
            return httpx.Response(400, json={"error": "transcript id not found"})
        del self.status[tid]
        return httpx.Response(200, json={"id": tid, "text": "Deleted by user."})

    def deletes(self) -> list[str]:
        return [p for m, p in self.requests if m == "DELETE"]


def _aai_client(aai: Aai, **kw) -> AssemblyAIClient:
    kw.setdefault("poll_s", 0.005)
    return AssemblyAIClient("key", transport=httpx.MockTransport(aai), **kw)


async def test_cancel_while_processing_cleanup_polls_then_deletes(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    aai = Aai()
    client = _aai_client(aai)
    task = asyncio.create_task(client.transcribe(AUDIO, []))
    while not aai.status:
        await asyncio.sleep(0.005)
    await asyncio.sleep(0.02)  # a few polls: still processing
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task  # the caller gets no text: nothing can be revised from it
    assert aai.deletes() == []  # never a DELETE while processing
    assert client.undeleted() == ["tr1"]
    await asyncio.sleep(0.03)
    assert aai.deletes() == [] and aai.status == {"tr1": "processing"}  # the cleanup is still polling
    aai.finish("tr1")
    await client.wait_cleanups(1.0)
    assert aai.deletes() == ["/v2/transcript/tr1"] and aai.status == {}
    assert client.undeleted() == []
    assert lines(caplog).count("report stt: cleanup (deleted)") == 1
    assert not any("bí mật" in line for line in lines(caplog))
    await client.aclose()


async def test_a_cleanup_after_an_error_status_deletes_too():
    aai = Aai()
    client = _aai_client(aai)
    task = asyncio.create_task(client.transcribe(AUDIO, []))
    while not aai.status:
        await asyncio.sleep(0.005)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    aai.finish("tr1", "error")
    await client.wait_cleanups(1.0)
    assert aai.deletes() == ["/v2/transcript/tr1"] and client.undeleted() == []
    await client.aclose()


async def test_delete_400_while_processing_is_not_a_delete(caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    aai = Aai()
    aai.status["tr9"] = "processing"
    client = _aai_client(aai)
    client._live.add("tr9")
    assert await client.delete("tr9") is False  # 400, and a GET says it is still there
    assert client.undeleted() == ["tr9"] and aai.status == {"tr9": "processing"}
    assert lines(caplog) == ["assemblyai delete failed: http_400"]
    aai.finish("tr9")
    assert await client.delete("tr9") is True and client.undeleted() == []
    # an id AssemblyAI no longer has: 400 on the DELETE and on the GET, so it counts as deleted
    assert await client.delete("tr9") is True
    assert await client.delete("never-seen") is True
    await client.aclose()


async def test_delete_404_counts_as_gone_only_when_a_get_agrees():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            return httpx.Response(404)
        return httpx.Response(200 if request.url.path.endswith("/here") else 404, json={"status": "completed"})

    client = AssemblyAIClient("key", transport=httpx.MockTransport(handler))
    assert await client.delete("gone") is True
    assert await client.delete("here") is False
    await client.aclose()


async def test_cleanup_gives_up_after_its_cap_and_keeps_the_id(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    aai = Aai()
    now = [0.0]

    def clock() -> float:
        now[0] += 1.0  # each look at the clock: one second later
        return now[0]

    client = _aai_client(aai, poll_s=0.0, cleanup_max_s=5.0, clock=clock)
    task = asyncio.create_task(client.transcribe(AUDIO, []))
    while not aai.status:
        await asyncio.sleep(0.005)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    before = len(aai.requests)
    await client.wait_cleanups(1.0)
    gets = [p for m, p in aai.requests[before:] if m == "GET"]
    assert 2 <= len(gets) <= 6  # bounded by the cap (5 clock seconds), not by the 60 s request timeout
    assert aai.deletes() == [] and client.undeleted() == ["tr1"]  # left for the pending-delete file
    assert "report stt: cleanup (gave_up)" in lines(caplog)
    await client.aclose()


async def test_cleanup_of_an_id_assemblyai_no_longer_has(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    aai = Aai()
    client = _aai_client(aai)
    task = asyncio.create_task(client.transcribe(AUDIO, []))
    while not aai.status:
        await asyncio.sleep(0.005)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    aai.status.clear()  # removed on their side
    await client.wait_cleanups(1.0)
    assert client.undeleted() == [] and "report stt: cleanup (gone)" in lines(caplog)
    await client.aclose()


async def test_stop_cancels_the_cleanups_and_returns_the_ids_left():
    aai = Aai()
    client = _aai_client(aai)
    tasks = [asyncio.create_task(client.transcribe(AUDIO, [])) for _ in range(2)]
    while len(aai.status) < 2:
        await asyncio.sleep(0.005)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert len(client._cleanups) == 2
    assert client.stop() == ["tr1", "tr2"]
    await asyncio.sleep(0.01)
    assert not client._cleanups and aai.deletes() == []
    # after stop a cancelled request starts no cleanup: its id only stays recorded
    aai.hold_create = None
    task = asyncio.create_task(client.transcribe(AUDIO, []))
    while len(aai.status) < 3:
        await asyncio.sleep(0.005)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert not client._cleanups and client.undeleted() == ["tr1", "tr2", "tr3"]
    await client.aclose()


async def test_cancel_during_the_final_delete_hands_the_id_over():
    aai = Aai()
    first = [True]
    inner = aai.__call__

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE" and first[0]:  # the request's own DELETE hangs until it is cancelled
            first[0] = False
            aai.requests.append(("DELETE", request.url.path))
            await asyncio.Event().wait()
        return await inner(request)

    client = AssemblyAIClient("key", poll_s=0.005, transport=httpx.MockTransport(handler))
    task = asyncio.create_task(client.transcribe(AUDIO, []))
    while not aai.status:
        await asyncio.sleep(0.005)
    aai.finish("tr1")
    for _ in range(400):
        if aai.deletes():
            break
        await asyncio.sleep(0.005)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await client.wait_cleanups(1.0)
    assert len(aai.deletes()) == 2  # the request's own (cut short), then the cleanup's
    assert client.undeleted() == [] and "tr1" not in aai.status
    await client.aclose()


async def test_create_cancelled_before_its_reply_logs_no_id(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    aai = Aai()
    aai.hold_create = asyncio.Event()
    client = _aai_client(aai)
    task = asyncio.create_task(client.transcribe(AUDIO, []))
    while ("POST", "/v2/transcript") not in aai.requests:
        await asyncio.sleep(0.005)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert lines(caplog) == ["report stt: undeletable (no_id)"]
    assert client.undeleted() == [] and not client._cleanups
    await client.aclose()


async def test_create_timed_out_logs_no_id_and_a_cancelled_upload_does_not(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/transcript":
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json={"upload_url": "u"})

    client = AssemblyAIClient("key", transport=httpx.MockTransport(handler))
    with pytest.raises(ReportSttError) as caught:
        await client.transcribe(AUDIO, [])
    assert caught.value.code == "timeout" and lines(caplog) == ["report stt: undeletable (no_id)"]
    await client.aclose()

    caplog.clear()
    hold = asyncio.Event()

    async def slow_upload(request: httpx.Request) -> httpx.Response:
        await hold.wait()
        return httpx.Response(200, json={"upload_url": "u"})

    client = AssemblyAIClient("key", transport=httpx.MockTransport(slow_upload))
    task = asyncio.create_task(client.transcribe(AUDIO, []))
    await asyncio.sleep(0.02)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert lines(caplog) == []  # no transcript was asked for yet
    await client.aclose()


async def test_an_odd_id_is_never_recorded_nor_put_in_a_url():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/upload":
            return httpx.Response(200, json={"upload_url": "u"})
        assert request.method == "POST", "nothing may be sent for an odd id"
        return httpx.Response(200, json={"id": "../../v2/other", "status": "queued"})

    client = AssemblyAIClient("key", transport=httpx.MockTransport(handler))
    with pytest.raises(ReportSttError) as caught:
        await client.transcribe(AUDIO, [])
    assert caught.value.code == "error" and client.undeleted() == []
    await client.aclose()
