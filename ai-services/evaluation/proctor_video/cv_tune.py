"""Cross-validated tuning of the server video rules BY SUBJECT on OEP. Counts only; never decodes video.

Why: the option-A thresholds were tuned on 5 subjects and did not hold on the 19 others (README, 29/11). This tool picks the
thresholds on some subjects and measures them on others, so the number it reports is for people the thresholds never saw.

Input is the cached per-frame features of `replay` made with the phone detector on every frame (dense); they are thinned to
every 4th phone result before the rules read them (as `brain_eval`: the production stream). Nothing is extracted again.

Method (the objective is Claude's choice, stated in `OBJECTIVE`):
  1. K-fold cross-validation by subject, stratified so each fold has actors and real students (`make_folds`, fixed seed).
  2. A grid over the counted kinds' main knobs (`build_components`). The kinds are independent state machines, so the events
     of each option are computed once per video per component, and a configuration is one option per component: the
     intervals each option hits are kept as bit sets (an interval is hit when ANY of the configuration's events is within
     the tolerance), so the whole product is searched without running the rules again. Counted false events add up.
  3. On the training folds: maximise excess hits = hits - chance median (the circular-shift chance of `metrics.chance`, the
     same shifts for every configuration), subject to counted false events <= MAX_FALSE_PER_10MIN per 10 honest minutes
     pooled over the training subjects; ties -> fewer false events, then fewer knobs changed from option A, then grid order.
  4. The chosen configuration is scored on the held-out fold; the K out-of-fold results are pooled (hits, chance draws and
     false events add up) = the honest estimate. The final configuration is chosen with the same objective on all subjects.

Run from ai-services/ (reads ~/datasets/oep only for the labels; `--cache` once per cache directory):

  .venv/bin/python -m evaluation.proctor_video.cv_tune --oep ~/datasets/oep --cache <dense dir> [--cache <dense dir>] \
      --out __document__/proctor-video/runs/2026-11-29-cv.json
"""
import argparse
import itertools
import json
import random
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from statistics import median
from typing import Sequence

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.proctor.video.features import FrameFeatures  # noqa: E402
from app.proctor.video.rules import VideoRules, detect  # noqa: E402
from evaluation.proctor_video import brain_eval, oep  # noqa: E402
from evaluation.proctor_video.baseline import detect_old  # noqa: E402
from evaluation.proctor_video.metrics import (  # noqa: E402
    Chance,
    Event,
    Interval,
    _near,
    as_events,
    honest_spans,
    score,
    shift_events,
)

TOL_S = 2.0
CHANCE_N = 200
MIN_SHIFT_S = 60.0  # as metrics.chance
FOLDS = 4
FOLD_SEED = 20261129
MAX_FALSE_PER_10MIN = 1.0
EXCLUDED_SENSITIVITY = (21, 22, 23, 24)  # labels look incomplete: they hold most held-out false events
OBJECTIVE = (
    "on the training subjects: maximise excess hits = hits - median of the circular-shift chance (same shifts for every "
    f"configuration), subject to counted false events <= {MAX_FALSE_PER_10MIN:g} per 10 honest minutes pooled over the "
    "training subjects; ties: fewer false events, then fewer knobs changed from option A, then grid order")
OPTION_A = VideoRules()


# ------------------------------------------------------------------ the grid

@dataclass(frozen=True)
class Option:
    """One setting of one component: `VideoRules` fields to override, or `off` (the kind is not counted at all)."""

    label: str
    fields: tuple[tuple[str, float | int | bool], ...] = ()
    off: bool = False
    default: bool = False  # this is what option A does

    @property
    def n_changed(self) -> int:
        """Knobs different from option A (an `off` that option A does not have counts 1)."""
        if self.off:
            return 0 if self.default else 1
        return sum(1 for n, v in self.fields if getattr(OPTION_A, n) != v)


