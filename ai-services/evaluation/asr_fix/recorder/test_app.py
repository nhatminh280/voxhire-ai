"""Tests for the recorder helpers (no network, no real microphone)."""

import json
import wave
from datetime import datetime, timezone

import numpy as np
import pytest

import core


def _tone(amp: float, seconds: float = 1.0, sr: int = 16000) -> np.ndarray:
    t = np.arange(int(seconds * sr)) / sr
    return amp * np.sin(2 * np.pi * 220 * t)


def _write_wav(path, samples, sr, channels=1):
    """Write float samples (shape (n,) or (n, channels)) as 16-bit WAV."""
    data = np.clip(samples, -1, 1)
    pcm = (data * 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


# ------------------------------------------------------------------ levels


def test_levels_of_known_sine():
    lv = core.compute_levels(_tone(0.5), 16000)
    assert lv.duration_s == pytest.approx(1.0)
    assert lv.peak_dbfs == pytest.approx(-6.0, abs=0.1)
    assert lv.rms_dbfs == pytest.approx(-9.0, abs=0.1)  # sine: peak - 3 dB
    assert core.verdict(lv)[0] == "ok"
    assert core.verdict(lv)[1] == "Ổn"


def test_verdict_silence():
    lv = core.compute_levels(np.zeros(16000), 16000)
    assert lv.peak_dbfs == core.FLOOR_DBFS
    assert core.verdict(lv)[0] == "silent"


def test_verdict_too_quiet():
    lv = core.compute_levels(_tone(0.02), 16000)  # about -34 dBFS peak
    code, text = core.verdict(lv)
    assert code == "quiet"
    assert text.startswith("Quá nhỏ")


def test_verdict_clipping():
    lv = core.compute_levels(np.clip(_tone(3.0), -1, 1), 16000)
    assert lv.clip_ratio > 0.1
    code, text = core.verdict(lv)
    assert code == "clipped"
    assert "rè" in text


def test_verdict_too_short():
    lv = core.compute_levels(_tone(0.5, seconds=0.2), 16000)
    assert core.verdict(lv)[0] == "short"


# ------------------------------------------------------------------ ffmpeg


def test_ffmpeg_converts_44k_stereo_to_16k_mono(tmp_path):
    sr = 44100
    left = _tone(0.4, 1.5, sr)
    stereo = np.stack([left, left * 0.5], axis=1)
    src = tmp_path / "in.wav"
    dst = tmp_path / "out.wav"
    _write_wav(src, stereo, sr, channels=2)

    core.convert_to_wav16k(src, dst)

    with wave.open(str(dst), "rb") as wf:
        assert wf.getframerate() == 16000
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getnframes() / 16000 == pytest.approx(1.5, abs=0.05)
    samples, rate = core.read_wav(dst)
    assert rate == 16000
    assert core.compute_levels(samples, rate).peak_dbfs > -12


def test_convert_rejects_garbage(tmp_path):
    src = tmp_path / "bad.wav"
    src.write_bytes(b"not audio at all")
    with pytest.raises(core.RecordingError):
        core.convert_to_wav16k(src, tmp_path / "out.wav")


# -------------------------------------------------------------------- meta


def test_save_recording_and_replace_on_rerecord(tmp_path):
    data = tmp_path / "data"
    src = tmp_path / "take.wav"
    _write_wav(src, _tone(0.3, 1.0, 44100), 44100)
    t1 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 11, 5, 10, 5, 0, tzinfo=timezone.utc)

    row, code = core.save_recording(
        src, "nguoi1", "s01", data, user_agent="UA-1", now=t1
    )
    assert code == "ok"
    assert row["file"] == "nguoi1_s01.wav"
    assert (data / "nguoi1" / "nguoi1_s01.wav").is_file()
    core.save_recording(src, "nguoi1", "s02", data, now=t1)

    _write_wav(src, _tone(0.3, 2.0, 44100), 44100)  # longer second take
    core.save_recording(src, "nguoi1", "s01", data, user_agent="UA-2", now=t2)

    lines = (data / "nguoi1" / "meta.jsonl").read_text().splitlines()
    rows = [json.loads(x) for x in lines]
    assert [r["id"] for r in rows] == ["s01", "s02"]  # replaced, not appended
    assert rows[0]["recorded_at"].startswith("2026-11-05T10:05:00")
    assert rows[0]["user_agent"] == "UA-2"
    assert rows[0]["duration_s"] == pytest.approx(2.0, abs=0.05)
    assert "user_agent" not in rows[1]  # none given, none stored
    assert {"peak_dbfs", "rms_dbfs", "duration_s"} <= set(rows[0])
    # no temp leftovers next to the recordings
    assert sorted(p.name for p in (data / "nguoi1").iterdir()) == [
        "meta.jsonl", "nguoi1_s01.wav", "nguoi1_s02.wav",
    ]  # fmt: skip


