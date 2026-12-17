"""Per-frame features: injected fake detectors (always) and the real models (when present)."""
import logging
import math
import os

import numpy as np
import pytest

from app.proctor.video.features import (
    BLEND_FULL,
    IRIS_H_FULL,
    IRIS_V_FULL,
    IRIS_WEIGHT,
    OBJECT_FILE,
    PHONE_CLASS,
    PHONE_INPUT,
    FaceBox,
    FrameFeatures,
    Landmarks,
    VisionModels,
    extract,
    blendshapes_from_categories,
    eye_gaze,
    faces_from_result,
    landmarks_from_result,
    phone_input,
    phone_score_from_logits,
    yaw_pitch,
)
from app.proctor.video.frames import Frame

# After the app imports on purpose: av loads first, then mediapipe (importing it first leaves av too little address space
# under the 4 GB ulimit the test runs use).
from mediapipe.tasks.python import vision  # noqa: E402
from mediapipe.tasks.python.components import containers as mpc  # noqa: E402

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


def test_missing_system_library_is_named_in_the_log(tmp_path, caplog, monkeypatch):
    # C1: in a slim image libmediapipe.so cannot find libEGL; the one log line names the library (not candidate data)
    from app.proctor.video import features as feat_mod
    for name in ("face_landmarker.task", "blaze_face_short_range.tflite", "dfine_s_coco.onnx"):
        (tmp_path / name).write_bytes(b"x")

    def boom(model_dir, face_min_score):
        raise OSError("/usr/local/lib/python3.12/site-packages/mediapipe/tasks/c/libmediapipe.so: "
                      "libEGL.so.1: cannot open shared object file: No such file or directory")

    monkeypatch.setattr(feat_mod, "_load_models", boom)
    with caplog.at_level(logging.INFO):
        assert VisionModels.load(str(tmp_path)) is None
    line = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING][-1]
    assert "OSError" in line and "libEGL.so.1" in line
    assert "/usr/local" not in line and "site-packages" not in line  # the library name only, never a path

    def other(model_dir, face_min_score):
        raise RuntimeError("corrupt /some/path/model.task")

    monkeypatch.setattr(feat_mod, "_load_models", other)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        assert VisionModels.load(str(tmp_path)) is None
    assert "/some/path" not in caplog.text and "RuntimeError" in caplog.text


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


def test_eye_gaze_iris_offset_signs_and_scale():
    h, v = eye_gaze(_eyes(iris_dx=0.25), {}, 100, 100)
    assert h == pytest.approx(0.25 / IRIS_H_FULL, abs=1e-6)  # iris toward image right is positive, on the normalised scale
    h, v = eye_gaze(_eyes(iris_dy=0.5), {}, 100, 100)
    assert v == pytest.approx(0.15 / IRIS_V_FULL, abs=1e-6)  # iris above the corner line is positive (looking up)
    h, v = eye_gaze(_eyes(iris_dx=-0.25, iris_dy=-0.5), {}, 100, 100)
    assert h < 0 and v < 0
    h, v = eye_gaze(_eyes(iris_dx=5.0), {}, 100, 100)
    assert h == 1.0  # clamped


def test_eye_gaze_blendshapes_combine_and_clamp():
    # subject's left eye looking out = toward image right; subject's right eye looking in = toward image right too
    bs = {"eyeLookOutLeft": 0.4, "eyeLookInRight": 0.4, "eyeLookUpLeft": 0.2, "eyeLookUpRight": 0.2}
    h, v = eye_gaze(_eyes(), bs, 100, 100)
    assert h == pytest.approx((1 - IRIS_WEIGHT) * 0.4 / BLEND_FULL, abs=1e-6)  # iris is 0, blendshape is normalised
    assert v == pytest.approx((1 - IRIS_WEIGHT) * 0.2 / BLEND_FULL, abs=1e-6)
    h, v = eye_gaze(_eyes(iris_dx=5.0), {"eyeLookOutLeft": 1.0, "eyeLookInRight": 1.0}, 100, 100)
    assert h == 1.0


def test_eye_gaze_out_and_in_are_a_difference():
    # looking out with the left eye while the "in" shape is also on: out - in, not the mean of the two
    h, _ = eye_gaze(None, {"eyeLookOutLeft": 0.6, "eyeLookInLeft": 0.2}, 100, 100)
    assert h == pytest.approx(0.4 / BLEND_FULL, abs=1e-6)