@dataclass(frozen=True)
class Component:
    """One counted kind and the options for it."""

    name: str
    kind: str
    options: tuple[Option, ...]


def _opt(label: str, **fields) -> Option:
    return Option(label, tuple(fields.items()), default=all(getattr(OPTION_A, n) == v for n, v in fields.items()))


def build_components() -> list[Component]:
    """The grid. Each component also has an `off` option (that kind not counted; a measurement of whether the kind earns its
    keep, not a product flag). face_absent is not counted by option A (`count_face_absent` False)."""
    gaze = [_opt(f"enter{e:g}_eye{t:g}_yaw{y:g}", gaze_enter_s=e, eye_h_thresh=t, eye_v_thresh=t, gaze_yaw_deg=y)
            for e, t, y in itertools.product((3.0, 5.0, 8.0), (0.35, 0.4, 0.5, 0.6, 9.0), (28.0, 35.0, 45.0))]
    phone = [_opt(f"k{k}n{n}_score{s:g}", phone_k=k, phone_n=n, phone_min_score=s)
             for (k, n), s in itertools.product(((2, 3), (3, 3), (3, 4), (4, 4)), (0.5, 0.6, 0.7, 0.8, 0.9))]
    multi = [_opt(f"min{m:g}_move{r:g}_static{s:g}", multi_face_min_s=m, static_face_move_rel=r, static_face_s=s)
             for m, r, s in itertools.product((2.0, 5.0, 10.0), (0.05, 0.1, 0.2), (15.0, 30.0))]
    absent = [Option("off", off=True, default=True),
              *(Option(f"on_{s:g}s", (("count_face_absent", True), ("face_absent_s", s))) for s in (5.0, 15.0))]
    off = lambda: Option("off", off=True)  # noqa: E731
    return [Component("gaze", "gaze_away", (*gaze, off())), Component("phone", "phone_detected", (*phone, off())),
            Component("multi", "multiple_faces", (*multi, off())), Component("absent", "face_absent", tuple(absent))]


def default_config(comps: Sequence[Component]) -> tuple[int, ...]:
    return tuple(next(i for i, o in enumerate(c.options) if o.default) for c in comps)


def config_rules(comps: Sequence[Component], cfg: Sequence[int]) -> VideoRules:
    """The `VideoRules` of a configuration (the `off` options have no field: see `config_off`)."""
    fields: dict = {}
    for c, i in zip(comps, cfg):
        fields.update(dict(c.options[i].fields))
    return replace(OPTION_A, **fields)


def config_off(comps: Sequence[Component], cfg: Sequence[int]) -> list[str]:
    """Kinds the configuration does not count at all, beyond what option A does."""
    return [c.kind for c, i in zip(comps, cfg) if c.options[i].off and not c.options[i].default]


def describe(comps: Sequence[Component], cfg: Sequence[int]) -> dict:
    """The configuration for the JSON: option labels, the `VideoRules` fields that differ from option A, kinds switched off."""
    changed = {n: v for n, v in config_rules(comps, cfg).__dict__.items() if getattr(OPTION_A, n) != v}
    return {"labels": {c.name: c.options[i].label for c, i in zip(comps, cfg)}, "fields_changed": changed,
            "kinds_off": config_off(comps, cfg), "knobs_changed": sum(c.options[i].n_changed for c, i in zip(comps, cfg))}


# ------------------------------------------------------------------ folds

def make_folds(subjects: Sequence[int], k: int = FOLDS, seed: int = FOLD_SEED) -> list[list[int]]:
    """`k` folds of subject numbers, stratified by group (actors dealt first, then real students, round robin from where the
    actors stopped, so the sizes differ by at most one and every group is spread as evenly as it can be). Fixed seed."""
    rnd = random.Random(seed)
    folds: list[list[int]] = [[] for _ in range(k)]
    cursor = 0
    for group in ("actor", "real"):
        members = sorted(n for n in subjects if oep.group_of(n) == group)
        rnd.shuffle(members)
        for n in members:
            folds[cursor % k].append(n)
            cursor += 1
    return [sorted(f) for f in folds]


