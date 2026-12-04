"""Precision / recall / F1 of every video detector and of the whole system on OEP, by interval and by frame. Counts only.

Detectors (each run on the `replay` feature cache, 4 sampled frames per second):
  - browser_gaze:   proctor.js look-away (head pose 12/22 deg, 4 s, eye check 0.25; eyes-only marks listed, not counted)
  - browser_faces:  proctor.js two-or-more faces for 2 s (`baseline.detect_old`)
  - server_gaze:    the server's gaze_away (head + eyes, 60 s baseline, 5 s)
  - server_faces:   the server's multiple_faces (5 s, static faces dropped)
  - server_phone:   the server's phone_detected (EfficientDet-Lite2, 3 of 3 results >= 0.5)
  - system:         every counted mark above together, a server mark that repeats a browser mark of the same kind
                    dropped as the backend does (an OA session: server gaze_down_sustained not counted)

Interval level (what HR sees): an event is a hit when it overlaps a labelled interval within +-2 s.
  recall    = labelled intervals with at least one counted event / all intervals
  precision = counted events that hit an interval / all counted events
  false /10 min = counted events that touch only honest time (outside every interval +-2 s), per 10 honest minutes
Frame level: a sampled frame is "flagged" when a counted event covers it and "cheating" when a labelled interval does;
  precision / recall / F1 / accuracy over all sampled frames.
Chance: the system's interval hits after 200 random circular shifts of its events (`metrics.chance`).

OEP's README does not name the cheat types 1, 2, 3, 5, 6 (see fetch_oep.md); recall per type keeps the numbers.

Run from ai-services/:

  .venv/bin/python -m evaluation.proctor_video.system_eval --oep ~/datasets/oep --cache <replay cache dir> [--out <json>]
"""
import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.proctor.video.rules import VideoRules, detect  # noqa: E402
from evaluation.proctor_video.baseline import OldRules, detect_old  # noqa: E402
from evaluation.proctor_video.browser_eye import TOL_S, detect_browser, load_videos  # noqa: E402
from evaluation.proctor_video.metrics import ChanceInput, Event, _near, as_events, chance  # noqa: E402

BROWSER_GAZE = OldRules(yaw_deg=12.0, pitch_deg=22.0, gaze_s=4.0)
BROWSER_EYE = 0.25
DETECTORS = ("browser_gaze", "browser_faces", "server_gaze", "server_faces", "server_phone", "system")


def detector_events(video) -> dict[str, list[Event]]:
    """Counted events of each detector on one video (the OA phase rules)."""
    bg = [e for e in detect_browser(video.feats, eye_thresh=BROWSER_EYE, eye_counted=False, rules=BROWSER_GAZE) if e.counted]
    bf = [e for e in detect_old(video.feats) if e.kind == "multiple_faces"]
    server = [e for e in as_events(detect(video.feats, VideoRules(), count_sustained_down=False)) if e.counted]
    out = {
        "browser_gaze": bg,
        "browser_faces": bf,
        "server_gaze": [e for e in server if e.kind == "gaze_away"],
        "server_faces": [e for e in server if e.kind == "multiple_faces"],
        "server_phone": [e for e in server if e.kind == "phone_detected"],
    }
    out["system"] = bg + bf + dedupe(server, {"gaze_away": bg, "multiple_faces": bf})
    return out


def dedupe(server: Sequence[Event], browser: dict[str, Sequence[Event]]) -> list[Event]:
    """Server events minus those the backend would count as a duplicate of a browser event of the same kind (an
    approximation of `services._browser_twin`: the two overlap, or one starts within 2 s of the other's end)."""
    out = []
    for e in server:
        twins = browser.get(e.kind, ())
        if any(b.start <= e.end + TOL_S and e.start <= b.end + TOL_S for b in twins):
            continue
        out.append(e)
    return out


def interval_counts(events: Sequence[Event], gt) -> dict:
    hit_events = sum(1 for e in events if any(_near(e, a, b, TOL_S) for a, b, _ in gt))
    by_type = defaultdict(lambda: [0, 0])
    hits = 0
    for a, b, t in gt:
        h = any(_near(e, a, b, TOL_S) for e in events)
        hits += h
        by_type[str(t)][0] += h
        by_type[str(t)][1] += 1
    return {"events": len(events), "hit_events": hit_events, "hits": hits, "intervals": len(gt),
            "by_type": {k: v for k, v in by_type.items()}}


def frame_counts(events: Sequence[Event], gt, feats) -> dict:
    tp = fp = fn = tn = 0
    spans = [(e.start, e.end) for e in events]
    for f in feats:
        flagged = any(a <= f.ts <= b for a, b in spans)
        cheat = any(a <= f.ts <= b for a, b, _ in gt)
        tp += flagged and cheat
        fp += flagged and not cheat
        fn += cheat and not flagged
        tn += not flagged and not cheat
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn}


