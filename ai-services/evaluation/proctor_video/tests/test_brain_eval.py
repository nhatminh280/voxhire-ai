"""brain_eval: segments, labels, the events as the backend stores them, the request, chance, extrapolation and the CLI, on
synthetic data (no OEP, no models)."""
import dataclasses
import gzip
import json

import pytest

from app.proctor.video.features import FrameFeatures
from app.proctor.video.rules import ServerEvent
from evaluation.proctor_video import brain_eval as be
from evaluation.proctor_video import replay


def server(kind, start, end, counted=True, **details):
    return ServerEvent(kind=kind, start_ts=start, end_ts=end, confidence=0.9, counted=counted, details=details)


def video(name="subject1", group="actor", video_s=600.0, gt=(), oa=(), interview=None):
    ev = be.risk_events(name, oa)
    return be.VideoData(name, group, video_s, list(gt), {"oa": ev, "interview": ev if interview is None else be.risk_events(name, interview)})


# ---- segments and labels

def test_cut_segments_absorbs_a_short_tail_and_keeps_a_long_one():
    assert be.cut_segments(1537.0, 600.0) == [(0.0, 600.0), (600.0, 1200.0), (1200.0, 1537.0)]  # 337 s >= half
    assert be.cut_segments(864.0, 600.0) == [(0.0, 600.0 + 264.0)]  # 264 s < half: absorbed, never dropped
    assert be.cut_segments(200.0, 600.0) == [(0.0, 200.0)]
    assert be.cut_segments(0.0, 600.0) == []


def test_label_needs_the_minimum_overlap():
    gt = [(100.0, 104.9, "2"), (300.0, 310.0, "2")]
    assert be.label(0, 200, gt) == "clean"  # 4.9 s overlap
    assert be.label(0, 305, gt) == "cheating"  # 5 s of the second interval
    assert be.label(0, 304.9, gt) == "clean"
    assert be.label(150, 250, gt) == "clean"


# ---- events as the backend stores them

def test_risk_events_are_server_unreviewed_and_keep_only_whitelisted_details():
    out = be.risk_events("subject1", [server("phone_detected", 10.0, 13.0, score=0.8, thumb="x.jpg", secret="no"),
                                      server("face_absent", 20.0, 30.0, counted=False, provisional=True)])
    p, f = out
    assert (p.source, p.review_status, p.counted, p.kind) == ("server", "unreviewed", True, "phone_detected")
    assert p.severity == "high" and f.severity == "medium"
    assert p.details == {"source": "server"}  # confidence, server_counted, score, thumb, secret: none is whitelisted
    assert f.counted is False


def test_risk_event_ids_are_unique_for_the_same_kind_and_moment():
    out = be.risk_events("s", [server("gaze_away", 5.01, 9.0), server("gaze_away", 5.04, 9.0)])
    assert len({e.id for e in out}) == 2


def test_shift_wraps_and_keeps_the_length():
    e = be.risk_events("s", [server("gaze_away", 95.0, 99.0)])
    out = be.shift_risk_events(e, 100.0, 10.0)[0]
    assert (out.started_at, out.ended_at - out.started_at) == (5.0, 4.0)
    assert e[0].started_at == 95.0  # the original is untouched


# ---- features

def feat(ts, phone=0.9):
    return FrameFeatures(ts=ts, brightness=120.0, faces=[], yaw=0.0, pitch=0.0, eye_h=0.0, eye_v=0.0, phone_score=phone,
                         diff_prev=1.0)


def test_thin_phone_keeps_every_fourth_score():
    out = be.thin_phone([feat(i * 0.25) for i in range(9)])
    assert [f.phone_score for f in out] == [0.9, None, None, None, 0.9, None, None, None, 0.9]


def write_cache(path, n, phone_every=1, fps=4.0, version=replay.CACHE_VERSION):
    rows = [dataclasses.asdict(feat(i * 0.25)) for i in range(n)]
    with gzip.open(path, "wt") as fh:
        json.dump({"version": version, "meta": {"video": "x.avi", "fps": fps, "phone_every": phone_every, "face_floor": 0.5},
                   "perf": {"video_s": n * 0.25}, "features": rows}, fh)


def test_load_dense_accepts_a_dense_cache_and_rejects_others(tmp_path):
    write_cache(tmp_path / "a.json.gz", 8)
    feats, perf = be.load_dense(tmp_path / "a.json.gz")
    assert len(feats) == 8 and perf["video_s"] == 2.0
    write_cache(tmp_path / "b.json.gz", 8, phone_every=4)
    with pytest.raises(ValueError, match="dense"):
        be.load_dense(tmp_path / "b.json.gz")
    write_cache(tmp_path / "c.json.gz", 8, version=99)
    with pytest.raises(ValueError, match="version"):
        be.load_dense(tmp_path / "c.json.gz")