# ------------------------------------------------------------------ data

@dataclass
class Video:
    name: str
    n: int
    group: str
    video_s: float
    gt: list[Interval]
    honest: list[tuple[float, float]]
    feats: list[FrameFeatures]  # the production stream (phone every 4th frame)


def load_videos(oep_root: Path, caches: Sequence[Path], subjects: set[int] | None = None) -> list[Video]:
    out = []
    for d in oep.subject_dirs(oep_root, subjects):
        path = next((c / f"{d.name}.json.gz" for c in caches if (c / f"{d.name}.json.gz").is_file()), None)
        if path is None:
            continue
        feats, perf = brain_eval.load_dense(path)
        video_s = float(perf.get("video_s") or feats[-1].ts + 1.0 / OPTION_A.fps)
        gt = oep.load_gt(d)
        n = oep.subject_number(d.name)
        out.append(Video(d.name, n, oep.group_of(n), video_s, gt, honest_spans(video_s, gt, TOL_S),
                         brain_eval.thin_phone(feats)))
    return out


def draw_shifts(v: Video, n: int, seed: int = 1) -> list[float]:
    """The `n` circular shifts (seconds) of one video, as `metrics.chance` draws them (uniform in [60, video_s - 60]; a
    video shorter than 120 s uses [0, video_s)). Its own stream: the same video gets the same shifts in any subject set."""
    rnd = random.Random(f"{seed}:{v.name}")
    lo, hi = (MIN_SHIFT_S, v.video_s - MIN_SHIFT_S) if v.video_s > 2 * MIN_SHIFT_S else (0.0, v.video_s)
    return [rnd.uniform(lo, hi) for _ in range(n)]


def hit_bits(events: Sequence[Event], gt: Sequence[Interval], tol_s: float = TOL_S) -> int:
    """Bit i set when interval i has a counted event within the tolerance (the scorer's definition of a hit)."""
    counted = [e for e in events if e.counted]
    bits = 0
    for i, (a, b, _) in enumerate(gt):
        if any(_near(e, a, b, tol_s) for e in counted):
            bits |= 1 << i
    return bits


@dataclass
class Table:
    """What the search reads: per component option, per draw (0 = real position, 1..n shifted), the bit set of intervals hit
    over ALL videos (video i's intervals start at bit offsets[i]); and per option the counted false events of each video."""

    videos: list[Video]
    offsets: list[int]
    n_draws: int
    shifts: list[list[float]]
    comps: list[Component] = field(default_factory=list)
    bits: list[list[list[int]]] = field(default_factory=list)  # [component][option] -> n_draws + 1 ints
    false: list[np.ndarray] = field(default_factory=list)  # [component] -> (options, videos)

    @classmethod
    def start(cls, videos: Sequence[Video], n_draws: int, seed: int = 1) -> "Table":
        offsets, total = [], 0
        for v in videos:
            offsets.append(total)
            total += len(v.gt)
        return cls(list(videos), offsets, n_draws, [draw_shifts(v, n_draws, seed) for v in videos])

    def bits_and_false(self, events_per_video: Sequence[Sequence[Event]]) -> tuple[list[int], np.ndarray]:
        """For one set of events (one list per video): the hit bit sets over the draws and the false events per video."""
        bits = [0] * (self.n_draws + 1)
        false = np.zeros(len(self.videos))
        for vi, (v, events) in enumerate(zip(self.videos, events_per_video)):
            events = [e for e in events if e.counted]
            off = self.offsets[vi]
            bits[0] |= hit_bits(events, v.gt) << off
            for d, k in enumerate(self.shifts[vi], start=1):
                bits[d] |= hit_bits(shift_events(events, v.video_s, k), v.gt) << off
            false[vi] = score(events, v.gt, v.honest, TOL_S).false_events
        return bits, false

    def add_components(self, comps: Sequence[Component], log=lambda s: None) -> None:
        self.comps = list(comps)
        for c in comps:
            rows, falses = [], []
            for opt in c.options:
                per_video = [option_events(c, opt, v) for v in self.videos]
                b, f = self.bits_and_false(per_video)
                rows.append(b)
                falses.append(f)
            self.bits.append(rows)
            self.false.append(np.array(falses))
            log(f"component {c.name}: {len(c.options)} options")