def _prf(tp: int, n_pred: int, n_true_hit: int, n_true: int) -> dict:
    p = tp / n_pred if n_pred else None
    r = n_true_hit / n_true if n_true else None
    f1 = 2 * p * r / (p + r) if p and r else None
    return {"precision": None if p is None else round(p, 3), "recall": None if r is None else round(r, 3),
            "f1": None if f1 is None else round(f1, 3)}


def evaluate(videos, chance_n: int = 200, per: dict[str, dict[str, list[Event]]] | None = None) -> dict:
    """`per` = events of each detector per video (same shape as `detector_events`); default: the fixed 04/12 rules."""
    per = per or {v.name: detector_events(v) for v in videos}
    out = {}
    for det in DETECTORS:
        out[det] = {}
        for g in ("all", "actor", "real"):
            vs = [v for v in videos if g == "all" or v.group == g]
            ic = [interval_counts(per[v.name][det], v.gt) for v in vs]
            fc = [frame_counts(per[v.name][det], v.gt, v.feats) for v in vs]
            false = 0
            honest_s = 0.0
            for v in vs:
                evs = per[v.name][det]
                false += sum(1 for e in evs if not any(_near(e, a, b, TOL_S) for a, b, _ in v.gt)
                             and any(e.start <= hb + 1e-9 and e.end >= ha - 1e-9 for ha, hb in v.honest))
                honest_s += sum(b - a for a, b in v.honest)
            events = sum(c["events"] for c in ic)
            hit_events = sum(c["hit_events"] for c in ic)
            hits = sum(c["hits"] for c in ic)
            intervals = sum(c["intervals"] for c in ic)
            by_type = defaultdict(lambda: [0, 0])
            for c in ic:
                for k, (h, n) in c["by_type"].items():
                    by_type[k][0] += h
                    by_type[k][1] += n
            tp, fp, fn, tn = (sum(c[k] for c in fc) for k in ("tp", "fp", "fn", "tn"))
            row = {
                "interval": {**_prf(hit_events, events, hits, intervals), "events": events, "hits": hits,
                             "intervals": intervals, "false_per_10min": round(false / (honest_s / 600), 2) if honest_s else None},
                "recall_by_type": {k: {"hits": h, "total": n, "recall": round(h / n, 3)} for k, (h, n) in sorted(by_type.items())},
                "frame": {**_prf(tp, tp + fp, tp, tp + fn), "accuracy": round((tp + tn) / max(1, tp + fp + fn + tn), 3),
                          "tp": tp, "fp": fp, "fn": fn, "tn": tn},
            }
            if det == "system" and chance_n:
                ch = chance([ChanceInput(per[v.name][det], v.gt, v.honest, v.video_s) for v in vs], n=chance_n, tol_s=TOL_S)
                row["chance"] = {"hits": ch.actual, "chance_median": ch.median, "p_one_sided": round(ch.p, 3)}
            out[det][g] = row
    return out


def render(res: dict) -> str:
    lines = ["| Bộ phát hiện | Nhóm | Precision | Recall | F1 | Mốc | Báo nhầm /10 phút | Frame P | Frame R | Frame F1 |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for det, groups in res.items():
        for g, r in groups.items():
            i, f = r["interval"], r["frame"]
            lines.append(f"| {det} | {g} | {i['precision']} | {i['recall']} | {i['f1']} | {i['events']} | "
                         f"{i['false_per_10min']} | {f['precision']} | {f['recall']} | {f['f1']} |")
    lines += ["", "Recall theo loại (tất cả 24 người):", "", "| Bộ phát hiện | " + " | ".join(
        f"loại {k}" for k in res["system"]["all"]["recall_by_type"]) + " |",
        "|---|" + "---|" * len(res["system"]["all"]["recall_by_type"])]
    for det, groups in res.items():
        rt = groups["all"]["recall_by_type"]
        lines.append(f"| {det} | " + " | ".join(f"{v['hits']}/{v['total']} ({v['recall']:.0%})" for v in rt.values()) + " |")
    ch = res["system"]["all"].get("chance")
    if ch:
        lines += ["", f"Hệ thống: trúng {ch['hits']} khoảng, mức ngẫu nhiên {ch['chance_median']}, p = {ch['p_one_sided']}"]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--oep", type=Path, required=True)
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--chance-n", type=int, default=200)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    res = evaluate(load_videos(a.oep, a.cache), a.chance_n)
    print(render(res))
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
