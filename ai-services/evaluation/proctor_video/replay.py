"""Old (browser proctor.js rules) against new (server detectors) on OEP videos or on own clips. Counts only.

Both run on the SAME per-frame features (`app.proctor.video.features`): the video is decoded and measured once at 4 fps
(phone every 4th frame), then `baseline.detect_old` (proctor.js ported) and `rules.detect` (the server rules) each read them.
So the comparison isolates the RULES, not the models. Features are cached (numbers only, never frames) so that sweeps
and reports re-run in seconds.

Run from ai-services/ (real models need `ulimit -v 8000000`; the dataset is only read, never copied; a zipped avi is
unpacked into --scratch for the run and removed again):

  OEP:   .venv/bin/python -m evaluation.proctor_video.replay --oep ~/datasets/oep --models <vision_model dir> \
             --cache <dir> --scratch <dir> [--subjects 1,10] [--sweep eye_h_thresh+eye_v_thresh=0.25,0.35,0.5,9 ...] \
             [--phase oa|interview] [--profile standard|strict] [--out results.json]
  Clip:  .venv/bin/python -m evaluation.proctor_video.replay --clip my.webm --labels labels.txt --models <dir>

`--labels`: one `START END label` per line (seconds or M:SS, `#` comments). In clip mode a `recording_gap` is also read
off the frame times (a hole of at least `gap_s` between frames), since a single file has no declared parts.
`--set FIELD=value`: the new rules run with that value instead of the default (the report then also lists the hits lost and
gained against the defaults, by the kinds that produced them). Values are checked: a whole number for an int field, not
negative, inside the field's range (for example `face_min_score` 0.5-1).
Every recall comes with its CHANCE level (`--chance-n`, `--chance-seed`): the same events moved by a random circular shift
of each video, scored again; P = share of draws (plus the real run) with at least as many hits. A recall that does not beat
that says nothing about detection. Old rules are reported two ways (see baseline.py): "faithful" (no face = no landmarker
pose) and "first port" (a detector face counts as present).
`--sweep FIELD=a,b,c`: new rules re-run with that `VideoRules` field set to each value (fields joined by `+` move
together); repeat the flag for more sweeps. Each sweep is one-at-a-time, the other fields stay at their defaults.
Fields that act at extraction (`phone_every`, `fps`) cannot be swept; `face_min_score` can only go UP from 0.5 (the
detector is run with its cut-off at 0.5 so the old rule's 0.5 can be reproduced).
"""
import argparse
import dataclasses
import gzip
import json
import math
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.proctor.video.features import OBJECT_FILE, FaceBox, FrameFeatures, VisionModels, extract  # noqa: E402
from app.proctor.video.frames import iter_frames  # noqa: E402
from app.proctor.video.rules import VideoRules, detect  # noqa: E402
from evaluation.proctor_video import diagnostics, oep  # noqa: E402
from evaluation.proctor_video.baseline import detect_old  # noqa: E402
from evaluation.proctor_video.metrics import (  # noqa: E402
    Chance,
    ChanceInput,
    Event,
    Interval,
    Metrics,
    as_events,
    chance,
    count_kinds,
    hit_diff,
    hit_sources,
    hits_by_kind,
    honest_spans,
    pool,
    score,
)

DETECTOR_FLOOR = 0.5  # the face detector's cut-off when extracting: the old rule's 0.5 (new rules filter at 0.6 themselves)
CACHE_VERSION = 1
CHANCE_N = 200
CHANCE_SEED = 1
DOWN_KINDS = ("gaze_down", "gaze_down_sustained")
NO_SWEEP = {"fps", "phone_every", "frame_period_s"}


# ------------------------------------------------------------------ features: extraction and cache

