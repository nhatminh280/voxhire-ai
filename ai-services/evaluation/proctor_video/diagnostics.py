"""Diagnostics over per-frame features: the numbers the open items of the earlier reviews ask for. Numbers only.

Everything here looks at HONEST frames (outside the labelled intervals, widened by the tolerance), so it describes how a
person behaves when nothing labelled happens.
"""
import math
from statistics import median
from typing import Sequence

from app.proctor.video.features import FrameFeatures
from app.proctor.video.rules import VideoRules, valid_faces

PHONE_CUTS = (0.2, 0.3, 0.4, 0.5, 0.6, 0.7)
EYE_CUTS = (0.25, 0.35, 0.5, 0.65)
DRIFT_CUTS = (0.02, 0.03, 0.05, 0.075, 0.1)
WINDOW_S = 30.0


def inside(ts: float, spans: Sequence[tuple[float, float]]) -> bool:
    return any(a <= ts <= b for a, b in spans)


def quantiles(values: Sequence[float], qs=(10, 50, 90, 99)) -> dict[str, float | None]:
    """Nearest-rank quantiles as {"p50": ..}; None for each when there are no values."""
    v = sorted(values)
    return {f"p{q}": (round(v[max(0, min(len(v) - 1, math.ceil(q / 100 * len(v)) - 1))], 3) if v else None) for q in qs}


def phone_stats(feats: Sequence[FrameFeatures], honest: Sequence[tuple[float, float]]) -> dict:
    """The phone detector's results on honest frames: how many, how many reach each score, the highest."""
    res = [f.phone_score for f in feats if f.phone_score is not None and inside(f.ts, honest)]
    return {"results": len(res), "max": round(max(res), 3) if res else None,
            "at_least": {str(c): sum(1 for s in res if s >= c) for c in PHONE_CUTS}}


def baseline(feats: Sequence[FrameFeatures], rules: VideoRules) -> dict | None:
    """The gaze baseline the rule would use: medians over the first `gaze_baseline_s` seconds that have a pose."""
    sample, secs = [], 0.0
    for f in feats:
        if f.yaw is not None and f.pitch is not None:
            sample.append(f)
            secs += rules.frame_period_s
            if secs >= rules.gaze_baseline_s:
                break
    if secs < rules.gaze_baseline_min_s:
        return None

    def med(vals):
        vals = [v for v in vals if v is not None]
        return median(vals) if vals else 0.0
    return {"yaw": med(f.yaw for f in sample), "pitch": med(f.pitch for f in sample),
            "eye_h": med(f.eye_h for f in sample), "eye_v": med(f.eye_v for f in sample), "face_s": round(secs, 1)}


def eye_stats(feats: Sequence[FrameFeatures], honest: Sequence[tuple[float, float]], rules: VideoRules) -> dict:
    """Frame-level look at the eye signals on honest frames (no smoothing): baseline values, the spread of the deviation
    from the baseline, and the share of frames over each cut. Shows where `eye_h_thresh` / `eye_v_thresh` cut."""
    base = baseline(feats, rules)
    if base is None:
        return {"baseline": None}
    dev = {"eye_h": [], "eye_v": [], "yaw": [], "pitch": []}
    for f in feats:
        if not inside(f.ts, honest):
            continue
        for k in dev:
            v = getattr(f, k)
            if v is not None:
                dev[k].append(abs(v - base[k]))
    out = {"baseline": {k: round(v, 3) for k, v in base.items()}, "frames": {k: len(v) for k, v in dev.items()}}
    for k in ("eye_h", "eye_v"):
        out[k] = {**quantiles(dev[k]), "share_over": {str(c): round(sum(1 for d in dev[k] if d > c) / len(dev[k]), 4)
                                                      for c in EYE_CUTS} if dev[k] else {}}
    for k, lim in (("yaw", rules.gaze_yaw_deg), ("pitch", rules.gaze_pitch_deg)):
        out[k] = {**quantiles(dev[k]), "share_over_limit": round(sum(1 for d in dev[k] if d > lim) / len(dev[k]), 4)
                  if dev[k] else None}
    return out


def drift_windows(feats: Sequence[FrameFeatures], honest: Sequence[tuple[float, float]], rules: VideoRules,
                  window_s: float = WINDOW_S, min_cover: float = 0.8) -> list[float]:
    """Per-window drift of the one face on screen: the rule's measure (the `static_drift_pct` percentile of the Chebyshev
    distance of the face centre from the window's median centre, divided by the median face height), for consecutive
    `window_s` windows lying inside honest time in which exactly one valid face is on screen in at least `min_cover` of the
    expected frames. A value below `static_face_move_rel` is a face the static rule would call a poster."""
    out: list[float] = []
    if not feats:
        return out
    t, end = feats[0].ts, feats[-1].ts
    need = int(min_cover * window_s * rules.fps)
    i = 0
    while t + window_s <= end + rules.frame_period_s + 1e-9:
        while i < len(feats) and feats[i].ts < t:
            i += 1
        j = i
        win = []
        while j < len(feats) and feats[j].ts < t + window_s:
            win.append(feats[j])
            j += 1
        t += window_s
        if not win or not (inside(win[0].ts, honest) and inside(win[-1].ts, honest)):
            continue
        if not all(inside(f.ts, honest) for f in win):
            continue
        one = [valid_faces(f, rules) for f in win]
        boxes = [b[0] for b in one if len(b) == 1]
        if len(boxes) < need:
            continue
        cx = [b.x + b.w / 2 for b in boxes]
        cy = [b.y + b.h / 2 for b in boxes]
        mx, my = median(cx), median(cy)
        d = sorted(max(abs(x - mx), abs(y - my)) for x, y in zip(cx, cy))
        p = d[max(0, min(len(d) - 1, math.ceil(rules.static_drift_pct / 100 * len(d)) - 1))]
        out.append(round(p / median(b.h for b in boxes), 4))
    return out


def drift_summary(values: Sequence[float]) -> dict:
    return {"windows": len(values), **quantiles(values),
            "below": {str(c): sum(1 for v in values if v < c) for c in DRIFT_CUTS}}


def presence_stats(feats: Sequence[FrameFeatures], honest: Sequence[tuple[float, float]], rules: VideoRules) -> dict:
    """On honest frames: no valid face and no pose; a valid face but no pose (what `_PoseLost` reports); 2+ valid faces."""
    n = none = lost = multi = 0
    for f in feats:
        if not inside(f.ts, honest):
            continue
        n += 1
        faces = valid_faces(f, rules)
        none += (not faces) and f.yaw is None
        lost += bool(faces) and f.yaw is None and f.pitch is None
        multi += len(faces) >= 2
    return {"frames": n, "no_face_no_pose": none, "face_but_pose_lost": lost, "two_plus_faces": multi}