def option_events(c: Component, opt: Option, v: Video) -> list[Event]:
    """The counted events of the component's kind with the option's fields (oa phase: sustained down looking not counted)."""
    if opt.off:
        return []
    rules = replace(OPTION_A, **dict(opt.fields))
    return [e for e in as_events(detect(v.feats, rules, count_sustained_down=False)) if e.counted and e.kind == c.kind]


def config_events(comps: Sequence[Component], cfg: Sequence[int], v: Video) -> list[Event]:
    return sorted((e for c, i in zip(comps, cfg) for e in option_events(c, c.options[i], v)),
                  key=lambda e: (e.start, e.kind))


# ------------------------------------------------------------------ sets and statistics

@dataclass
class SetDef:
    """A set of videos (indexes into `Table.videos`)."""

    name: str
    videos: list[int]
    imask: int  # the bits of their intervals
    vmask: np.ndarray  # 0/1 over all videos
    honest_s: float
    total: int  # intervals


def make_set(t: Table, name: str, videos: Sequence[int]) -> SetDef:
    imask, vmask, honest, total = 0, np.zeros(len(t.videos)), 0.0, 0
    for vi in videos:
        n = len(t.videos[vi].gt)
        imask |= ((1 << n) - 1) << t.offsets[vi]
        vmask[vi] = 1.0
        honest += sum(b - a for a, b in t.videos[vi].honest)
        total += n
    return SetDef(name, sorted(videos), imask, vmask, honest, total)


@dataclass
class Stats:
    """One configuration on one set: hits, the chance draws, false events and honest time."""

    actual: int
    total: int
    draws: list[int]
    false: int
    honest_s: float

    @property
    def chance(self) -> Chance:
        p = (1 + sum(1 for d in self.draws if d >= self.actual)) / (1 + len(self.draws)) if self.draws else 1.0
        return Chance(self.actual, self.total, self.draws, p)

    @property
    def excess(self) -> float:
        return self.actual - self.chance.median

    @property
    def false_per_10min(self) -> float | None:
        return self.false / (self.honest_s / 600.0) if self.honest_s > 0 else None

    def to_dict(self) -> dict:
        c = self.chance.to_dict()
        fp = self.false_per_10min
        return {"hits": self.actual, "total": self.total, "recall": round(self.actual / self.total, 3) if self.total else None,
                "chance_median": c["chance_median"], "chance_p10": c["chance_p10"], "chance_p90": c["chance_p90"],
                "p_one_sided": c["p_one_sided"], "excess_hits": round(self.excess, 1), "false_events": self.false,
                "honest_s": round(self.honest_s, 1), "false_per_10min": None if fp is None else round(fp, 2), "n_draws": c["n"]}


def pool_stats(parts: Sequence[Stats]) -> Stats:
    """Add up disjoint video sets (draw i of each part is an independent shift of different videos, so draws add)."""
    n = min((len(p.draws) for p in parts), default=0)
    return Stats(sum(p.actual for p in parts), sum(p.total for p in parts),
                 [sum(p.draws[i] for p in parts) for i in range(n)], sum(p.false for p in parts),
                 sum(p.honest_s for p in parts))


def stats_of(t: Table, bits: Sequence[int], false: np.ndarray, sd: SetDef) -> Stats:
    hs = [(b & sd.imask).bit_count() for b in bits]
    return Stats(hs[0], sd.total, hs[1:], int(round(float(false @ sd.vmask))), sd.honest_s)


