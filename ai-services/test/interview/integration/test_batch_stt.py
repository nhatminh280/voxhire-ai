"""Batch STT of answer ranges from a fixture recording (task 3.15)."""

import io
import json
import wave

import av
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.api import stt_router
from app.infra.stt import batch
from app.main import app


def recording(fmt: str = "webm", codec: str = "libopus", seconds: float = 3.0,
              rate: int = 48_000) -> bytes:
    """A browser-like recording: one 440 Hz tone, mono."""
    buf = io.BytesIO()
    with av.open(buf, "w", format=fmt) as out:
        stream = out.add_stream(codec, rate=rate)
        stream.layout = "mono"
        n = int(rate * seconds)
        tone = (0.3 * np.sin(2 * np.pi * 440 * np.arange(n) / rate) * 32767).astype(np.int16)
        for i in range(0, n, 960):
            frame = av.AudioFrame.from_ndarray(tone[i:i + 960].reshape(1, -1), format="s16",
                                               layout="mono")
            frame.sample_rate = rate
            for packet in stream.encode(frame):
                out.mux(packet)
        for packet in stream.encode(None):
            out.mux(packet)
    return buf.getvalue()


def seconds_of(wav_bytes: bytes) -> float:
    with wave.open(io.BytesIO(wav_bytes)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16_000, 1, 2)
        return w.getnframes() / w.getframerate()


@pytest.mark.parametrize("fmt,codec", [("webm", "libopus"), ("wav", "pcm_s16le")])
def test_each_range_is_cut_to_16k_mono_wav(fmt, codec):
    cuts = batch.cut_ranges(recording(fmt, codec), {"a": (0.5, 1.5), "b": (2.5, 9.0), "c": (5, 6)})
    assert seconds_of(cuts["a"]) == pytest.approx(1.0, abs=0.02)
    assert seconds_of(cuts["b"]) == pytest.approx(0.5, abs=0.03)  # cut short at the end
    assert seconds_of(cuts["c"]) == 0.0  # after the end


def test_a_recording_without_audio_is_refused():
    with pytest.raises(ValueError):
        batch.cut_ranges(b"not a media file", {"a": (0, 1)})


async def test_short_cuts_are_empty_and_failures_are_reported_per_answer():
    cuts = batch.cut_ranges(recording(), {"ok": (0, 1), "short": (0, 0.1), "bad": (1, 2)})

    async def stt(audio, language):
        if seconds_of(audio) > 0.9 and stt.calls:
            raise RuntimeError("whisper down")
        stt.calls += 1
        return f" text {language} "
    stt.calls = 0

    texts, failed = await batch.transcribe_ranges(cuts, "vi", stt)
    assert texts == {"ok": "text vi", "short": ""} and failed == ["bad"]


def test_the_route_returns_texts_by_answer(monkeypatch):
    seen = []

    async def fake(audio, language):
        seen.append((round(seconds_of(audio), 1), language))
        return "câu trả lời"

    monkeypatch.setattr(stt_router, "_whisper", fake)
    resp = TestClient(app).post(
        "/api/v1/stt/ranges",
        files={"file": ("recording.webm", recording(), "video/webm")},
        data={"ranges": json.dumps([{"id": "a1", "start": 0.2, "end": 1.2}]), "language": "vi"})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"texts": {"a1": "câu trả lời"}, "failed": []}
    assert seen == [(1.0, "vi")]


@pytest.mark.parametrize("ranges", ["nope", json.dumps([{"id": "a", "start": 2, "end": 1}])])
def test_bad_ranges_are_a_422(ranges):
    resp = TestClient(app).post("/api/v1/stt/ranges",
                                files={"file": ("r.webm", recording(), "video/webm")},
                                data={"ranges": ranges})
    assert resp.status_code == 422
