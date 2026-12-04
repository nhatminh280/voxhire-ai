"""Choose the browser look-away thresholds by cross-validation BY SUBJECT on OEP. Counts only; reads `replay` caches.

The rule is `browser_eye.detect_browser` (proctor.js: head pose against a 3 s baseline, the eye check, eyes-only marks
listed and not counted). A configuration is (yaw deg, pitch deg, seconds to open, eye threshold or none).

Objective: the most EXCESS hits (hits minus the median hits of the same events after random circular shifts, as
`cv_tune`) while counted false marks stay at or below `cap` per 10 honest minutes (user 04/12), pooled over the subjects the
choice is made on. Raw hits would reward thresholds so low that a mark is open almost all the time (tried 04/12: 12/8 deg
won with 415 hits, of which 367 were chance). Ties: fewer false marks, then the configuration nearest the 04/12 values.

  1. K stratified folds by subject (actors and real students spread over the folds; fixed seed).
  2. For each fold: choose on the other folds, score on this one. The K held-out scores pooled are the honest estimate
     (people the thresholds never saw), with the chance level of those held-out events (`metrics.chance`).
  3. The final configuration is chosen the same way on every subject.

Run from ai-services/:

  .venv/bin/python -m evaluation.proctor_video.browser_cv --oep ~/datasets/oep --cache <replay cache dir> \
      [--cap 4] [--folds 4] [--workers 4] [--out <json>]
"""
import argparse
import itertools
import json
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evaluation.proctor_video.baseline import OldRules  # noqa: E402
from evaluation.proctor_video.browser_eye import TOL_S, load_videos, detect_browser  # noqa: E402
from evaluation.proctor_video.metrics import ChanceInput, chance, score, shift_events  # noqa: E402

YAWS = (10.0, 12.0, 15.0, 18.0, 20.0, 22.0, 25.0, 28.0, 32.0)
PITCHES = (8.0, 10.0, 12.0, 15.0, 18.0, 22.0, 26.0)
GAZE_S = (2.0, 3.0, 4.0, 5.0)
EYES = (None, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6)
NOW = (25.0, 18.0, 3.0, 0.4)  # the hand-picked 04/12 values this tool was run against (proctor.js now holds its choice)
OLD = (28.0, 22.0, 5.0, None)  # proctor.js before 04/12
SEED = 1
SELECT_SHIFTS = 50  # chance draws used for the choice (the report uses --chance-n)
MIN_SHIFT_S = 60.0

Config = tuple  # (yaw, pitch, gaze_s, eye | None)


def grid() -> list[Config]:
    return list(itertools.product(YAWS, PITCHES, GAZE_S, EYES))


def events_for(video, cfg: Config):
    yaw, pitch, gaze_s, eye = cfg
    return detect_browser(video.feats, eye_thresh=eye, eye_counted=False,
                          rules=OldRules(yaw_deg=yaw, pitch_deg=pitch, gaze_s=gaze_s))


@dataclass(frozen=True)
class Cell:
    hits: int
    total: int
    false: int
    honest_s: float
    draws: tuple = ()  # hits after each of the video's SELECT_SHIFTS fixed shifts


def shifts_of(video, n: int = SELECT_SHIFTS) -> list[float]:
    """The video's own fixed shifts (uniform in [60, video_s - 60]), the same for every configuration."""
    rnd = random.Random(f"{SEED}:{video.name}")
    lo, hi = (MIN_SHIFT_S, video.video_s - MIN_SHIFT_S) if video.video_s > 2 * MIN_SHIFT_S else (0.0, video.video_s)
    return [rnd.uniform(lo, hi) for _ in range(n)]


def _hits(events, video) -> int:
    return sum(c.hits for c in score(events, video.gt, video.honest, TOL_S).per_type.values())


def _video_row(args) -> list[Cell]:
    video, cfgs = args
    shifts = shifts_of(video)
    out = []
    for cfg in cfgs:
        evs = events_for(video, cfg)
        m = score(evs, video.gt, video.honest, TOL_S)
        draws = tuple(_hits(shift_events(evs, video.video_s, k), video) for k in shifts)
        out.append(Cell(sum(c.hits for c in m.per_type.values()), sum(c.total for c in m.per_type.values()),
                        m.false_events, m.honest_s, draws))
    return out