def extract_features(video: Path, models: VisionModels, rules: VideoRules = VideoRules()) -> tuple[list[FrameFeatures], dict]:
    """Decode + measure a whole video; returns (features, perf). perf = video_s, frames, wall_s, cpu_s (process CPU,
    all threads: decoder + models)."""
    wall0, cpu0 = time.perf_counter(), time.process_time()
    feats = list(extract(iter_frames(str(video), rules.fps, 0.0), models, rules.phone_every))
    perf = {"frames": len(feats), "wall_s": round(time.perf_counter() - wall0, 2),
            "cpu_s": round(time.process_time() - cpu0, 2),
            "video_s": round(feats[-1].ts + 1.0 / rules.fps, 2) if feats else 0.0}
    return feats, perf


def save_features(path: Path, feats: Sequence[FrameFeatures], perf: dict, meta: dict) -> None:
    rows = [dataclasses.asdict(f) for f in feats]
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt") as fh:
        json.dump({"version": CACHE_VERSION, "meta": meta, "perf": perf, "features": rows}, fh)


def load_features(path: Path, meta: dict) -> tuple[list[FrameFeatures], dict] | None:
    """The cached features, or None when missing, from another version or made for other settings (`meta`)."""
    try:
        with gzip.open(path, "rt") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if data.get("version") != CACHE_VERSION or data.get("meta") != meta:
        return None
    feats = [FrameFeatures(**{**r, "faces": [FaceBox(**b) for b in r["faces"]]}) for r in data["features"]]
    return feats, data["perf"]


# ------------------------------------------------------------------ one video

@dataclass
class VideoResult:
    name: str
    group: str  # "actor", "real" or "own"
    video_s: float
    perf: dict
    gt: list[Interval]
    honest: list[tuple[float, float]]
    feats: list[FrameFeatures]
    extra: list[Event]  # events from outside the frame rules (recording_gap read off the frame times)
    events_old: list[Event]  # the faithful old port: no face = no landmarker pose
    events_old_bz: list[Event]  # the first port: a detector face also counts as present (see baseline.py)
    events_new: list[Event]
    old: Metrics
    old_bz: Metrics
    new: Metrics
    new_down: Metrics  # what-if: gaze_down and gaze_down_sustained counted too
    kinds_old: dict
    kinds_new: dict  # hits per interval type by event kind (counted and uncounted)
    kinds_new_counted: dict  # the same, counted events only
    sources_old: dict  # counted hits per type grouped by the exact kinds that produced them
    sources_new: dict
    diag: dict
    cpu: dict = field(default_factory=dict)
    diff: dict | None = None  # with non-default rules: hits lost / gained against the defaults, by "type:kinds"


def timestamp_gaps(feats: Sequence[FrameFeatures], gap_s: float) -> list[Event]:
    """A `recording_gap` for every hole of at least gap_s between consecutive frames (clip mode: no declared parts)."""
    return [Event("recording_gap", a.ts, b.ts, True) for a, b in zip(feats, feats[1:]) if b.ts - a.ts >= gap_s - 1e-6]


def _by_kind(events: Iterable[Event], honest: Sequence[tuple[float, float]] | None = None) -> dict:
    out: dict[str, dict[str, int]] = {}
    for e in events:
        if honest is not None and not any(e.start <= b and e.end >= a for a, b in honest):
            continue
        row = out.setdefault(e.kind, {"counted": 0, "uncounted": 0})
        row["counted" if e.counted else "uncounted"] += 1
    return dict(sorted(out.items()))


