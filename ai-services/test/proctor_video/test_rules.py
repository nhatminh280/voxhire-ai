"""Rules: synthetic feature streams at 4 fps in, server events out. No media, no models."""
import math
from dataclasses import replace

import pytest

from app.proctor.video.features import FaceBox, FrameFeatures
from app.proctor.video.rules import ServerEvent, VideoRules
from app.proctor.video.rules import detect as _detect

# The mechanism tests below were written for the rules before the 27/11 OEP change (gaze entry 3 s, eye 0.35, phone 2 of
# 3, face_absent and video_frozen counted) and before the 30/11 phone model change (EfficientDet, score 0.5), and test
# the state machines, not the defaults. They run on these rules explicitly; the shipped defaults are tested on their
# own (test_shipped_defaults_*).
PRE_OEP = VideoRules(phone_min_score=0.5, phone_k=2, gaze_enter_s=3.0, eye_h_thresh=0.35, eye_v_thresh=0.35,
                     count_face_absent=True, count_video_frozen=True)


def detect(features, rules=PRE_OEP, *args, **kw):
    return _detect(features, rules, *args, **kw)

DT = 0.25  # 4 fps
MAIN = FaceBox(0.35, 0.25, 0.30, 0.40, 0.95)
SECOND = FaceBox(0.75, 0.30, 0.15, 0.20, 0.90)
_KEEP = object()
_SWAY = (-0.03, 0.0, 0.03, 0.0)  # a live head never holds perfectly still: 0.075 of MAIN's height, above the 0.05 floor


def live(box: FaceBox, n: int) -> FaceBox:
    return FaceBox(box.x + _SWAY[n % 4], box.y, box.w, box.h, box.score)


class Stream:
    """Builds a feature stream; `add(seconds, **overrides)` appends seconds * 4 frames (so 3 s = 12 frames)."""

    def __init__(self):
        self.frames: list[FrameFeatures] = []
        self.t = 0.0

    def add(self, seconds, *, faces=_KEEP, **kw):
        base = dict(brightness=120.0, yaw=0.0, pitch=0.0, eye_h=0.0, eye_v=0.0, phone_score=None, diff_prev=5.0)
        base["faces"] = [MAIN] if faces is _KEEP else faces
        base.update(kw)
        frozen = base["diff_prev"] is not None and base["diff_prev"] < 1.0  # a frozen picture freezes the face boxes too
        faces_in = base["faces"]
        for _ in range(int(round(seconds / DT))):
            if not frozen:  # MAIN stands for the (live) candidate: it sways a little from frame to frame
                base["faces"] = [live(b, len(self.frames)) if b is MAIN else b for b in faces_in]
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

def test_two_faces_5s():
    s = Stream().warm().add(5.0, faces=[MAIN, SECOND]).add(2.0)
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.counted and ev.details["static"] is False
    assert ev.start_ts == pytest.approx(60.0) and ev.end_ts == pytest.approx(64.75)
    assert ev.confidence == 1.0  # every frame hit: the confidence is certainty only
    assert ev.details["score"] == pytest.approx(0.90)  # the detector score is reported apart


def test_two_faces_under_5s_is_nothing():
    s = Stream().warm().add(4.75, faces=[MAIN, SECOND]).add(2.0)
    assert "multiple_faces" not in kinds(detect(s.frames))


def test_multiple_faces_minimum_is_5s_under_the_shipped_defaults():
    # OEP cross-validation 29/11: 19 frames at 4 fps (4.75 s of hit time; add(4.9) would round to 20) is nothing, 5.0 s is an event
    shorter = Stream().warm().add(4.75, faces=[MAIN, SECOND]).add(2.0)
    assert "multiple_faces" not in kinds(_detect(shorter.frames))
    exact = Stream().warm().add(5.0, faces=[MAIN, SECOND]).add(2.0)
    assert only(_detect(exact.frames), "multiple_faces").counted is True


def test_small_second_face_ignored():
    tiny = FaceBox(0.8, 0.3, 0.04, 0.05, 0.95)
    s = Stream().warm().add(10.0, faces=[MAIN, tiny])
    assert "multiple_faces" not in kinds(detect(s.frames))


def test_low_score_second_face_ignored():
    weak = FaceBox(0.8, 0.3, 0.15, 0.2, 0.55)
    s = Stream().warm().add(10.0, faces=[MAIN, weak])
    assert "multiple_faces" not in kinds(detect(s.frames))


def test_one_dropped_frame_does_not_split_multiple_faces():
    s = Stream().warm().add(2.5, faces=[MAIN, SECOND]).add(0.25).add(2.5, faces=[MAIN, SECOND]).add(2.0)
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.start_ts == pytest.approx(60.0) and ev.end_ts == pytest.approx(65.0)


def test_static_second_face():
    s = Stream().add(40.0, faces=[MAIN, SECOND]).add(2.0)  # the poster is there from the first frame
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.details["static"] is True and ev.counted is False


