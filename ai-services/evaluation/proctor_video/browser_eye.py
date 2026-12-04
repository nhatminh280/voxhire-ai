"""Would an eye-direction check in the BROWSER help? The browser gaze rule (`baseline.detect_old`) with the server's eye
measure added, scored on OEP. Counts only; reads the feature caches of `replay`, never decodes video.

The browser today turns a frame "away" on no face or on the head pose (yaw > 28 deg, pitch > 22 deg from the mean of the
first 3 s). This variant also turns it away when |eye_h - base_h| or |eye_v - base_v| is above `eye_thresh`, the two eye
baselines being the mean of the same first 3 s (the browser has no 60 s median). Every other timer is the browser's
(5 s to open, 1 s back in range to close). With `eye_thresh=None` the gaze events equal `detect_old`'s (tested).

`eye_h` / `eye_v` are the server's (`features.eye_gaze`: iris position mixed 50/50 with the eyeLook* blendshapes), so a
JavaScript port would have to compute the same thing; the measure here is of the RULE, assuming that port is faithful.

An event whose off frames were all off by the eyes alone (head in range, face present) is an "eye-only" event: the number
the browser would add. `--eye-uncounted` scores the variant where those are listed for HR but not counted.

Run from ai-services/:

  .venv/bin/python -m evaluation.proctor_video.browser_eye --oep ~/datasets/oep --cache <replay cache dir> \
      [--thresh 0.4,0.5,0.6] [--out <json>]
"""
import argparse
import gzip
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.proctor.video.features import FaceBox, FrameFeatures  # noqa: E402
from evaluation.proctor_video import oep  # noqa: E402
from evaluation.proctor_video.baseline import OldRules  # noqa: E402
from evaluation.proctor_video.metrics import ChanceInput, Event, chance, hit_diff, honest_spans, pool, score  # noqa: E402

TOL_S = 2.0
CHANCE_N = 200
GROUPS = ("all", "actor", "real")


@dataclass
class Video:
    name: str
    group: str
    video_s: float
    gt: list
    honest: list
    feats: list[FrameFeatures]


def load_cache(path: Path) -> tuple[list[FrameFeatures], dict]:
    """A `replay` feature cache (any phone density: the gaze rule never reads the phone score)."""
    with gzip.open(path, "rt") as fh:
        data = json.load(fh)
    feats = [FrameFeatures(**{**r, "faces": [FaceBox(**b) for b in r["faces"]]}) for r in data["features"]]
    return feats, data["perf"]


def load_videos(root: Path, cache: Path) -> list[Video]:
    out = []
    for d in oep.subject_dirs(root):
        path = cache / f"{d.name}.json.gz"
        if not path.is_file():
            continue
        feats, perf = load_cache(path)
        video_s = float(perf.get("video_s") or feats[-1].ts + 0.25)
        gt = oep.load_gt(d)
        out.append(Video(d.name, oep.group_of(oep.subject_number(d.name)), video_s, gt, honest_spans(video_s, gt, TOL_S),
                         feats))
    return out


def detect_browser(features: Iterable[FrameFeatures], eye_thresh: float | None = None, eye_counted: bool = True,
                   rules: OldRules = OldRules()) -> list[Event]:
    """The browser's gaze_away rule (`baseline.detect_old`, presence "landmarker"), plus the eye check when `eye_thresh` is
    set. Eye-only events have kind "gaze_away_eye" and are counted unless `eye_counted` is False."""
    out: list[Event] = []
    t0 = None
    pose_s: list[tuple[float, float]] = []
    eye_s: list[tuple[float, float]] = []
    base = ebase = None
    away_from = back_from = gaze_open = None
    other_off = False  # an off frame of the open (or opening) run was off by no face or the head
    last = 0.0

    def close(end: float) -> None:
        eye_only = not other_off
        kind = "gaze_away_eye" if eye_only else "gaze_away"
        out.append(Event(kind, gaze_open, end, counted=eye_counted or not eye_only))

    for f in features:
        now = last = f.ts
        t0 = now if t0 is None else t0
        pose = (f.yaw, f.pitch) if f.yaw is not None and f.pitch is not None else None
        eyes = (f.eye_h, f.eye_v) if f.eye_h is not None and f.eye_v is not None else None
        if base is None:
            if pose:
                pose_s.append(pose)
            if eyes:
                eye_s.append(eyes)
            if now - t0 < rules.calibrate_s:
                continue
            base = tuple(sum(s[i] for s in pose_s) / len(pose_s) for i in (0, 1)) if pose_s else (0.0, 0.0)
            ebase = tuple(sum(s[i] for s in eye_s) / len(eye_s) for i in (0, 1)) if eye_s else (0.0, 0.0)
        head_off = f.yaw is None or (pose is not None and (abs(pose[0] - base[0]) > rules.yaw_deg
                                                          or abs(pose[1] - base[1]) > rules.pitch_deg))
        eye_off = (eye_thresh is not None and eyes is not None
                   and (abs(eyes[0] - ebase[0]) > eye_thresh or abs(eyes[1] - ebase[1]) > eye_thresh))
        if head_off or eye_off:
            back_from = None
            if away_from is None:
                away_from = now
                if gaze_open is None:  # a new run; inside an open event a short return keeps what it was off by
                    other_off = False
            other_off = other_off or head_off
            if now - away_from >= rules.gaze_s - 1e-9 and gaze_open is None:
                gaze_open = away_from
        else:
            away_from = None
            if gaze_open is not None:
                back_from = now if back_from is None else back_from
                if now - back_from >= rules.exit_s - 1e-9:
                    close(back_from)
                    gaze_open = back_from = None
    if gaze_open is not None:
        close(last)
    return out


