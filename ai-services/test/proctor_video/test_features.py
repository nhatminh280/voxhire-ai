"""Per-frame features: injected fake detectors (always) and the real MediaPipe models (when present)."""
import logging
import os

import numpy as np
import pytest

from app.proctor.video.features import (
    IRIS_V_GAIN,
    FaceBox,
    FrameFeatures,
    Landmarks,
    VisionModels,
    extract,
    eye_gaze,
    yaw_pitch,
)
from app.proctor.video.frames import Frame

MODEL_DIR = os.environ.get("PROCTOR_VISION_MODEL_DIR", "")
needs_models = pytest.mark.skipif(
    not (MODEL_DIR and os.path.isdir(MODEL_DIR)), reason="PROCTOR_VISION_MODEL_DIR not set"
)


def _frame(ts: float, value: int = 100) -> Frame:
    return Frame(ts=ts, rgb=np.full((48, 64, 3), value, np.uint8), brightness=float(value))


def _fake_models(calls: dict) -> VisionModels:
    def faces(rgb):
        calls["faces"] += 1
        return [FaceBox(0.4, 0.3, 0.2, 0.3, 0.9), FaceBox(0.1, 0.1, 0.1, 0.1, 0.5)]

    def landmark(rgb):
        return Landmarks(yaw=12.0, pitch=-5.0, eye_h=0.1, eye_v=-0.2)

    def phone(rgb):
        calls["phone"] += 1
        return 0.7

    return VisionModels(detect_faces=faces, landmark=landmark, detect_phone=phone)


def test_missing_models_none(tmp_path, caplog):
    with caplog.at_level(logging.INFO):
        assert VisionModels.load(str(tmp_path)) is None
        assert VisionModels.load("") is None
        assert VisionModels.load(str(tmp_path / "nope")) is None


def test_partial_models_none(tmp_path):
    (tmp_path / "face_landmarker.task").write_bytes(b"x")
    assert VisionModels.load(str(tmp_path)) is None


def test_extract_with_fake_models():
    calls = {"faces": 0, "phone": 0}
    frames = [_frame(10.0 + i * 0.25) for i in range(9)]
    out = list(extract(frames, _fake_models(calls), phone_every=4))
    assert len(out) == 9 and all(isinstance(o, FrameFeatures) for o in out)
    assert [o.phone_score is not None for o in out] == [i % 4 == 0 for i in range(9)]
    assert calls["phone"] == 3 and calls["faces"] == 9
    assert len(out[0].faces) == 2  # nothing filtered here: the rules filter later
    assert (out[0].yaw, out[0].pitch, out[0].eye_h, out[0].eye_v) == (12.0, -5.0, 0.1, -0.2)
    assert out[0].diff_prev == 0.0 and all(o.diff_prev == 0.0 for o in out)  # identical frames
    assert out[3].ts == 10.75 and out[3].brightness == 100.0


def test_diff_prev_measures_change():
    calls = {"faces": 0, "phone": 0}
    out = list(extract([_frame(0, 100), _frame(0.25, 110), _frame(0.5, 110)], _fake_models(calls)))
    assert out[0].diff_prev == 0.0
    assert out[1].diff_prev == pytest.approx(10.0, abs=0.5)
    assert out[2].diff_prev == 0.0


def test_no_face_gives_none_pose():
    models = VisionModels(detect_faces=lambda rgb: [], landmark=lambda rgb: None, detect_phone=lambda rgb: 0.0)
    f = next(extract([_frame(0)], models))
    assert f.faces == [] and f.yaw is None and f.pitch is None and f.eye_h is None and f.eye_v is None


def test_extract_is_lazy():
    calls = {"faces": 0, "phone": 0}
    it = extract((_frame(i * 0.25) for i in range(100)), _fake_models(calls))
    next(it)
    assert calls["faces"] == 1


def _rot_y(deg):
    a = np.radians(deg)
    return np.array([[np.cos(a), 0, np.sin(a)], [0, 1, 0], [-np.sin(a), 0, np.cos(a)]])


def _rot_x(deg):
    a = np.radians(deg)
    return np.array([[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]])


def _matrix(r, scale=1.0):
    m = np.eye(4)
    m[:3, :3] = r * scale
    return m


def test_yaw_pitch_identity_and_scale():
    assert yaw_pitch(_matrix(np.eye(3))) == (pytest.approx(0, abs=1e-6), pytest.approx(0, abs=1e-6))
    assert yaw_pitch(_matrix(np.eye(3), scale=7.5)) == (pytest.approx(0, abs=1e-6), pytest.approx(0, abs=1e-6))