# ---- the request and the brain

def test_a_segment_without_events_is_low_with_complete_coverage():
    (r,) = be.assess_segments("oa", [], [(0.0, 600.0)])
    # every REQUIRED detector ran (face, focus, recording); the marker itself lists only "usb", which never blocks a level
    assert r.level == "low" and r.coverage.checked == ["face", "focus", "recording"] and r.coverage.not_checked == ["usb"]


def test_two_counted_phones_in_the_segment_make_high_one_makes_medium():
    two = be.risk_events("s", [server("phone_detected", 10, 13), server("phone_detected", 100, 103)])
    (r,) = be.assess_segments("oa", two, [(0.0, 600.0)])
    assert r.level == "high" and [f.rule for f in r.findings] == ["R1"]
    (r,) = be.assess_segments("oa", two[:1], [(0.0, 600.0)])
    assert r.level == "medium"


def test_an_event_belongs_to_the_segment_its_start_is_in():
    ev = be.risk_events("s", [server("phone_detected", 590, 650), server("phone_detected", 610, 613)])
    a, b = be.assess_segments("oa", ev, [(0.0, 600.0), (600.0, 1200.0)])
    assert (a.level, b.level) == ("medium", "medium")  # one each, not two in the first


def test_uncounted_events_never_count_and_gaze_down_sustained_counts_only_in_the_interview_phase():
    v = video(video_s=600.0, oa=[server("gaze_down_sustained", 10.0 * i, 10.0 * i + 4, counted=False) for i in range(4)],
              interview=[server("gaze_down_sustained", 10.0 * i, 10.0 * i + 4, counted=True) for i in range(4)])
    (oa,) = be.assess_segments("oa", v.events["oa"], [(0.0, 600.0)])
    (iv,) = be.assess_segments("interview", v.events["interview"], [(0.0, 600.0)])
    assert (oa.level, iv.level) == ("low", "medium")


def test_high_sources_name_the_rule_and_the_event_kinds():
    ev = be.risk_events("s", [server("phone_detected", 10, 13), server("phone_detected", 100, 103)])
    (r,) = be.assess_segments("oa", ev, [(0.0, 600.0)])
    assert be.high_sources(r, ev) == ["R1:phone_detected"]
    assert be.high_sources(r, ev, "medium") == []


# ---- summary

def rows():
    return [
        {"label": "clean", "level": "low", "high_sources": [], "medium_sources": []},
        {"label": "clean", "level": "high", "high_sources": ["R1:phone_detected"], "medium_sources": []},
        {"label": "clean", "level": "medium", "high_sources": [], "medium_sources": ["R1:multiple_faces"]},
        {"label": "cheating", "level": "medium", "high_sources": [], "medium_sources": []},
        {"label": "cheating", "level": "low", "high_sources": [], "medium_sources": []},
    ]


def test_summarize_rates_and_rules():
    s = be.summarize(rows())
    assert s["false_high"] == {"hits": 1, "total": 3, "rate": 0.333}
    assert s["medium_or_high_on_clean"]["hits"] == 2
    assert s["medium_or_high_on_cheating"] == {"hits": 1, "total": 2, "rate": 0.5}
    assert s["false_high_rules"] == {"R1:phone_detected": 1}
    assert s["medium_on_clean_rules"] == {"R1:multiple_faces": 1}


def test_summarize_with_no_clean_segment_has_no_rate():
    s = be.summarize([r for r in rows() if r["label"] == "cheating"])
    assert s["false_high"] == {"hits": 0, "total": 0, "rate": None}


# ---- chance

def test_chance_is_deterministic_and_counts_are_consistent():
    v = video(video_s=1200.0, gt=[(100.0, 200.0, "2")],
              oa=[server("phone_detected", 150, 153), server("phone_detected", 160, 163)])
    a = be.chance_test([v], "oa", 300.0, n=20, seed=3)
    assert a == be.chance_test([v], "oa", 300.0, n=20, seed=3)
    assert set(a) == set(be.CHANCE_MEASURES)
    assert a["cheating_high"]["actual"] == 1 and a["clean_high"]["actual"] == 0
    assert all(x["n"] == 20 and 0 < x["p_one_sided"] <= 1 for x in a.values())
    # two events 10 s apart stay together (the shift moves them as one) but not in the labelled segment: high is rare
    assert a["cheating_high"]["chance_median"] <= 1


# ---- honest-time extrapolation

def test_poisson_at_least():
    assert be.poisson_at_least(0.0, 1) == 0.0
    assert be.poisson_at_least(1.0, 1) == pytest.approx(0.6321, abs=1e-4)
    assert be.poisson_at_least(1.0, 2) == pytest.approx(0.2642, abs=1e-4)