def evaluate_video(name: str, group: str, feats: list[FrameFeatures], perf: dict, gt: list[Interval],
                   rules: VideoRules = VideoRules(), phase: str = "oa", profile: str = "standard", tol_s: float = 2.0,
                   honest_pad_s: float | None = None, gaps: bool = False) -> VideoResult:
    """Run old and new on the features and score both (see metrics.py)."""
    video_s = perf.get("video_s") or (feats[-1].ts + 1.0 / rules.fps if feats else 0.0)
    honest = honest_spans(video_s, gt, tol_s if honest_pad_s is None else honest_pad_s)
    cpu0 = time.process_time()
    old_events = detect_old(feats, profile)
    cpu_old = time.process_time() - cpu0
    old_bz_events = detect_old(feats, profile, presence="blazeface")
    cpu0 = time.process_time()
    new_events = as_events(detect(feats, rules, count_sustained_down=(phase != "oa")))
    cpu_new = time.process_time() - cpu0
    extra = timestamp_gaps(feats, rules.gap_s) if gaps else []
    new_events = sorted(new_events + extra, key=lambda e: (e.start, e.kind))
    diff = None
    if rules != VideoRules():
        default_events = sorted(as_events(detect(feats, VideoRules(), count_sustained_down=(phase != "oa"))) + extra,
                                key=lambda e: (e.start, e.kind))
        lost, gained = hit_diff(default_events, new_events, gt, tol_s)
        diff = {"lost": lost, "gained": gained}
    # the extraction cost is shared by both rule sets; the old rules ran in the candidate's browser, so its CPU is not ours
    old = score(old_events, gt, honest, tol_s, video_s=video_s)
    old_bz = score(old_bz_events, gt, honest, tol_s, video_s=video_s)
    new = score(new_events, gt, honest, tol_s, cpu_s=perf.get("cpu_s", 0.0) + cpu_new, video_s=video_s)
    down = score(count_kinds(new_events, DOWN_KINDS), gt, honest, tol_s, video_s=video_s)
    diag = {
        "phone": diagnostics.phone_stats(feats, honest),
        "eye": diagnostics.eye_stats(feats, honest, rules),
        "drift_windows": diagnostics.drift_windows(feats, honest, rules),
        "presence": diagnostics.presence_stats(feats, honest, rules),
        "events_new_in_honest": _by_kind(new_events, honest),
        "events_old_in_honest": _by_kind(old_events, honest),
    }
    return VideoResult(name, group, video_s, perf, gt, honest, feats, extra, old_events, old_bz_events, new_events, old,
                       old_bz, new, down, hits_by_kind(old_events, gt, tol_s), hits_by_kind(new_events, gt, tol_s),
                       hits_by_kind(new_events, gt, tol_s, counted_only=True), hit_sources(old_events, gt, tol_s),
                       hit_sources(new_events, gt, tol_s), diag,
                       {"rules_new_s": round(cpu_new, 3), "rules_old_s": round(cpu_old, 3)}, diff)


def result_dict(r: VideoResult) -> dict:
    return {
        "name": r.name, "group": r.group, "video_s": r.video_s, "perf": r.perf, "gt_intervals": len(r.gt),
        "gt_by_type": {t: sum(1 for g in r.gt if g[2] == t) for t in sorted({g[2] for g in r.gt})},
        "honest_s": round(sum(b - a for a, b in r.honest), 1), "cpu": r.cpu,
        "old": r.old.to_dict(), "old_blazeface": r.old_bz.to_dict(), "new": r.new.to_dict(),
        "new_down": r.new_down.to_dict(), "kinds_old": r.kinds_old, "kinds_new": r.kinds_new,
        "kinds_new_counted": r.kinds_new_counted,
        "sources_old": r.sources_old, "sources_new": r.sources_new, "diff_vs_default": r.diff,
        "events_new": _by_kind(r.events_new), "events_old": _by_kind(r.events_old), "diag": r.diag,
    }


# ------------------------------------------------------------------ sweeps

# (low, high) a swept value must lie in, beyond "finite and not negative". The extraction fixes some floors: the face
# detector ran with its cut-off at 0.5 and the phone detector reports from 0.2.
RANGES = {"face_min_score": (DETECTOR_FLOOR, 1.0), "phone_min_score": (0.2, 1.0), "face_min_h": (0.0, 1.0),
          "counted_min_conf": (0.0, 1.0), "gaze_down_frac": (0.0, 1.0), "check_gaze_frac": (0.0, 1.0),
          "check_min_cover": (0.0, 1.0), "frozen_face_drift": (0.0, 1.0), "low_light_mean": (0.0, 255.0),
          "near_black_mean": (0.0, 255.0)}


def _check_range(name: str, v: float) -> None:
    lo, hi = RANGES.get(name, (0.0, math.inf))
    if not math.isfinite(v) or not lo <= v <= hi:
        raise ValueError(f"{name}={v:g} is outside {lo:g}..{hi:g}")


