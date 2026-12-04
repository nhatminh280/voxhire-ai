"""Cross-validated tuning of the browser AND server video rules TOGETHER on OEP (cach 1 of the 04/12 handoff). Counts only;
reads the `replay` caches (4 fps, phone every 4th frame), never decodes video.

Five components, each a list of options (one setting of its knobs, or `off`):
  bg  browser look-away   (yaw, pitch, seconds, eye check)       `browser_eye.detect_browser`
  bf  browser two faces   (detector score, min face height, s)   `baseline.detect_old`        (all three can be done in JS)
  sg  server look-away    (baseline s, enter s, head limits, eye) `rules.detect` gaze_away
  sf  server two faces    (min s, score, height, static drop)    `rules.detect` multiple_faces (static drop = server only)
  sp  server phone        (k of n, min score)                    `rules.detect` phone_detected
A configuration is one option per component; the system is bg + bf + the server events minus those that repeat a browser
event of the same kind (`system_eval.dedupe`, as the backend).

Objective (as `browser_cv` and `cv_tune`): the most EXCESS hits (hits minus the median hits of the same events after random
circular shifts, the same shifts for every configuration) while the counted false marks of the WHOLE system stay at or below
`cap` per 10 honest minutes. Raw hits would reward thresholds so low that a mark is almost always open.

  1. Folds by subject, stratified actor / real (`cv_tune.make_folds`, fixed seed).
  2. Per fold, on the other folds: each component's options are cut to a short list (the best excess for each false level,
     the 04/12 option and `off` always kept), the product of the short lists is searched with bit sets (an interval is hit
     when ANY component hits it) and a SUM of false marks (an upper bound: dedupe can only remove false marks). The best
     candidates are then re-scored exactly with dedupe and the cap is applied to that exact number.
  3. The chosen configuration is applied to the fold's held-out subjects. The held-out events of all folds are pooled and
     scored by `system_eval.evaluate`: the honest estimate, for people the thresholds never saw.
  4. The final configuration is chosen the same way on all subjects (a number in the sample, not an estimate).
  5. Bootstrap by subject (resampling subjects within actor / real) of after minus before.

Run from ai-services/ (heavy: use nice; ~25 min with 8 workers):

  nice .venv/bin/python -m evaluation.proctor_video.improve_cv --oep ~/datasets/oep --cache ~/datasets/oep-cache \
      [--caps 8.64,5] [--workers 8] --out __document__/proctor-video/runs/2026-12-04-cai-thien-cv.json
"""
import argparse
import heapq
import itertools
import json
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import median
from typing import Callable, Sequence

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.proctor.video.rules import VideoRules, detect  # noqa: E402
from evaluation.proctor_video import cv_tune, oep, system_eval  # noqa: E402
from evaluation.proctor_video.baseline import OldRules, detect_old  # noqa: E402
from evaluation.proctor_video.browser_eye import TOL_S, detect_browser, load_videos  # noqa: E402
from evaluation.proctor_video.metrics import Event, as_events, score  # noqa: E402

COMPONENTS = ("bg", "bf", "sg", "sf", "sp")
SELECT_DRAWS = 50
SHORTLIST = 10
PROXY_SLACK = 1.25  # candidates are generated under cap * this (the sum of false marks overstates the deduped system)
TOP = 40  # candidates re-scored exactly per set
DEFAULT_CAPS = (3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 8.64, 10.0)
BOOT_N = 2000
SERVER_OFF = 9.0  # an eye threshold no measure reaches: the eye check is off


# ------------------------------------------------------------------ the grid

@dataclass(frozen=True)
class Opt:
    label: str
    params: tuple = ()
    default: bool = False  # what the product does today (04/12)
    off: bool = False


