"""replay: the full pipeline (decode -> features -> old + new rules -> score) on synthetic clips with fake models."""
import json
from dataclasses import replace

import pytest

from app.proctor.video.features import FaceBox, Landmarks, VisionModels
from app.proctor.video.rules import VideoRules
from evaluation.proctor_video import oep, replay, report
from test.proctor_video.clips import make_webm

FACE = FaceBox(0.35, 0.25, 0.30, 0.40, 0.95)


def color(t):
    """0-20 live; 20-40 dark (not identical frame to frame); 40-50 live; 50-70 frozen; (hole 70-110); 110-114 live;
    114-134 head turned (red)."""
    wob = 6 if int(round(t * 4)) % 2 else 0
    if t < 20:
        return (110, 40 + wob, 110)
    if t < 40:
        return (15, 15, 15) if wob else (5, 5, 5)
    if t < 50:
        return (110, 40 + wob, 110)
    if t < 70:
        return (110, 40, 110)
    if t < 114:
        return (110, 40 + wob, 110)
    return (225, 40 + wob, 40)


def fake_models():
    def faces(rgb):
        return [] if float(rgb.mean()) < 20 else [FACE]

    def landmark(rgb):
        if float(rgb.mean()) < 20:
            return None
        return Landmarks(yaw=45.0 if float(rgb[..., 0].mean()) > 200 else 0.0, pitch=0.0, eye_h=0.0, eye_v=0.0)

    return VisionModels(detect_faces=faces, landmark=landmark, detect_phone=lambda rgb: 0.0)


def times():
    return [i * 0.25 for i in range(280)] + [110 + i * 0.25 for i in range(96)]  # a hole between 70 and 110 s


@pytest.fixture
def clip(tmp_path):
    p = tmp_path / "clip.webm"
    make_webm(p, times(), size=(64, 48), color=color)
    labels = tmp_path / "labels.txt"
    labels.write_text("20 40 dark\n52 68 frozen\n72 108 gap\n116 132 look_away\n")
    return p, labels


def test_synthetic_clip_through_the_full_pipeline(clip, tmp_path):
    p, labels = clip
    r = replay.run_clip(p, labels, fake_models(), cache=tmp_path / "cache")
    seen = r.kinds_new
    assert "video_frozen" in seen["frozen"] and "low_light" in seen["dark"]
    assert "recording_gap" in seen["gap"] and "gaze_away" in seen["look_away"]
    # dark is shown to HR but not counted, so it is a miss for recall; the other three are counted hits
    assert r.new.per_type["dark"].hits == 0
    assert [r.new.per_type[t].hits for t in ("frozen", "gap", "look_away")] == [1, 1, 1]
    # the browser rules: no frozen / gap detector; the dark stretch is "no face for 5 s", which they do call gaze_away
    assert r.old.per_type["frozen"].hits == 0 and r.old.per_type["gap"].hits == 0
    assert r.old.per_type["look_away"].hits == 1 and r.old.per_type["dark"].hits == 1
    assert r.new.cpu_s is not None and r.old.cpu_s is None


def test_feature_cache_is_used_and_checked(clip, tmp_path):
    p, labels = clip
    cache = tmp_path / "cache"
    a = replay.run_clip(p, labels, fake_models(), cache=cache)
    assert (cache / "clip.json.gz").is_file()
    broken = VisionModels(detect_faces=lambda rgb: 1 / 0, landmark=lambda rgb: None, detect_phone=lambda rgb: 0.0)
    b = replay.run_clip(p, labels, broken, cache=cache)  # the broken models are never called: cached features
    assert b.kinds_new == a.kinds_new and len(b.feats) == len(a.feats)
    assert a.feats[5] == b.feats[5]


def test_sweep_parse_and_run(clip):
    names, values = replay.parse_sweep("eye_h_thresh+eye_v_thresh=0.25,0.35,9")
    assert names == ["eye_h_thresh", "eye_v_thresh"] and values == [0.25, 0.35, 9.0]
    assert replay.parse_sweep("phone_k=1,2") == (["phone_k"], [1, 2])
    for bad in ("nope=1", "phone_every=1", "gaze_yaw_deg", "phone_k+gaze_yaw_deg=1"):
        with pytest.raises(ValueError):
            replay.parse_sweep(bad)


def test_sweep_changes_the_default_marked_row(clip):
    p, labels = clip
    r = replay.run_clip(p, labels, fake_models())
    rows = replay.sweep([r], "face_absent_s=5,30", VideoRules(), gaps=True)
    assert [x["default"] for x in rows] == [True, False]
    assert rows[0]["all"]["per_type"]["dark"]["hits"] == 0  # low_light stays uncounted at any value
    shorter = replay.sweep([r], "gaze_enter_s=3,30", VideoRules(), gaps=True)
    assert shorter[0]["own"]["per_type"]["look_away"]["hits"] == 1
    assert shorter[1]["own"]["per_type"]["look_away"]["hits"] == 0  # a 20 s look-away is not 30 s


