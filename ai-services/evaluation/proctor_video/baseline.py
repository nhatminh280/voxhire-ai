"""The browser's vision rules (`frontend/src/lib/proctor.js`) ported to Python over the same `FrameFeatures`.

Only the camera rules are ported: `gaze_away` and `multiple_faces`. Tab switches, paste, devices and keys are browser
events with no video equivalent. Every number below cites its line in `frontend/src/lib/proctor.js` (as of the commit this
tool was written against); the file is the reference, this port must follow it.

Differences that cannot be avoided, because the port reads the server's features and not the browser's landmarker:
  - The browser's face count `n` is the FaceLandmarker's (numFaces 3, min detection / presence confidence 0.5, lines 26-27 and
    219). `presence="landmarker"` (the default, the faithful variant) takes `n === 0` (no face: line 227) from the server's
    landmarker (a pose is there) and counts two faces (`n >= 2`, line 239) from the BlazeFace detector at score >= 0.5, with a
    landmarker face counted at least once. `presence="blazeface"` is the first port: a detector face OR a landmarker face is a
    face, so a frame the detector sees but the landmarker does not is "present". The browser would call it "away", so this
    variant makes the old rules look QUIETER (fewer gaze_away). Neither is exact: the server's landmarker runs on single
    images, the browser's on video with tracking, and the browser's likely loses the face less often.
  - The head pose comes from the same transformation matrix but with the server's formula (`features.yaw_pitch`: yaw =
    atan2(fx, fz), pitch = atan2(fy, hypot(fx, fz)) from the face's forward vector). proctor.js `headPose` (line 35) uses
    `atan2(d[8], d[10])` and `atan2(-d[9], d[5])`. The two agree for a head that only turns or only nods and differ a little
    for a mix of both, and the sign is opposite (only |deviation| is used). Not recomputed from the matrix: the cache holds the
    server's angles only.
  - The browser ticks every 250 ms of wall time on its own clock (line 10); the port uses the recording's frame times
    (4 fps by the sampling, a tick = a frame). A tick that finds no new video frame in the browser is not modelled.
"""
from dataclasses import dataclass
from typing import Iterable

from app.proctor.video.features import FrameFeatures
from evaluation.proctor_video.metrics import Event


@dataclass(frozen=True)
class OldRules:
    """The constants of proctor.js, standard profile, as measured before 04/12. proctor.js moved on 04/12 (user, after the
    cross-validation in browser_cv.py): tab grace 0.5 s, yaw 12, pitch 22, look-away 4 s (strict 3 s), eye check 0.25; that
    is OldRules(yaw_deg=12.0, pitch_deg=22.0, gaze_s=4.0) with browser_eye eye_thresh 0.25. The defaults stay so the earlier
    runs can be reproduced."""

    yaw_deg: float = 28.0  # line 12: YAW_LIMIT, degrees from the calibrated baseline
    pitch_deg: float = 22.0  # line 13: PITCH_LIMIT
    calibrate_s: float = 3.0  # line 11: CALIBRATE_MS = 3000, the baseline is the mean of the first 3 s
    gaze_s: float = 5.0  # line 47: GAZE_MS = strict ? 3000 : 5000
    faces_s: float = 2.0  # line 48: FACES_MS = strict ? 1500 : 2000
    exit_s: float = 1.0  # lines 237 and 248: back in range / single face for 1000 ms ends the episode
    min_detection_confidence: float = 0.5  # lines 26-27: minFaceDetectionConfidence
    fps: float = 4.0  # line 10: VISION_TICK_MS = 250 (~4 fps)

    @classmethod
    def for_profile(cls, profile: str = "standard") -> "OldRules":
        """`strict` shortens the two timers (lines 47-48): 3 s and 1.5 s."""
        return cls(gaze_s=3.0, faces_s=1.5) if profile == "strict" else cls()


def _faces(f: FrameFeatures, r: OldRules) -> int:
    """Faces for the two-face rule: the detector's, and a landmarker face counts at least once (line 219)."""
    n = sum(1 for b in f.faces if b.score >= r.min_detection_confidence)
    return max(n, 1) if f.yaw is not None else n


def detect_old(features: Iterable[FrameFeatures], profile: str = "standard", rules: OldRules | None = None,
               presence: str = "landmarker") -> list[Event]:
    """Run the browser's rules over the features and return its events (all counted: the browser has no confidence).

    `presence` = "landmarker" (default, faithful) or "blazeface" (the first port); see the module docstring."""
    if presence not in ("landmarker", "blazeface"):
        raise ValueError("presence is 'landmarker' or 'blazeface'")
    r = rules or OldRules.for_profile(profile)
    out: list[Event] = []
    t0: float | None = None
    samples: list[tuple[float, float]] = []
    base: tuple[float, float] | None = None
    away_from = back_from = multi_from = single_from = None  # lines 198-201
    gaze_open: float | None = None  # open.has('gaze_away'): the start of the open episode
    faces_open: float | None = None
    last = 0.0
    for f in features:
        now = f.ts
        t0 = now if t0 is None else t0
        last = now
        n = _faces(f, r)  # the two-face count (line 239 uses it)
        n_lm = n if presence == "blazeface" else int(f.yaw is not None)  # what `n === 0` (line 227) is tested on
        pose = (f.yaw, f.pitch) if f.yaw is not None and f.pitch is not None else None  # line 220
        if base is None:  # lines 221-225: calibrate for the first 3 s, then evaluate this frame too
            if pose:
                samples.append(pose)
            if now - t0 < r.calibrate_s:
                continue
            base = (sum(s[0] for s in samples) / len(samples), sum(s[1] for s in samples) / len(samples)) if samples else (0.0, 0.0)
        away = n_lm == 0 or (pose is not None and (abs(pose[0] - base[0]) > r.yaw_deg or abs(pose[1] - base[1]) > r.pitch_deg))  # 227
        if away:  # lines 228-234
            back_from = None
            away_from = now if away_from is None else away_from
            if now - away_from >= r.gaze_s - 1e-9 and gaze_open is None:
                gaze_open = away_from
        else:  # lines 235-238
            away_from = None
            if gaze_open is not None:
                back_from = now if back_from is None else back_from
                if now - back_from >= r.exit_s - 1e-9:
                    out.append(Event("gaze_away", gaze_open, back_from))
                    gaze_open = back_from = None
        if n >= 2:  # lines 239-245
            single_from = None
            multi_from = now if multi_from is None else multi_from
            if now - multi_from >= r.faces_s - 1e-9 and faces_open is None:
                faces_open = multi_from
        else:  # lines 246-249
            multi_from = None
            if faces_open is not None:
                single_from = now if single_from is None else single_from
                if now - single_from >= r.exit_s - 1e-9:
                    out.append(Event("multiple_faces", faces_open, single_from))
                    faces_open = single_from = None
    if gaze_open is not None:  # the cleanup closes what is open (lines 260-262)
        out.append(Event("gaze_away", gaze_open, last))
    if faces_open is not None:
        out.append(Event("multiple_faces", faces_open, last))
    return sorted(out, key=lambda e: (e.start, e.kind))