def test_moving_second_face_is_not_static():
    s = Stream().warm()
    for i in range(40):  # 40 s, the second face walks 0.35 of the frame width
        s.add(1.0, faces=[MAIN, FaceBox(0.55 + 0.009 * i, 0.30, 0.15, 0.20, 0.90)])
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
    assert ev.confidence == 1.0
    assert ev.details["score"] == pytest.approx(0.6)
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
    s = Stream().warm().add(3.0, yaw=40.0)  # enters on 3 s of continuous look
    for _ in range(16):  # then 0.75 s back in range (absorbed), 0.25 s off, ...
        s.add(0.75).add(DT, yaw=40.0)
    s.add(3.0)
    ev = only(detect(s.frames), "gaze_away")
    assert ev.confidence == pytest.approx(28 / 76, abs=0.01)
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
    assert (r.face_min_h, r.face_min_score, r.multi_face_min_s, r.static_face_s, r.static_face_move_rel) == (
        0.08, 0.6, 5.0, 30.0, 0.05)
    assert (r.track_link_rel, r.track_link_gap_rel, r.track_gap_s) == (0.5, 1.0, 2.0)
    assert (r.phone_min_score, r.phone_k, r.phone_n) == (0.5, 2, 3)  # phone_k 3 on 27/11, 2 on 23/12; 0.5: D-FINE-S (0.6 on 30/11, 0.5 on 23/12)
    assert (r.gaze_baseline_s, r.gaze_yaw_deg, r.gaze_pitch_deg, r.eye_h_thresh, r.eye_v_thresh) == (
        60.0, 28.0, 22.0, 0.4, 0.4)  # eyes 0.35 -> 0.4 (OEP 27/11)
    assert (r.gaze_enter_s, r.gaze_exit_s, r.face_absent_s, r.low_light_mean) == (5.0, 1.0, 5.0, 40.0)  # entry 3 -> 5
    assert (r.frozen_s, r.frozen_diff, r.gap_s, r.speech_min_s, r.check_pad_s) == (10.0, 1.0, 30.0, 2.0, 2.0)
    assert (r.count_face_absent, r.count_video_frozen, r.count_speech_during_oa) == (False, False, False)
    with pytest.raises(Exception):
        r.gaze_yaw_deg = 1.0  # frozen dataclass
    s = Stream().warm().add(6.0, yaw=20.0).add(2.0)
    assert _detect(s.frames, r) == []
    assert kinds(_detect(s.frames, replace(r, gaze_yaw_deg=15.0))) == ["gaze_away"]


# ---------- the shipped defaults (OEP 27/11, user decision "option A") ----------

def test_shipped_defaults_gaze_needs_5s_and_eyes_past_04():
    four = Stream().warm().add(4.75, yaw=40.0).add(2.0)
    assert _detect(four.frames) == []  # 4.75 s: below the 5 s entry
    five = Stream().warm().add(5.0, yaw=40.0).add(2.0)
    ev = only(_detect(five.frames), "gaze_away")
    assert ev.counted is True
    eyes = Stream().warm().add(6.0, eye_h=0.38).add(2.0)
    assert _detect(eyes.frames) == []  # 0.38 off the baseline: inside 0.4
    eyes = Stream().warm().add(6.0, eye_h=0.45).add(2.0)
    assert only(_detect(eyes.frames), "gaze_away").details["direction"] == "right"


def test_shipped_defaults_phone_needs_2_of_3():
    s = Stream().warm(4.0)
    for sc in (0.7, 0.2, 0.2, 0.7, 0.2, 0.2):  # 1 of every 3: nothing at phone_k 2
        s.add(DT, phone_score=sc).add(0.75)
    assert kinds(_detect(s.add(2.0).frames)) == []
    s = Stream().warm(4.0)
    for sc in (0.7, 0.7, 0.2, 0.7, 0.7, 0.2):  # 2 of every 3: an event at phone_k 2
        s.add(DT, phone_score=sc).add(0.75)
    assert kinds(_detect(s.add(2.0).frames)) == ["phone_detected"]
    s = Stream().warm(4.0)
    for sc in (0.7, 0.7, 0.7):
        s.add(DT, phone_score=sc).add(0.75)
    assert only(_detect(s.add(2.0).frames), "phone_detected").counted is True


def test_shipped_defaults_phone_score_050():
    # D-FINE-S: 0.6 on 30/11 (OEP and our own clips, README "Đổi model điện thoại"), 0.5 on 23/12
    for sc, want in ((0.48, []), (0.5, ["phone_detected"])):
        s = Stream().warm(4.0)
        for _ in range(3):
            s.add(DT, phone_score=sc).add(0.75)
        assert kinds(_detect(s.add(2.0).frames)) == want


def test_shipped_defaults_face_absent_and_frozen_listed_not_counted():
    gone = dict(faces=[], yaw=None, pitch=None, eye_h=None, eye_v=None)
    ev = only(_detect(Stream().warm().add(8.0, brightness=130.0, **gone).add(2.0).frames), "face_absent")
    assert ev.counted is False and ev.details["provisional"] is True
    ev = only(_detect(Stream().warm().add(11.0, diff_prev=0.5).add(2.0).frames), "video_frozen")
    assert ev.counted is False and ev.details["provisional"] is True
    # with the flags on they count again, and carry no provisional mark
    on = replace(VideoRules(), count_face_absent=True, count_video_frozen=True)
    ev = only(_detect(Stream().warm().add(8.0, brightness=130.0, **gone).add(2.0).frames, on), "face_absent")
    assert ev.counted is True and "provisional" not in ev.details
    ev = only(_detect(Stream().warm().add(11.0, diff_prev=0.5).add(2.0).frames, on), "video_frozen")
    assert ev.counted is True and "provisional" not in ev.details
    # low light is unchanged: never counted, never provisional
    ev = only(_detect(Stream().warm().add(8.0, brightness=15.0, **gone).add(2.0).frames), "low_light")
    assert ev.counted is False and "provisional" not in ev.details


def test_shipped_defaults_multiple_faces_and_sustained_down_still_counted():
    s = Stream().warm().add(5.0, faces=[MAIN, SECOND]).add(2.0)
    assert only(_detect(s.frames), "multiple_faces").counted is True
    s = Stream().warm().add(20.0, pitch=-35.0).add(2.0)
    assert only(_detect(s.frames), "gaze_down_sustained").counted is True
    assert only(_detect(s.frames, VideoRules(), False), "gaze_down_sustained").counted is False  # OA


# ================= fix round 1 =================
GONE = dict(faces=[], yaw=None, pitch=None, eye_h=None, eye_v=None)
NOPOSE = dict(yaw=None, pitch=None, eye_h=None, eye_v=None)
POSTER = FaceBox(0.75, 0.30, 0.15, 0.20, 0.90)


def counted(events, kind):
    return [e for e in events if e.kind == kind and e.counted]


# ---------- C1: static faces per track ----------

def test_poster_with_candidate_dropouts_gives_no_counted_event():
    s = Stream()
    for _ in range(6):  # the candidate's face drops for 1 s every 15 s; the poster never moves
        s.add(15.0, faces=[MAIN, POSTER]).add(1.0, faces=[POSTER], **NOPOSE)
    ev = detect(s.frames)
    assert counted(ev, "multiple_faces") == []
    assert any(e.kind == "multiple_faces" and e.details["static"] for e in ev)


