"""tts-vieneu HTTP layer with a FAKE engine (no model, no network)."""

import array
import asyncio
import logging
import math
import struct
import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

RATE = 24000
SECRET = "BI-MAT-KHONG-DUOC-GHI-LOG-123"


def tone(ms: int, rate: int = RATE, amp: float = 0.25) -> np.ndarray:
    n = rate * ms // 1000
    t = np.arange(n, dtype=np.float32)
    return (amp * np.sin(2 * math.pi * 300 * t / rate)).astype(np.float32)


def s16(x: np.ndarray) -> bytes:
    return (x * 32767).clip(-32768, 32767).astype("<i2").tobytes()


class FakeEngine:
    """Yields the given chunks; optional gate between chunks, call tracking."""

    model = "fake-model"
    voices = ("Mai Anh", "Hải Đăng")
    default_voice = "Mai Anh"

    def __init__(self, chunks=None, sample_rate=RATE, gate=None, delay=0.0, fail_with=None):
        self.chunks = chunks if chunks is not None else [tone(100), tone(100), tone(100)]
        self.sample_rate = sample_rate
        self.gate = gate
        self.delay = delay
        self.fail_with = fail_with
        self.calls = []
        self.active = 0
        self.max_active = 0
        self.closed = threading.Event()
        self.produced = 0
        self._lock = threading.Lock()

    def resolve_voice(self, name):
        if name in self.voices:
            return name
        return None

    def stream(self, text, voice):
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        self.calls.append((text, voice))
        try:
            if self.fail_with is not None:
                raise self.fail_with
            for i, chunk in enumerate(self.chunks):
                if i == 1 and self.gate is not None:
                    assert self.gate.wait(5), "client never read the first chunk"
                if self.delay:
                    time.sleep(self.delay)
                self.produced += 1
                yield chunk
        finally:
            with self._lock:
                self.active -= 1
            self.closed.set()


@pytest.fixture
def mod(vieneu_modules):
    return vieneu_modules[1]


def make_client(mod, engine, ready_event=None):
    def loader():
        if ready_event is not None:
            assert ready_event.wait(5)
        return engine

    return TestClient(mod.create_app(loader, model="repo/fake-model"))