def make_folds(groups: Sequence[str], k: int, seed: int = SEED) -> list[list[int]]:
    """Video indices into k folds; each group (actor / real) is shuffled and dealt round-robin, so folds are balanced."""
    folds: list[list[int]] = [[] for _ in range(k)]
    j = 0
    for g in sorted(set(groups)):
        idx = [i for i, x in enumerate(groups) if x == g]
        random.Random(f"{seed}:{g}").shuffle(idx)
        for i in idx:
            folds[j % k].append(i)
            j += 1
    return [sorted(f) for f in folds]


def pooled(table: list[list[Cell]], ci: int, videos: Sequence[int]) -> Cell:
    cells = [table[v][ci] for v in videos]
    n = min((len(c.draws) for c in cells), default=0)
    draws = tuple(sum(c.draws[d] for c in cells) for d in range(n))
    return Cell(sum(c.hits for c in cells), sum(c.total for c in cells), sum(c.false for c in cells),
                sum(c.honest_s for c in cells), draws)


def excess(c: Cell) -> float:
    """Hits minus the median of the pooled shifted hits (0 draws: the hits themselves)."""
    if not c.draws:
        return float(c.hits)
    d = sorted(c.draws)
    mid = len(d) // 2
    med = d[mid] if len(d) % 2 else (d[mid - 1] + d[mid]) / 2
    return c.hits - med


def rate(c: Cell) -> float:
    return c.false / (c.honest_s / 600.0) if c.honest_s > 0 else 0.0


def _distance(cfg: Config) -> float:
    eye = (cfg[3] or 1.0) - (NOW[3] or 1.0)
    return abs(cfg[0] - NOW[0]) / 10 + abs(cfg[1] - NOW[1]) / 10 + abs(cfg[2] - NOW[2]) + abs(eye)


def choose(table: list[list[Cell]], cfgs: Sequence[Config], videos: Sequence[int], cap: float) -> int:
    """Index of the configuration with the most excess hits on `videos` and false marks <= cap per 10 min (ties: fewer
    false, then nearest NOW). None of them under the cap: the one with the fewest false marks per 10 min."""
    scored = [(ci, pooled(table, ci, videos)) for ci in range(len(cfgs))]
    ok = [(ci, c) for ci, c in scored if rate(c) <= cap + 1e-9]
    if not ok:
        return min(scored, key=lambda x: (rate(x[1]), _distance(cfgs[x[0]])))[0]
    return max(ok, key=lambda x: (excess(x[1]), -x[1].false, -_distance(cfgs[x[0]])))[0]


def _label(cfg: Config) -> str:
    return f"{cfg[0]:g}°/{cfg[1]:g}°, {cfg[2]:g} s, mắt {cfg[3] if cfg[3] is not None else 'không'}"


def _summary(videos, events_by_video: dict, idx: Sequence[int], chance_n: int) -> dict:
    vs = [videos[i] for i in idx]
    cells = [score(events_by_video[v.name], v.gt, v.honest, TOL_S) for v in vs]
    hits = sum(sum(c.hits for c in m.per_type.values()) for m in cells)
    total = sum(sum(c.total for c in m.per_type.values()) for m in cells)
    false = sum(m.false_events for m in cells)
    honest = sum(m.honest_s for m in cells)
    ch = chance([ChanceInput(events_by_video[v.name], v.gt, v.honest, v.video_s) for v in vs], n=chance_n, tol_s=TOL_S)
    eye_out = sum(1 for v in vs for e in events_by_video[v.name] if e.kind == "gaze_away_eye"
                  and not any(e.start <= b + TOL_S and e.end >= a - TOL_S for a, b, _ in v.gt))
    return {"eye_only_listed_outside_per_10min": round(eye_out / (honest / 600.0), 2) if honest else None,"hits": hits, "total": total, "recall": round(hits / total, 3) if total else None,
            "chance_median": ch.median, "excess": round(hits - ch.median, 1), "p_one_sided": round(ch.p, 3),
            "false": false, "honest_min": round(honest / 60, 1),
            "false_per_10min": round(false / (honest / 600.0), 2) if honest else None}