def _opts(name: str) -> list[Opt]:
    out: list[Opt] = []
    if name == "bg":
        for y, p, s, e in itertools.product((10.0, 12.0, 15.0, 20.0, 25.0), (12.0, 15.0, 18.0, 22.0, 26.0),
                                            (2.0, 3.0, 4.0, 5.0), (None, 0.2, 0.25, 0.3, 0.4)):
            out.append(Opt(f"{y:g}°/{p:g}°, {s:g} s, mắt {e if e is not None else 'không'}", (y, p, s, e),
                           default=(y, p, s, e) == (12.0, 22.0, 4.0, 0.25)))
    elif name == "bf":
        for sc, h, s in itertools.product((0.5, 0.6, 0.7), (0.0, 0.05, 0.08), (1.5, 2.0, 3.0, 5.0)):
            out.append(Opt(f"điểm ≥ {sc:g}, cao ≥ {h:g}, {s:g} s", (sc, h, s), default=(sc, h, s) == (0.5, 0.0, 2.0)))
    elif name == "sg":
        for b, e, yp, eye in itertools.product((30.0, 60.0, 120.0), (3.0, 4.0, 5.0, 8.0), ((20.0, 15.0), (28.0, 22.0), (35.0, 28.0)),
                                               (0.3, 0.4, 0.5, SERVER_OFF)):
            out.append(Opt(f"nền {b:g} s, mở {e:g} s, đầu {yp[0]:g}°/{yp[1]:g}°, mắt {eye if eye < SERVER_OFF else 'không'}",
                           (b, e, yp[0], yp[1], eye), default=(b, e, yp[0], yp[1], eye) == (60.0, 5.0, 28.0, 22.0, 0.4)))
    elif name == "sf":
        for m, sc, h, st in itertools.product((2.0, 3.0, 5.0, 8.0), (0.5, 0.6, 0.7), (0.05, 0.08, 0.12), (30.0, 1e9)):
            out.append(Opt(f"≥ {m:g} s, điểm ≥ {sc:g}, cao ≥ {h:g}, {'bỏ mặt đứng yên' if st < 1e9 else 'không bỏ mặt đứng yên'}",
                           (m, sc, h, st), default=(m, sc, h, st) == (5.0, 0.6, 0.08, 30.0)))
    elif name == "sp":
        for (k, n), sc in itertools.product(((1, 1), (2, 2), (2, 3), (3, 3), (3, 4)), (0.4, 0.5, 0.6, 0.7, 0.8)):
            out.append(Opt(f"{k}/{n} kết quả ≥ {sc:g}", (k, n, sc), default=(k, n, sc) == (3, 3, 0.5)))
    else:
        raise ValueError(name)
    out.append(Opt("tắt", off=True))
    return out


def build_options() -> list[list[Opt]]:
    return [_opts(n) for n in COMPONENTS]


def option_events(comp: str, opt: Opt, video) -> list[Event]:
    """The COUNTED events of one component with one option's settings, on one video."""
    if opt.off:
        return []
    if comp == "bg":
        y, p, s, e = opt.params
        evs = detect_browser(video.feats, eye_thresh=e, eye_counted=False, rules=OldRules(yaw_deg=y, pitch_deg=p, gaze_s=s))
        return [x for x in evs if x.counted]
    if comp == "bf":
        sc, h, s = opt.params
        feats = [replace(f, faces=[b for b in f.faces if b.h >= h]) for f in video.feats] if h > 0 else video.feats
        return [x for x in detect_old(feats, rules=OldRules(min_detection_confidence=sc, faces_s=s)) if x.kind == "multiple_faces"]
    base = VideoRules()
    if comp == "sg":
        b, e, y, p, eye = opt.params
        rules = replace(base, gaze_baseline_s=b, gaze_enter_s=e, gaze_yaw_deg=y, gaze_pitch_deg=p, eye_h_thresh=eye, eye_v_thresh=eye)
        kind = "gaze_away"
    elif comp == "sf":
        m, sc, h, st = opt.params
        rules = replace(base, multi_face_min_s=m, face_min_score=sc, face_min_h=h, static_face_s=st)
        kind = "multiple_faces"
    else:
        k, n, sc = opt.params
        rules = replace(base, phone_k=k, phone_n=n, phone_min_score=sc)
        kind = "phone_detected"
    return [e for e in as_events(detect(video.feats, rules, count_sustained_down=False)) if e.counted and e.kind == kind]


def system_events(parts: dict[str, list[Event]]) -> list[Event]:
    """bg + bf + the server events that do not repeat a browser event of the same kind."""
    server = parts["sg"] + parts["sf"] + parts["sp"]
    return sorted(parts["bg"] + parts["bf"] + system_eval.dedupe(server, {"gaze_away": parts["bg"], "multiple_faces": parts["bf"]}),
                  key=lambda e: (e.start, e.kind))


def detector_dict(parts: dict[str, list[Event]]) -> dict[str, list[Event]]:
    """The shape `system_eval.evaluate` reads."""
    return {"browser_gaze": parts["bg"], "browser_faces": parts["bf"], "server_gaze": parts["sg"], "server_faces": parts["sf"],
            "server_phone": parts["sp"], "system": system_events(parts)}


