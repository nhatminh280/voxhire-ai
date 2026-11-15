"""Timed transcript of one speaker's track (SOW-13 §5.4): windows, offsets, fallbacks."""

from typing import ClassVar

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import BadRequestError

from app.api import stt_router
from app.infra.stt import segments
from app.main import app
from test.interview.integration.test_batch_stt import recording, seconds_of


def _windows(audio: bytes, window_s: float) -> list[tuple[float, float, float]]:
    return [(o, d, seconds_of(w)) for o, d, w in segments.windows(audio, window_s)]


@pytest.mark.parametrize("fmt,codec", [("webm", "libopus"), ("wav", "pcm_s16le")])
def test_a_track_is_cut_into_consecutive_windows_of_16k_mono_wav(fmt, codec):
    cut = _windows(recording(fmt, codec, seconds=2.5), 1.0)
    assert [o for o, _d, _s in cut] == [0.0, 1.0, 2.0]
    assert [d for _o, d, _s in cut] == pytest.approx([1.0, 1.0, 0.5], abs=0.03)
    assert [s for _o, _d, s in cut] == pytest.approx([d for _o, d, _s in cut])
    [whole] = _windows(recording(fmt, codec, seconds=2.5), 600)
    assert whole[0] == 0.0 and whole[1] == pytest.approx(2.5, abs=0.03)


def test_a_track_without_audio_is_refused_on_the_first_step():
    with pytest.raises(ValueError):
        next(segments.windows(b"not a media file"))


def test_segments_move_onto_the_track_clock_and_stay_inside_their_window():
    result = {"text": "ignored", "segments": [
        {"start": 0.5, "end": 2.0, "text": " hello "},
        {"start": 9.0, "end": 12.0, "text": "past the end"},
        {"start": 3.0, "end": 4.0, "text": "  "},
        {"start": 4.0, "end": 5.0, "text": "Thank you.", "no_speech_prob": 0.9, "avg_logprob": -1.4},
        {"start": 5.0, "end": 6.0, "text": "kept", "no_speech_prob": 0.9, "avg_logprob": -0.2},
    ]}
    assert segments.place(result, 600.0, 10.0) == [
        {"start": 600.5, "end": 602.0, "text": "hello"},
        {"start": 609.0, "end": 610.0, "text": "past the end"},
        {"start": 605.0, "end": 606.0, "text": "kept"},
    ]


def test_a_window_without_segments_is_one_segment_with_its_text():
    assert segments.place({"text": " xin chào ", "segments": None}, 600.0, 42.5) == [
        {"start": 600.0, "end": 642.5, "text": "xin chào"}]
    assert segments.place({"text": "", "segments": []}, 0.0, 5.0) == []
    # segments that were all silence are not replaced by the (invented) text
    silent = {"text": "Thank you.", "segments": [
        {"start": 0, "end": 1, "text": "Thank you.", "no_speech_prob": 0.95, "avg_logprob": -2}]}
    assert segments.place(silent, 0.0, 5.0) == []


async def test_each_window_is_transcribed_once_and_failures_are_reported():
    calls = []

    async def stt(wav, language):
        n = len(calls)
        calls.append((round(seconds_of(wav), 2), language))
        if n == 1:
            raise RuntimeError("whisper down")
        return {"text": "", "segments": [{"start": 0.1, "end": 0.6, "text": f"w{n}"}]}

    # 2.1 s in 1 s windows: the 0.1 s tail holds no word and is not sent
    found, failed = await segments.transcribe_track(recording(seconds=2.1), "vi", stt, 1.0)
    assert calls == [(1.0, "vi"), (1.0, "vi")]
    assert found == [{"start": 0.1, "end": 0.6, "text": "w0"}]
    assert failed == [{"start": 1.0, "end": 2.0}]


def _post(audio: bytes, language: str = "en"):
    return TestClient(app).post("/api/v1/stt/segments",
                                files={"file": ("part.webm", audio, "audio/webm")},
                                data={"language": language})