def config_bits(t: Table, cfg: Sequence[int]) -> tuple[list[int], np.ndarray]:
    rows = [t.bits[c][i] for c, i in enumerate(cfg)]
    bits = [0] * (t.n_draws + 1)
    for r in rows:
        bits = [a | b for a, b in zip(bits, r)]
    return bits, sum(t.false[c][i] for c, i in enumerate(cfg))


def config_stats(t: Table, cfg: Sequence[int], sd: SetDef) -> Stats:
    bits, false = config_bits(t, cfg)
    return stats_of(t, bits, false, sd)


# ------------------------------------------------------------------ the search

@dataclass
class Choice:
    cfg: tuple[int, ...]
    excess: float
    hits: int
    chance_median: float
    false: int


def search(t: Table, sets: dict[str, SetDef], max_false_10min: float = MAX_FALSE_PER_10MIN) -> dict[str, Choice]:
    """For each set, the configuration that maximises excess hits under the false-event cap (see the module docstring)."""
    comps = t.comps
    sizes = [len(c.options) for c in comps]
    changed = [np.array([o.n_changed for o in c.options]) for c in comps]
    per_set = {name: [t.false[c] @ sd.vmask for c in range(len(comps))] for name, sd in sets.items()}
    cap = {name: max_false_10min * sd.honest_s / 600.0 + 1e-9 for name, sd in sets.items()}
    best: dict[str, tuple | None] = {name: None for name in sets}
    masks = {name: sd.imask for name, sd in sets.items()}
    idx = 0
    for gi in range(sizes[0]):
        for pi in range(sizes[1]):
            gp = [a | b for a, b in zip(t.bits[0][gi], t.bits[1][pi])]
            for mi in range(sizes[2]):
                gpm = [a | b for a, b in zip(gp, t.bits[2][mi])]
                for fi in range(sizes[3]):
                    cfg = (gi, pi, mi, fi)
                    idx += 1
                    ok = []
                    for name in sets:
                        fv = per_set[name]
                        false = fv[0][gi] + fv[1][pi] + fv[2][mi] + fv[3][fi]
                        if false <= cap[name]:
                            ok.append((name, int(round(false))))
                    if not ok:
                        continue
                    u = [a | b for a, b in zip(gpm, t.bits[3][fi])]
                    n_changed = sum(int(changed[c][i]) for c, i in enumerate(cfg))
                    for name, false in ok:
                        hs = [(x & masks[name]).bit_count() for x in u]
                        med = median(hs[1:])
                        key = (-(hs[0] - med), false, n_changed, idx)
                        if best[name] is None or key < best[name][0]:
                            best[name] = (key, Choice(cfg, hs[0] - med, hs[0], med, false))
    return {name: b[1] for name, b in best.items() if b is not None}


# ------------------------------------------------------------------ one cross-validation

GROUPS = ("all", "actor", "real")


def group_sets(t: Table, name: str, videos: Sequence[int]) -> dict[str, SetDef]:
    return {g: make_set(t, f"{name}_{g}", [vi for vi in videos if g == "all" or t.videos[vi].group == g]) for g in GROUPS}


