"""The browser's vision rules (`frontend/src/lib/proctor.js`) ported to Python over the same `FrameFeatures`.

Only the camera rules are ported: `gaze_away` and `multiple_faces`. Tab switches, paste, devices and keys are browser
events with no video equivalent. Every number below cites its line in `frontend/src/lib/proctor.js` (as of the commit this
tool was written against); the file is the reference, this port must follow it.

Differences that cannot be avoided, because the port reads the server's features and not the browser's landmarker:
  - The browser counts faces with the FaceLandmarker (numFaces 3, min detection / presence confidence 0.5, line 26-27).
    The port counts the detector's faces (BlazeFace short range) with score >= 0.5, and a face the landmarker found
    (yaw available) counts at least once. No height filter: the browser has none.
  - The head pose is the same transformation matrix of the same landmarker; the port's yaw/pitch have their own sign
    convention, which does not matter (only |deviation| is used).
  - The browser ticks every 250 ms of wall time on its own clock (line 10); the port uses the recording's frame times
    (4 fps by the sampling, a tick = a frame). A tick that finds no new video frame in the browser is not modelled.
"""
from dataclasses import dataclass
from typing import Iterable

from app.proctor.video.features import FrameFeatures
from evaluation.proctor_video.metrics import Event


@dataclass(frozen=True)
class OldRules:
    """The constants of proctor.js, standard profile."""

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
    n = sum(1 for b in f.faces if b.score >= r.min_detection_confidence)
    return max(n, 1) if f.yaw is not None else n  # a landmarker face is a face (line 218: faceLandmarks.length)


def detect_old(features: Iterable[FrameFeatures], profile: str = "standard", rules: OldRules | None = None) -> list[Event]:
    """Run the browser's rules over the features and return its events (all counted: the browser has no confidence)."""
    r = rules or OldRules.for_profile(profile)
    out: list[Event] = []
    t0: float | None = None
    samples: list[tuple[float, float]] = []
    base: tuple[float, float] | None = None
    away_from = back_from = multi_from = single_from = None  # lines 199-203
    gaze_open: float | None = None  # open.has('gaze_away'): the start of the open episode
    faces_open: float | None = None
    last = 0.0
    for f in features:
        now = f.ts
        t0 = now if t0 is None else t0
        last = now
        n = _faces(f, r)
        pose = (f.yaw, f.pitch) if n and f.yaw is not None and f.pitch is not None else None  # line 220
        if base is None:  # lines 221-225: calibrate for the first 3 s, then evaluate this frame too
            if pose:
                samples.append(pose)
            if now - t0 < r.calibrate_s:
                continue
            base = (sum(s[0] for s in samples) / len(samples), sum(s[1] for s in samples) / len(samples)) if samples else (0.0, 0.0)
        away = n == 0 or (pose is not None and (abs(pose[0] - base[0]) > r.yaw_deg or abs(pose[1] - base[1]) > r.pitch_deg))  # 227
        if away:  # lines 228-235
            back_from = None
            away_from = now if away_from is None else away_from
            if now - away_from >= r.gaze_s - 1e-9 and gaze_open is None:
                gaze_open = away_from
        else:  # lines 236-238
            away_from = None
            if gaze_open is not None:
                back_from = now if back_from is None else back_from
                if now - back_from >= r.exit_s - 1e-9:
                    out.append(Event("gaze_away", gaze_open, back_from))
                    gaze_open = back_from = None
        if n >= 2:  # lines 239-247
            single_from = None
            multi_from = now if multi_from is None else multi_from
            if now - multi_from >= r.faces_s - 1e-9 and faces_open is None:
                faces_open = multi_from
        else:  # lines 247-249
            multi_from = None
            if faces_open is not None:
                single_from = now if single_from is None else single_from
                if now - single_from >= r.exit_s - 1e-9:
                    out.append(Event("multiple_faces", faces_open, single_from))
                    faces_open = single_from = None
    if gaze_open is not None:  # the cleanup closes what is open (lines 255-258)
        out.append(Event("gaze_away", gaze_open, last))
    if faces_open is not None:
        out.append(Event("multiple_faces", faces_open, last))
    return sorted(out, key=lambda e: (e.start, e.kind))
