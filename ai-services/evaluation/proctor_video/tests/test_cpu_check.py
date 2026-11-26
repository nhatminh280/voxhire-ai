"""cpu_check.measure on a synthetic clip with fake models (no real models, no dataset)."""
import json
import os

from evaluation.proctor_video import cpu_check
from evaluation.proctor_video.tests.test_replay import fake_models
from test.proctor_video.clips import make_webm


def test_measure_reports_numbers_and_never_the_path(tmp_path):
    clip = tmp_path / "clip.webm"
    make_webm(clip, [i * 0.25 for i in range(120)], size=(64, 48), color=(110, 40, 110))
    r = cpu_check.measure(str(clip), fake_models(), seconds=20.0)
    assert r["frames"] == 80 and r["video_s"] == 20.0
    assert r["cpu_s"] >= 0 and r["wall_s"] > 0 and r["cpu_s_per_video_min"] is not None
    assert "clip.webm" not in json.dumps(r)


def test_in_process_pinning_caps_blas_before_numpy(monkeypatch):
    for v in cpu_check.BLAS_VARS:
        monkeypatch.delenv(v, raising=False)
    cpu_check._cap_blas_before_numpy(["--video", "x", "--cpus", "4,5", "--in-process"])
    assert [os.environ[v] for v in cpu_check.BLAS_VARS] == ["2", "2", "2"]


def test_blas_caps_set_from_outside_are_kept_and_taskset_runs_leave_them_alone(monkeypatch):
    for v in cpu_check.BLAS_VARS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("OMP_NUM_THREADS", "1")
    cpu_check._cap_blas_before_numpy(["--cpus=0,1,2", "--in-process"])
    assert os.environ["OMP_NUM_THREADS"] == "1" and os.environ["OPENBLAS_NUM_THREADS"] == "3"
    for v in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        monkeypatch.delenv(v)
    cpu_check._cap_blas_before_numpy(["--cpus", "0,1"])  # no --in-process: nothing set
    assert "OPENBLAS_NUM_THREADS" not in os.environ
