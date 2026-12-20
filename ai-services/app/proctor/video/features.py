"""Per-frame features for the server-side proctor check (MediaPipe Tasks in IMAGE mode + onnxruntime).

MediaPipe runs on the CPU. The phone model runs on the GPU when PROCTOR_PHONE_DEVICE=cuda and the image has
onnxruntime-gpu (the AI image's default, ORT_GPU=1), otherwise on the CPU.

Three models, fetched at image build by scripts/fetch_vision_models.py (Apache 2.0, never committed):
  - FaceLandmarker (num_faces=1, blendshapes and transformation matrix on): head pose and eye direction;
  - FaceDetector (BlazeFace short range): every face box, to count faces;
  - D-FINE-S (COCO, ONNX on onnxruntime): phone score = the best "cell phone" query, only every `phone_every`-th frame.
    It replaced EfficientDet-Lite2 on 30/11: a phone that only shows a corner is caught far more often, at the same
    false-alarm rate on OEP (__document__/proctor-video/README.md, "Đổi model điện thoại").

The rules (thresholds, episodes) live elsewhere; this module only measures. A missing model file means `load` returns
None and the server check is off ("not checked"). Frames and landmarks are never logged.

Coordinates and signs (the same for the recording as the camera saw it, not mirrored):
  yaw    degrees, positive = face turned toward image right (+x); pitch degrees, positive = looking up (+y of the face).
  eye_h  -1..1, positive = eyes toward image right; eye_v -1..1, positive = eyes up.
"""
import logging
import math
import os
import re
from dataclasses import dataclass
from typing import Callable, Iterable, Iterator, Mapping, Sequence

import numpy as np

from app.proctor.video.frames import Frame

logger = logging.getLogger(__name__)

LANDMARKER_FILE = "face_landmarker.task"
DETECTOR_FILE = "blaze_face_short_range.tflite"
OBJECT_FILE = "dfine_s_coco.onnx"
PHONE_CLASS = 67  # "cell phone" in the 80-class COCO order of D-FINE's logits (config id2label)
PHONE_INPUT = 640  # the model's square input; smaller inputs were faster but missed more corners (README)
PHONE_THREADS = 2  # = pool.MAX_CPUS: the analysis child is pinned to that many CPUs
PHONE_DEVICE_ENV = "PROCTOR_PHONE_DEVICE"  # cuda | cpu (default)
PHONE_SCORE_FLOOR = 0.2  # (Claude chọn) the detector reports from here so the rules can pick the threshold (phone_min_score)
FACE_MIN_SCORE = 0.6  # = VideoRules.face_min_score: the face detector's own cut-off, set explicitly (its default is 0.5)
MIN_LID_OPEN = 0.15  # (Claude chọn) lid gap / eye width below this: eye closed, no vertical iris offset
# Eye direction is built from two sources on different scales, so each is divided by its typical full-turn value first
# (Claude chọn, from the eye anatomy and one OEP clip; Task 7 tunes thresholds, not these):
IRIS_H_FULL = 0.5  # iris centre can travel about half of the eye's half-width sideways (iris diameter ~ 0.45 of eye width)
IRIS_V_FULL = 0.3  # and about a third of it vertically (the lids limit it)
BLEND_FULL = 0.8  # eyeLook* blendshape difference that stands for a full turn (scores rarely go above ~0.8)
IRIS_WEIGHT = 0.5  # weight of the iris source; the blendshape source gets 1 - IRIS_WEIGHT. With one source missing, the
#                    other is used alone on the same normalised scale, so the output does not jump.

# MediaPipe face mesh indices (478 points with iris): subject's right eye is on the image left.
_RIGHT = {"outer": 33, "inner": 133, "upper": 159, "lower": 145, "iris": 468}
_LEFT = {"inner": 362, "outer": 263, "upper": 386, "lower": 374, "iris": 473}


@dataclass(frozen=True)
class FaceBox:
    """A face box normalised to 0-1 (x, y = top-left corner), with the detector score."""

    x: float
    y: float
    w: float
    h: float
    score: float