def test_eye_gaze_one_source_missing_keeps_the_scale():
    # the same full-turn look gives the same value from either source alone, so a source dropping out does not jump
    iris_only = eye_gaze(_eyes(iris_dx=0.25), {}, 100, 100)[0]
    bs_only = eye_gaze(None, {"eyeLookOutLeft": 0.4, "eyeLookInRight": 0.4}, 100, 100)[0]
    both = eye_gaze(_eyes(iris_dx=0.25), {"eyeLookOutLeft": 0.4, "eyeLookInRight": 0.4}, 100, 100)[0]
    assert iris_only == pytest.approx(0.5, abs=1e-6) and bs_only == pytest.approx(0.5, abs=1e-6)
    assert both == pytest.approx(0.5, abs=1e-6)


def test_eye_gaze_blendshapes_only_and_nothing():
    bs = {"eyeLookDownLeft": 0.4, "eyeLookDownRight": 0.4}
    h, v = eye_gaze(None, bs, 100, 100)
    assert h is None
    assert v == pytest.approx(-0.4 / BLEND_FULL, abs=1e-6)
    assert eye_gaze(None, {}, 100, 100) == (None, None)


def _det(x, y, w, h, score, name="face"):
    return mpc.Detection(mpc.BoundingBox(x, y, w, h), [mpc.Category(score=score, category_name=name)])


def test_faces_from_result_normalises_and_clamps():
    res = vision.FaceDetectorResult(
        [_det(160, 120, 160, 240, 0.91), _det(-20, -10, 100, 100, 0.7), _det(600, 440, 100, 100, 0.65)]
    )
    a, b, c = faces_from_result(res, 640, 480)
    assert (a.x, a.y, a.w, a.h) == pytest.approx((0.25, 0.25, 0.25, 0.5)) and a.score == pytest.approx(0.91)
    assert (b.x, b.y) == (0.0, 0.0)  # starts outside the frame: clamped
    assert b.w == pytest.approx(80 / 640) and b.h == pytest.approx(90 / 480)  # and the part outside is cut off
    assert c.x + c.w <= 1.0 and c.y + c.h <= 1.0
    for f in (a, b, c):
        assert 0.0 <= f.x <= 1.0 and 0.0 <= f.y <= 1.0 and f.w >= 0.0 and f.h >= 0.0
    assert faces_from_result(vision.FaceDetectorResult([]), 640, 480) == []


def test_blendshapes_from_categories():
    cats = [mpc.Category(score=0.3, category_name="eyeLookUpLeft"), mpc.Category(score=None, category_name="jawOpen"),
            mpc.Category(score=0.9, category_name=None)]
    assert blendshapes_from_categories(cats) == {"eyeLookUpLeft": pytest.approx(0.3), "jawOpen": 0.0}


def _landmarker_result(matrix=True, blend=True, face=True):
    pts = [mpc.NormalizedLandmark(x=p.x, y=p.y) for p in _eyes(iris_dx=0.25)]
    bs = [mpc.Category(score=0.4, category_name="eyeLookOutLeft"), mpc.Category(score=0.4, category_name="eyeLookInRight")]
    return vision.FaceLandmarkerResult(
        face_landmarks=[pts] if face else [],
        face_blendshapes=[bs] if face and blend else [],
        facial_transformation_matrixes=[_matrix(_rot_y(30), scale=4.0)] if face and matrix else [],
    )


def test_landmarks_from_result_full():
    lm = landmarks_from_result(_landmarker_result(), 100, 100)
    assert lm.yaw == pytest.approx(30, abs=1e-6) and lm.pitch == pytest.approx(0, abs=1e-6)
    assert lm.eye_h == pytest.approx(0.5, abs=1e-6)  # iris 0.5 and blendshape 0.5 on the same normalised scale
    assert lm.eye_v == pytest.approx(0.0, abs=1e-6)


def test_landmarks_from_result_parts_missing():
    assert landmarks_from_result(_landmarker_result(face=False), 100, 100) is None
    lm = landmarks_from_result(_landmarker_result(matrix=False, blend=False), 100, 100)
    assert lm.yaw is None and lm.pitch is None
    assert lm.eye_h == pytest.approx(0.5, abs=1e-6)  # iris alone


def test_phone_score_from_logits():
    logits = np.full((300, 80), -9.0, dtype=np.float32)
    logits[12, PHONE_CLASS] = 0.0  # sigmoid 0.5
    logits[40, PHONE_CLASS] = 2.0  # sigmoid 0.881: the best phone query wins
    logits[7, PHONE_CLASS - 1] = 9.0  # another class (any score) never counts
    assert phone_score_from_logits(logits) == pytest.approx(1 / (1 + math.exp(-2.0)))
    logits[40, PHONE_CLASS] = logits[12, PHONE_CLASS] = -9.0
    assert phone_score_from_logits(logits) == 0.0  # below PHONE_SCORE_FLOOR: reported as 0.0, like "no phone"
    logits[3, PHONE_CLASS] = -1.0  # sigmoid 0.269 >= floor 0.2
    assert phone_score_from_logits(logits) == pytest.approx(1 / (1 + math.exp(1.0)))


