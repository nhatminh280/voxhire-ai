"""The proctor.js vision rules ported to Python: same thresholds, same timers, on hand-made features."""
import pytest

from app.proctor.video.features import FaceBox, FrameFeatures
from evaluation.proctor_video.baseline import OldRules, detect_old

FACE = FaceBox(0.4, 0.3, 0.2, 0.3, 0.9)


def feat(ts, faces=1, yaw=0.0, pitch=0.0, score=0.9):
    boxes = [FaceBox(0.4 + 0.3 * i, 0.3, 0.2, 0.3, score) for i in range(faces)]
    return FrameFeatures(ts=ts, brightness=100.0, faces=boxes, yaw=yaw if faces else None, pitch=pitch if faces else None,
                         eye_h=0.0, eye_v=0.0, phone_score=None, diff_prev=5.0)


def run(spec, **kw):
    """spec: list of (seconds, dict(feat kwargs)); 4 fps from ts = 0."""
    out, t = [], 0.0
    for secs, k in spec:
        for _ in range(int(secs * 4)):
            out.append(feat(t, **k))
            t += 0.25
    return detect_old(out, **kw)


def kinds(events):
    return [(e.kind, round(e.start, 2), round(e.end, 2)) for e in events]


def test_head_turn_needs_five_seconds():
    # yaw 29 deg from a straight baseline (> 28). The timer is first off frame -> now >= 5 s, so 20 frames (4.75 s
    # apart) are no event and 21 frames are one; it ends at the first frame back in range
    assert run([(5, {}), (5.0, {"yaw": 29.0}), (5, {})]) == []
    ev = run([(5, {}), (5.25, {"yaw": 29.0}), (5, {})])
    assert kinds(ev) == [("gaze_away", 5.0, 10.25)]


def test_limits_are_strict_28_and_22():
    assert run([(5, {}), (8, {"yaw": 28.0}), (3, {})]) == []
    assert run([(5, {}), (8, {"pitch": 22.0}), (3, {})]) == []
    assert kinds(run([(5, {}), (8, {"pitch": -22.5}), (3, {})]))[0][0] == "gaze_away"


def test_baseline_is_the_mean_of_the_first_three_seconds():
    # the candidate sits turned 20 deg from the first frame on: that is "straight", so 40 deg is only 20 off
    assert run([(8, {"yaw": 20.0}), (8, {"yaw": 40.0}), (3, {})]) == []
    assert kinds(run([(8, {"yaw": 20.0}), (8, {"yaw": 50.0}), (3, {})]))[0][0] == "gaze_away"


def test_no_face_for_five_seconds_is_gaze_away():
    ev = run([(5, {}), (6, {"faces": 0}), (3, {})])
    assert kinds(ev) == [("gaze_away", 5.0, 11.0)]


def test_one_good_frame_resets_the_five_second_timer():
    spec = [(5, {})]
    for _ in range(3):
        spec += [(4.5, {"yaw": 40.0}), (0.25, {})]  # a single frame back in range every 4.5 s
    spec += [(3, {})]
    assert run(spec) == []


def test_end_needs_one_second_back_in_range_and_ends_at_the_start_of_it():
    # back in range for 0.75 s only: the episode stays open, ends later at the second return
    ev = run([(5, {}), (6, {"yaw": 40.0}), (0.75, {}), (2, {"yaw": 40.0}), (3, {})])
    assert kinds(ev) == [("gaze_away", 5.0, 13.75)]


def test_two_faces_for_two_seconds():
    assert run([(5, {}), (2.0, {"faces": 2}), (5, {})]) == []  # 8 frames span 1.75 s
    ev = run([(5, {}), (2.25, {"faces": 2}), (5, {})])
    assert kinds(ev) == [("multiple_faces", 5.0, 7.25)]


def test_faces_below_detection_confidence_half_do_not_count():
    assert run([(5, {}), (4, {"faces": 2, "score": 0.45}), (5, {})]) == []


def test_strict_profile_is_three_seconds_and_one_and_a_half():
    assert kinds(run([(5, {}), (3.25, {"yaw": 40.0}), (3, {})], profile="strict"))[0][0] == "gaze_away"
    assert kinds(run([(5, {}), (1.75, {"faces": 2}), (3, {})], profile="strict"))[0][0] == "multiple_faces"
    assert run([(5, {}), (3.25, {"yaw": 40.0}), (3, {})]) == []


def test_open_episode_ends_at_the_last_frame():
    ev = run([(5, {}), (7, {"yaw": 40.0})])
    assert len(ev) == 1 and ev[0].end >= 11.5


def test_no_face_follows_the_landmarker_not_the_detector():
    # for 6.25 s the detector sees a face but the landmarker finds none (no pose): the browser's n is 0, so it is away
    def lost(ts):
        return FrameFeatures(**{**feat(ts).__dict__, "yaw": None, "pitch": None})
    frames = [feat(i * 0.25) for i in range(20)] + [lost(5.0 + i * 0.25) for i in range(25)]
    frames += [feat(11.25 + i * 0.25) for i in range(8)]
    assert [e.kind for e in detect_old(frames)] == ["gaze_away"]
    assert detect_old(frames, presence="blazeface") == []  # the first port: the detector's face made it "present"
    with pytest.raises(ValueError):
        detect_old(frames, presence="nope")


def test_rules_are_the_proctor_js_numbers():
    r = OldRules()
    assert (r.yaw_deg, r.pitch_deg, r.calibrate_s, r.exit_s) == (28.0, 22.0, 3.0, 1.0)
    assert (r.gaze_s, r.faces_s) == (5.0, 2.0) and r.min_detection_confidence == 0.5