def test_the_route_returns_the_segments_of_the_whole_track(monkeypatch):
    async def fake(wav, language):
        return {"text": "", "segments": [{"start": 0.2, "end": 0.4, "text": language}]}

    monkeypatch.setattr(stt_router, "_segments_stt", fake)
    monkeypatch.setattr(segments, "WINDOW_S", 1.0)
    resp = _post(recording(seconds=2.5), "vi")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"failed": [], "segments": [
        {"start": 0.2, "end": 0.4, "text": "vi"},
        {"start": 1.2, "end": 1.4, "text": "vi"},
        {"start": 2.2, "end": 2.4, "text": "vi"},
    ]}


def test_a_server_without_segments_gives_one_segment_per_window(monkeypatch):
    async def fake(wav, language):
        return {"text": "một đoạn", "segments": []}

    monkeypatch.setattr(stt_router, "_segments_stt", fake)
    monkeypatch.setattr(segments, "WINDOW_S", 2.0)
    first, second = _post(recording(seconds=3.0)).json()["segments"]
    assert first == {"start": 0.0, "end": 2.0, "text": "một đoạn"}
    assert (second["start"], second["text"]) == (2.0, "một đoạn")
    assert second["end"] == pytest.approx(3.0, abs=0.03)


def test_bad_tracks_are_a_422_and_a_dead_stt_is_a_502(monkeypatch):
    async def down(wav, language):
        raise RuntimeError("no STT endpoint is configured")

    monkeypatch.setattr(stt_router, "_segments_stt", down)
    assert _post(b"").status_code == 422
    assert _post(b"not a media file").status_code == 422
    assert _post(recording(seconds=1.0)).status_code == 502


class _FakeOpenAI:
    """AsyncOpenAI stand-in: records the calls; refuses verbose_json when asked to."""

    calls: ClassVar[list[dict]] = []
    refuse_verbose = False

    def __init__(self, **kwargs):
        self.audio = self
        self.transcriptions = self

    async def create(self, **kwargs):
        _FakeOpenAI.calls.append(kwargs)
        if kwargs.get("response_format") == "verbose_json":
            if _FakeOpenAI.refuse_verbose:
                request = httpx.Request("POST", "http://stt/v1/audio/transcriptions")
                raise BadRequestError("unsupported response_format",
                                      response=httpx.Response(400, request=request), body=None)
            segment = type("Seg", (), {"start": 0.0, "end": 1.5, "text": "hi",
                                       "no_speech_prob": 0.01, "avg_logprob": -0.1})()
            return type("Verbose", (), {"text": "hi", "segments": [segment]})()
        return type("Plain", (), {"text": "plain text"})()


@pytest.fixture
def fake_openai(monkeypatch):
    _FakeOpenAI.calls = []
    _FakeOpenAI.refuse_verbose = False
    monkeypatch.setattr(stt_router, "AsyncOpenAI", _FakeOpenAI)
    monkeypatch.setattr(stt_router, "_stt_target", lambda lang: ("http://stt/v1", "k", f"whisper-{lang}"))
    return _FakeOpenAI


async def test_the_stt_is_asked_for_segment_times_in_the_session_language(fake_openai):
    out = await stt_router._segments_stt(b"RIFF", "vi-VN")
    [call] = fake_openai.calls
    assert (call["model"], call["language"], call["response_format"]) == ("whisper-vi", "vi", "verbose_json")
    assert call["timestamp_granularities"] == ["segment"]
    assert out == {"text": "hi", "segments": [
        {"start": 0.0, "end": 1.5, "text": "hi", "no_speech_prob": 0.01, "avg_logprob": -0.1}]}


async def test_a_server_refusing_verbose_json_is_asked_for_the_text(fake_openai):
    fake_openai.refuse_verbose = True
    out = await stt_router._segments_stt(b"RIFF", "en")
    assert [c.get("response_format") for c in fake_openai.calls] == ["verbose_json", None]
    assert out == {"text": "plain text", "segments": []}