def run_cv(t: Table, folds: Sequence[Sequence[int]], excluded: Sequence[int] = (), log=lambda s: None) -> dict:
    """Steps 3-5 of the module docstring on the videos whose subject is not in `excluded` (the same folds, those subjects
    dropped)."""
    index = {v.n: i for i, v in enumerate(t.videos)}
    fold_vis = [[index[n] for n in f if n in index and n not in excluded] for f in folds]
    included = [vi for f in fold_vis for vi in f]
    train = {f"fold{k}": make_set(t, f"fold{k}_train", [vi for j, f in enumerate(fold_vis) if j != k for vi in f])
             for k in range(len(fold_vis))}
    everything = make_set(t, "all", included)
    chosen = search(t, {**train, "all": everything})
    default = default_config(t.comps)
    per_fold, parts = [], {g: [] for g in GROUPS}
    for k, test_vis in enumerate(fold_vis):
        ch = chosen[f"fold{k}"]
        test = group_sets(t, f"fold{k}_test", test_vis)
        stats = {g: config_stats(t, ch.cfg, sd) for g, sd in test.items()}
        a_stats = {g: config_stats(t, default, sd) for g, sd in test.items()}
        for g in GROUPS:
            parts[g].append(stats[g])
        per_fold.append({
            "fold": k, "test_subjects": sorted(t.videos[vi].n for vi in test_vis),
            "chosen": describe(t.comps, ch.cfg),
            "train": {"hits": ch.hits, "chance_median": ch.chance_median, "excess_hits": round(ch.excess, 1),
                      "false_events": ch.false, "honest_s": round(train[f"fold{k}"].honest_s, 1),
                      "false_per_10min": round(ch.false / (train[f"fold{k}"].honest_s / 600.0), 2)},
            "test": {g: s.to_dict() for g, s in stats.items()}, "option_a_test": {g: s.to_dict() for g, s in a_stats.items()}})
        log(f"fold {k}: test {sorted(t.videos[vi].n for vi in test_vis)} chosen {describe(t.comps, ch.cfg)['labels']}")
    pooled = {g: pool_stats(parts[g]).to_dict() for g in GROUPS}
    final = chosen["all"]
    sets_all = group_sets(t, "all", included)
    a_all = {g: config_stats(t, default, sd).to_dict() for g, sd in sets_all.items()}
    final_all = {g: config_stats(t, final.cfg, sd).to_dict() for g, sd in sets_all.items()}
    agree = {c.name: sum(1 for p in per_fold if p["chosen"]["labels"][c.name] == c.options[final.cfg[ci]].label)
             for ci, c in enumerate(t.comps)}
    return {"excluded_subjects": sorted(excluded), "subjects": sorted(t.videos[vi].n for vi in included),
            "folds": [sorted(t.videos[vi].n for vi in f) for f in fold_vis], "per_fold": per_fold,
            "out_of_fold": pooled, "option_a_on_the_same_subjects": a_all,
            "final": {"config": describe(t.comps, final.cfg), "in_sample_all": final_all,
                      "train_objective": {"excess_hits": round(final.excess, 1), "false_events": final.false},
                      "folds_agreeing_per_component": agree}}


# ------------------------------------------------------------------ checks and baselines

def decomposition_check(t: Table, n: int = 12, seed: int = 7) -> dict:
    """The component events together must be the counted events `detect` gives for the same rules: run on random
    configurations over every video. Returns the number checked and the mismatches (must be 0)."""
    rnd = random.Random(seed)
    cfgs = [default_config(t.comps)] + [tuple(rnd.randrange(len(c.options)) for c in t.comps) for _ in range(n - 1)]
    bad = 0
    for cfg in cfgs:
        rules, off = config_rules(t.comps, cfg), set(config_off(t.comps, cfg))
        for v in t.videos:
            full = {(e.kind, round(e.start, 3), round(e.end, 3)) for e in as_events(detect(v.feats, rules, count_sustained_down=False))
                    if e.counted and e.kind not in off and e.kind in {c.kind for c in t.comps}}
            parts = {(e.kind, round(e.start, 3), round(e.end, 3)) for e in config_events(t.comps, cfg, v)}
            bad += full != parts
    return {"configs": len(cfgs), "videos": len(t.videos), "mismatches": bad}