# ------------------------------------------------------------------ the table (parallel)

_T: cv_tune.Table | None = None
_OPTS: list[list[Opt]] = []


def _work(args):
    ci, oi = args
    comp, opt = COMPONENTS[ci], _OPTS[ci][oi]
    bits, false = _T.bits_and_false([option_events(comp, opt, v) for v in _T.videos])
    return ci, oi, bits, false


def build_table(videos, workers: int, log=print) -> cv_tune.Table:
    global _T, _OPTS
    t = cv_tune.Table.start(videos, SELECT_DRAWS)
    _T, _OPTS = t, build_options()
    t.bits = [[None] * len(o) for o in _OPTS]
    t.false = [np.zeros((len(o), len(videos))) for o in _OPTS]
    jobs = [(ci, oi) for ci, o in enumerate(_OPTS) for oi in range(len(o))]
    log(f"{len(videos)} videos, options per component {[len(o) for o in _OPTS]}, {len(jobs)} jobs")
    t0, done = time.time(), 0
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for ci, oi, bits, false in ex.map(_work, jobs, chunksize=4):
            t.bits[ci][oi] = bits
            t.false[ci][oi] = false
            done += 1
            if done % 100 == 0:
                log(f"  {done}/{len(jobs)} options ({time.time() - t0:.0f} s)")
    return t


# ------------------------------------------------------------------ the search

def _opt_stats(t: cv_tune.Table, ci: int, oi: int, sd: cv_tune.SetDef) -> tuple[float, float]:
    hs = [(b & sd.imask).bit_count() for b in t.bits[ci][oi]]
    return hs[0] - median(hs[1:]), float(t.false[ci][oi] @ sd.vmask)


def shortlist(t: cv_tune.Table, ci: int, sd: cv_tune.SetDef, false_limit: float, k: int = SHORTLIST) -> list[int]:
    """Options of one component worth combining on this set: the frontier of (excess up, false down) among those whose own
    false marks fit the limit, thinned to `k`; the 04/12 option and `off` are always kept."""
    opts = _OPTS[ci]
    keep = {oi for oi, o in enumerate(opts) if o.default or o.off}
    pts = sorted(((f, -x, oi) for oi in range(len(opts)) for x, f in [_opt_stats(t, ci, oi, sd)] if f <= false_limit + 1e-9))
    front, best = [], -1e18
    for f, nx, oi in pts:
        if -nx > best + 1e-9:
            front.append(oi)
            best = -nx
    if len(front) > k:
        front = [front[round(i * (len(front) - 1) / (k - 1))] for i in range(k)]
    return sorted(keep | set(front))


def search(t: cv_tune.Table, sd: cv_tune.SetDef, cap: float, top: int = TOP) -> list[tuple[float, tuple[int, ...]]]:
    """The `top` configurations by (excess, fewer false, fewer changes) with SUM of false <= cap * PROXY_SLACK per 10 min on
    the set: [(sum false, cfg)] best first."""
    limit = cap * PROXY_SLACK * sd.honest_s / 600.0 + 1e-9
    short = [shortlist(t, ci, sd, limit) for ci in range(len(COMPONENTS))]
    fv = [t.false[ci] @ sd.vmask for ci in range(len(COMPONENTS))]
    changed = [np.array([0 if (o.default) else 1 for o in _OPTS[ci]]) for ci in range(len(COMPONENTS))]
    mask = sd.imask

    def gen():
        idx = 0
        for a in short[0]:
            ba = t.bits[0][a]
            for b in short[1]:
                bb = [x | y for x, y in zip(ba, t.bits[1][b])]
                fb = fv[0][a] + fv[1][b]
                if fb > limit:
                    continue
                for c in short[2]:
                    bc = [x | y for x, y in zip(bb, t.bits[2][c])]
                    fc = fb + fv[2][c]
                    if fc > limit:
                        continue
                    for d in short[3]:
                        bd = [x | y for x, y in zip(bc, t.bits[3][d])]
                        fd = fc + fv[3][d]
                        if fd > limit:
                            continue
                        for e in short[4]:
                            f = fd + fv[4][e]
                            if f > limit:
                                continue
                            idx += 1
                            hs = [(x | y) & mask for x, y in zip(bd, t.bits[4][e])]
                            hs = [h.bit_count() for h in hs]
                            n_ch = int(changed[0][a] + changed[1][b] + changed[2][c] + changed[3][d] + changed[4][e])
                            yield (-(hs[0] - median(hs[1:])), f, n_ch, idx), (a, b, c, d, e)
    best = heapq.nsmallest(top, gen(), key=lambda x: x[0])
    return [(key[1], cfg) for key, cfg in best]


