"""app.py render pipeline with a fake gtts module (no network, no ffmpeg)."""

import array
import importlib.util
import math
import sys
import time
import types
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
RATE = 24000
TONE_MS = 200


class FakeGTTSError(Exception):
    """Stands in for gtts.tts.gTTSError."""


@pytest.fixture
def tts(monkeypatch):
    """Import app.py under a private name with gtts faked out."""
    calls = []
    fail_langs = set()

    class FakeGTTS:
        def __init__(self, text, lang="vi"):
            self.text, self.lang = text, lang

        def write_to_fp(self, fp):
            calls.append((self.lang, self.text))
            # Reverse the delay by length so parallel finish order != input order.
            time.sleep(max(0.0, 0.05 - 0.01 * len(self.text)))
            if self.lang in fail_langs:
                raise FakeGTTSError("blocked")
            fp.write(f"{self.lang}|{self.text}".encode())

    gtts = types.ModuleType("gtts")
    gtts.gTTS = FakeGTTS
    gtts_tts = types.ModuleType("gtts.tts")
    gtts_tts.gTTSError = FakeGTTSError
    monkeypatch.setitem(sys.modules, "gtts", gtts)
    monkeypatch.setitem(sys.modules, "gtts.tts", gtts_tts)
    monkeypatch.syspath_prepend(str(HERE))

    spec = importlib.util.spec_from_file_location("tts_vi_app", HERE / "app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def fake_ffmpeg(data, speed, out_args, in_args=None):
        if in_args:  # encoding the joined PCM: pass it through unchanged
            return data
        # The "mp3" is f"{lang}|{text}": a tone whose amplitude marks the text.
        amp = 3000 + 500 * (sum(data) % 40)
        n = RATE * TONE_MS // 1000
        return array.array(
            "h", (int(amp * math.sin(2 * math.pi * 300 * i / RATE)) for i in range(n))
        ).tobytes()

    monkeypatch.setattr(mod, "_ffmpeg", fake_ffmpeg)
    mod.calls = calls
    mod.fail_langs = fail_langs
    return mod


def _peaks(pcm: bytes, n: int, gap_ms: int = 60) -> list[int]:
    samples = array.array("h")
    samples.frombytes(pcm)
    step = RATE * (TONE_MS + gap_ms) // 1000
    return [max(samples[i * step:i * step + RATE * TONE_MS // 1000]) for i in range(n)]


def _amp(tts, lang: str, text: str) -> int:
    return 3000 + 500 * (sum(f"{lang}|{text}".encode()) % 40)


def test_segments_are_joined_in_text_order(tts):
    text = "một hai <en>Docker</en> ba bốn <en>RAG</en> năm"
    pcm = tts._render(text, "pcm", 1.0)
    order = [("vi", "một hai"), ("en", "Docker"), ("vi", "ba bốn"), ("en", "RAG"), ("vi", "năm")]
    assert _peaks(pcm, 5) == pytest.approx([_amp(tts, *seg) for seg in order], abs=40)
    assert len(pcm) == 5 * 2 * RATE * TONE_MS // 1000 + 4 * 2 * RATE * 60 // 1000


def test_plain_text_is_one_vi_call(tts):
    tts._render("xin chào", "pcm", 1.0)
    assert tts.calls == [("vi", "xin chào")]


def test_whole_text_and_segment_caches(tts):
    tts._render("xin <en>API</en>", "pcm", 1.0)
    n = len(tts.calls)
    tts._render("xin <en>API</en>", "pcm", 1.0)
    assert len(tts.calls) == n  # whole-text hit
    tts._render("chào <en>API</en>", "pcm", 1.0)
    assert tts.calls[n:] == [("vi", "chào")]  # the "API" segment came from cache


def test_en_failure_retries_with_vi_and_is_not_cached(tts):
    tts.fail_langs.add("en")
    text = "tại sao <en>FastAPI</en> nhỉ"
    pcm = tts._render(text, "pcm", 1.0)
    assert ("vi", "FastAPI") in tts.calls
    assert len(pcm) > 0
    tts.fail_langs.clear()
    before = len(tts.calls)
    pcm2 = tts._render(text, "pcm", 1.0)
    # Not served from the whole-text cache: Google is asked again, with the
    # English voice this time, so the audio differs from the degraded one.
    assert ("en", "FastAPI") in tts.calls[before:]
    assert pcm2 != pcm


def test_clean_render_is_cached_whole(tts):
    text = "tại sao <en>FastAPI</en> nhỉ"
    tts._render(text, "pcm", 1.0)
    n = len(tts.calls)
    tts._render(text, "pcm", 1.0)
    assert len(tts.calls) == n


def test_vi_failure_is_502(tts):
    tts.fail_langs.add("vi")
    with pytest.raises(tts.HTTPException) as exc:
        tts.speech(tts.SpeechRequest(input="xin chào", response_format="pcm"))
    assert exc.value.status_code == 502


def test_encoded_format_gets_joined_pcm(tts):
    out = tts._render("a <en>b</en>", "mp3", 1.0)
    assert len(out) == 2 * 2 * RATE * TONE_MS // 1000 + 2 * RATE * 60 // 1000


def test_trim_off_has_no_gap(tts, monkeypatch):
    monkeypatch.setattr(tts, "TRIM", False)
    pcm = tts._render("a <en>b</en>", "pcm", 1.0)
    assert len(pcm) == 2 * 2 * RATE * TONE_MS // 1000


def test_health_reports_flags(tts):
    assert tts.health()["en_voice"] is True
    assert tts.health()["trim"] is True