def test_poster_larger_than_the_face_gives_no_counted_event():
    big = FaceBox(0.70, 0.10, 0.30, 0.45, 0.95)
    s = Stream()
    for i in range(40):  # the candidate moves, the poster is larger than their face
        s.add(1.0, faces=[FaceBox(0.20 + 0.01 * i, 0.25, 0.25, 0.35, 0.95), big])  # sways smoothly
    assert counted(detect(s.frames), "multiple_faces") == []


def test_poster_of_similar_size_gives_no_counted_event():
    sim = FaceBox(0.70, 0.10, 0.30, 0.40, 0.95)
    s = Stream()
    for i in range(40):  # the sort order of the two sizes flips from frame to frame
        s.add(1.0, faces=[FaceBox(0.35, 0.25, 0.29 + 0.02 * (i % 2), 0.40, 0.95), sim])
    assert counted(detect(s.frames), "multiple_faces") == []


def test_moving_second_person_is_still_counted_with_a_still_candidate():
    s = Stream().warm()  # the candidate's box never changes and they were alone for a minute
    for i in range(40):
        s.add(1.0, faces=[MAIN, FaceBox(0.55 + 0.009 * i, 0.30, 0.15, 0.20, 0.90)])
    ev = detect(s.frames)
    assert len(counted(ev, "multiple_faces")) == 1 and not ev[0].details["static"]


def test_real_person_next_to_a_poster_is_counted_for_their_part_only():
    s = Stream()
    for i in range(100):  # a poster from the first frame; the candidate sways slowly across the frame
        s.add(1.0, faces=[FaceBox(0.10 + 0.004 * i, 0.25, 0.30, 0.40, 0.95), POSTER])
    for i in range(20):  # then a person walks in for 5 s at t = 100 (three faces)
        s.add(DT, faces=[MAIN, POSTER, FaceBox(0.05 + 0.007 * i, 0.3, 0.15, 0.2, 0.9)])
    s.add(2.0)
    ev = counted(detect(s.frames), "multiple_faces")
    assert len(ev) == 1 and ev[0].start_ts == pytest.approx(100.0) and ev[0].end_ts == pytest.approx(104.75)
    assert ev[0].details["static"] is False


def test_poster_present_exactly_static_face_s():
    def run(seconds):
        s = Stream()
        for i in range(int(seconds / DT)):  # the candidate sways (not static); the poster is there from the first frame
            s.add(DT, faces=[FaceBox(0.10 + 0.002 * i, 0.25, 0.30, 0.40, 0.95), POSTER])
        for i in range(8):
            s.add(DT, faces=[FaceBox(0.10 + 0.002 * (i + int(seconds / DT)), 0.25, 0.30, 0.40, 0.95)])
        return only(detect(s.frames), "multiple_faces").details["static"]
    assert run(30.0) is True
    assert run(29.75) is False


def test_static_drift_is_strictly_below_the_limit():
    # The second face (h 0.25) alternates between centres 0.25 and 0.375 (median 0.3125): drift 0.0625 = 0.25 of its height.
    rules = replace(VideoRules(), static_face_move_rel=0.25)
    s = Stream()
    for i in range(40):  # the candidate drifts across the frame (not static); the other face is there from the start
        s.add(1.0, faces=[FaceBox(0.45 + 0.00625 * i, 0.25, 0.30, 0.30, 0.95),
                          FaceBox(0.1875 if i % 2 == 0 else 0.3125, 0.6, 0.125, 0.25, 0.9)])
    assert only(detect(s.frames, rules), "multiple_faces").details["static"] is False
    ev = only(detect(s.frames, replace(rules, static_face_move_rel=0.2501)), "multiple_faces")
    assert ev.details["static"] is True


# ---------- I1: gaze entry ----------

def test_two_short_glances_are_not_one_event():
    s = Stream().warm().add(2.0, yaw=40.0).add(0.75).add(2.0, yaw=40.0).add(3.0)
    assert "gaze_away" not in kinds(detect(s.frames))


def test_yaw_jitter_around_the_threshold_gives_no_counted_event():
    s = Stream().warm()
    for _ in range(6):
        s.add(0.5, yaw=29.0).add(0.5, yaw=27.0)
    s.add(3.0)
    assert counted(detect(s.frames), "gaze_away") == []
    s = Stream().warm()
    for _ in range(4):
        s.add(0.75, yaw=29.0).add(0.5, yaw=27.0)
    s.add(3.0)
    assert counted(detect(s.frames), "gaze_away") == []


def test_three_second_continuous_look_is_one_event_and_one_frame_blip_is_tolerated():
    s = Stream().warm().add(3.0, yaw=40.0).add(2.0)
    assert kinds(detect(s.frames)) == ["gaze_away"]
    s = Stream().warm().add(1.5, yaw=40.0).add(DT).add(1.5, yaw=40.0).add(2.0)  # 3 s of off frames, one blip frame
    assert kinds(detect(s.frames)) == ["gaze_away"]
    s = Stream().warm().add(1.5, yaw=40.0).add(0.5).add(1.5, yaw=40.0).add(2.0)  # a two-frame gap restarts the run
    assert kinds(detect(s.frames)) == []


def test_in_range_stretch_of_075s_is_absorbed_after_entry():
    s = Stream().warm().add(3.0, yaw=40.0).add(0.75).add(3.0, yaw=40.0).add(2.0)
    ev = only(detect(s.frames), "gaze_away")
    assert ev.end_ts == pytest.approx(60.0 + 3.0 + 0.75 + 2.75)


def test_event_starts_at_the_run_that_qualified_not_at_an_earlier_glance():
    s = Stream().warm().add(1.0, yaw=40.0).add(2.0).add(3.0, yaw=-40.0).add(2.0)
    ev = only(detect(s.frames), "gaze_away")
    assert ev.start_ts == pytest.approx(63.0) and ev.details["direction"] == "left"


# ---------- I2: direction split ----------