def events_of(cfg: Sequence[int], video, cache: dict) -> dict[str, list[Event]]:
    out = {}
    for ci, oi in enumerate(cfg):
        key = (ci, oi, video.name)
        if key not in cache:
            cache[key] = option_events(COMPONENTS[ci], _OPTS[ci][oi], video)
        out[COMPONENTS[ci]] = cache[key]
    return out


def exact_stats(t: cv_tune.Table, cfg: Sequence[int], sd: cv_tune.SetDef, cache: dict) -> cv_tune.Stats:
    """The configuration's SYSTEM (with dedupe) on the set: hits, chance draws, false marks."""
    vis = sd.videos
    bits_all = [0] * (t.n_draws + 1)
    false = np.zeros(len(t.videos))
    for vi in vis:
        v = t.videos[vi]
        evs = system_events(events_of(cfg, v, cache))
        b, f = _bits_one(t, vi, evs)
        bits_all = [x | y for x, y in zip(bits_all, b)]
        false[vi] = f
    return cv_tune.stats_of(t, bits_all, false, sd)


def _bits_one(t: cv_tune.Table, vi: int, events: Sequence[Event]) -> tuple[list[int], int]:
    v, off = t.videos[vi], t.offsets[vi]
    bits = [cv_tune.hit_bits(events, v.gt) << off]
    bits += [cv_tune.hit_bits(cv_tune.shift_events(events, v.video_s, k), v.gt) << off for k in t.shifts[vi]]
    return bits, score(events, v.gt, v.honest, TOL_S).false_events


def choose(t: cv_tune.Table, sd: cv_tune.SetDef, cap: float, cache: dict) -> tuple[tuple[int, ...], cv_tune.Stats]:
    """The best exact configuration on the set under the cap: the search's candidates re-scored with dedupe. Nothing under
    the cap: the 04/12 configuration's neighbour with the fewest false marks (never silently over the cap)."""
    cands = search(t, sd, cap)
    scored = [(cfg, exact_stats(t, cfg, sd, cache)) for _, cfg in cands]
    ok = [(cfg, s) for cfg, s in scored if s.false_per_10min is not None and s.false_per_10min <= cap + 1e-9]
    pool = ok or sorted(scored, key=lambda x: x[1].false)[:1]
    changed = lambda cfg: sum(0 if _OPTS[ci][oi].default else 1 for ci, oi in enumerate(cfg))  # noqa: E731
    cfg, st = max(pool, key=lambda x: (x[1].excess, -x[1].false, -changed(x[0])))
    return cfg, st


def default_cfg() -> tuple[int, ...]:
    return tuple(next(i for i, o in enumerate(opts) if o.default) for opts in _OPTS)


def describe(cfg: Sequence[int]) -> dict:
    return {c: {"label": _OPTS[ci][oi].label, "params": list(_OPTS[ci][oi].params), "off": _OPTS[ci][oi].off,
                "is_today": _OPTS[ci][oi].default} for ci, (c, oi) in enumerate(zip(COMPONENTS, cfg))}


# ------------------------------------------------------------------ cross-validation

def run_cap(t: cv_tune.Table, folds: Sequence[Sequence[int]], cap: float, chance_n: int, log=print) -> dict:
    """The honest (out-of-fold) result of one cap, plus the final configuration on all subjects."""
    videos = t.videos
    index = {v.n if hasattr(v, "n") else oep.subject_number(v.name): i for i, v in enumerate(videos)}
    fold_vis = [[index[n] for n in f if n in index] for f in folds]
    cache: dict = {}
    oof: dict[str, dict] = {}
    per_fold = []
    for k, test_vis in enumerate(fold_vis):
        train = [vi for j, f in enumerate(fold_vis) if j != k for vi in f]
        cfg, st = choose(t, cv_tune.make_set(t, f"fold{k}", train), cap, cache)
        for vi in test_vis:
            oof[videos[vi].name] = detector_dict(events_of(cfg, videos[vi], cache))
        per_fold.append({"fold": k, "test": [videos[vi].name for vi in test_vis], "config": describe(cfg),
                         "train": {"excess": round(st.excess, 1), "hits": st.actual, "false_per_10min": round(st.false_per_10min, 2)}})
        log(f"  cap {cap}: fold {k} done")
    allset = cv_tune.make_set(t, "all", [vi for f in fold_vis for vi in f])
    cfg, st = choose(t, allset, cap, cache)
    final = {vi.name: detector_dict(events_of(cfg, vi, cache)) for vi in videos}
    return {"cap": cap, "per_fold": per_fold, "final_config": describe(cfg),
            "out_of_fold": system_eval.evaluate(videos, chance_n, per=oof),
            "final_in_sample": system_eval.evaluate(videos, chance_n, per=final),
            "_oof_events": oof}