def parse_sweep(spec: str) -> tuple[list[str], list]:
    """`a+b=1,2,3` -> (["a", "b"], [1, 2, 3]) with values typed like the `VideoRules` field. Raises ValueError."""
    if "=" not in spec:
        raise ValueError("--sweep needs FIELD=a,b,c")
    names, _, vals = spec.partition("=")
    fields = {f.name: f.type for f in dataclasses.fields(VideoRules)}
    out_names = [n.strip() for n in names.split("+")]
    for n in out_names:
        if n not in fields:
            raise ValueError(f"unknown VideoRules field: {n}")
        if n in NO_SWEEP:
            raise ValueError(f"{n} acts at extraction and cannot be swept")
    kinds = {fields[n] for n in out_names}
    if len(kinds) != 1:
        raise ValueError("fields swept together must have the same type")
    cast = kinds.pop()
    values = []
    for raw in (v for v in vals.split(",") if v.strip()):
        number = float(raw)
        if cast is int:
            if number != int(number):
                raise ValueError(f"{names}: {raw} is not a whole number")
            value = int(number)
        else:
            value = cast(raw)
        for n in out_names:
            _check_range(n, float(value))
        values.append(value)
    if not values:
        raise ValueError("--sweep has no values")
    return out_names, values


def parse_overrides(specs: Sequence[str]) -> VideoRules:
    """`--set FIELD=value` (fields joined by + move together) -> VideoRules with those values. Raises ValueError."""
    fields: dict = {}
    for spec in specs:
        names, values = parse_sweep(spec)
        if len(values) != 1:
            raise ValueError("--set takes exactly one value")
        fields.update({n: values[0] for n in names})
    return replace(VideoRules(), **fields)


def chance_input(r: VideoResult, events: Sequence[Event]) -> ChanceInput:
    return ChanceInput(events, r.gt, r.honest, r.video_s)


def sweep(results: Sequence[VideoResult], spec: str, base: VideoRules = VideoRules(), phase: str = "oa",
          tol_s: float = 2.0, gaps: bool = False, chance_n: int = CHANCE_N, chance_seed: int = CHANCE_SEED) -> list[dict]:
    """Re-run the NEW rules on every video's cached features for each value; one row per value, pooled over all videos
    and per group, with the chance level of the pooled recall (events shifted at random). The default is marked `default`."""
    names, values = parse_sweep(spec)
    rows = []
    for v in values:
        rules = replace(base, **{n: v for n in names})
        per: dict[str, list[Metrics]] = {"all": [], "actor": [], "real": [], "own": []}
        cpu_s = 0.0
        shifted_in: list[ChanceInput] = []
        for r in results:
            t0 = time.process_time()
            events = as_events(detect(r.feats, rules, count_sustained_down=(phase != "oa"))) + (
                timestamp_gaps(r.feats, rules.gap_s) if gaps else [])
            cpu_s += time.process_time() - t0
            m = score(events, r.gt, r.honest, tol_s, video_s=r.video_s)
            per["all"].append(m)
            per[r.group].append(m)
            shifted_in.append(chance_input(r, events))
        rows.append({"fields": names, "value": v, "default": all(getattr(base, n) == v for n in names),
                     **{g: pool(ms).to_dict() for g, ms in per.items() if ms}, "rules_cpu_s": round(cpu_s, 2),
                     "chance": chance(shifted_in, chance_n, chance_seed, tol_s).to_dict()})
    return rows


# ------------------------------------------------------------------ modes

def run_clip(clip: Path, labels: Path, models: VisionModels, rules: VideoRules = VideoRules(), phase: str = "oa",
             profile: str = "standard", tol_s: float = 2.0, cache: Path | None = None) -> VideoResult:
    """One own clip with hand-written labels."""
    meta = {"video": Path(clip).name, "size": Path(clip).stat().st_size, "face_floor": DETECTOR_FLOOR, "fps": rules.fps,
            "phone_every": rules.phone_every, "phone_model": OBJECT_FILE}
    cached = load_features(cache / f"{Path(clip).stem}.json.gz", meta) if cache else None
    feats, perf = cached or extract_features(Path(clip), models, rules)
    if cache and not cached:
        save_features(cache / f"{Path(clip).stem}.json.gz", feats, perf, meta)
    return evaluate_video(Path(clip).name, "own", feats, perf, oep.load_labels(labels), rules, phase, profile, tol_s, gaps=True)


