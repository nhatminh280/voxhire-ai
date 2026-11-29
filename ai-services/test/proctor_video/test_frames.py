"""Frame decoding: PyAV, variable frame rate, truncated files, downscale, brightness."""
import numpy as np

from app.proctor.video.frames import Frame, iter_frames

from .clips import make_webm


def test_vfr_webm_timestamps(tmp_path):
    path = tmp_path / "vfr.webm"
    make_webm(path, [0, 0.1, 0.35, 0.4, 0.9, 1.0, 1.3, 1.6])
    frames = list(iter_frames(str(path), fps=4, start_ts=100.0))
    ts = [f.ts for f in frames]
    assert len(ts) >= 4
    assert ts == sorted(ts) and len(set(ts)) == len(ts)  # monotonic, no duplicates
    assert abs(ts[0] - 100.0) < 0.05
    assert all(b - a >= 0.2 for a, b in zip(ts, ts[1:]))  # kept at ~fps by pts, not every frame
    assert 100.0 + 0.3 < ts[1] < 100.0 + 0.45  # the 0.35 frame follows the 0.1 one (pts, not a counter)
    assert all(isinstance(f, Frame) for f in frames)


def test_truncated_file_stops_cleanly(tmp_path):
    path = tmp_path / "full.webm"
    make_webm(path, [i * 0.1 for i in range(60)], noise=True)
    data = path.read_bytes()
    cut = tmp_path / "cut.webm"
    cut.write_bytes(data[: len(data) // 2])
    frames = list(iter_frames(str(cut), fps=4, start_ts=0.0))
    assert 0 < len(frames) < len(list(iter_frames(str(path), fps=4, start_ts=0.0)))


def test_unreadable_file_yields_nothing(tmp_path):
    bad = tmp_path / "bad.webm"
    bad.write_bytes(b"not a video at all")
    assert list(iter_frames(str(bad), fps=4, start_ts=0.0)) == []
    assert list(iter_frames(str(tmp_path / "missing.webm"), fps=4, start_ts=0.0)) == []


def test_downscale(tmp_path):
    path = tmp_path / "big.webm"
    make_webm(path, [0, 0.3], size=(1920, 1080))
    frames = list(iter_frames(str(path), fps=4, start_ts=0.0, max_w=640))
    assert frames
    assert frames[0].rgb.shape == (360, 640, 3)
    assert frames[0].rgb.dtype == np.uint8


def test_small_input_not_upscaled(tmp_path):
    path = tmp_path / "small.webm"
    make_webm(path, [0, 0.3], size=(320, 240))
    frames = list(iter_frames(str(path), fps=4, start_ts=0.0))
    assert frames[0].rgb.shape[1] == 320


def test_brightness(tmp_path):
    dark, light = tmp_path / "dark.webm", tmp_path / "light.webm"
    make_webm(dark, [0, 0.3], color=(0, 0, 0))
    make_webm(light, [0, 0.3], color=(200, 200, 200))
    assert next(iter_frames(str(dark), fps=4, start_ts=0.0)).brightness < 5
    assert 180 < next(iter_frames(str(light), fps=4, start_ts=0.0)).brightness < 220
