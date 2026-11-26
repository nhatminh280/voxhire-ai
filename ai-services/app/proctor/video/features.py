"""Per-frame features for the server-side proctor check (MediaPipe Tasks, IMAGE mode, CPU).

Three models, fetched at image build by scripts/fetch_vision_models.py (Apache 2.0, never committed):
  - FaceLandmarker (num_faces=1, blendshapes and transformation matrix on): head pose and eye direction;
  - FaceDetector (BlazeFace short range): every face box, to count faces;
  - ObjectDetector (EfficientDet-Lite2, allowlist "cell phone"): phone score, only every `phone_every`-th frame.

The rules (thresholds, episodes) live elsewhere; this module only measures. A missing model file means `load` returns
None and the server check is off ("not checked"). Frames and landmarks are never logged.

Coordinates and signs (the same for the recording as the camera saw it, not mirrored):
  yaw    degrees, positive = face turned toward image right (+x); pitch degrees, positive = looking up (+y of the face).
  eye_h  -1..1, positive = eyes toward image right; eye_v -1..1, positive = eyes up.
"""
import logging
import math
import os
from dataclasses import dataclass
from typing import Callable, Iterable, Iterator, Mapping, Sequence

import numpy as np

from app.proctor.video.frames import Frame

logger = logging.getLogger(__name__)