def test_oep_folder_with_incomplete_and_missing_subjects(tmp_path):
    root = tmp_path / "oep"
    (root / "subject1").mkdir(parents=True)
    make_webm(root / "subject1" / "Yousef1.avi", times(), size=(64, 48), color=color)  # webm bytes under an .avi name
    (root / "subject1" / "gt.txt").write_text("0154\t0214\t1\r\n0020\t0040\t3\r\n")
    (root / "subject10").mkdir()
    (root / "subject10" / "gt.txt").write_text("0010 0020 2\n")
    (root / "subject10" / "x1.avi").write_bytes(b"short")
    size = (root / "subject1" / "Yousef1.avi").stat().st_size
    (root / "files.txt").write_text(f"OEP database/subject1/Yousef1.avi  {size}  2024-01-16 12:38:43.562000\n"
                                    "OEP database/subject10/x1.avi  999  2024-01-16 12:38:43.562000\n")
    results, skipped = replay.run_oep(root, None, fake_models(), tmp_path / "cache", tmp_path / "scratch", log=lambda s: None)
    assert [r.name for r in results] == ["subject1"] and skipped == {"subject10": "webcam download incomplete"}
    r = results[0]
    assert r.group == "actor" and r.gt == [(114.0, 134.0, "1"), (20.0, 40.0, "3")]
    assert r.new.per_type["1"].hits == 1 and r.old.per_type["1"].hits == 1
    out = replay.build_output(results, skipped, {}, {})
    assert out["pooled"]["actor"]["new"]["per_type"]["1"]["total"] == 1 and "real" not in out["pooled"]
    json.dumps(out)  # serialisable: numbers and names only
    text = __import__("evaluation.proctor_video.report", fromlist=["render"]).render(out)
    assert "old (proctor.js port, faithful" in text and "subject1" in text


def test_no_models_and_no_cache_skips_the_subject(tmp_path):
    root = tmp_path / "oep"
    (root / "subject2").mkdir(parents=True)
    (root / "subject2" / "gt.txt").write_text("0010 0020 2\n")
    (root / "subject2" / "a1.avi").write_bytes(b"12345")
    results, skipped = replay.run_oep(root, None, None, None, tmp_path / "s", log=lambda s: None)
    assert results == [] and skipped == {"subject2": "no cached features and no models"}


def test_set_overrides_the_default_rules():
    r = replay.parse_overrides(["phone_k=2", "eye_h_thresh+eye_v_thresh=0.35"])  # the pre-27/11 values
    assert (r.phone_k, r.eye_h_thresh, r.eye_v_thresh, r.gaze_enter_s) == (2, 0.35, 0.35, 5.0)  # the rest: defaults
    assert replay.parse_overrides([]) == VideoRules()
    with pytest.raises(ValueError):
        replay.parse_overrides(["phone_k=1,2"])


def test_set_and_sweep_values_are_checked():
    for bad in ("phone_k=2.7", "face_min_score=0.4", "face_min_score=1.5", "phone_min_score=0.1", "gaze_yaw_deg=-5",
                "gaze_yaw_deg=nan", "low_light_mean=300", "phone_k=1,2.5"):
        with pytest.raises(ValueError):
            replay.parse_sweep(bad)
        with pytest.raises(ValueError):
            replay.parse_overrides([bad])
    assert replay.parse_sweep("face_min_score=0.5,0.8") == (["face_min_score"], [0.5, 0.8])
    assert replay.parse_sweep("phone_k=2.0,3") == (["phone_k"], [2, 3])  # a whole number written as a float is fine
    with pytest.raises(ValueError):
        replay.parse_overrides(["not_a_field=1"])
    with pytest.raises(ValueError):
        replay.parse_overrides(["phone_k=5"])  # k above n: the rules' own check


def test_chance_in_the_output_and_the_report(clip):
    p, labels = clip
    r = replay.run_clip(p, labels, fake_models())
    out = replay.build_output([r], {}, {"gaze_enter_s=3,30": replay.sweep([r], "gaze_enter_s=3,30", gaps=True, chance_n=20)},
                              {"chance_n": 20})
    c = out["pooled"]["all"]["chance"]
    assert set(c) == {"old", "old_blazeface", "new", "new_down"} and c["new"]["n"] == 20
    assert 0 < c["new"]["p_one_sided"] <= 1 and c["new"]["total"] == 4
    assert out["sweeps"]["gaze_enter_s=3,30"][0]["chance"]["n"] == 20
    assert out["videos"][0]["sources_new"]["look_away"] == {"gaze_away": 1}
    assert out["videos"][0]["diff_vs_default"] is None
    text = report.render(out)
    assert "chance level" in text and "P(chance >= real)" in text and "faithful" in text


def test_non_default_rules_list_the_hits_they_lose(clip):
    p, labels = clip
    feats = replay.run_clip(p, labels, fake_models()).feats
    perf = {"video_s": 134.0, "cpu_s": 1.0}
    r = replay.evaluate_video("c", "own", feats, perf, oep.load_labels(labels), replace(VideoRules(), gaze_enter_s=30.0), gaps=True)
    assert r.diff == {"lost": {"look_away:gaze_away": 1}, "gained": {}}
