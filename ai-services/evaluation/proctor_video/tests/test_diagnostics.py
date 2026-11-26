"""Diagnostics over hand-made features."""
from app.proctor.video.features import FaceBox, FrameFeatures
from app.proctor.video.rules import VideoRules
from evaluation.proctor_video import diagnostics as d

R = VideoRules()


def feat(ts, box=None, yaw=0.0, pitch=0.0, eye_h=0.0, eye_v=0.0, phone=None):
    faces = [box] if box else []
    return FrameFeatures(ts=ts, brightness=100.0, faces=faces, yaw=yaw if box else None, pitch=pitch if box else None,
                         eye_h=eye_h if box else None, eye_v=eye_v if box else None, phone_score=phone, diff_prev=5.0)


def box(dx=0.0, h=0.4):
    return FaceBox(0.4 + dx, 0.3, 0.3, h, 0.9)


def test_drift_of_a_still_and_a_moving_face():
    still = [feat(i * 0.25, box(0.0005 * (i % 3))) for i in range(480)]  # 120 s
    moving = [feat(i * 0.25, box(0.05 * ((i // 8) % 2))) for i in range(480)]
    honest = [(0.0, 200.0)]
    a = d.drift_windows(still, honest, R)
    b = d.drift_windows(moving, honest, R)
    assert len(a) == 4 and max(a) < 0.01
    assert len(b) == 4 and min(b) > 0.05
    s = d.drift_summary(a)
    assert s["windows"] == 4 and s["below"]["0.05"] == 4 and s["below"]["0.02"] == 4


def test_drift_windows_need_honest_time_and_one_face():
    f = [feat(i * 0.25, box()) for i in range(240)]
    assert d.drift_windows(f, [(0.0, 20.0)], R) == []  # the window is not entirely honest
    two = [FrameFeatures(**{**x.__dict__, "faces": [box(), box(0.5)]}) for x in f]
    assert d.drift_windows(two, [(0.0, 100.0)], R) == []


def test_phone_stats_count_honest_results_only():
    f = [feat(0.0, box(), phone=0.9), feat(1.0, box(), phone=0.3), feat(2.0, box(), phone=None), feat(50.0, box(), phone=0.8)]
    s = d.phone_stats(f, [(0.0, 10.0)])
    assert s["results"] == 2 and s["max"] == 0.9 and s["at_least"]["0.5"] == 1 and s["at_least"]["0.2"] == 2


def test_eye_stats_baseline_and_share_over():
    f = [feat(i * 0.25, box(), eye_h=0.1) for i in range(300)]  # 75 s with a steady 0.1
    f += [feat(75 + i * 0.25, box(), eye_h=0.6) for i in range(40)]  # deviation 0.5 for 10 s
    s = d.eye_stats(f, [(0.0, 200.0)], R)
    assert s["baseline"]["eye_h"] == 0.1
    assert s["eye_h"]["share_over"]["0.35"] == round(40 / 340, 4)
    assert s["eye_h"]["share_over"]["0.65"] == 0.0


def test_eye_stats_without_enough_face_time():
    assert d.eye_stats([feat(i * 0.25, box()) for i in range(10)], [(0.0, 10.0)], R) == {"baseline": None}


def test_presence_stats():
    f = [feat(0.0, box()), feat(0.25), FrameFeatures(**{**feat(0.5, box()).__dict__, "yaw": None, "pitch": None})]
    s = d.presence_stats(f, [(0.0, 1.0)], R)
    assert s == {"frames": 3, "no_face_no_pose": 1, "face_but_pose_lost": 1, "two_plus_faces": 0}