def run(videos, cap: float, k: int, workers: int, chance_n: int, log=print) -> dict:
    cfgs = grid()
    log(f"{len(videos)} videos x {len(cfgs)} configurations")
    with ProcessPoolExecutor(max_workers=workers) as ex:
        table = list(ex.map(_video_row, [(v, cfgs) for v in videos]))
    groups = [v.group for v in videos]
    folds = make_folds(groups, k)
    oof_events, per_fold = {}, []
    for f, test in enumerate(folds):
        train = [i for i in range(len(videos)) if i not in test]
        ci = choose(table, cfgs, train, cap)
        tr = pooled(table, ci, train)
        per_fold.append({"fold": f, "test": [videos[i].name for i in test], "chosen": _label(cfgs[ci]),
                         "train_hits": tr.hits, "train_excess": round(excess(tr), 1),
                         "train_false_per_10min": round(rate(tr), 2)})
        for i in test:
            oof_events[videos[i].name] = events_for(videos[i], cfgs[ci])
    everyone = list(range(len(videos)))
    final = choose(table, cfgs, everyone, cap)
    fixed = {}
    for name, cfg in (("cũ (trước 04/12)", OLD), ("hiện tại (04/12)", NOW), ("chọn cuối", cfgs[final])):
        evs = {v.name: events_for(v, cfg) for v in videos}
        fixed[name] = {"config": _label(cfg), **{g: _summary(videos, evs, [i for i in everyone if g == "all" or groups[i] == g],
                                                         chance_n) for g in ("all", "actor", "real")}}
    oof = {g: _summary(videos, oof_events, [i for i in everyone if g == "all" or groups[i] == g], chance_n)
           for g in ("all", "actor", "real")}
    return {"cap_false_per_10min": cap, "folds": k, "seed": SEED, "grid": {"yaw": YAWS, "pitch": PITCHES,
            "gaze_s": GAZE_S, "eye": EYES}, "per_fold": per_fold, "out_of_fold": oof, "final": _label(cfgs[final]),
            "fixed": fixed}


def render(r: dict) -> str:
    lines = [f"# Kiểm chéo ngưỡng trình duyệt (giới hạn báo nhầm {r['cap_false_per_10min']}/10 phút, {r['folds']} nhóm)", ""]
    for f in r["per_fold"]:
        lines.append(f"- nhóm {f['fold']}: chọn {f['chosen']} (trên nhóm luyện: trúng {f['train_hits']}, "
                     f"vượt ngẫu nhiên {f['train_excess']:+}, "
                     f"báo nhầm {f['train_false_per_10min']}/10 phút)")
    lines += ["", "| | nhóm | trúng | ngẫu nhiên | vượt | p | báo nhầm /10 phút | mốc chỉ do mắt (liệt kê) /10 phút |",
              "|---|---|---|---|---|---|---|---|"]
    rows = [("**kiểm chéo (người chưa thấy)**", r["out_of_fold"])] + [(f"{k}: {v['config']}", v) for k, v in r["fixed"].items()]
    for name, d in rows:
        for g in ("all", "actor", "real"):
            s = d[g]
            lines.append(f"| {name} | {g} | {s['hits']}/{s['total']} | {s['chance_median']} | {s['excess']:+} | "
                         f"{s['p_one_sided']} | {s['false_per_10min']} | {s['eye_only_listed_outside_per_10min']} |")
    lines += ["", f"Chọn cuối trên cả {sum(len(f['test']) for f in r['per_fold'])} người: **{r['final']}**"]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--oep", type=Path, required=True)
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--cap", type=float, default=4.0)
    ap.add_argument("--folds", type=int, default=4)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--chance-n", type=int, default=200)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    res = run(load_videos(a.oep, a.cache), a.cap, a.folds, a.workers, a.chance_n)
    print(render(res))
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(res, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