def test_right_then_down_is_two_events():
    s = Stream().warm().add(5.0, yaw=40.0).add(6.0, pitch=-35.0).add(3.0)
    ev = detect(s.frames)
    away, down = only(ev, "gaze_away"), only(ev, "gaze_down")
    assert away.counted and away.details["direction"] == "right" and not down.counted
    assert away.end_ts < down.start_ts and away.start_ts == pytest.approx(60.0)
    assert down.start_ts == pytest.approx(65.0) and down.end_ts == pytest.approx(70.75)


def test_down_then_right_is_two_events_and_short_other_class_is_absorbed():
    s = Stream().warm().add(6.0, pitch=-35.0).add(5.0, yaw=40.0).add(3.0)
    ev = detect(s.frames)
    assert only(ev, "gaze_away").details["direction"] == "right"
    s = Stream().warm().add(6.0, pitch=-35.0).add(1.5, yaw=40.0).add(4.0, pitch=-35.0).add(3.0)
    ev = detect(s.frames)
    assert kinds(ev) == ["gaze_down"]  # a 1.5 s sideways glance inside a down-look is not a separate event


# ---------- I3: sustained down-looking ----------

def test_gaze_down_is_uncounted_and_its_confidence_is_certainty():
    s = Stream().warm().add(5.0, pitch=-30.0).add(2.0)
    ev = only(detect(s.frames), "gaze_down")
    assert ev.counted is False and ev.confidence == 1.0


def test_long_gaze_down_adds_a_counted_sustained_event():
    s = Stream().warm().add(15.0, pitch=-30.0).add(2.0)
    ev = detect(s.frames)
    sus = only(ev, "gaze_down_sustained")
    assert sus.counted and sus.details["reasons"] == ["long"]
    assert sus.start_ts == pytest.approx(60.0) and sus.end_ts == pytest.approx(74.75)
    assert only(ev, "gaze_down").counted is False
    s = Stream().warm().add(14.75, pitch=-30.0).add(2.0)
    assert "gaze_down_sustained" not in kinds(detect(s.frames))


def test_frequent_gaze_down_adds_one_sustained_event():
    s = Stream().warm()
    for _ in range(17):  # 5 s down every 20 s: 25 % of any 300 s window
        s.add(5.0, pitch=-30.0).add(15.0)
    ev = detect(s.frames)
    sus = only(ev, "gaze_down_sustained")
    assert sus.counted and sus.details["reasons"] == ["frequent"]
    s = Stream().warm()
    for _ in range(20):  # 3 s down every 30 s: 10 %
        s.add(3.0, pitch=-30.0).add(27.0)
    assert "gaze_down_sustained" not in kinds(detect(s.frames))


def test_sustained_down_can_be_emitted_uncounted_for_the_oa():
    s = Stream().warm().add(20.0, pitch=-30.0).add(2.0)
    ev = detect(s.frames, count_sustained_down=False)
    sus = only(ev, "gaze_down_sustained")
    assert sus.counted is False and 0.0 < sus.confidence <= 1.0
    assert only(detect(s.frames), "gaze_down_sustained").counted is True


def test_count_gaze_false_lists_every_gaze_kind_uncounted():
    s = Stream().warm().add(4.0, yaw=40.0).add(5.0).add(20.0, pitch=-30.0).add(2.0)
    ev = detect(s.frames, count_gaze=False)
    for kind in ("gaze_away", "gaze_down", "gaze_down_sustained"):
        assert [e.counted for e in ev if e.kind == kind] == [False] * len([e for e in ev if e.kind == kind]) != []
    live = detect(s.frames)
    assert [e.counted for e in live if e.kind == "gaze_away"] == [True]
    assert [e.counted for e in live if e.kind == "gaze_down_sustained"] == [True]


# ---------- I4: confidence is certainty ----------

def test_phone_at_055_with_misses_is_counted():
    s = Stream().warm(8.0)
    for sc in [0.55, 0.2, 0.55, 0.55, 0.2, 0.55]:
        s.add(DT, phone_score=sc).add(0.75)
    ev = only(detect(s.add(2.0).frames), "phone_detected")
    assert ev.counted and ev.details["score"] == pytest.approx(0.55)


def test_second_person_at_065_with_drops_is_counted():
    weak = FaceBox(0.75, 0.3, 0.15, 0.2, 0.65)
    s = Stream().warm(10)
    for i in range(7):
        s.add(0.75, faces=[MAIN, FaceBox(0.75 - 0.02 * i, 0.3, 0.15, 0.2, 0.65)]).add(DT)
    ev = only(detect(s.add(2.0).frames), "multiple_faces")
    assert ev.counted and ev.details["score"] == pytest.approx(0.65) and weak.score == 0.65


# ---------- I5: face without pose ----------

def test_face_present_but_pose_lost_is_unknown_direction_uncounted():
    s = Stream().warm().add(20.0, **NOPOSE).add(2.0)
    ev = only(detect(s.frames), "gaze_away")
    assert ev.details["direction"] == "unknown" and ev.counted is False
    assert ev.start_ts == pytest.approx(60.0) and ev.end_ts == pytest.approx(79.75)
    s = Stream().warm().add(2.75, **NOPOSE).add(2.0)
    assert detect(s.frames) == []


# ---------- M1: eye baseline ----------

def test_eye_baseline_removes_a_constant_offset():
    s = Stream().add(70.0, eye_v=0.4).add(5.0, eye_v=0.45)  # this person's eyes always read "up"
    assert detect(s.frames) == []
    s = Stream().add(70.0, eye_v=0.4).add(4.0, eye_v=0.9).add(2.0, eye_v=0.4)
    assert only(detect(s.frames), "gaze_away").details["direction"] == "up"
    s = Stream().add(70.0, eye_h=-0.4).add(4.0, eye_h=0.0).add(2.0, eye_h=-0.4)  # looks right of their own straight
    assert only(detect(s.frames), "gaze_away").details["direction"] == "right"


# ---------- M2: frozen needs unmoved faces; covered camera ----------

def test_frozen_requires_face_boxes_unchanged():
    s = Stream().warm()
    for i in range(44):  # a dim, still room: the picture barely changes but the face box keeps moving
        s.add(DT, diff_prev=0.5, faces=[FaceBox(0.35 + 0.01 * (i % 2), 0.25, 0.30, 0.40, 0.95)])
    assert "video_frozen" not in kinds(detect(s.add(2.0).frames))
    s = Stream().warm().add(11.0, diff_prev=0.5)  # same boxes
    assert only(detect(s.frames), "video_frozen").counted