# ------------------------------------------------------------------ bootstrap

def video_counts(video, events: Sequence[Event]) -> dict:
    """Counts of one video's system events: what the interval metrics are sums of."""
    ic = system_eval.interval_counts(events, video.gt)
    m = score(events, video.gt, video.honest, TOL_S)
    return {"events": ic["events"], "hit_events": ic["hit_events"], "hits": ic["hits"], "intervals": ic["intervals"],
            "false": m.false_events, "honest_s": m.honest_s}


def _metrics(rows: Sequence[dict]) -> dict:
    ev, he = sum(r["events"] for r in rows), sum(r["hit_events"] for r in rows)
    hi, iv = sum(r["hits"] for r in rows), sum(r["intervals"] for r in rows)
    hs, fa = sum(r["honest_s"] for r in rows), sum(r["false"] for r in rows)
    p, r = (he / ev if ev else 0.0), (hi / iv if iv else 0.0)
    return {"precision": p, "recall": r, "f1": 2 * p * r / (p + r) if p + r else 0.0, "false_per_10min": fa / (hs / 600.0) if hs else 0.0}


def bootstrap(before: dict[str, dict], after: dict[str, dict], groups: dict[str, str], n: int = BOOT_N, seed: int = 1) -> dict:
    """After minus before, resampling SUBJECTS with replacement inside actor / real (same subjects drawn for both).
    Returns the observed difference, the 95% interval and the share of resamples above 0 for each metric."""
    names = sorted(before)
    by_group = {g: [x for x in names if groups[x] == g] for g in sorted(set(groups[x] for x in names))}
    rnd = random.Random(seed)
    keys = ("precision", "recall", "f1", "false_per_10min")
    draws = {k: [] for k in keys}
    for _ in range(n):
        pick = [rnd.choice(m) for m in by_group.values() for _ in m]
        b, a = _metrics([before[x] for x in pick]), _metrics([after[x] for x in pick])
        for k in keys:
            draws[k].append(a[k] - b[k])
    b0, a0 = _metrics([before[x] for x in names]), _metrics([after[x] for x in names])
    out = {}
    for k in keys:
        d = np.array(draws[k])
        out[k] = {"before": round(b0[k], 3), "after": round(a0[k], 3), "diff": round(a0[k] - b0[k], 3),
                  "ci95": [round(float(np.percentile(d, 2.5)), 3), round(float(np.percentile(d, 97.5)), 3)],
                  "share_above_0": round(float((d > 0).mean()), 3)}
    return {"n": n, "subjects": len(names), "metrics": out}


# ------------------------------------------------------------------ one component at a time

