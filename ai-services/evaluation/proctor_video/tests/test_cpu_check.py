"""cpu_check.measure on a synthetic clip with fake models (no real models, no dataset)."""
import json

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
