"""OEP dataset statistics for the report: videos, minutes, frames, labelled cheating by type. Counts only.

Native numbers (fps, frame count, resolution) come from the webcam file's header (OpenCV, no decoding of frames). Sampled
numbers come from the `replay` feature cache (4 frames per second, the rate every detector here runs at): frames, frames
with a face pose, frames with two or more detector faces, and how many sampled frames fall inside a labelled interval.

Run from ai-services/:

  .venv/bin/python -m evaluation.proctor_video.dataset_stats --oep ~/datasets/oep --cache <replay cache dir> [--out <json>]
"""
import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evaluation.proctor_video import oep  # noqa: E402
from evaluation.proctor_video.browser_eye import load_cache  # noqa: E402
from evaluation.proctor_video.metrics import honest_spans  # noqa: E402

TOL_S = 2.0


def merged_seconds(intervals: Sequence[tuple[float, float]]) -> float:
    """Total length of the union of the intervals (labelled instances can overlap)."""
    total, end = 0.0, None
    for a, b in sorted(intervals):
        if end is None or a > end:
            total += b - a
            end = b
        elif b > end:
            total += b - end
            end = b
    return total


def inside(ts: float, intervals: Sequence[tuple[float, float]]) -> bool:
    return any(a <= ts <= b for a, b in intervals)


def native_header(path: Path) -> dict:
    import cv2
    cap = cv2.VideoCapture(str(path))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    finally:
        cap.release()
    return {"fps": round(fps, 2), "frames": n, "width": w, "height": h, "seconds": round(n / fps, 1) if fps else None}


def subject_stats(d: Path, cache: Path, sizes: dict) -> dict:
    gt = oep.load_gt(d)
    w = oep.find_webcam(d, sizes)
    native = native_header(w.path) if w and w.kind == "avi" else {}
    path = cache / f"{d.name}.json.gz" if cache else None
    feats, perf = load_cache(path) if path and path.is_file() else ([], {})
    video_s = float(perf.get("video_s") or (feats[-1].ts + 0.25 if feats else native.get("seconds") or 0.0))
    spans = [(a, b) for a, b, _ in gt]
    by_type = defaultdict(lambda: {"instances": 0, "seconds": 0.0})
    for a, b, t in gt:
        by_type[str(t)]["instances"] += 1
        by_type[str(t)]["seconds"] += b - a
    sampled_in = sum(1 for f in feats if inside(f.ts, spans))
    honest = honest_spans(video_s, gt, TOL_S)
    return {
        "subject": d.name, "group": oep.group_of(oep.subject_number(d.name)), "native": native,
        "video_s": round(video_s, 1), "instances": len(gt), "cheat_s": round(merged_seconds(spans), 1),
        "honest_s": round(sum(b - a for a, b in honest), 1),
        "by_type": {k: {"instances": v["instances"], "seconds": round(v["seconds"], 1)} for k, v in sorted(by_type.items())},
        "sampled_frames": len(feats), "sampled_in_cheat": sampled_in,
        "sampled_with_pose": sum(1 for f in feats if f.yaw is not None),
        "sampled_two_faces": sum(1 for f in feats if sum(1 for b in f.faces if b.score >= 0.5) >= 2),
        "native_in_cheat": round(merged_seconds(spans) * native.get("fps", 0)) if native else None,
    }


def totals(rows: list[dict]) -> dict:
    def agg(rs):
        bt = defaultdict(lambda: {"instances": 0, "seconds": 0.0})
        for r in rs:
            for k, v in r["by_type"].items():
                bt[k]["instances"] += v["instances"]
                bt[k]["seconds"] += v["seconds"]
        return {
            "subjects": len(rs), "minutes": round(sum(r["video_s"] for r in rs) / 60, 1),
            "native_frames": sum(r["native"].get("frames", 0) for r in rs),
            "native_frames_in_cheat": sum(r["native_in_cheat"] or 0 for r in rs),
            "sampled_frames": sum(r["sampled_frames"] for r in rs),
            "sampled_in_cheat": sum(r["sampled_in_cheat"] for r in rs),
            "sampled_with_pose": sum(r["sampled_with_pose"] for r in rs),
            "sampled_two_faces": sum(r["sampled_two_faces"] for r in rs),
            "instances": sum(r["instances"] for r in rs),
            "cheat_minutes": round(sum(r["cheat_s"] for r in rs) / 60, 1),
            "honest_minutes": round(sum(r["honest_s"] for r in rs) / 60, 1),
            "by_type": {k: {"instances": v["instances"], "minutes": round(v["seconds"] / 60, 1)} for k, v in sorted(bt.items())},
        }
    return {g: agg([r for r in rows if g == "all" or r["group"] == g]) for g in ("all", "actor", "real")}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--oep", type=Path, required=True)
    ap.add_argument("--cache", type=Path, help="replay cache dir; without it the sampled-frame columns are 0")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    sizes = oep.expected_sizes(a.oep)
    rows = [subject_stats(d, a.cache, sizes) for d in oep.subject_dirs(a.oep)]
    res = {"subjects": rows, "totals": totals(rows)}
    print(json.dumps(res["totals"], indent=1))
    natives = {(r["native"].get("width"), r["native"].get("height"), r["native"].get("fps")) for r in rows}
    print("native formats:", natives)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