def single_cv(t: cv_tune.Table, folds: Sequence[Sequence[int]], comp: str, cap: float) -> dict:
    """Cross-validate ONE component alone: on the training folds the option with the most excess hits whose own false marks
    are <= cap per 10 min (nothing fits: `off`), applied to the held-out fold. Pooled held-out counts against the 04/12 option
    on the same subjects. The component's false marks are its own (no dedupe)."""
    ci = COMPONENTS.index(comp)
    videos = t.videos
    index = {v.n: i for i, v in enumerate(videos)}
    fold_vis = [[index[n] for n in f if n in index] for f in folds]
    off = next(i for i, o in enumerate(_OPTS[ci]) if o.off)
    today = next(i for i, o in enumerate(_OPTS[ci]) if o.default)
    picked, rows_after, rows_before = [], {}, {}
    for k, test_vis in enumerate(fold_vis):
        sd = cv_tune.make_set(t, f"f{k}", [vi for j, f in enumerate(fold_vis) if j != k for vi in f])
        best, best_key = off, None
        for oi in range(len(_OPTS[ci])):
            ex, fa = _opt_stats(t, ci, oi, sd)
            if fa > cap * sd.honest_s / 600.0 + 1e-9:
                continue
            key = (ex, -fa, int(_OPTS[ci][oi].default))
            if best_key is None or key > best_key:
                best, best_key = oi, key
        picked.append({"fold": k, "option": _OPTS[ci][best].label, "off": _OPTS[ci][best].off})
        for vi in test_vis:
            v = videos[vi]
            rows_after[v.name] = video_counts(v, option_events(comp, _OPTS[ci][best], v))
            rows_before[v.name] = video_counts(v, option_events(comp, _OPTS[ci][today], v))
    f = lambda m: {k: round(x, 3) for k, x in m.items()}  # noqa: E731
    return {"component": comp, "cap": cap, "per_fold": picked, "today_option": _OPTS[ci][today].label,
            "before": f(_metrics(list(rows_before.values()))), "after_out_of_fold": f(_metrics(list(rows_after.values()))),
            "before_counts": _sum_counts(rows_before.values()), "after_counts": _sum_counts(rows_after.values())}


def _sum_counts(rows) -> dict:
    rows = list(rows)
    return {k: sum(r[k] for r in rows) for k in ("events", "hit_events", "hits", "intervals", "false")}


SINGLE_CAPS = {"bf": (1.0, 2.0, 3.32, 5.0), "sg": (0.29, 1.0, 2.0), "sf": (0.54, 1.0, 2.0), "sp": (0.5, 1.0, 1.43, 2.5)}


# ------------------------------------------------------------------ main

def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--oep", type=Path, required=True)
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--caps", default=",".join(f"{c:g}" for c in DEFAULT_CAPS))
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--chance-n", type=int, default=200)
    ap.add_argument("--boot-n", type=int, default=BOOT_N)
    ap.add_argument("--single", action="store_true", help="only the one-component-at-a-time cross-validation (bf sg sf sp)")
    ap.add_argument("--subjects", default="", help="comma list of subject numbers (smoke test)")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    videos = load_videos(a.oep, a.cache)
    if a.subjects:
        keep = {int(x) for x in a.subjects.split(",")}
        videos = [v for v in videos if oep.subject_number(v.name) in keep]
    for v in videos:
        v.n = oep.subject_number(v.name)
    t0 = time.time()
    t = build_table(videos, a.workers)
    folds = cv_tune.make_folds([v.n for v in videos])
    print(f"table {time.time() - t0:.0f} s; folds {folds}")
    if a.single:
        res = {c: [single_cv(t, folds, c, cap) for cap in caps] for c, caps in SINGLE_CAPS.items()}
        for c, rows in res.items():
            for r in rows:
                print(c, r["cap"], r["before"], r["after_out_of_fold"], [p["option"] for p in r["per_fold"]])
        if a.out:
            a.out.parent.mkdir(parents=True, exist_ok=True)
            a.out.write_text(json.dumps(res, indent=1, ensure_ascii=False))
        return 0
    groups = {v.name: v.group for v in videos}
    before_per = {v.name: system_eval.detector_events(v) for v in videos}
    before = system_eval.evaluate(videos, a.chance_n, per=before_per)
    before_counts = {v.name: video_counts(v, before_per[v.name]["system"]) for v in videos}
    result = {"cache": a.cache.name, "folds": folds, "components": {c: [o.label for o in _OPTS[i]] for i, c in enumerate(COMPONENTS)},
              "today_config": describe(default_cfg()), "before": before, "caps": {}}
    for cap in [float(x) for x in a.caps.split(",")]:
        r = run_cap(t, folds, cap, a.chance_n)
        oof = r.pop("_oof_events")
        after_counts = {v.name: video_counts(v, oof[v.name]["system"]) for v in videos}
        r["bootstrap_vs_before"] = bootstrap(before_counts, after_counts, groups, a.boot_n)
        result["caps"][f"{cap:g}"] = r
        s, b = r["out_of_fold"]["system"]["all"]["interval"], before["system"]["all"]["interval"]
        print(f"cap {cap:g}: out-of-fold P {s['precision']} R {s['recall']} F1 {s['f1']} false {s['false_per_10min']} "
              f"(before P {b['precision']} R {b['recall']} F1 {b['f1']} false {b['false_per_10min']}) [{time.time() - t0:.0f} s]", flush=True)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(result, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
