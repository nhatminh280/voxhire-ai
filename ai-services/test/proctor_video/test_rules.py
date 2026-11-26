"""Rules: synthetic feature streams at 4 fps in, server events out. No media, no models."""
from dataclasses import replace

import pytest

from app.proctor.video.features import FaceBox, FrameFeatures
from app.proctor.video.rules import ServerEvent, VideoRules, detect

DT = 0.25  # 4 fps
MAIN = FaceBox(0.35, 0.25, 0.30, 0.40, 0.95)
SECOND = FaceBox(0.75, 0.30, 0.15, 0.20, 0.90)
_KEEP = object()


class Stream:
    """Builds a feature stream; `add(seconds, **overrides)` appends seconds * 4 frames (so 3 s = 12 frames)."""

    def __init__(self):
        self.frames: list[FrameFeatures] = []
        self.t = 0.0

    def add(self, seconds, *, faces=_KEEP, **kw):
        base = dict(brightness=120.0, yaw=0.0, pitch=0.0, eye_h=0.0, eye_v=0.0, phone_score=None, diff_prev=5.0)
        base["faces"] = [MAIN] if faces is _KEEP else faces
        base.update(kw)
        for _ in range(int(round(seconds / DT))):
            self.frames.append(FrameFeatures(ts=self.t, **base))
            self.t += DT
        return self

    def warm(self, seconds=60.0):
        """A candidate sitting straight: used to fix the gaze baseline."""
        return self.add(seconds)


def kinds(events):
    return [e.kind for e in events]


def only(events, kind):
    found = [e for e in events if e.kind == kind]
    assert len(found) == 1, f"{kind}: expected one event, got {kinds(events)}"
    return found[0]


# ---------- multiple_faces ----------

def test_two_faces_2s():
    s = Stream().warm().add(2.0, faces=[MAIN, SECOND]).add(2.0)
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.counted and ev.details["static"] is False
    assert ev.start_ts == pytest.approx(60.0) and ev.end_ts == pytest.approx(61.75)
    assert 0.85 <= ev.confidence <= 0.95  # all frames hit x second face score 0.90


def test_two_faces_under_2s_is_nothing():
    s = Stream().warm().add(1.75, faces=[MAIN, SECOND]).add(2.0)
    assert "multiple_faces" not in kinds(detect(s.frames))


def test_small_second_face_ignored():
    tiny = FaceBox(0.8, 0.3, 0.04, 0.05, 0.95)
    s = Stream().warm().add(10.0, faces=[MAIN, tiny])
    assert "multiple_faces" not in kinds(detect(s.frames))


def test_low_score_second_face_ignored():
    weak = FaceBox(0.8, 0.3, 0.15, 0.2, 0.55)
    s = Stream().warm().add(10.0, faces=[MAIN, weak])
    assert "multiple_faces" not in kinds(detect(s.frames))


def test_one_dropped_frame_does_not_split_multiple_faces():
    s = Stream().warm().add(1.5, faces=[MAIN, SECOND]).add(0.25).add(1.5, faces=[MAIN, SECOND]).add(2.0)
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.start_ts == pytest.approx(60.0) and ev.end_ts == pytest.approx(63.0)


def test_static_second_face():
    s = Stream().warm().add(40.0, faces=[MAIN, SECOND]).add(2.0)
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.details["static"] is True and ev.counted is False
    assert ev.confidence < 0.5  # "low confidence" in the spec


def test_moving_second_face_is_not_static():
    s = Stream().warm()
    for i in range(40):  # 40 s, the second face drifts 6 % of the frame
        x = 0.70 + 0.06 * (i % 2)
        s.add(1.0, faces=[MAIN, FaceBox(x, 0.30, 0.15, 0.20, 0.90)])
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.details["static"] is False and ev.counted is True


def test_second_face_still_but_event_shorter_than_30s_is_not_static():
    s = Stream().warm().add(20.0, faces=[MAIN, SECOND]).add(2.0)
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.details["static"] is False and ev.counted is True


# ---------- phone_detected ----------

def phone_stream(scores):
    s = Stream().warm(8.0)
    for sc in scores:
        s.add(DT, phone_score=sc)
        s.add(0.75)  # three frames the detector skipped (phone_score None)
    return s.add(2.0)