def test_frozen_with_no_face_and_with_a_face_that_appears():
    s = Stream().warm().add(11.0, diff_prev=0.0, **GONE)
    assert "video_frozen" in kinds(detect(s.frames))
    s = Stream().warm()
    for i in range(44):  # a face present on every other frame: not unchanged
        s.add(DT, diff_prev=0.0, faces=[MAIN] if i % 2 else [])
    assert "video_frozen" not in kinds(detect(s.frames))


def test_near_black_marks_a_covered_camera_and_stays_uncounted():
    s = Stream().warm().add(6.0, brightness=3.0, **GONE).add(2.0)
    ev = only(detect(s.frames), "low_light")
    assert ev.counted is False and ev.details["near_black"] is True and ev.details["covered"] is True
    s = Stream().warm().add(6.0, brightness=25.0, **GONE).add(2.0)
    ev = only(detect(s.frames), "low_light")
    assert ev.details["near_black"] is False and ev.details["covered"] is False


# ---------- M4: validation ----------

def test_phone_k_n_validated():
    for k, n in ((0, 3), (4, 3)):
        with pytest.raises(ValueError):
            VideoRules(phone_k=k, phone_n=n)
    assert VideoRules(phone_k=1, phone_n=1).phone_k == 1


# ---------- M5: exact thresholds ----------

def test_yaw_exactly_at_threshold_is_not_off():
    assert detect(Stream().warm().add(5.0, yaw=28.0).add(2.0).frames) == []
    assert kinds(detect(Stream().warm().add(5.0, yaw=28.0625).add(2.0).frames)) == ["gaze_away"]


def test_pitch_and_eye_exactly_at_threshold_are_not_off():
    assert detect(Stream().warm().add(5.0, pitch=22.0).add(2.0).frames) == []
    assert detect(Stream().warm().add(5.0, eye_h=0.35).add(2.0).frames) == []


def test_phone_score_exactly_at_threshold_is_positive():
    s = Stream().warm(4.0)
    for sc in (0.5, 0.5):
        s.add(DT, phone_score=sc).add(0.75)
    assert kinds(detect(s.add(2.0).frames)) == ["phone_detected"]
    s = Stream().warm(4.0)
    for sc in (0.4999, 0.4999):
        s.add(DT, phone_score=sc).add(0.75)
    assert detect(s.add(2.0).frames) == []


def test_face_exactly_at_min_height_and_score_is_valid():
    edge = FaceBox(0.75, 0.3, 0.1, 0.08, 0.6)
    assert kinds(detect(Stream().warm().add(5.0, faces=[MAIN, edge]).add(2.0).frames)) == ["multiple_faces"]
    below = FaceBox(0.75, 0.3, 0.1, 0.0799, 0.6)
    assert detect(Stream().warm().add(3.0, faces=[MAIN, below]).add(2.0).frames) == []
    below = FaceBox(0.75, 0.3, 0.1, 0.08, 0.5999)
    assert detect(Stream().warm().add(3.0, faces=[MAIN, below]).add(2.0).frames) == []


def test_absent_exactly_5s_and_frozen_exactly_10s():
    assert kinds(detect(Stream().warm().add(5.0, **GONE).add(2.0).frames)) == ["face_absent"]
    assert kinds(detect(Stream().warm().add(10.0, diff_prev=0.0).add(2.0).frames)) == ["video_frozen"]
    assert detect(Stream().warm().add(10.0, diff_prev=1.0).add(2.0).frames) == []  # diff is strictly below 1.0


def test_brightness_exactly_40_is_not_low_light():
    assert kinds(detect(Stream().warm().add(6.0, brightness=40.0, **GONE).add(2.0).frames)) == ["face_absent"]
    assert kinds(detect(Stream().warm().add(6.0, brightness=39.9, **GONE).add(2.0).frames)) == ["low_light"]


def test_confidence_exactly_half_is_counted():
    rules = replace(PRE_OEP, phone_n=4)
    s = Stream().warm(4.0)
    for sc in (0.7, 0.2, 0.2, 0.7):
        s.add(DT, phone_score=sc).add(0.75)
    ev = only(detect(s.add(2.0).frames, rules), "phone_detected")
    assert ev.confidence == 0.5 and ev.counted is True
    rules = replace(rules, counted_min_conf=0.51)
    assert only(detect(s.frames, rules), "phone_detected").counted is False


# ================= fix round 2 =================
def sway(i):
    """The candidate's box drifting slowly across the frame (not a static track)."""
    return FaceBox(0.10 + 0.002 * i, 0.25, 0.30, 0.40, 0.95)


def test_seated_accomplice_appearing_late_is_counted():
    s = Stream().warm(120.0)  # the candidate alone (and perfectly still) for two minutes
    for i in range(240):  # 60 s: a quiet small face (h 0.10) jittering +-0.016, first seen at t = 120
        x = 0.78 + (0.016 if i % 2 else -0.016)
        s.add(DT, faces=[MAIN, FaceBox(x, 0.30, 0.08, 0.10, 0.9)])
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.counted and ev.details["static"] is False
    assert ev.start_ts == pytest.approx(120.0) and ev.end_ts == pytest.approx(179.75)


def test_still_candidate_with_an_accomplice_arriving_late_is_counted():
    s = Stream().warm(60.0)  # the candidate (MAIN sways 0.075 of its height) alone for 30 % of the phase
    for i in range(560):  # then an accomplice for the other 70 % (140 s), jittering the same way
        s.add(DT, faces=[MAIN, FaceBox(0.78 + _SWAY[i % 4] / 2, 0.30, 0.08, 0.10, 0.9)])
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.counted and ev.details["static"] is False
    assert ev.start_ts == pytest.approx(60.0) and ev.end_ts == pytest.approx(199.75)