def test_phone_input_resizes_to_the_model_square():
    rgb = np.zeros((480, 640, 3), dtype=np.uint8)
    rgb[:, :, 0] = 255  # pure red, RGB order kept
    x = phone_input(rgb)
    assert x.shape == (1, 3, PHONE_INPUT, PHONE_INPUT) and x.dtype == np.float32
    assert x[0, 0].min() == pytest.approx(1.0) and x[0, 1].max() == 0.0 and x[0, 2].max() == 0.0  # 0..1, no mean/std

def test_diff_prev_none_on_size_change():
    calls = {"faces": 0, "phone": 0}
    small = Frame(ts=0.5, rgb=np.full((24, 32, 3), 100, np.uint8), brightness=100.0)
    out = list(extract([_frame(0.0), small, small], _fake_models(calls)))
    assert out[0].diff_prev == 0.0 and out[1].diff_prev is None and out[2].diff_prev == 0.0


def test_extract_skips_a_failing_frame_and_logs_once(caplog):
    calls = {"faces": 0, "phone": 0}
    models = _fake_models(calls)
    real_faces = models.detect_faces
    seen = {"n": 0}

    def flaky(rgb):
        seen["n"] += 1
        if seen["n"] in (2, 3):
            raise RuntimeError("boom")
        return real_faces(rgb)

    models.detect_faces = flaky
    with caplog.at_level(logging.INFO):
        out = list(extract([_frame(i * 0.25) for i in range(5)], models))
    assert [o.ts for o in out] == [0.0, 0.75, 1.0]  # frames 1 and 2 skipped, the run goes on
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "RuntimeError" in warnings[0].getMessage()
    assert "2 skipped" in caplog.records[-1].getMessage()
    assert "boom" not in caplog.text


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


@needs_models
def test_real_phone_model_io_matches_the_code():
    # a wrong file, export or output name would otherwise only show as "no phone ever"
    import onnxruntime

    s = onnxruntime.InferenceSession(os.path.join(MODEL_DIR, OBJECT_FILE), providers=["CPUExecutionProvider"])
    assert [i.name for i in s.get_inputs()] == ["pixel_values"]
    out = {o.name: o.shape for o in s.get_outputs()}
    assert out["logits"][1:] == [300, 80] and PHONE_CLASS < 80
    logits = s.run(["logits"], {"pixel_values": phone_input(np.full((480, 640, 3), 128, dtype=np.uint8))})[0][0]
    assert logits.shape == (300, 80)
    assert phone_score_from_logits(logits) < 0.5  # a flat grey frame is not a phone


@pytest.mark.parametrize("device", ["", "cpu", "CPU", "nonsense"])
def test_phone_model_stays_on_the_cpu_unless_cuda_is_asked(device):
    from app.proctor.video.features import phone_providers

    assert phone_providers(device, available=["CUDAExecutionProvider", "CPUExecutionProvider"]) == ["CPUExecutionProvider"]


@pytest.mark.parametrize("device", ["cuda", "GPU", " cuda "])
def test_phone_model_uses_the_gpu_when_cuda_is_asked_and_available(device):
    from app.proctor.video.features import phone_providers

    assert phone_providers(device, available=["CUDAExecutionProvider", "CPUExecutionProvider"]) == [
        "CUDAExecutionProvider", "CPUExecutionProvider"]


def test_phone_model_falls_back_to_the_cpu_without_a_cuda_provider(caplog):
    from app.proctor.video.features import phone_providers

    with caplog.at_level("WARNING"):
        assert phone_providers("cuda", available=["CPUExecutionProvider"]) == ["CPUExecutionProvider"]
    assert "no CUDA provider" in caplog.text


def test_phone_device_comes_from_the_environment(monkeypatch):
    from app.proctor.video.features import PHONE_DEVICE_ENV, phone_providers

    monkeypatch.setenv(PHONE_DEVICE_ENV, "cuda")
    assert phone_providers(available=["CUDAExecutionProvider", "CPUExecutionProvider"])[0] == "CUDAExecutionProvider"
    monkeypatch.delenv(PHONE_DEVICE_ENV)
    assert phone_providers(available=["CUDAExecutionProvider", "CPUExecutionProvider"]) == ["CPUExecutionProvider"]
