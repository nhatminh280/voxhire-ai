"""The browser gaze rule with the eye check added: equal to the faithful port without it, eye-only events marked."""
import random

from app.proctor.video.features import FaceBox, FrameFeatures
from evaluation.proctor_video.baseline import detect_old
from evaluation.proctor_video.browser_eye import detect_browser


def feat(ts, face=True, yaw=0.0, pitch=0.0, eh=0.0, ev=0.0):
    return FrameFeatures(ts=ts, brightness=100.0, faces=[FaceBox(0.4, 0.3, 0.2, 0.3, 0.9)] if face else [],
                         yaw=yaw if face else None, pitch=pitch if face else None, eye_h=eh if face else None,
                         eye_v=ev if face else None, phone_score=None, diff_prev=5.0)


def frames(spec):
    out, t = [], 0.0
    for secs, k in spec:
        for _ in range(int(secs * 4)):
            out.append(feat(t, **k))
            t += 0.25
    return out


def rows(events):
    return [(e.kind, round(e.start, 2), round(e.end, 2), e.counted) for e in events]


def test_without_the_eye_check_it_is_the_browser_rule():
    rnd = random.Random(7)
    spec = []
    for _ in range(60):
        k = rnd.choice([{}, {"yaw": 35.0}, {"pitch": -30.0}, {"face": False}, {"eh": 0.9}])
        spec.append((rnd.choice([0.5, 2, 6, 9]), k))
    fs = frames([(4, {})] + spec)
    old = [(e.kind, e.start, e.end) for e in detect_old(fs) if e.kind == "gaze_away"]
    assert [(e.kind, e.start, e.end) for e in detect_browser(fs)] == old


def test_eyes_alone_make_an_eye_only_event():
    fs = frames([(4, {}), (6, {"eh": 0.5}), (3, {})])
    assert detect_browser(fs) == []
    assert rows(detect_browser(fs, eye_thresh=0.4)) == [("gaze_away_eye", 4.0, 10.0, True)]
    assert rows(detect_browser(fs, eye_thresh=0.4, eye_counted=False)) == [("gaze_away_eye", 4.0, 10.0, False)]
    assert detect_browser(fs, eye_thresh=0.6) == []


def test_an_event_with_a_head_turn_is_a_plain_gaze_away_and_stays_counted():
    fs = frames([(4, {}), (3, {"eh": 0.5}), (3, {"yaw": 35.0}), (3, {})])
    assert rows(detect_browser(fs, eye_thresh=0.4, eye_counted=False)) == [("gaze_away", 4.0, 10.0, True)]


def test_a_short_return_inside_an_open_event_keeps_the_head_turn():
    fs = frames([(4, {}), (6, {"yaw": 35.0}), (0.5, {}), (6, {"eh": 0.5}), (3, {})])
    assert [e.kind for e in detect_browser(fs, eye_thresh=0.4)] == ["gaze_away"]


def test_the_eye_baseline_is_the_mean_of_the_first_three_seconds():
    # looking 0.3 to the side all along is the baseline, not an event; 0.3 + 0.5 off it is
    fs = frames([(4, {"eh": 0.3}), (6, {"eh": 0.8}), (3, {"eh": 0.3})])
    assert detect_browser(frames([(13, {"eh": 0.3})]), eye_thresh=0.4) == []
    assert [e.kind for e in detect_browser(fs, eye_thresh=0.4)] == ["gaze_away_eye"]