def test_accomplice_from_the_start_who_moves_normally_is_counted():
    s = Stream()
    for i in range(400):
        s.add(DT, faces=[MAIN, FaceBox(0.70 + 0.04 * ((i // 8) % 2), 0.30, 0.15, 0.20, 0.9)])
    assert only(detect(s.frames), "multiple_faces").counted


def test_poster_with_a_candidate_who_moves_a_tenth_of_the_frame_per_frame_is_uncounted():
    s = Stream()
    for i in range(240):
        s.add(DT, faces=[FaceBox(0.15 + 0.1 * (i % 4), 0.25, 0.30, 0.40, 0.95), POSTER])  # steps of 0.1, back and forth
    ev = detect(s.frames)
    assert counted(ev, "multiple_faces") == []


def test_normal_head_movement_stays_one_track():
    # 0.1 of the face height per frame (0.04 of the frame), dropping out for 1 s now and then: still not static, and a
    # second moving person is counted throughout (a broken track would let the poster logic misfire).
    s = Stream()
    for i in range(480):
        a = FaceBox(0.30 + 0.004 * i * (1 if (i // 40) % 2 == 0 else -1) % 0.4, 0.25, 0.30, 0.40, 0.95)
        s.add(DT, faces=[a, FaceBox(0.70, 0.3 + 0.001 * i, 0.15, 0.2, 0.9)])
    ev = detect(s.frames)
    assert len([e for e in ev if e.kind == "multiple_faces"]) == 1 and ev[0].counted is True


def test_poster_from_the_start_with_a_moving_candidate_is_uncounted_even_with_dropouts():
    s = Stream()
    for i in range(160):  # a poster with MORE frames than the candidate, who drops out for 1 s every 10 s
        s.add(DT, faces=[sway(i // 4), POSTER])
        if i % 40 == 39:
            s.add(1.0, faces=[POSTER], **NOPOSE)
    ev = detect(s.frames)
    assert counted(ev, "multiple_faces") == []
    assert any(e.kind == "multiple_faces" and e.details["static"] for e in ev)


def test_accomplice_present_from_the_start_with_small_live_jitter_is_counted():
    # relative drift: +-0.016 of the frame on a face 0.10 high is 0.16 of its height, not a poster (limit 0.15).
    s = Stream()
    for i in range(480):
        x = 0.78 + (0.016 if i % 2 else -0.016)
        s.add(DT, faces=[sway(i // 4), FaceBox(x, 0.30, 0.08, 0.10, 0.9)])
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.counted and ev.details["static"] is False


def test_poster_present_from_the_start_stays_uncounted_even_with_detector_jitter():
    s = Stream()
    for i in range(480):
        x = 0.75 + (0.002 if i % 2 else -0.002)
        s.add(DT, faces=[sway(i // 4), FaceBox(x, 0.30, 0.15, 0.20, 0.9)])
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.counted is False and ev.details["static"] is True


def test_poster_that_appears_at_60s_after_a_screen_reangle_is_uncounted():
    s = Stream().warm().add(40.0, faces=[MAIN, POSTER]).add(2.0)  # nothing special about the first seconds any more
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.counted is False and ev.details["static"] is True
    # the laptop is nudged after 60 s: the poster jumps well beyond the link radius and is a new track, static again after 30 s
    s = Stream().add(60.0, faces=[MAIN, POSTER]).add(60.0, faces=[MAIN, FaceBox(0.50, 0.55, 0.15, 0.20, 0.9)]).add(2.0)
    ev = detect(s.frames)
    assert counted(ev, "multiple_faces") == [] and all(e.details["static"] for e in ev if e.kind == "multiple_faces")


def test_very_still_accomplice_from_the_start_is_uncounted_known_limit():
    s = Stream().add(60.0, faces=[MAIN, SECOND]).add(2.0)  # both faces perfectly still from the first frame
    ev = only(detect(s.frames), "multiple_faces")
    assert ev.details["static"] is True and ev.counted is False


# ---------- N2: short down-glances add up ----------

def test_short_down_glances_add_up_to_a_sustained_event():
    s = Stream().warm()
    for _ in range(86):  # 2 s down / 1.5 s up for 5 min: no single glance reaches the 3 s entry
        s.add(2.0, pitch=-30.0).add(1.5)
    ev = detect(s.frames)
    assert "gaze_down" not in kinds(ev)
    sus = only(ev, "gaze_down_sustained")
    assert sus.counted and sus.details["reasons"] == ["frequent"] and sus.details["down_s"] >= 60.0
    assert sus.confidence == 1.0


def test_honest_typist_down_glances_give_nothing():
    s = Stream().warm()
    for _ in range(60):  # 0.5 s down every 10 s for 10 min: 5 %
        s.add(0.5, pitch=-30.0).add(9.5)
    assert detect(s.frames) == []


def test_down_glances_at_just_under_and_at_the_fraction():
    def run(down_s):
        s = Stream().warm()
        for _ in range(40):  # 40 cycles of 10 s = 400 s
            s.add(down_s, pitch=-30.0).add(10.0 - down_s)
        return kinds(detect(s.frames))
    assert run(1.75) == []  # 17.5 % of every window
    assert run(2.0) == ["gaze_down_sustained"]  # exactly 20 %


# ================= fix round 3 =================
def test_blink_like_single_down_frames_do_not_feed_the_sustained_window():
    s = Stream().warm()
    for _ in range(300):  # one down frame a second for 5 min: 25 % of all frames, but never a run of two
        s.add(DT, pitch=-30.0).add(0.75)
    assert detect(s.frames) == []


def test_two_frame_down_runs_do_feed_it():
    s = Stream().warm()
    for _ in range(300):  # 0.5 s down every second
        s.add(0.5, pitch=-30.0).add(0.5)
    assert kinds(detect(s.frames)) == ["gaze_down_sustained"]


def test_static_rule_needs_30s_and_strict_drift_in_the_default_rules():
    # A face that moves 0.06 of its height (0.012 of the frame) around its median is not static (limit 0.05).
    s = Stream()
    for i in range(160):
        s.add(DT, faces=[MAIN, FaceBox(0.75 + (0.012 if i % 2 else -0.012), 0.30, 0.15, 0.20, 0.9)])
    assert only(detect(s.frames), "multiple_faces").counted is True


# ================= fix round 4 =================
PH = 0.16  # poster face height in the round-4 streams


def walker(i):
    """A live candidate: the box sways smoothly (0.05 of the frame, 0.125 of its height)."""
    return FaceBox(0.30 + 0.05 * math.sin(i / 15), 0.25, 0.30, 0.40, 0.95)


def still_poster(i, dx=0.0, dy=0.0):
    """A poster with detector jitter of +-0.001 of the frame (0.006 of its height)."""
    j = 0.001 if i % 2 else -0.001
    return FaceBox(0.75 + dx + j, 0.15 + dy + j, 0.12, PH, 0.9)


def multi(events):
    return [e for e in events if e.kind == "multiple_faces"]


@pytest.mark.parametrize("hidden_s, every_s", [(3.0, 20.0), (5.0, 25.0)])
def test_poster_hidden_for_more_than_2s_at_short_intervals_stays_uncounted(hidden_s, every_s):
    # F1: the candidate leans in front of the poster for 3-5 s every 20-25 s; it comes back where it was.
    s = Stream()
    for i in range(4 * 300):
        hidden = (i * DT) % every_s < hidden_s
        s.add(DT, faces=[walker(i)] + ([] if hidden else [still_poster(i)]))
    ev = multi(detect(s.frames))
    assert len(ev) >= 10 and all(e.details["static"] and not e.counted for e in ev)


@pytest.mark.parametrize("k", [0.1, 0.2, 0.4])
def test_poster_nudged_at_120s_then_still_stays_uncounted(k):
    # F2: the camera is nudged at 120 s (everything moves by k x the poster's height), then holds still for 3 min.
    s = Stream()
    for i in range(4 * 300):
        dy = k * PH if i * DT >= 120.0 else 0.0
        c = walker(i)
        s.add(DT, faces=[FaceBox(c.x, c.y + dy, c.w, c.h, c.score), still_poster(i, dy=dy)])
    ev = multi(detect(s.frames))
    assert ev and all(e.details["static"] and not e.counted for e in ev)


def test_poster_nudged_twice_15s_apart_stays_uncounted():
    s = Stream()
    for i in range(4 * 300):
        t = i * DT
        dy = (0.2 * PH if t >= 120.0 else 0.0) + (0.2 * PH if t >= 135.0 else 0.0)
        s.add(DT, faces=[walker(i), still_poster(i, dy=dy)])
    ev = multi(detect(s.frames))
    assert ev and all(e.details["static"] and not e.counted for e in ev)


def test_poster_hidden_now_and_then_and_nudged_stays_uncounted():
    s = Stream()
    for i in range(4 * 300):
        t = i * DT
        hidden = t % 20.0 < 3.0
        s.add(DT, faces=[walker(i)] + ([] if hidden else [still_poster(i, dy=0.2 * PH if t >= 120.0 else 0.0)]))
    ev = multi(detect(s.frames))
    assert ev and all(e.details["static"] and not e.counted for e in ev)


def test_poster_partly_covered_now_and_then_stays_uncounted():
    # The box shifts by 0.3 of its height for 10 s every 100 s, from the very first frame: those stretches are too short
    # to judge alone and join the poster's segment, where they are under 10 % of the faces.
    s = Stream()
    for i in range(4 * 600):
        covered = (i // 40) % 10 == 0
        s.add(DT, faces=[walker(i), still_poster(i, dx=0.3 * PH if covered else 0.0)])
    ev = multi(detect(s.frames))
    assert ev and all(e.details["static"] and not e.counted for e in ev)


def test_a_face_passing_over_a_hidden_poster_does_not_take_its_track():
    # A candidate of the poster's size leans onto the poster's spot for 4 s every 30 s (the poster is hidden behind
    # them): continuity comes first, so the poster's track keeps only poster faces.
    s = Stream()
    for i in range(4 * 300):
        if (i * DT) % 30.0 < 4.0:
            s.add(DT, faces=[FaceBox(0.75, 0.15, 0.12, PH, 0.95)])
        else:
            s.add(DT, faces=[FaceBox(0.40 + 0.03 * math.sin(i / 5), 0.25, 0.12, PH, 0.95), still_poster(i)])
    ev = multi(detect(s.frames))
    assert ev and not [e for e in ev if e.counted]


def test_accomplice_coming_back_to_the_same_seat_is_counted():
    # Relinking at the same place keeps one track, and a live jitter (0.1 of the face height) is never static.
    s = Stream()
    for i in range(4 * 300):
        away = (i * DT) % 60.0 < 10.0
        x = 0.78 + (0.01 if i % 2 else -0.01)
        s.add(DT, faces=[walker(i)] + ([] if away else [FaceBox(x, 0.30, 0.08, 0.10, 0.85)]))
    ev = multi(detect(s.frames))
    assert len(ev) == 5 and all(e.counted and not e.details["static"] for e in ev)


@pytest.mark.parametrize("sway, hold_s", [(0.04, 25.0), (0.06, 90.0), (0.075, 35.0)])
def test_still_accomplice_who_shifts_posture_is_counted(sway, hold_s):
    # A shift is a cut only with static_face_s on both sides; a sway above 0.05 of the face height is never static.
    s = Stream()
    for i in range(4 * 300):
        n = int(i * DT // hold_s)
        a = FaceBox(0.70 + (n % 6) * 0.03, 0.30 + sway * 0.10 * math.sin(2 * math.pi * i / 16), 0.08, 0.10, 0.85)
        s.add(DT, faces=[walker(i), a])
    ev = multi(detect(s.frames))
    assert len(ev) == 1 and ev[0].counted and ev[0].start_ts == 0.0 and ev[0].end_ts == pytest.approx(299.75)


def test_very_still_accomplice_holding_each_posture_90s_is_counted():
    # Sway 0.04 of the face height (below the 0.05 floor) for 90 s at a time: each posture would be a static segment, but
    # three lasting moves in 6 min (> static_max_moves per 10 min) make the track a live person.
    s = Stream()
    for i in range(4 * 360):
        n = int(i * DT // 90.0)
        a = FaceBox(0.70 + (n % 2) * 0.03, 0.30 + 0.004 * math.sin(2 * math.pi * i / 16), 0.08, 0.10, 0.85)
        s.add(DT, faces=[walker(i), a])
    ev = multi(detect(s.frames))
    assert len(ev) == 1 and ev[0].counted and not ev[0].details["static"]


def test_round4_fields():
    r = VideoRules()
    assert (r.static_split_rel, r.static_level_n, r.track_relink_s, r.track_relink_rel) == (0.05, 8, 60.0, 0.1)
    with pytest.raises(ValueError):
        VideoRules(static_level_n=0)


# ================= fix round 5 =================
def still_shifter(i, hold_s, sway, x0, step, h):
    """A very still person (sway x h) who shifts by `step` of the frame every hold_s seconds (back and forth)."""
    n = int(i * DT // hold_s)
    return FaceBox(x0 + (n % 2) * step, 0.25 + sway * h * math.sin(2 * math.pi * i / 16), h * 0.75, h, 0.95)


@pytest.mark.parametrize("sway", [0.02, 0.04])
def test_still_candidate_who_shifts_posture_does_not_hide_a_moving_accomplice(sway):
    # G1 (probe8 A): the candidate holds still 90 s between 0.3 h shifts; an accomplice moves normally beside them.
    s = Stream()
    for i in range(4 * 600):
        c = still_shifter(i, 90.0, sway, 0.30, 0.3 * 0.40, 0.40)
        s.add(DT, faces=[c, FaceBox(0.70 + 0.04 * math.sin(i / 7), 0.30, 0.15, 0.20, 0.9)])
    ev = multi(detect(s.frames))
    assert len(ev) == 1 and ev[0].counted and ev[0].end_ts - ev[0].start_ts == pytest.approx(599.75)


def test_poster_nudged_twice_far_apart_stays_uncounted():
    # Two lasting moves in 10 min is what a nudged poster does: still static in each place.
    s = Stream()
    for i in range(4 * 600):
        t = i * DT
        dy = (0.2 * PH if t >= 200.0 else 0.0) + (0.2 * PH if t >= 400.0 else 0.0)
        s.add(DT, faces=[walker(i), still_poster(i, dy=dy)])
    ev = multi(detect(s.frames))
    assert ev and all(e.details["static"] and not e.counted for e in ev)


def test_still_accomplice_who_shifts_at_most_twice_in_10_min_is_uncounted_known_limit():
    s = Stream()
    for i in range(4 * 600):
        n = min(2, int(i * DT // 200.0))  # two shifts, at 200 s and 400 s, sway 0.04 h
        a = FaceBox(0.70 + n * 0.03, 0.30 + 0.004 * math.sin(2 * math.pi * i / 16), 0.08, 0.10, 0.85)
        s.add(DT, faces=[walker(i), a])
    ev = multi(detect(s.frames))
    assert ev and all(e.details["static"] and not e.counted for e in ev)


def test_mixed_event_reports_its_static_rest():
    # G2: a poster for 5 min and a person walking through for 10 s at 120 s. The 10 s are counted; the poster stretches
    # before and after are reported as static, uncounted events; nothing with two faces on screen is dropped.
    s = Stream()
    for i in range(4 * 300):
        faces = [walker(i), still_poster(i)]
        if 120.0 <= i * DT < 130.0:
            faces.append(FaceBox(0.05 + 0.002 * (i - 480), 0.30, 0.12, 0.16, 0.9))
        s.add(DT, faces=faces)
    ev = multi(detect(s.frames))
    real = [e for e in ev if e.counted]
    assert len(real) == 1 and real[0].start_ts == pytest.approx(120.0) and real[0].end_ts == pytest.approx(129.75)
    assert not real[0].details["static"]
    rest = [e for e in ev if not e.counted]
    assert [(e.start_ts, e.end_ts) for e in rest] == [(0.0, 119.75), (130.0, 299.75)]
    assert all(e.details["static"] and e.details["static_faces"] == 1 for e in rest)


def test_mixed_event_static_rest_with_the_move_gate_off():
    # probe8 H 0.04 h / 35 s with the move gate opened: the counted part is the same as without the rest, and the static
    # rest of the event (about 561 s) is now reported instead of dropped.
    rules = replace(VideoRules(), static_max_moves=1000)
    s = Stream()
    for i in range(4 * 600):
        n = int(i * DT // 35.0)
        a = FaceBox(0.70 + (n % 6) * 0.03, 0.30 + 0.004 * math.sin(2 * math.pi * i / 16), 0.08, 0.10, 0.85)
        s.add(DT, faces=[walker(i), a])
    ev = multi(detect(s.frames, rules))
    counted_s = sum(e.end_ts - e.start_ts for e in ev if e.counted)
    static_s = sum(e.end_ts - e.start_ts for e in ev if not e.counted)
    assert all(e.details["static"] != e.counted for e in ev)
    assert 0 < counted_s < 60.0 and static_s > 500.0
    covered = sorted((e.start_ts, e.end_ts) for e in ev)
    assert covered[0][0] == 0.0 and covered[-1][1] == pytest.approx(599.75)
    assert all(b[0] - a[1] <= 0.25 + 1e-9 for a, b in zip(covered, covered[1:]))  # back to back, no hole


def test_round5_fields():
    r = VideoRules()
    assert (r.static_max_moves, r.static_moves_window_s) == (2, 600.0)
    with pytest.raises(ValueError):
        VideoRules(static_moves_window_s=0.0)


def test_gaze_off_flags_use_the_rules_baseline():
    from app.proctor.video.rules import gaze_off_flags

    s = Stream().add(12, yaw=0.0).add(2, yaw=40.0).add(1, yaw=None, pitch=None, eye_h=None, eye_v=None)
    flags = gaze_off_flags(s.frames, VideoRules())
    assert flags[:48] == [False] * 48  # straight (baseline = median of the face time, 0 degrees)
    assert flags[48:56] == [True] * 8  # 40 degrees from it, past gaze_yaw_deg
    assert flags[56:] == [None] * 4  # nothing measurable
    assert gaze_off_flags([], VideoRules()) == []