def run_oep(root: Path, subjects: set[int] | None, models: VisionModels | None, cache: Path | None, scratch: Path,
            rules: VideoRules = VideoRules(), phase: str = "oa", profile: str = "standard", tol_s: float = 2.0,
            honest_pad_s: float | None = None, log: Callable[[str], None] = print) -> tuple[list[VideoResult], dict]:
    """Every selected subject whose webcam avi is complete. Returns (results, skipped: {subjectN: reason})."""
    sizes = oep.expected_sizes(root)
    results, skipped = [], {}
    for d in oep.subject_dirs(root, subjects):
        n = oep.subject_number(d.name)
        w = oep.find_webcam(d, sizes)
        if w is None or not w.complete:
            skipped[d.name] = "no webcam file" if w is None else "webcam download incomplete"
            continue
        gt = oep.load_gt(d)
        meta = {"video": w.path.name, "size": w.path.stat().st_size, "face_floor": DETECTOR_FLOOR, "fps": rules.fps,
                "phone_every": rules.phone_every, "phone_model": OBJECT_FILE}
        cached = load_features(cache / f"{d.name}.json.gz", meta) if cache else None
        if cached:
            feats, perf = cached
        else:
            if models is None:
                skipped[d.name] = "no cached features and no models"
                continue
            log(f"{d.name}: extracting")
            with oep.open_webcam(w, scratch) as video:
                feats, perf = extract_features(video, models, rules)
            if cache:
                save_features(cache / f"{d.name}.json.gz", feats, perf, meta)
        if not feats:
            skipped[d.name] = "no frames decoded"
            continue
        results.append(evaluate_video(d.name, oep.group_of(n), feats, perf, gt, rules, phase, profile, tol_s, honest_pad_s))
        log(f"{d.name}: {len(feats)} frames, {perf['video_s']:.0f} s, cpu {perf['cpu_s']:.0f} s")
    return results, skipped


# ------------------------------------------------------------------ report

def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, timeout=10,
                              cwd=Path(__file__).resolve().parent).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def group_chance(rs: Sequence[VideoResult], n: int, seed: int, tol_s: float) -> dict:
    """Chance level of the pooled recall of each variant (shifted events), for one group of videos."""
    which = {"old": "events_old", "old_blazeface": "events_old_bz", "new": "events_new"}
    out = {k: chance([chance_input(r, getattr(r, attr)) for r in rs], n, seed, tol_s).to_dict() for k, attr in which.items()}
    out["new_down"] = chance([chance_input(r, count_kinds(r.events_new, DOWN_KINDS)) for r in rs], n, seed, tol_s).to_dict()
    return out


def build_output(results: Sequence[VideoResult], skipped: dict, sweeps: dict, args: dict) -> dict:
    groups: dict[str, list[VideoResult]] = {"all": list(results)}
    for r in results:
        groups.setdefault(r.group, []).append(r)
    pooled = {}
    for g, rs in groups.items():
        drift = [v for r in rs for v in r.diag["drift_windows"]]
        pooled[g] = {
            "subjects": [r.name for r in rs], "old": pool(r.old for r in rs).to_dict(),
            "old_blazeface": pool(r.old_bz for r in rs).to_dict(), "new": pool(r.new for r in rs).to_dict(),
            "chance": group_chance(rs, args.get("chance_n", CHANCE_N), args.get("chance_seed", CHANCE_SEED),
                                   args.get("tol_s", 2.0)),
            "new_down": pool(r.new_down for r in rs).to_dict(), "drift": diagnostics.drift_summary(drift),
            "cpu": _cpu(rs),
        }
    return {"commit": _git("rev-parse", "--short", "HEAD"), "dirty": bool(_git("status", "--porcelain", "--", "..")),
            "date": time.strftime("%Y-%m-%d"), "args": args, "skipped": skipped, "pooled": pooled,
            "videos": [result_dict(r) for r in results], "sweeps": sweeps}