def test_yaw_pitch_angles_and_signs():
    yaw, pitch = yaw_pitch(_matrix(_rot_y(30)))
    assert yaw == pytest.approx(30, abs=1e-6) and pitch == pytest.approx(0, abs=1e-6)
    yaw, pitch = yaw_pitch(_matrix(_rot_y(-20)))
    assert yaw == pytest.approx(-20, abs=1e-6)
    yaw, pitch = yaw_pitch(_matrix(_rot_x(-25)))  # rotating the face toward +y (up) gives positive pitch
    assert pitch == pytest.approx(25, abs=1e-6) and yaw == pytest.approx(0, abs=1e-6)
    yaw, pitch = yaw_pitch(_matrix(_rot_x(25), scale=3.0))
    assert pitch == pytest.approx(-25, abs=1e-6)


def test_yaw_pitch_bad_matrix_is_none():
    assert yaw_pitch(None) == (None, None)
    assert yaw_pitch(np.zeros((4, 4))) == (None, None)
    assert yaw_pitch(np.eye(3)) == (None, None)


class _P:
    def __init__(self, x, y):
        self.x, self.y = x, y


def _eyes(iris_dx=0.0, iris_dy=0.0):
    """478 landmarks on a 100x100 image: eyes at y=0.4, 0.2 wide, iris offset in units of half eye width."""
    pts = [_P(0.5, 0.5)] * 478

    # right eye (subject's right, image left): 33 outer-left, 133 inner-right, lids 159/145, iris centre 468
    pts[33], pts[133] = _P(0.2, 0.4), _P(0.4, 0.4)
    pts[159], pts[145] = _P(0.3, 0.37), _P(0.3, 0.43)
    pts[468] = _P(0.3 + iris_dx * 0.1, 0.4 - iris_dy * 0.03)
    # left eye (image right): 362 inner-left, 263 outer-right, lids 386/374, iris centre 473
    pts[362], pts[263] = _P(0.6, 0.4), _P(0.8, 0.4)
    pts[386], pts[374] = _P(0.7, 0.37), _P(0.7, 0.43)
    pts[473] = _P(0.7 + iris_dx * 0.1, 0.4 - iris_dy * 0.03)
    return pts


def test_eye_gaze_centered():
    h, v = eye_gaze(_eyes(), {}, 100, 100)
    assert h == pytest.approx(0, abs=1e-6) and v == pytest.approx(0, abs=1e-6)


def test_eye_gaze_iris_offset_signs():
    h, v = eye_gaze(_eyes(iris_dx=0.5), {}, 100, 100)
    assert h == pytest.approx(0.5, abs=1e-6)  # iris toward image right is positive
    h, v = eye_gaze(_eyes(iris_dy=0.5), {}, 100, 100)
    assert v == pytest.approx(0.15 * IRIS_V_GAIN, abs=1e-6)  # iris above the corner line is positive (looking up)
    h, v = eye_gaze(_eyes(iris_dx=-0.5, iris_dy=-0.5), {}, 100, 100)
    assert h < 0 and v < 0


def test_eye_gaze_blendshapes_combine_and_clamp():
    # subject's left eye looking out = toward image right; subject's right eye looking in = toward image right too
    bs = {"eyeLookOutLeft": 0.8, "eyeLookInRight": 0.8, "eyeLookUpLeft": 0.6, "eyeLookUpRight": 0.6}
    h, v = eye_gaze(_eyes(), bs, 100, 100)
    assert h == pytest.approx(0.4, abs=1e-6)  # mean of iris (0) and blendshape (0.8)
    assert v == pytest.approx(0.3, abs=1e-6)
    h, v = eye_gaze(_eyes(iris_dx=5.0), {"eyeLookOutLeft": 1.0, "eyeLookInRight": 1.0}, 100, 100)
    assert -1.0 <= h <= 1.0


def test_eye_gaze_blendshapes_only_and_nothing():
    bs = {"eyeLookDownLeft": 0.4, "eyeLookDownRight": 0.4}
    h, v = eye_gaze(None, bs, 100, 100)
    assert h is None or h == pytest.approx(0, abs=1e-6)
    assert v == pytest.approx(-0.4, abs=1e-6)
    assert eye_gaze(None, {}, 100, 100) == (None, None)


@needs_models
def test_real_models_load_and_run_on_blank_image():
    models = VisionModels.load(MODEL_DIR)
    assert models is not None
    try:
        out = list(extract([_frame(0.0, 128), _frame(0.25, 128)], models))
        assert len(out) == 2
        assert out[0].faces == [] and out[0].yaw is None
        assert out[0].phone_score is not None and 0.0 <= out[0].phone_score <= 1.0
        assert out[1].phone_score is None
    finally:
        models.close()