def test_phone_k_of_n():
    ev = only(detect(phone_stream([0.6, 0.6, 0.2]).frames), "phone_detected")
    assert ev.counted
    assert ev.start_ts == pytest.approx(8.0) and ev.end_ts == pytest.approx(9.0)
    assert ev.confidence == pytest.approx(0.6)
    assert ev.details["peak_score"] == pytest.approx(0.6)
    assert "phone_detected" not in kinds(detect(phone_stream([0.6, 0.2, 0.2]).frames))


def test_phone_skipped_frames_do_not_count():
    # A single detection with the rest None is one hit in the window, not two.
    assert "phone_detected" not in kinds(detect(phone_stream([0.9]).frames))


def test_phone_flicker_stays_one_event_and_ends_at_last_hit():
    ev = only(detect(phone_stream([0.7, 0.2, 0.7, 0.7, 0.2, 0.2, 0.2]).frames), "phone_detected")
    assert ev.start_ts == pytest.approx(8.0) and ev.end_ts == pytest.approx(8.0 + 3.0)


def test_phone_two_separate_sightings_are_two_events():
    ev = [e for e in detect(phone_stream([0.7, 0.7, 0.1, 0.1, 0.1, 0.7, 0.7]).frames) if e.kind == "phone_detected"]
    assert len(ev) == 2


def test_phone_low_score_below_threshold_ignored():
    assert "phone_detected" not in kinds(detect(phone_stream([0.45, 0.45, 0.45]).frames))


# ---------- gaze ----------

def test_gaze_hysteresis():
    s = Stream().warm().add(3.0, yaw=40.0).add(0.25).add(3.0, yaw=40.0).add(2.0)
    ev = only(detect(s.frames), "gaze_away")
    assert ev.start_ts == pytest.approx(60.0)
    assert ev.end_ts == pytest.approx(66.0)
    assert ev.counted and ev.details["direction"] == "right"


def test_gaze_blip_of_one_second_splits_into_two_events():
    s = Stream().warm().add(3.0, yaw=40.0).add(1.0).add(3.0, yaw=40.0).add(2.0)
    assert kinds(detect(s.frames)).count("gaze_away") == 2


def test_gaze_shorter_than_enter_is_nothing():
    s = Stream().warm().add(2.75, yaw=40.0).add(5.0)
    assert "gaze_away" not in kinds(detect(s.frames))


def test_gaze_eyes_only():
    s = Stream().warm().add(4.0, eye_h=0.6).add(2.0)
    ev = only(detect(s.frames), "gaze_away")
    assert ev.counted and ev.details["direction"] == "right"


def test_gaze_eyes_left():
    s = Stream().warm().add(4.0, eye_h=-0.6).add(2.0)
    assert only(detect(s.frames), "gaze_away").details["direction"] == "left"


def test_gaze_up_by_eyes():
    s = Stream().warm().add(4.0, eye_v=0.6).add(2.0)
    ev = only(detect(s.frames), "gaze_away")
    assert ev.details["direction"] == "up" and ev.counted


def test_gaze_down_not_counted():
    # Pitch is positive UP (Task 1), so looking down is a negative pitch (the plan's "+30" used the other sign).
    s = Stream().warm().add(5.0, pitch=-30.0).add(2.0)
    ev = only(detect(s.frames), "gaze_down")
    assert ev.counted is False and ev.details["direction"] == "down"
    assert "gaze_away" not in kinds(detect(s.frames))


def test_gaze_down_by_eyes_not_counted():
    s = Stream().warm().add(5.0, eye_v=-0.6).add(2.0)
    assert only(detect(s.frames), "gaze_down").counted is False


def test_pitch_up_30_is_gaze_away():
    s = Stream().warm().add(5.0, pitch=30.0).add(2.0)
    ev = only(detect(s.frames), "gaze_away")
    assert ev.details["direction"] == "up" and ev.counted