@dataclass(frozen=True)
class Landmarks:
    """What the landmarker gives for the main face. Any field is None when it could not be measured."""

    yaw: float | None
    pitch: float | None
    eye_h: float | None
    eye_v: float | None


@dataclass(frozen=True)
class FrameFeatures:
    """All measurements for one kept frame."""

    ts: float
    brightness: float
    faces: list[FaceBox]
    yaw: float | None
    pitch: float | None
    eye_h: float | None
    eye_v: float | None
    phone_score: float | None  # None on frames the phone detector skipped
    diff_prev: float | None  # mean abs gray difference to the previous kept frame (0-255); 0.0 for the first frame and
    #                          None when the frame size changed (no comparison, must not read as "frozen")


def yaw_pitch(matrix) -> tuple[float | None, float | None]:
    """Head yaw and pitch (degrees) from the landmarker's 4x4 facial transformation matrix.

    The matrix maps the canonical face to the camera (x right, y up, z toward the camera; the canonical face looks along
    +z). Its upper-left 3x3 is a rotation times a uniform scale, so the face's forward direction is the third column,
    normalised: f = (fx, fy, fz). Then yaw = atan2(fx, fz) (positive = toward +x) and pitch = atan2(fy, hypot(fx, fz))
    (positive = up). Roll is not needed and not computed. Returns (None, None) for a missing or degenerate matrix.
    """
    try:
        m = np.asarray(matrix, dtype=np.float64)
        if m.shape != (4, 4):
            return None, None
        f = m[:3, 2]
        norm = float(np.linalg.norm(f))
        if not math.isfinite(norm) or norm < 1e-9:
            return None, None
        fx, fy, fz = f / norm
        return math.degrees(math.atan2(fx, fz)), math.degrees(math.atan2(fy, math.hypot(fx, fz)))
    except (TypeError, ValueError):
        return None, None


def _clamp(v: float) -> float:
    return max(-1.0, min(1.0, v))


def _iris_offsets(pts: Sequence, width: int, height: int, idx: Mapping[str, int]) -> tuple[float | None, float | None]:
    """Iris centre relative to the eye centre (midpoint of the two corners), in units of half the eye width, along the eye's
    own axes (so a tilted head does not leak into it), then divided by IRIS_H_FULL / IRIS_V_FULL (the typical full-turn
    travel) and clamped to -1..1. h > 0: toward image right; v > 0: up. v is None while the eye is nearly closed."""

    def xy(name):
        p = pts[idx[name]]
        return np.array([p.x * width, p.y * height], dtype=np.float64)

    a, b = (xy("outer"), xy("inner")) if idx is _RIGHT else (xy("inner"), xy("outer"))  # a = image-left corner
    axis = b - a
    eye_w = float(np.linalg.norm(axis))
    if eye_w < 1e-6:
        return None, None
    ux = axis / eye_w
    up_dir = np.array([ux[1], -ux[0]])  # perpendicular to the corner line; image y grows downward
    if up_dir[1] > 0:
        up_dir = -up_dir
    delta = xy("iris") - (a + b) / 2
    h = float(np.dot(delta, ux)) / (eye_w / 2) / IRIS_H_FULL
    v = None
    if float(np.linalg.norm(xy("upper") - xy("lower"))) / eye_w >= MIN_LID_OPEN:
        v = _clamp(float(np.dot(delta, up_dir)) / (eye_w / 2) / IRIS_V_FULL)
    return _clamp(h), v