def _cpu(rs: Sequence[VideoResult]) -> dict:
    video_min = sum(r.video_s for r in rs) / 60.0
    if not video_min:
        return {}
    ext = sum(r.perf.get("cpu_s", 0.0) for r in rs)
    wall = sum(r.perf.get("wall_s", 0.0) for r in rs)
    return {"video_min": round(video_min, 1), "extract_cpu_s_per_min": round(ext / video_min, 2),
            "extract_wall_s_per_min": round(wall / video_min, 2), "cores_used": round(ext / wall, 2) if wall else None,
            "rules_new_cpu_s_per_min": round(sum(r.cpu["rules_new_s"] for r in rs) / video_min, 3),
            "rules_old_cpu_s_per_min": round(sum(r.cpu["rules_old_s"] for r in rs) / video_min, 3)}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--oep", type=Path, help="OEP root, for example ~/datasets/oep")
    src.add_argument("--clip", type=Path, help="one own clip (needs --labels)")
    ap.add_argument("--labels", type=Path)
    ap.add_argument("--subjects", help="comma list of subject numbers (default: every complete one)")
    ap.add_argument("--models", type=Path, help="directory with the MediaPipe model files (needed to extract)")
    ap.add_argument("--cache", type=Path, help="directory for the per-video feature cache (numbers only)")
    ap.add_argument("--scratch", type=Path, default=Path("/tmp/proctor_video_scratch"), help="where a zipped avi is unpacked")
    ap.add_argument("--sweep", action="append", default=[], metavar="FIELD=a,b,c")
    ap.add_argument("--set", action="append", default=[], metavar="FIELD=value",
                    help="run the new rules with this VideoRules value instead of the default (repeatable)")
    ap.add_argument("--phase", choices=("oa", "interview"), default="oa")
    ap.add_argument("--profile", choices=("standard", "strict"), default="standard")
    ap.add_argument("--tol", type=float, default=2.0, help="seconds either side of an interval for a hit (default 2)")
    ap.add_argument("--honest-pad", type=float, default=None, help="seconds around an interval left out of the honest time")
    ap.add_argument("--chance-n", type=int, default=CHANCE_N, help="random shifts for the chance level (default 200)")
    ap.add_argument("--chance-seed", type=int, default=CHANCE_SEED)
    ap.add_argument("--out", type=Path, help="write the full results (numbers only) as JSON")
    a = ap.parse_args(argv)
    if a.clip and not a.labels:
        ap.error("--clip needs --labels")
    try:
        for s in a.sweep:
            parse_sweep(s)
        base = parse_overrides(a.set)
    except ValueError as exc:
        ap.error(str(exc))
    models = VisionModels.load(str(a.models), face_min_score=DETECTOR_FLOOR) if a.models else None
    if a.clip:
        results, skipped = [run_clip(a.clip, a.labels, models, base, a.phase, a.profile, a.tol, a.cache)], {}
    else:
        only = {int(x) for x in a.subjects.split(",")} if a.subjects else None
        results, skipped = run_oep(a.oep, only, models, a.cache, a.scratch, base, a.phase, a.profile, a.tol, a.honest_pad)
    if models is not None:
        models.close()
    sweeps = {s: sweep(results, s, base, a.phase, a.tol, gaps=bool(a.clip), chance_n=a.chance_n, chance_seed=a.chance_seed) for s in a.sweep}
    out = build_output(results, skipped, sweeps, {"phase": a.phase, "profile": a.profile, "tol_s": a.tol,
                                                  "honest_pad_s": a.honest_pad, "set": a.set, "sweeps": a.sweep,
                                                  "chance_n": a.chance_n, "chance_seed": a.chance_seed})
    from evaluation.proctor_video.report import render
    print(render(out))
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