def _rate(n: int, s: float) -> float | None:
    return round(n / (s / 600.0), 2) if s > 0 else None


def evaluate(videos: Sequence[Video], thresholds: Sequence[float], chance_n: int = CHANCE_N) -> dict:
    """Per variant and group: hits, recall, chance, false events per 10 honest minutes, eye-only events, gained/lost."""
    variants = {"browser_now": dict(eye_thresh=None)}
    for t in thresholds:
        variants[f"eye_{t:g}"] = dict(eye_thresh=t)
        variants[f"eye_{t:g}_listed"] = dict(eye_thresh=t, eye_counted=False)
    events = {name: {v.name: detect_browser(v.feats, **kw) for v in videos} for name, kw in variants.items()}
    out = {"videos": len(videos), "tol_s": TOL_S, "chance_n": chance_n, "variants": {}}
    for name in variants:
        out["variants"][name] = {}
        for g in GROUPS:
            vs = [v for v in videos if g == "all" or v.group == g]
            if not vs:
                continue
            m = pool(score(events[name][v.name], v.gt, v.honest, TOL_S) for v in vs)
            hits = sum(c.hits for c in m.per_type.values())
            total = sum(c.total for c in m.per_type.values())
            ch = chance([ChanceInput(events[name][v.name], v.gt, v.honest, v.video_s) for v in vs], n=chance_n,
                        tol_s=TOL_S)
            eye_ev = [e for v in vs for e in events[name][v.name] if e.kind == "gaze_away_eye"]
            honest_eye = sum(1 for v in vs for e in events[name][v.name] if e.kind == "gaze_away_eye"
                             and not any(e.start <= b + TOL_S and e.end >= a - TOL_S for a, b, _ in v.gt))
            gained, lost = {}, {}
            for v in vs:
                lo, ga = hit_diff(events["browser_now"][v.name], events[name][v.name], v.gt, TOL_S)
                for k, n in ga.items():
                    gained[k] = gained.get(k, 0) + n
                for k, n in lo.items():
                    lost[k] = lost.get(k, 0) + n
            out["variants"][name][g] = {
                "hits": hits, "total": total, "recall": round(hits / total, 3) if total else None,
                "chance_median": ch.median, "chance_p90": ch.quantile(0.9), "p_one_sided": round(ch.p, 3),
                "excess_hits": round(hits - ch.median, 1),
                "false_events": m.false_events, "false_by_kind": m.false_by_kind, "honest_min": round(m.honest_s / 60, 1),
                "false_per_10min": _rate(m.false_events, m.honest_s),
                "eye_only_events": len(eye_ev), "eye_only_outside_intervals": honest_eye,
                "eye_only_outside_per_10min": _rate(honest_eye, m.honest_s),
                "gained": dict(sorted(gained.items())), "lost": dict(sorted(lost.items())),
            }
    return out


def render(res: dict) -> str:
    lines = [f"# Browser eye check on OEP ({res['videos']} videos, tolerance {res['tol_s']} s, chance n={res['chance_n']})",
             "", "| variant | group | hits/total | recall | chance median | excess | p | false /10 min | eye-only outside /10 min "
             "| gained | lost |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, groups in res["variants"].items():
        for g, r in groups.items():
            lines.append(f"| {name} | {g} | {r['hits']}/{r['total']} | {r['recall']} | {r['chance_median']} | "
                         f"{r['excess_hits']} | {r['p_one_sided']} | {r['false_per_10min']} | "
                         f"{r['eye_only_outside_per_10min']} | {sum(r['gained'].values())} | {sum(r['lost'].values())} |")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--oep", type=Path, required=True)
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--thresh", default="0.4,0.5,0.6")
    ap.add_argument("--chance-n", type=int, default=CHANCE_N)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    videos = load_videos(a.oep, a.cache)
    res = evaluate(videos, [float(x) for x in a.thresh.split(",")], a.chance_n)
    print(render(res))
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