def old_rules_stats(t: Table, folds_sets: dict[str, SetDef], presence: str | None = None) -> dict:
    """The browser rules (`baseline.detect_old`, faithful unless presence="blazeface") on the same sets."""
    kw = {"presence": presence} if presence else {}
    bits, false = t.bits_and_false([detect_old(v.feats, "standard", **kw) for v in t.videos])
    return {name: stats_of(t, bits, false, sd).to_dict() for name, sd in folds_sets.items()}


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, timeout=10,
                              cwd=Path(__file__).resolve().parent).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def grid_summary(comps: Sequence[Component]) -> dict:
    return {c.name: {"kind": c.kind, "options": [o.label for o in c.options], "n": len(c.options),
                     "default": next(o.label for o in c.options if o.default)} for c in comps}


def named_sets(t: Table, excluded: Sequence[int] = ()) -> dict[str, SetDef]:
    """Sets for the baselines: all, actor, real, and the 5 in-sample / 19 held-out subjects of 29/11 (a cross-check)."""
    vis = [i for i, v in enumerate(t.videos) if v.n not in excluded]
    out = {}
    for g in GROUPS:
        out[g] = make_set(t, g, [i for i in vis if g == "all" or t.videos[i].group == g])
    tuned = (1, 2, 3, 10, 11)
    out["in_sample_5"] = make_set(t, "in_sample_5", [i for i in vis if t.videos[i].n in tuned])
    out["held_out_19"] = make_set(t, "held_out_19", [i for i in vis if t.videos[i].n not in tuned])
    return out


def build_output(t: Table, folds: Sequence[Sequence[int]], log=lambda s: None) -> dict:
    default = default_config(t.comps)
    out = {"commit": _git("rev-parse", "--short", "HEAD"), "date": time.strftime("%Y-%m-%d"),
           "args": {"objective": OBJECTIVE, "folds": len(folds), "fold_seed": FOLD_SEED, "chance_n": t.n_draws,
                    "tol_s": TOL_S, "max_false_per_10min": MAX_FALSE_PER_10MIN, "phase": "oa",
                    "phone_every": brain_eval.PHONE_EVERY, "excluded_in_sensitivity": list(EXCLUDED_SENSITIVITY)},
           "grid": grid_summary(t.comps),
           "configurations": int(np.prod([len(c.options) for c in t.comps])),
           "videos": {v.name: {"group": v.group, "video_s": round(v.video_s, 1), "gt_intervals": len(v.gt)} for v in t.videos},
           "decomposition_check": decomposition_check(t), "folds": [list(f) for f in folds]}
    for key, excluded in (("main", ()), ("sensitivity_without_21_24", EXCLUDED_SENSITIVITY)):
        log(f"-- {key}")
        res = run_cv(t, folds, excluded, log)
        sets = named_sets(t, excluded)
        res["baselines"] = {
            "option_a": {n: config_stats(t, default, sd).to_dict() for n, sd in sets.items()},
            "old_browser_faithful": old_rules_stats(t, sets), "old_browser_first_port": old_rules_stats(t, sets, "blazeface")}
        out[key] = res
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--oep", type=Path, required=True)
    ap.add_argument("--cache", type=Path, action="append", required=True, help="a dense feature cache directory (repeatable)")
    ap.add_argument("--chance-n", type=int, default=CHANCE_N)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    log = lambda s: print(f"[{time.strftime('%H:%M:%S')}] {s}", file=sys.stderr, flush=True)  # noqa: E731
    videos = load_videos(a.oep, a.cache)
    log(f"{len(videos)} videos: {[v.n for v in videos]}")
    t = Table.start(videos, a.chance_n)
    t.add_components(build_components(), log)
    folds = make_folds([v.n for v in videos])
    out = build_output(t, folds, log)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(out, indent=1))
    for key in ("main", "sensitivity_without_21_24"):
        r = out[key]
        print(key, "out-of-fold", {g: (s["hits"], s["chance_median"], s["p_one_sided"], s["false_per_10min"])
                                   for g, s in r["out_of_fold"].items()})
        print(key, "final", r["final"]["config"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