def _mean(values: Iterable[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def _blend(bs: Mapping[str, float], names: Sequence[tuple[str, float]]) -> float | None:
    """Signed sum of the blendshape values that are present, e.g. out - in for one eye (None when none is present)."""
    vals = [sign * bs[n] for n, sign in names if n in bs]
    return sum(vals) if vals else None


def eye_gaze(
    points: Sequence | None, blendshapes: Mapping[str, float], width: int, height: int
) -> tuple[float | None, float | None]:
    """Eye direction (eye_h, eye_v) in -1..1: a weighted mix of two sources, each first put on a -1..1 scale.

    Iris source: per eye, the iris centre (landmarks 468 / 473) relative to the midpoint of the eye corners (33-133 /
    362-263), along the corner line for h and perpendicular to it for v, in units of half the eye width, divided by
    IRIS_H_FULL / IRIS_V_FULL, then averaged over both eyes. The lids (159-145 / 386-374) only tell when the eye is
    closed: measured against the lid midpoint, the vertical offset did not follow the blendshapes (the lids move with the
    gaze).

    Blendshape source (the subject's left eye is on the image right): per eye out - in (h) and up - down (v), averaged
    over both eyes, divided by BLEND_FULL.

    Mix: IRIS_WEIGHT * iris + (1 - IRIS_WEIGHT) * blendshape, clamped. If a source is missing the other one is used alone;
    both are on the same normalised scale, so the value does not jump when one drops out (for instance the iris v while
    the lids narrow).
    """
    iris_h = iris_v = None
    if points is not None and len(points) >= 478:
        rh, rv = _iris_offsets(points, width, height, _RIGHT)
        lh, lv = _iris_offsets(points, width, height, _LEFT)
        iris_h, iris_v = _mean([rh, lh]), _mean([rv, lv])
    bs_h = _mean(
        [
            _blend(blendshapes, [("eyeLookOutLeft", 1), ("eyeLookInLeft", -1)]),
            _blend(blendshapes, [("eyeLookInRight", 1), ("eyeLookOutRight", -1)]),
        ]
    )
    bs_v = _mean(
        [
            _blend(blendshapes, [("eyeLookUpLeft", 1), ("eyeLookDownLeft", -1)]),
            _blend(blendshapes, [("eyeLookUpRight", 1), ("eyeLookDownRight", -1)]),
        ]
    )
    if bs_h is not None:
        bs_h = _clamp(bs_h / BLEND_FULL)
    if bs_v is not None:
        bs_v = _clamp(bs_v / BLEND_FULL)

    def combine(iris, bs):
        if iris is None and bs is None:
            return None
        if iris is None:
            return bs
        if bs is None:
            return iris
        return _clamp(IRIS_WEIGHT * iris + (1 - IRIS_WEIGHT) * bs)

    return combine(iris_h, bs_h), combine(iris_v, bs_v)


@dataclass
class VisionModels:
    """The three detectors as plain callables on an HxWx3 uint8 RGB array (so tests can inject fakes).

    One instance serves one session at a time: MediaPipe task objects are not shared across threads.
    """

    detect_faces: Callable[[np.ndarray], list[FaceBox]]
    landmark: Callable[[np.ndarray], Landmarks | None]
    detect_phone: Callable[[np.ndarray], float]
    _closers: tuple = ()

    def close(self) -> None:
        for closer in self._closers:
            try:
                closer()
            except Exception:  # closing must never raise into the caller
                pass

    @classmethod
    def load(cls, model_dir: str | None, face_min_score: float = FACE_MIN_SCORE) -> "VisionModels | None":
        """Load the three vision models from `model_dir`, or return None (one INFO line) when any file is missing or
        unloadable.

        `face_min_score` is the face detector's own cut-off (default FACE_MIN_SCORE, the rules' face_min_score)."""
        files = [LANDMARKER_FILE, DETECTOR_FILE, OBJECT_FILE]
        if not model_dir or not os.path.isdir(model_dir):
            logger.info("proctor video: no vision model directory, server video check off (not checked)")
            return None
        missing = [f for f in files if not os.path.isfile(os.path.join(model_dir, f))]
        if missing:
            logger.info("proctor video: %d of %d vision model files missing, server video check off (not checked)",
                        len(missing), len(files))
            return None
        try:
            return _load_models(model_dir, face_min_score)
        except Exception as exc:  # corrupt file, mediapipe / onnxruntime missing: off, not a crash
            logger.warning("proctor video: vision models failed to load (%s%s), server video check off (not checked)",
                           type(exc).__name__, _missing_library(exc))
            return None


_LIB_RE = re.compile(r"(?<![\w/.+-])(lib[\w.+-]*\.so(?:\.\d+)*)\s*:\s*cannot open shared object file")


def _missing_library(exc: Exception) -> str:
    """", missing libEGL.so.1" for a loader OSError (a system library name, never a path), else ""."""
    if not isinstance(exc, OSError):
        return ""
    m = _LIB_RE.search(str(exc))
    return f", missing {m.group(1)}" if m else ""


def _unit(v: float) -> float:
    return max(0.0, min(1.0, v))


def faces_from_result(result, width: int, height: int) -> list[FaceBox]:
    """FaceDetectorResult -> FaceBox list, normalised by the image size and clamped to the frame (0-1, x + w <= 1)."""
    out = []
    for det in result.detections:
        bb = det.bounding_box
        score = det.categories[0].score if det.categories else 0.0
        x, y = _unit(bb.origin_x / width), _unit(bb.origin_y / height)
        w, h = _unit((bb.origin_x + bb.width) / width) - x, _unit((bb.origin_y + bb.height) / height) - y
        out.append(FaceBox(x, y, max(0.0, w), max(0.0, h), float(score or 0.0)))
    return out


def blendshapes_from_categories(categories) -> dict[str, float]:
    """A blendshape category list -> {name: score}; entries without a name are skipped."""
    return {c.category_name: float(c.score or 0.0) for c in categories if c.category_name}


def landmarks_from_result(result, width: int, height: int) -> Landmarks | None:
    """FaceLandmarkerResult -> Landmarks for the first face (yaw/pitch from the matrix, eyes from landmarks + blendshapes).

    None when no face was found. A missing matrix or blendshape list only leaves those parts None / empty.
    """
    if not result.face_landmarks:
        return None
    matrices = result.facial_transformation_matrixes
    yaw, pitch = yaw_pitch(matrices[0]) if matrices is not None and len(matrices) else (None, None)
    bs = blendshapes_from_categories(result.face_blendshapes[0]) if result.face_blendshapes else {}
    eye_h, eye_v = eye_gaze(result.face_landmarks[0], bs, width, height)
    return Landmarks(yaw, pitch, eye_h, eye_v)


def phone_input(rgb: np.ndarray) -> np.ndarray:
    """HxWx3 uint8 RGB -> the D-FINE input (1, 3, PHONE_INPUT, PHONE_INPUT) float32 in 0-1 (bilinear resize, no
    mean/std: the model's preprocessor_config has do_normalize false)."""
    import cv2

    x = cv2.resize(rgb, (PHONE_INPUT, PHONE_INPUT), interpolation=cv2.INTER_LINEAR)
    return (x.astype(np.float32) / 255.0).transpose(2, 0, 1)[None]


def phone_score_from_logits(logits: np.ndarray) -> float:
    """D-FINE logits (queries x 80 classes) -> the best "cell phone" probability (sigmoid: the model is trained with a
    focal loss, one independent score per class), or 0.0 below PHONE_SCORE_FLOOR."""
    score = float(1.0 / (1.0 + np.exp(-float(np.max(logits[:, PHONE_CLASS])))))
    return score if score >= PHONE_SCORE_FLOOR else 0.0


def phone_providers(device: str | None = None, available: Sequence[str] | None = None) -> list[str]:
    """onnxruntime providers for the phone model. `cuda` (or `gpu`): the GPU first, the CPU for any op it lacks; when
    this onnxruntime has no CUDA provider (CPU package, no GPU passed to the container) a warning and the CPU. Anything
    else: the CPU. `device` defaults to PROCTOR_PHONE_DEVICE."""
    if device is None:
        device = os.environ.get(PHONE_DEVICE_ENV, "")
    if device.strip().lower() not in ("cuda", "gpu"):
        return ["CPUExecutionProvider"]
    if available is None:
        import onnxruntime

        preload = getattr(onnxruntime, "preload_dlls", None)  # CUDA / cuDNN from the nvidia-* wheels (onnxruntime-gpu)
        if preload is not None:
            try:
                preload()
            except Exception as exc:  # missing libraries: the provider check below then fails over to the CPU
                logger.warning("phone model: CUDA libraries not loaded (%s)", type(exc).__name__)
        available = onnxruntime.get_available_providers()
    if "CUDAExecutionProvider" in available:
        return ["CUDAExecutionProvider", "CPUExecutionProvider"]
    logger.warning("phone model: %s=%s but this onnxruntime has no CUDA provider, using the CPU", PHONE_DEVICE_ENV, device)
    return ["CPUExecutionProvider"]


def _load_models(model_dir: str, face_min_score: float = FACE_MIN_SCORE) -> VisionModels:
    import mediapipe as mp
    import onnxruntime
    from mediapipe.tasks.python import BaseOptions, vision

    def path(name):
        return BaseOptions(model_asset_path=os.path.join(model_dir, name))

    mode = vision.RunningMode.IMAGE
    landmarker = vision.FaceLandmarker.create_from_options(
        vision.FaceLandmarkerOptions(
            base_options=path(LANDMARKER_FILE),
            running_mode=mode,
            num_faces=1,
            output_face_blendshapes=True,
            output_facial_transformation_matrixes=True,
        )
    )
    detector = vision.FaceDetector.create_from_options(
        vision.FaceDetectorOptions(
            base_options=path(DETECTOR_FILE), running_mode=mode, min_detection_confidence=face_min_score
        )
    )
    opts = onnxruntime.SessionOptions()
    opts.intra_op_num_threads = PHONE_THREADS
    opts.inter_op_num_threads = 1
    # no busy-waiting between calls: the idle phone threads would otherwise spin on the CPUs MediaPipe needs
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    phone = onnxruntime.InferenceSession(os.path.join(model_dir, OBJECT_FILE), sess_options=opts,
                                         providers=phone_providers())
    logger.info("phone model: D-FINE-S on %s", "GPU" if phone.get_providers()[0] == "CUDAExecutionProvider" else "CPU")

    def image(rgb: np.ndarray):
        return mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))

    def detect_faces(rgb):
        h, w = rgb.shape[:2]
        return faces_from_result(detector.detect(image(rgb)), w, h)

    def landmark(rgb):
        h, w = rgb.shape[:2]
        return landmarks_from_result(landmarker.detect(image(rgb)), w, h)

    def detect_phone(rgb):
        return phone_score_from_logits(phone.run(["logits"], {"pixel_values": phone_input(rgb)})[0][0])

    return VisionModels(detect_faces, landmark, detect_phone, (landmarker.close, detector.close))


