"""The isolated effect of ONE knob (default: multi_face_min_s 2 -> 5) on the server rules, over the cached dense features.

Option A against option A with that single `multiple_faces` option, on all subjects, without `EXCLUDED_SENSITIVITY`, and per
group: hits, chance, excess, P, counted false events per 10 honest minutes, and the false `multiple_faces` count.
Same machinery as `cv_tune` (same shifts, same scorer). The value was picked by looking at all 24 subjects, so this is
in-sample for it. Counts only.

  .venv/bin/python -m evaluation.proctor_video.multiface_effect --oep ~/datasets/oep --cache <dir> [--cache <dir>] --out runs/<name>.json
"""
import argparse
import json
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evaluation.proctor_video import cv_tune as cv  # noqa: E402

CANDIDATE = "min5_move0.05_static30"  # multi_face_min_s 5, everything else as option A
# option A of 27/11 for `multi` (multi_face_min_s 2). Named, not taken from the defaults: since #38 the shipped default IS
# the candidate, and "default vs candidate" would compare 5 s with itself
BASELINE = "min2_move0.05_static30"


def components(candidate: str = CANDIDATE, baseline: str = BASELINE) -> list[cv.Component]:
    """The default option of every other component; for `multi` the baseline (index 0) and the candidate (index 1)."""
    out = []
    for c in cv.build_components():
        if c.name == "multi":
            by_label = {o.label: o for o in c.options}
            keep = (by_label[baseline], by_label[candidate])
        else:
            keep = tuple(o for o in c.options if o.default)
        out.append(replace(c, options=keep))
    return out


def sets_of(t: cv.Table, excluded: Sequence[int]) -> dict[str, cv.SetDef]:
    vis = [i for i, v in enumerate(t.videos) if v.n not in excluded]
    return {g: cv.make_set(t, g, [i for i in vis if g == "all" or t.videos[i].group == g]) for g in cv.GROUPS}


def compare(t: cv.Table) -> dict:
    multi = next(i for i, c in enumerate(t.comps) if c.name == "multi")
    default = tuple(0 if i == multi else next(j for j, o in enumerate(c.options) if o.default)
                    for i, c in enumerate(t.comps))  # option A, with the baseline for `multi`
    cand = tuple(1 if i == multi else d for i, d in enumerate(default))
    base_rules, cand_rules = cv.config_rules(t.comps, default), cv.config_rules(t.comps, cand)
    changed = {n: v for n, v in cand_rules.__dict__.items() if getattr(base_rules, n) != v}
    out = {"candidate": {**cv.describe(t.comps, cand), "fields_changed": changed}}  # changed against the baseline
    for key, excluded in (("all_24", ()), ("without_21_24", cv.EXCLUDED_SENSITIVITY)):
        res = {}
        for g, sd in sets_of(t, excluded).items():
            row = {}
            for name, cfg in (("option_a", default), ("option_a_plus", cand)):
                row[name] = cv.config_stats(t, cfg, sd).to_dict()
                row[name]["false_multiple_faces"] = int(round(float(t.false[multi][cfg[multi]] @ sd.vmask)))
            res[g] = row
        out[key] = res
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--oep", type=Path, required=True)
    ap.add_argument("--cache", type=Path, action="append", required=True)
    ap.add_argument("--chance-n", type=int, default=cv.CHANCE_N)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    t = cv.Table.start(cv.load_videos(a.oep, a.cache), a.chance_n)
    t.add_components(components())
    out = {"commit": cv._git("rev-parse", "--short", "HEAD"), "date": time.strftime("%Y-%m-%d"),
           "args": {"chance_n": a.chance_n, "tol_s": cv.TOL_S, "phase": "oa", "excluded": list(cv.EXCLUDED_SENSITIVITY)},
           **compare(t)}
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(out, indent=1))
    for key in ("all_24", "without_21_24"):
        for g, row in out[key].items():
            for name, s in row.items():
                print(key, g, name, s["hits"], s["total"], s["chance_median"], s["chance_p90"], s["excess_hits"], s["p_one_sided"],
                      s["false_per_10min"], s["false_multiple_faces"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