def wait_ready(client, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if client.get("/health").json()["ready"]:
            return
        time.sleep(0.01)
    raise AssertionError("engine never became ready")


def post(client, **body):
    body.setdefault("model", "tts-1")
    body.setdefault("input", "Xin chào")
    body.setdefault("voice", "main")
    body.setdefault("response_format", "pcm")
    return client.post("/v1/audio/speech", json=body)


def test_health_503_while_loading_then_200_when_ready(mod):
    gate = threading.Event()
    with make_client(mod, FakeEngine(), ready_event=gate) as client:
        resp = client.get("/health")
        assert resp.status_code == 503  # the compose healthcheck stays unhealthy
        assert resp.json() == {
            "status": "unavailable",
            "service": "tts-vieneu",
            "engine": "vieneu",
            "model": "repo/fake-model",
            "ready": False,
            "error": None,  # still loading, not broken
        }
        gate.set()
        wait_ready(client)
        ok = client.get("/health")
        assert ok.status_code == 200
        assert ok.json() == {
            "status": "ok",
            "service": "tts-vieneu",
            "engine": "vieneu",
            "model": "repo/fake-model",
            "ready": True,
        }


def test_health_reports_a_load_failure(mod):
    class Broken(Exception):
        pass

    def loader():
        raise Broken("secret detail must not leak")

    with TestClient(mod.create_app(loader, model="m")) as client:
        deadline = time.time() + 5
        body = {}
        while time.time() < deadline:
            resp = client.get("/health")
            body = resp.json()
            if body.get("error"):
                break
            time.sleep(0.01)
        assert resp.status_code == 503
        assert body["ready"] is False
        assert body["error"] == "Broken"  # the type name only
        assert "secret" not in resp.text


def test_health_503_when_the_engine_thread_is_wedged(mod):
    gate = threading.Event()

    class Wedged(FakeEngine):
        def stream(self, text, voice):
            gate.wait(5)  # the model call that never returns
            yield from super().stream(text, voice)

    app = mod.create_app(
        lambda: Wedged(), model="m", first_audio_timeout=0.1, stall_after=0.3
    )
    with TestClient(app) as client:
        wait_ready(client)
        assert post(client).status_code == 503  # no audio in time
        assert client.get("/health").status_code == 200  # stalled only briefly
        time.sleep(0.4)
        resp = client.get("/health")
        assert resp.status_code == 503
        assert resp.json()["ready"] is False
        assert resp.json()["error"] == "stalled"
        gate.set()  # the engine returns: healthy again
        deadline = time.time() + 5
        while client.get("/health").status_code != 200 and time.time() < deadline:
            time.sleep(0.02)
        assert client.get("/health").status_code == 200


def test_synthesis_is_503_until_ready(mod):
    gate = threading.Event()
    with make_client(mod, FakeEngine(), ready_event=gate) as client:
        resp = post(client)
        assert resp.status_code == 503
        gate.set()


def test_pcm_body_is_the_engine_audio_in_order(mod):
    chunks = [tone(100, amp=0.1), tone(100, amp=0.2), tone(100, amp=0.3)]
    engine = FakeEngine(chunks=chunks)
    with make_client(mod, engine) as client:
        wait_ready(client)
        resp = post(client, input="Xin chào")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("audio/pcm")
        assert resp.headers["x-request-id"]
        assert resp.content == s16(np.concatenate(chunks))
    assert engine.calls == [("Xin chào", "Mai Anh")]  # text passed as-is, "main" -> default


def test_wav_has_unknown_length_header_then_the_same_pcm(mod):
    chunks = [tone(100), tone(100)]
    with make_client(mod, FakeEngine(chunks=chunks)) as client:
        wait_ready(client)
        resp = post(client, response_format="wav")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("audio/wav")
        body = resp.content
        assert body[:4] == b"RIFF" and body[8:12] == b"WAVE"
        assert struct.unpack_from("<I", body, 4)[0] == 0xFFFFFFFF
        assert struct.unpack_from("<I", body, 40)[0] == 0xFFFFFFFF
        assert struct.unpack_from("<I", body, 24)[0] == RATE
        assert body[44:] == s16(np.concatenate(chunks))


@pytest.mark.parametrize("fmt", ["mp3", "opus", "flac", "", "PCM16"])
def test_unsupported_format_is_400(mod, fmt):
    with make_client(mod, FakeEngine()) as client:
        wait_ready(client)
        assert post(client, response_format=fmt).status_code == 400


def test_bad_requests_are_400(mod):
    with make_client(mod, FakeEngine()) as client:
        wait_ready(client)
        assert post(client, input="").status_code == 400
        assert post(client, input="   ").status_code == 400
        assert post(client, voice="Không Có Giọng Này").status_code == 400
        assert client.post("/v1/audio/speech", json={}).status_code == 400


def test_named_voice_and_default_voice(mod):
    engine = FakeEngine()
    with make_client(mod, engine) as client:
        wait_ready(client)
        assert post(client, voice="Hải Đăng").status_code == 200
        assert post(client, voice="").status_code == 200
        assert post(client, voice=None).status_code == 200
    assert [v for _, v in engine.calls] == ["Hải Đăng", "Mai Anh", "Mai Anh"]


def test_extra_openai_fields_are_ignored(mod):
    with make_client(mod, FakeEngine()) as client:
        wait_ready(client)
        resp = post(client, speed=1.3, stream_format="audio", instructions="x")
        assert resp.status_code == 200


def test_engine_failure_before_audio_is_an_error_status(mod):
    engine = FakeEngine(fail_with=RuntimeError("boom " + SECRET))
    with make_client(mod, engine) as client:
        wait_ready(client)
        resp = post(client, input=SECRET)
        assert resp.status_code == 500
        assert SECRET not in resp.text


def test_silent_output_is_an_error_status(mod):
    engine = FakeEngine(chunks=[np.zeros(2400, dtype=np.float32)])
    with make_client(mod, engine) as client:
        wait_ready(client)
        assert post(client).status_code == 500


def test_leading_silence_is_trimmed_to_40ms(mod):
    chunks = [np.zeros(RATE // 5, dtype=np.float32), tone(100)]  # 200 ms silence
    with make_client(mod, FakeEngine(chunks=chunks)) as client:
        wait_ready(client)
        pcm = post(client).content
    assert 140 <= len(pcm) / 2 / RATE * 1000 <= 150  # 40 ms kept + 100 ms tone


def test_48khz_engine_is_resampled_to_24khz(mod):
    pytest.importorskip("soxr")
    chunks = [tone(250, rate=48000), tone(250, rate=48000)]
    with make_client(mod, FakeEngine(chunks=chunks, sample_rate=48000)) as client:
        wait_ready(client)
        pcm = post(client).content
    seconds = len(pcm) / 2 / RATE
    assert 0.45 <= seconds <= 0.55


def test_text_is_never_logged(mod, caplog):
    caplog.set_level(logging.DEBUG)
    engine_ok = FakeEngine()
    with make_client(mod, engine_ok) as client:
        wait_ready(client)
        post(client, input=SECRET)
    engine_bad = FakeEngine(fail_with=RuntimeError("boom " + SECRET))
    with make_client(mod, engine_bad) as client:
        wait_ready(client)
        post(client, input=SECRET)
    assert SECRET not in caplog.text
    assert f"len={len(SECRET)}" in caplog.text


def test_engine_audio_is_streamed_not_buffered(mod):
    """The first bytes reach the consumer while the engine is still blocked."""

    async def scenario():
        gate = threading.Event()
        engine = FakeEngine(gate=gate)
        state = mod.AppState(engine=engine, model="m")
        body = await mod.open_stream(state, "xin chào", "Mai Anh", "pcm", "rid-1")
        first = await anext(body)
        assert first  # first audio is available while chunk 2 is held back
        assert engine.produced == 1 and not gate.is_set()
        gate.set()
        rest = [part async for part in body]
        assert b"".join(rest) and len(rest) >= 1

    asyncio.run(scenario())


def test_wav_stream_emits_header_before_any_audio_is_needed(mod):
    async def scenario():
        state = mod.AppState(engine=FakeEngine(), model="m")
        body = await mod.open_stream(state, "xin chào", "Mai Anh", "wav", "rid-2")
        first = await anext(body)
        assert first[:4] == b"RIFF"
        pcm = first[44:] + b"".join([part async for part in body])
        assert len(pcm) == 3 * 100 * RATE // 1000 * 2

    asyncio.run(scenario())


def test_syntheses_never_overlap(mod):
    engine = FakeEngine(delay=0.02)
    with make_client(mod, engine) as client:
        wait_ready(client)
        results = []

        def call():
            results.append(post(client).status_code)

        threads = [threading.Thread(target=call) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
    assert results == [200, 200, 200]
    assert engine.max_active == 1


def test_closing_the_stream_stops_the_engine(mod):
    async def scenario():
        engine = FakeEngine(chunks=[tone(100)] * 200, delay=0.01)
        state = mod.AppState(engine=engine, model="m")
        body = await mod.open_stream(state, "xin chào", "Mai Anh", "pcm", "rid-3")
        await anext(body)
        await body.aclose()  # the client went away
        deadline = time.time() + 5
        while not engine.closed.is_set() and time.time() < deadline:
            await asyncio.sleep(0.01)
        assert engine.closed.is_set()
        assert engine.produced < 100

    asyncio.run(scenario())


def test_no_first_audio_in_time_is_a_503_and_stops_the_engine(mod):
    async def scenario():
        gate = threading.Event()  # never set: the engine stalls before audio 1

        class Stalled(FakeEngine):
            def stream(self, text, voice):
                assert gate.wait(5)
                yield from super().stream(text, voice)

        engine = Stalled()
        state = mod.AppState(engine=engine, model="m", first_audio_timeout=0.2)
        started = time.time()
        with pytest.raises(mod.HTTPException) as err:
            await mod.open_stream(state, "xin chào", "Mai Anh", "pcm", "rid-4")
        assert err.value.status_code == 503
        assert time.time() - started < 2
        gate.set()  # release the thread; it must see the cancel after one chunk
        await asyncio.sleep(0.2)
        assert engine.produced <= 1

    asyncio.run(scenario())


def test_default_first_audio_timeout_is_3_seconds(mod, monkeypatch):
    monkeypatch.delenv("FIRST_AUDIO_TIMEOUT_S", raising=False)
    monkeypatch.delenv("CHUNK_TIMEOUT_S", raising=False)
    state = mod.AppState()
    assert state.first_audio_timeout == 3.0
    assert state.chunk_timeout == 3.0
    assert state.stall_after == 15.0


def test_a_stall_between_chunks_ends_the_response_with_an_error(mod):
    async def scenario():
        gate = threading.Event()  # never set: chunk 2 never comes
        engine = FakeEngine(gate=gate)
        state = mod.AppState(engine=engine, model="m", chunk_timeout=0.2)
        body = await mod.open_stream(state, "xin chào", "Mai Anh", "pcm", "rid-5")
        assert await anext(body)
        started = time.time()
        with pytest.raises(mod.SynthesisStalled):
            await anext(body)
        assert time.time() - started < 2
        gate.set()  # unblock the thread; it must see the cancel and stop
        deadline = time.time() + 5
        while not engine.closed.is_set() and time.time() < deadline:
            await asyncio.sleep(0.01)
        assert engine.closed.is_set()

    asyncio.run(scenario())


def test_an_engine_error_after_audio_is_an_error_not_a_clean_end(mod):
    class Late(FakeEngine):
        def stream(self, text, voice):
            yield tone(100)
            raise RuntimeError("boom " + SECRET)

    async def scenario():
        state = mod.AppState(engine=Late(), model="m")
        body = await mod.open_stream(state, "xin chào", "Mai Anh", "pcm", "rid-6")
        assert await anext(body)
        with pytest.raises(mod.SynthesisFailed) as err:
            async for _ in body:
                pass
        assert SECRET not in str(err.value)

    asyncio.run(scenario())