def _gray(rgb: np.ndarray) -> np.ndarray:
    r, g, b = (rgb[..., i].astype(np.uint16) for i in range(3))
    return ((r * 77 + g * 150 + b * 29) >> 8).astype(np.uint8)


def extract(frames: Iterable[Frame], models: VisionModels, phone_every: int = 4) -> Iterator[FrameFeatures]:
    """Run the models over frames lazily; one FrameFeatures per frame. The phone detector runs on frames 0, N, 2N, ...

    Faces are not filtered here (the rules do that later). `diff_prev` is the mean abs gray difference to the previous
    kept frame: 0.0 for the first frame, None when the frame size changed. A frame whose models raise is skipped (not
    yielded); the first such error is logged with its type, and the total is logged at the end, so the run goes on.
    """
    prev_gray: np.ndarray | None = None
    count = errors = 0
    for i, fr in enumerate(frames):
        try:
            gray = _gray(fr.rgb)
            diff: float | None = 0.0
            if prev_gray is not None:
                if prev_gray.shape == gray.shape:
                    diff = float(np.abs(gray.astype(np.int16) - prev_gray.astype(np.int16)).mean())
                else:
                    diff = None
            lm = models.landmark(fr.rgb)
            phone = models.detect_phone(fr.rgb) if i % max(1, phone_every) == 0 else None
            feat = FrameFeatures(
                ts=fr.ts,
                brightness=fr.brightness,
                faces=models.detect_faces(fr.rgb),
                yaw=lm.yaw if lm else None,
                pitch=lm.pitch if lm else None,
                eye_h=lm.eye_h if lm else None,
                eye_v=lm.eye_v if lm else None,
                phone_score=phone,
                diff_prev=diff,
            )
        except Exception as exc:  # one bad frame must not end the run
            errors += 1
            if errors == 1:
                logger.warning("proctor video: frame skipped after %s (further errors are only counted)", type(exc).__name__)
            continue
        prev_gray = gray
        count += 1
        yield feat
    logger.info("proctor video: features for %d frames, %d skipped on errors", count, errors)
