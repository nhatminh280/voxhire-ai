"""score(): hits, misses, false events, offsets and CPU, on hand-made intervals (no media, no models)."""
import pytest

from evaluation.proctor_video.metrics import (
    Event,
    Metrics,
    honest_spans,
    count_kinds,
    hits_by_kind,
    pool,
    score,
)

GT = [(10.0, 20.0, "1"), (50.0, 54.0, "1"), (100.0, 130.0, "2")]


def ev(kind, a, b, counted=True):
    return Event(kind, a, b, counted)


def test_hits_misses_and_per_type_recall():
    events = [ev("gaze_away", 12.0, 18.0), ev("multiple_faces", 101.0, 103.0)]
    m = score(events, GT, [(0.0, 600.0)])
    assert m.per_type["1"].hits == 1 and m.per_type["1"].total == 2
    assert m.per_type["2"].hits == 1 and m.per_type["2"].total == 1
    assert m.recall("1") == 0.5 and m.recall("2") == 1.0
    assert m.recall() == pytest.approx(2 / 3)  # all types together


def test_tolerance_is_two_seconds_each_side():
    # ends 2.0 s before the interval starts: still a hit; 2.1 s: a miss. Same after the interval's end.
    assert score([ev("x", 5.0, 8.0)], GT[:1], [], tol_s=2.0).per_type["1"].hits == 1
    assert score([ev("x", 5.0, 7.9)], GT[:1], [], tol_s=2.0).per_type["1"].hits == 0
    assert score([ev("x", 22.0, 30.0)], GT[:1], [], tol_s=2.0).per_type["1"].hits == 1
    assert score([ev("x", 22.1, 30.0)], GT[:1], [], tol_s=2.0).per_type["1"].hits == 0


def test_uncounted_events_never_hit_and_are_never_false():
    events = [ev("gaze_down", 12.0, 18.0, counted=False), ev("low_light", 300.0, 400.0, counted=False)]
    m = score(events, GT, [(0.0, 600.0)])
    assert m.per_type["1"].hits == 0 and m.false_events == 0


def test_false_events_outside_gt_per_ten_minutes():
    events = [
        ev("gaze_away", 12.0, 18.0),  # inside gt: a hit, not false
        ev("phone_detected", 200.0, 204.0),  # false
        ev("face_absent", 300.0, 310.0),  # false
        ev("multiple_faces", 21.0, 24.0),  # within 2 s of the end of gt: not false
    ]
    honest = [(0.0, 8.0), (22.0, 48.0), (56.0, 98.0), (132.0, 1200.0)]
    m = score(events, GT, honest)
    assert m.false_events == 2
    assert m.false_by_kind == {"phone_detected": 1, "face_absent": 1}
    assert m.honest_s == pytest.approx(8 + 26 + 42 + 1068)
    assert m.false_per_10min == pytest.approx(2 / (m.honest_s / 600.0))


def test_event_outside_every_honest_span_is_ignored():
    # an event past the end of the video (or in a hole of the honest spans that is not gt) is not counted against the rate
    m = score([ev("face_absent", 900.0, 910.0)], GT, [(0.0, 600.0)])
    assert m.false_events == 0


def test_no_honest_time_gives_no_rate():
    assert score([], GT, []).false_per_10min is None


def test_median_offset_is_signed_and_absolute():
    gt = [(10.0, 20.0, "1"), (40.0, 50.0, "1"), (80.0, 90.0, "1")]
    # starts 3 s late, 1 s early, exactly on time: offsets +3, -1, 0 (earliest matching event's start - gt start)
    events = [ev("gaze_away", 13.0, 19.0), ev("gaze_away", 39.0, 45.0), ev("gaze_away", 80.0, 85.0)]
    m = score(events, gt, [])
    assert m.median_offset_s == 0.0
    assert m.median_abs_offset_s == 1.0
    assert sorted(m.offsets) == [-1.0, 0.0, 3.0]


def test_earliest_matching_event_gives_the_offset():
    m = score([ev("a", 15.0, 16.0), ev("b", 11.0, 12.0)], [(10.0, 20.0, "1")], [])
    assert m.offsets == [1.0]


def test_long_interval_recall_ignores_short_ones():
    # the 4 s interval (50-54) is shorter than the 5 s the old rule needs: tracked apart
    m = score([ev("x", 12.0, 18.0)], GT, [])
    assert m.per_type_long["1"].total == 1 and m.per_type_long["1"].hits == 1
    assert m.per_type["1"].total == 2


def test_cpu_per_video_minute():
    m = score([], GT, [], cpu_s=30.0, video_s=120.0)
    assert m.cpu_s_per_video_min == pytest.approx(15.0)
    assert score([], GT, []).cpu_s_per_video_min is None


def test_honest_spans_are_the_complement_of_padded_gt():
    spans = honest_spans(200.0, [(10.0, 20.0, "1"), (18.0, 30.0, "2"), (190.0, 199.0, "3")], pad_s=2.0)
    assert spans == [(0.0, 8.0), (32.0, 188.0)]
    assert honest_spans(100.0, [], pad_s=2.0) == [(0.0, 100.0)]
    assert honest_spans(100.0, [(0.0, 100.0, "1")], pad_s=2.0) == []


def test_pool_adds_counts_and_joins_offsets():
    a = score([ev("x", 12.0, 18.0)], [(10.0, 20.0, "1")], [(0.0, 600.0)], cpu_s=6.0, video_s=60.0)
    b = score([ev("y", 30.0, 31.0)], [(10.0, 20.0, "1")], [(0.0, 600.0)], cpu_s=6.0, video_s=60.0)
    p = pool([a, b])
    assert p.per_type["1"].hits == 1 and p.per_type["1"].total == 2
    assert p.false_events == 1 and p.honest_s == 1200.0
    assert p.false_per_10min == pytest.approx(0.5)
    assert p.cpu_s_per_video_min == pytest.approx(6.0)
    assert isinstance(pool([]), Metrics)


def test_hits_by_kind_includes_uncounted_events():
    events = [ev("gaze_down", 12.0, 18.0, counted=False), ev("gaze_away", 14.0, 15.0), ev("x", 200.0, 201.0)]
    table = hits_by_kind(events, GT)
    assert table["1"]["gaze_down"] == 1 and table["1"]["gaze_away"] == 1
    assert table["2"] == {} and table["1"].get("x", 0) == 0


def test_what_if_counting_a_kind_needs_confidence():
    events = [Event("gaze_down", 12.0, 18.0, False, 0.8), Event("gaze_down", 52.0, 53.0, False, 0.3),
              Event("low_light", 100.0, 110.0, False, 1.0)]
    base = score(events, GT, [(0.0, 600.0)])
    assert base.per_type["1"].hits == 0
    m = score(count_kinds(events, ["gaze_down"]), GT, [(0.0, 600.0)])
    assert m.per_type["1"].hits == 1 and m.per_type["2"].hits == 0  # only the confident one counts; low_light was not asked for