LANDMARKER_FILE = "face_landmarker.task"
DETECTOR_FILE = "blaze_face_short_range.tflite"
OBJECT_FILE = "efficientdet_lite2.tflite"
PHONE_CATEGORY = "cell phone"
PHONE_SCORE_FLOOR = 0.2  # (Claude chọn) the detector reports from here so the rules can pick the threshold (phone_min_score)
IRIS_WEIGHT = 0.5  # (Claude chọn) eye_h / eye_v = IRIS_WEIGHT * iris offset + (1 - IRIS_WEIGHT) * blendshape value
MIN_LID_OPEN = 0.15  # (Claude chọn) lid gap / eye width below this: eye closed, no vertical iris offset
IRIS_V_GAIN = 2.0  # (Claude chọn) the iris moves ~1/3 as far vertically as horizontally; measured on one OEP clip only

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
    diff_prev: float  # mean abs gray difference to the previous kept frame (0-255); 0 for the first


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
    own axes (so a tilted head does not leak into it). h > 0: toward image right; v > 0: up. v is scaled by IRIS_V_GAIN
    because the iris moves less vertically than horizontally, and is None while the eye is nearly closed (lid gap)."""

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
    h = float(np.dot(delta, ux)) / (eye_w / 2)
    v = None
    if float(np.linalg.norm(xy("upper") - xy("lower"))) / eye_w >= MIN_LID_OPEN:
        v = _clamp(IRIS_V_GAIN * float(np.dot(delta, up_dir)) / (eye_w / 2))
    return _clamp(h), v


def _mean(values: Iterable[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def _blend(bs: Mapping[str, float], names: Sequence[tuple[str, float]]) -> float | None:
    """Mean of the signed blendshape values that are present (name, sign)."""
    return _mean(sign * bs[n] for n, sign in names if n in bs)


def eye_gaze(
    points: Sequence | None, blendshapes: Mapping[str, float], width: int, height: int
) -> tuple[float | None, float | None]:
    """Eye direction (eye_h, eye_v) in -1..1: the mean of the iris offset and the eyeLook* blendshapes.

    Iris offset: per eye, the iris centre (landmarks 468 / 473) relative to the midpoint of the eye corners (33-133 /
    362-263), along the corner line for h and perpendicular to it for v, divided by half the eye width (v times
    IRIS_V_GAIN), then averaged over both eyes. The lids (159-145 / 386-374) only tell when the eye is closed: measured
    against the lid midpoint the vertical offset did not follow the blendshapes (the lids move with the gaze). Blendshapes (subject's left eye is on the image right): h =
    mean(outLeft - inLeft, inRight - outRight), v = mean(upLeft - downLeft, upRight - downRight), all in 0-1 steps, so
    the result is signed. When only one source exists it is used alone. Both are weighted IRIS_WEIGHT / (1 - IRIS_WEIGHT).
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

    def combine(iris, bs):
        if iris is None and bs is None:
            return None
        if iris is None:
            return _clamp(bs)
        if bs is None:
            return _clamp(iris)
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
    def load(cls, model_dir: str | None) -> "VisionModels | None":
        """Load the MediaPipe models from `model_dir`, or return None (one INFO line) when any file is missing or unloadable."""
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
            return _load_mediapipe(model_dir)
        except Exception as exc:  # corrupt file, mediapipe missing: off, not a crash
            logger.warning("proctor video: vision models failed to load (%s), server video check off (not checked)",
                           type(exc).__name__)
            return None


def _load_mediapipe(model_dir: str) -> VisionModels:
    import mediapipe as mp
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
        vision.FaceDetectorOptions(base_options=path(DETECTOR_FILE), running_mode=mode)
    )
    objects = vision.ObjectDetector.create_from_options(
        vision.ObjectDetectorOptions(
            base_options=path(OBJECT_FILE),
            running_mode=mode,
            category_allowlist=[PHONE_CATEGORY],
            score_threshold=PHONE_SCORE_FLOOR,
            max_results=3,
        )
    )

    def image(rgb: np.ndarray):
        return mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))

    def detect_faces(rgb):
        h, w = rgb.shape[:2]
        out = []
        for det in detector.detect(image(rgb)).detections:
            bb = det.bounding_box
            score = det.categories[0].score if det.categories else 0.0
            out.append(FaceBox(bb.origin_x / w, bb.origin_y / h, bb.width / w, bb.height / h, float(score)))
        return out

    def landmark(rgb):
        res = landmarker.detect(image(rgb))
        if not res.face_landmarks:
            return None
        h, w = rgb.shape[:2]
        yaw, pitch = yaw_pitch(res.facial_transformation_matrixes[0]) if res.facial_transformation_matrixes else (None, None)
        bs = {c.category_name: float(c.score) for c in res.face_blendshapes[0]} if res.face_blendshapes else {}
        eye_h, eye_v = eye_gaze(res.face_landmarks[0], bs, w, h)
        return Landmarks(yaw, pitch, eye_h, eye_v)

    def detect_phone(rgb):
        scores = [c.score for d in objects.detect(image(rgb)).detections for c in d.categories
                  if c.category_name == PHONE_CATEGORY]
        return float(max(scores)) if scores else 0.0

    return VisionModels(detect_faces, landmark, detect_phone, (landmarker.close, detector.close, objects.close))


def _gray(rgb: np.ndarray) -> np.ndarray:
    r, g, b = (rgb[..., i].astype(np.uint16) for i in range(3))
    return ((r * 77 + g * 150 + b * 29) >> 8).astype(np.uint8)


def extract(frames: Iterable[Frame], models: VisionModels, phone_every: int = 4) -> Iterator[FrameFeatures]:
    """Run the models over frames lazily; one FrameFeatures per frame. The phone detector runs on frames 0, N, 2N, ...

    Faces are not filtered here (the rules do that later). `diff_prev` is the mean abs gray difference to the previous
    kept frame.
    """
    prev_gray: np.ndarray | None = None
    count = 0
    for i, fr in enumerate(frames):
        gray = _gray(fr.rgb)
        diff = 0.0
        if prev_gray is not None and prev_gray.shape == gray.shape:
            diff = float(np.abs(gray.astype(np.int16) - prev_gray.astype(np.int16)).mean())
        prev_gray = gray
        lm = models.landmark(fr.rgb)
        phone = models.detect_phone(fr.rgb) if i % max(1, phone_every) == 0 else None
        yield FrameFeatures(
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
        count += 1
    logger.info("proctor video: features for %d frames", count)