def test_mirror_symmetry():
    left = detect(Stream().warm().add(4.0, yaw=-35.0).add(2.0).frames)
    right = detect(Stream().warm().add(4.0, yaw=35.0).add(2.0).frames)
    assert kinds(left) == kinds(right) == ["gaze_away"]
    assert left[0].confidence == pytest.approx(right[0].confidence)
    assert left[0].counted == right[0].counted
    assert (left[0].start_ts, left[0].end_ts) == (right[0].start_ts, right[0].end_ts)
    assert left[0].details["direction"] == "left" and right[0].details["direction"] == "right"


def test_baseline_offset():
    # Camera sits high: the candidate's straight-ahead pose is pitch +25 (beyond the 22 degree threshold on its own).
    s = Stream().add(70.0, pitch=25.0).add(5.0, pitch=26.0)
    assert kinds(detect(s.frames)) == []
    # ... and a real 30 degree move from that baseline is still caught.
    s = Stream().add(70.0, pitch=25.0).add(4.0, pitch=55.0).add(2.0, pitch=25.0)
    assert only(detect(s.frames), "gaze_away").details["direction"] == "up"


def test_baseline_offset_small():
    s = Stream().add(70.0, pitch=15.0, yaw=-8.0).add(5.0, pitch=15.0, yaw=-8.0)
    assert kinds(detect(s.frames)) == []


def test_gaze_in_first_minute_is_found_after_baseline():
    # Looks away at 20 s, before the 60 s baseline is complete: the buffered frames are checked once it is known.
    s = Stream().add(20.0).add(4.0, yaw=40.0).add(60.0)
    ev = only(detect(s.frames), "gaze_away")
    assert ev.start_ts == pytest.approx(20.0)


def test_baseline_is_a_median_not_a_mean():
    # 70 % of the first minute straight, 30 % turned away: the median stays straight, so the turn is an event.
    s = Stream().add(42.0).add(18.0, yaw=40.0).add(10.0).add(1.0)
    ev = only(detect(s.frames), "gaze_away")
    assert ev.start_ts == pytest.approx(42.0)


def test_short_stream_without_enough_face_time_uses_zero_baseline():
    s = Stream().add(2.0).add(4.0, yaw=40.0).add(1.0)  # 7 s in total, below gaze_baseline_min_s
    ev = only(detect(s.frames), "gaze_away")
    assert ev.details["baseline"] == "default"


def test_gaze_unknown_when_face_lost_does_not_extend():
    s = Stream().warm().add(2.0, yaw=40.0).add(2.0, faces=[], yaw=None, pitch=None, eye_h=None, eye_v=None).add(2.0)
    assert "gaze_away" not in kinds(detect(s.frames))


def test_gaze_confidence_is_hit_fraction_and_low_confidence_is_not_counted():
    s = Stream().warm()
    for _ in range(8):  # hit, miss, miss, ...: gaps of 0.5 s never reach the 1 s exit
        s.add(DT, yaw=40.0).add(0.5)
    s.add(3.0)
    ev = only(detect(s.frames), "gaze_away")
    assert ev.confidence == pytest.approx(1 / 3, abs=0.05)
    assert ev.counted is False


# ---------- face_absent / low_light ----------

def test_low_light_vs_absent():
    gone = dict(faces=[], yaw=None, pitch=None, eye_h=None, eye_v=None)
    dark = Stream().warm().add(6.0, brightness=15.0, **gone).add(2.0)
    ev = detect(dark.frames)
    assert kinds(ev) == ["low_light"] and ev[0].counted is False
    bright = Stream().warm().add(6.0, brightness=130.0, **gone).add(2.0)
    ev = detect(bright.frames)
    assert kinds(ev) == ["face_absent"] and ev[0].counted is True
    assert ev[0].start_ts == pytest.approx(60.0)


def test_absent_shorter_than_5s_is_nothing():
    gone = dict(faces=[], yaw=None, pitch=None, eye_h=None, eye_v=None)
    s = Stream().warm().add(4.75, **gone).add(2.0)
    assert kinds(detect(s.frames)) == []


def test_absent_ends_when_face_returns_for_half_a_second():
    gone = dict(faces=[], yaw=None, pitch=None, eye_h=None, eye_v=None)
    s = Stream().warm().add(3.0, **gone).add(0.5).add(3.0, **gone).add(2.0)
    assert kinds(detect(s.frames)) == []