def test_honest_false_counts_only_events_away_from_the_labels():
    v = video(video_s=1000.0, gt=[(400.0, 500.0, "2")],
              oa=[server("phone_detected", 100, 103), server("phone_detected", 450, 453), server("gaze_away", 700, 710),
                  server("phone_detected", 900, 903, counted=False)])
    out = be.honest_false([v])
    assert out["false_by_kind"] == {"gaze_away": 1, "phone_detected": 1}
    assert out["per_video"]["subject1"]["false_at_s"] == [100]
    assert out["honest_s"] == pytest.approx(1000 - 104 - 0.0, abs=1.0)  # 100 s of label + 2 s pad each side
    assert out["false_phone_per_honest_min"] == pytest.approx(1 / (out["honest_s"] / 60), abs=1e-3)
    p30 = out["poisson_honest_session"]["30"]
    assert p30["p_phone_high"] < p30["p_phone_high_scattered"] < p30["p_phone_medium_or_high"]


def test_poisson_burst_is_a_seeded_simulation_between_zero_and_the_unrestricted_probability():
    assert be.poisson_burst(0.0, 1800.0, 300.0) == 0.0
    a = be.poisson_burst(1 / 600.0, 1800.0, 300.0, n=2000)
    assert a == be.poisson_burst(1 / 600.0, 1800.0, 300.0, n=2000)
    assert 0 < a < be.poisson_at_least(3.0, 2)
    assert be.poisson_burst(1 / 600.0, 1800.0, 1800.0, n=4000) == pytest.approx(be.poisson_at_least(3.0, 2), abs=0.03)


# ---- the CLI

def test_main_runs_on_a_synthetic_cache_and_writes_numbers_only(tmp_path, capsys):
    root = tmp_path / "oep"
    (root / "subject1").mkdir(parents=True)
    (root / "subject1" / "gt.txt").write_text("0010\t0030\t2\r\n")
    cache = tmp_path / "cache"
    cache.mkdir()
    write_cache(cache / "subject1.json.gz", 2000)  # 500 s
    out = tmp_path / "out.json"
    rc = be.main(["--oep", str(root), "--cache", str(cache), "--subjects", "1", "--seg", "300,100", "--chance-n", "5",
                  "--out", str(out)])
    assert rc == 0
    data = json.loads(out.read_text())
    assert set(data["configs"]) == {"oa_300", "oa_100", "interview_300", "interview_100"}
    assert data["configs"]["oa_100"]["groups"]["all"]["clean"]["n"] + data["configs"]["oa_100"]["groups"]["all"]["cheating"]["n"] == 5
    assert "caveats" in data and "oa_300" in capsys.readouterr().out
    # no path, no frames, no media in the file
    assert str(tmp_path) not in out.read_text()


def test_main_stops_when_the_cache_is_not_dense(tmp_path, capsys):
    root = tmp_path / "oep"
    (root / "subject1").mkdir(parents=True)
    (root / "subject1" / "gt.txt").write_text("0010\t0030\t2\n")
    cache = tmp_path / "cache"
    cache.mkdir()
    write_cache(cache / "subject1.json.gz", 40, phone_every=4)
    assert be.main(["--oep", str(root), "--cache", str(cache), "--subjects", "1"]) == 2
    assert "cannot use the cache" in capsys.readouterr().err


def test_main_reads_two_cache_directories_and_records_the_set_values(tmp_path):
    root = tmp_path / "oep"
    for n in (1, 4):
        (root / f"subject{n}").mkdir(parents=True)
        (root / f"subject{n}" / "gt.txt").write_text("0010\t0030\t2\n")
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    write_cache(a / "subject1.json.gz", 2000)
    write_cache(b / "subject4.json.gz", 2000)
    out = tmp_path / "out.json"
    rc = be.main(["--oep", str(root), "--cache", str(a), "--cache", str(b), "--seg", "300", "--chance-n", "3",
                  "--set", "phone_k=2", "--out", str(out)])
    assert rc == 0
    data = json.loads(out.read_text())
    assert set(data["videos"]) == {"subject1", "subject4"}
    assert data["args"]["rules"].endswith("with phone_k=2")
    assert data["caveats"][0].startswith("2 videos (2 actors, 0 real students)") and "phone_k=2" in data["caveats"][1]


def test_main_rejects_a_bad_set_value(tmp_path, capsys):
    root = tmp_path / "oep"
    (root / "subject1").mkdir(parents=True)
    (root / "subject1" / "gt.txt").write_text("0010\t0030\t2\n")
    cache = tmp_path / "cache"
    cache.mkdir()
    write_cache(cache / "subject1.json.gz", 40)
    assert be.main(["--oep", str(root), "--cache", str(cache), "--set", "phone_k=9"]) == 2
    assert "cannot use the cache" in capsys.readouterr().err
