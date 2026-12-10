"""Interval and frame scoring of the system evaluation on hand-made events."""
from types import SimpleNamespace

from evaluation.proctor_video.metrics import Event
from evaluation.proctor_video.system_eval import _prf, dedupe, frame_counts, interval_counts

GT = [(10.0, 20.0, 1), (50.0, 55.0, 2)]


def test_interval_counts_hits_events_and_types():
    evs = [Event("gaze_away", 21.0, 25.0), Event("phone_detected", 100.0, 103.0)]  # 1 s after the first interval: a hit
    c = interval_counts(evs, GT)
    assert (c["events"], c["hit_events"], c["hits"], c["intervals"]) == (2, 1, 1, 2)
    assert c["by_type"] == {"1": [1, 1], "2": [0, 1]}


def test_frame_counts_cover_every_frame_once():
    feats = [SimpleNamespace(ts=t) for t in (5.0, 12.0, 18.0, 30.0, 52.0)]
    c = frame_counts([Event("gaze_away", 11.0, 30.0)], GT, feats)
    assert c == {"tp": 2, "fp": 1, "fn": 1, "tn": 1}


def test_prf_handles_empty_predictions():
    assert _prf(0, 0, 0, 5) == {"precision": None, "recall": 0.0, "f1": None}
    assert _prf(3, 4, 2, 4) == {"precision": 0.75, "recall": 0.5, "f1": 0.6}


def test_a_server_mark_repeating_a_browser_mark_is_dropped():
    browser = {"gaze_away": [Event("gaze_away", 10.0, 20.0)]}
    server = [Event("gaze_away", 21.5, 30.0), Event("gaze_away", 40.0, 45.0), Event("phone_detected", 12.0, 15.0)]
    assert [(e.kind, e.start) for e in dedupe(server, browser)] == [("gaze_away", 40.0), ("phone_detected", 12.0)]