def test_face_from_landmarker_only_counts_as_present():
    s = Stream().warm().add(8.0, faces=[])  # detector misses, but the landmarker still has a pose
    assert "face_absent" not in kinds(detect(s.frames))


# ---------- video_frozen ----------

def test_frozen():
    s = Stream().warm().add(11.0, diff_prev=0.0).add(2.0)
    ev = only(detect(s.frames), "video_frozen")
    assert ev.counted and ev.start_ts == pytest.approx(60.0)


def test_frozen_needs_10s():
    s = Stream().warm().add(9.75, diff_prev=0.0).add(2.0)
    assert "video_frozen" not in kinds(detect(s.frames))


def test_frozen_none_diff_does_not_count():
    s = Stream().warm().add(30.0, diff_prev=None)
    assert "video_frozen" not in kinds(detect(s.frames))


def test_frozen_first_frame_zero_is_not_evidence():
    s = Stream().add(0.25, diff_prev=0.0).add(20.0)  # the first frame always has diff 0.0
    assert "video_frozen" not in kinds(detect(s.frames))


def test_noisy_video_is_not_frozen():
    s = Stream().warm().add(30.0, diff_prev=1.5)
    assert "video_frozen" not in kinds(detect(s.frames))


# ---------- general ----------

def test_thumb_ts_are_start_middle_end():
    s = Stream().warm().add(8.0, yaw=40.0).add(2.0)
    ev = only(detect(s.frames), "gaze_away")
    start, mid, end = ev.thumb_ts
    assert start == ev.start_ts and end == ev.end_ts and start < mid < end
    assert mid == pytest.approx((start + end) / 2, abs=DT)


def test_clean_session_has_no_events():
    assert detect(Stream().warm(300.0).frames) == []


def test_empty_stream():
    assert detect([]) == []


def test_events_sorted_and_typed():
    s = Stream().warm().add(4.0, yaw=40.0).add(2.0).add(3.0, faces=[MAIN, SECOND]).add(2.0)
    ev = detect(s.frames)
    assert [e.start_ts for e in ev] == sorted(e.start_ts for e in ev)
    assert all(isinstance(e, ServerEvent) and 0.0 <= e.confidence <= 1.0 and len(e.thumb_ts) == 3 for e in ev)


def test_timestamp_gap_ends_the_episode():
    # 40 s with no frames (a recording gap, handled elsewhere): the two looks are two events, not one long one.
    s = Stream().warm().add(3.0, yaw=40.0)
    s.t += 40.0
    s.add(3.0, yaw=40.0).add(2.0)
    assert kinds(detect(s.frames)).count("gaze_away") == 2


def test_accepts_a_generator():
    s = Stream().warm().add(4.0, yaw=40.0).add(2.0)
    assert kinds(detect(f for f in s.frames)) == ["gaze_away"]


def test_rules_are_tunable_and_frozen():
    r = VideoRules()
    assert (r.face_min_h, r.face_min_score, r.multi_face_min_s, r.static_face_s, r.static_face_move) == (
        0.08, 0.6, 2.0, 30.0, 0.02)
    assert (r.phone_min_score, r.phone_k, r.phone_n) == (0.5, 2, 3)
    assert (r.gaze_baseline_s, r.gaze_yaw_deg, r.gaze_pitch_deg, r.eye_h_thresh, r.eye_v_thresh) == (
        60.0, 28.0, 22.0, 0.35, 0.35)
    assert (r.gaze_enter_s, r.gaze_exit_s, r.face_absent_s, r.low_light_mean) == (3.0, 1.0, 5.0, 40.0)
    assert (r.frozen_s, r.frozen_diff, r.gap_s, r.speech_min_s, r.check_pad_s) == (10.0, 1.0, 30.0, 2.0, 2.0)
    with pytest.raises(Exception):
        r.gaze_yaw_deg = 1.0  # frozen dataclass
    s = Stream().warm().add(4.0, yaw=20.0).add(2.0)
    assert detect(s.frames) == []
    assert kinds(detect(s.frames, replace(r, gaze_yaw_deg=15.0))) == ["gaze_away"]
