"""Audio side of the server check: decode the Opus track, find speech (VAD), cut segments. Synthetic sounds only."""
import numpy as np

from app.proctor.video import audio
from app.proctor.video.rules import VideoRules
from test.proctor_video.clips import make_webm, silence, voice

RATE = 16000


def test_decode_resamples_to_16k_mono_with_offset(tmp_path):
    p = tmp_path / "a.webm"
    make_webm(p, [i * 0.25 for i in range(8)], size=(64, 48), audio=voice(2.0))
    decoded = audio.decode_pcm16k(str(p))
    assert decoded is not None
    offset, pcm = decoded
    assert pcm.dtype == np.int16 and pcm.ndim == 1
    assert abs(len(pcm) / RATE - 2.0) < 0.1
    assert 0.0 <= offset < 0.1


def test_decode_missing_file_or_no_audio_is_none(tmp_path):
    assert audio.decode_pcm16k(str(tmp_path / "nope.webm")) is None
    p = tmp_path / "v.webm"
    make_webm(p, [0.0, 0.25], size=(64, 48))
    assert audio.decode_pcm16k(str(p)) is None


def _speech_pcm():
    return np.concatenate([silence(2.0, RATE), voice(3.0, rate=RATE), silence(2.0, RATE)])


def test_silero_finds_voice_not_tone_or_silence():
    rules = VideoRules()
    segs = audio.find_speech(_speech_pcm(), rules)
    assert len(segs) == 1
    start, end = segs[0]
    assert 1.8 <= start <= 2.6 and 4.6 <= end <= 5.6
    tone = (np.sin(2 * np.pi * 440 * np.arange(3 * RATE) / RATE) * 8000).astype(np.int16)
    assert audio.find_speech(tone, rules) == []
    assert audio.find_speech(silence(3.0, RATE), rules) == []


def test_energy_fallback_finds_loud_stretch(monkeypatch):
    monkeypatch.setattr(audio, "_silero_session", lambda: None)  # silero unavailable
    segs = audio.find_speech(_speech_pcm(), VideoRules())
    assert len(segs) == 1
    assert 1.8 <= segs[0][0] <= 2.2 and 4.8 <= segs[0][1] <= 5.4
    assert audio.find_speech(silence(3.0, RATE), VideoRules()) == []


def test_segments_hysteresis_merges_short_pauses_and_drops_blips():
    # frame scores at 10 ms: speech 0.3 s, a 0.2 s pause, speech 0.3 s, a 1 s pause, a 0.1 s blip
    scores = np.array([0.9] * 30 + [0.0] * 20 + [0.9] * 30 + [0.0] * 100 + [0.9] * 10 + [0.0] * 50)
    segs = audio.segments_from_scores(scores, 0.01, on=0.5, off=0.35, min_silence_s=0.55, min_speech_s=0.25)
    assert len(segs) == 1
    assert abs(segs[0][0] - 0.0) < 0.011 and abs(segs[0][1] - 0.8) < 0.011


def test_group_speech_merges_close_segments_by_time():
    groups = audio.group_speech([(0.0, 1.0), (2.0, 3.0), (10.0, 10.5)], merge_s=3.0)
    assert groups == [(0.0, 3.0, 2.0), (10.0, 10.5, 0.5)]