def test_save_rejects_silent_and_short_keeping_old_take(tmp_path):
    data = tmp_path / "data"
    good = tmp_path / "good.wav"
    _write_wav(good, _tone(0.3), 16000)
    core.save_recording(good, "nguoi2", "s03", data)
    before = (data / "nguoi2" / "nguoi2_s03.wav").read_bytes()

    silent = tmp_path / "silent.wav"
    _write_wav(silent, np.zeros(16000), 16000)
    with pytest.raises(core.RecordingError):
        core.save_recording(silent, "nguoi2", "s03", data)

    short = tmp_path / "short.wav"
    _write_wav(short, _tone(0.3, 0.2), 16000)
    with pytest.raises(core.RecordingError):
        core.save_recording(short, "nguoi2", "s03", data)

    assert (data / "nguoi2" / "nguoi2_s03.wav").read_bytes() == before
    assert len(core.load_meta(data / "nguoi2" / "meta.jsonl")) == 1


def test_unknown_speaker_rejected(tmp_path):
    src = tmp_path / "a.wav"
    _write_wav(src, _tone(0.3), 16000)
    with pytest.raises(core.RecordingError):
        core.save_recording(src, "../evil", "s01", tmp_path / "data")


# ------------------------------------------------------------------ resume


def test_resume_index(tmp_path):
    data = tmp_path / "data"
    src = tmp_path / "a.wav"
    _write_wav(src, _tone(0.3), 16000)
    ids = ["s01", "s02", "s03", "s04"]
    assert core.recorded_ids(data, "nguoi3") == set()
    assert core.first_unrecorded_index(ids, set()) == 0

    core.save_recording(src, "nguoi3", "s01", data)
    core.save_recording(src, "nguoi3", "s02", data)
    core.save_recording(src, "nguoi3", "s04", data)  # s03 skipped
    done = core.recorded_ids(data, "nguoi3")
    assert done == {"s01", "s02", "s04"}
    assert core.first_unrecorded_index(ids, done) == 2

    # a meta row whose wav was deleted does not count as recorded
    (data / "nguoi3" / "nguoi3_s02.wav").unlink()
    done = core.recorded_ids(data, "nguoi3")
    assert core.first_unrecorded_index(ids, done) == 1
    assert core.first_unrecorded_index(ids, set(ids)) is None


# --------------------------------------------------------- kit / sets / code


def test_kit_sets():
    items = core.load_items()
    assert len(items) == 50
    assert len(core.select_items(items, core.SET_ALL)) == 50
    short = core.select_items(items, core.SET_SHORT)
    long_ = core.select_items(items, core.SET_LONG)
    assert [len(short), len(long_)] == [40, 10]
    assert all(i.get("question") for i in long_)


def test_access_code():
    assert core.check_code(None, "anything")
    assert core.check_code("", None)
    assert core.check_code("AB12", "AB12")
    assert core.check_code("AB12", "  AB12 ")
    assert not core.check_code("AB12", "ab12")
    assert not core.check_code("AB12", "")
    assert not core.check_code("AB12", None)


def test_ui_builds_without_server(tmp_path):
    import app

    demo = app.build_ui(core.load_items(), tmp_path / "data", "AB12")
    assert demo is not None
