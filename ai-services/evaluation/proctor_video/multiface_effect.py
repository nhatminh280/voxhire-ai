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


def components(candidate: str = CANDIDATE) -> list[cv.Component]:
    """The default option of every component, and for `multi` also the candidate."""
    out = []
    for c in cv.build_components():
        keep = tuple(o for o in c.options if o.default or (c.name == "multi" and o.label == candidate))
        out.append(replace(c, options=keep))
    return out


def sets_of(t: cv.Table, excluded: Sequence[int]) -> dict[str, cv.SetDef]:
    vis = [i for i, v in enumerate(t.videos) if v.n not in excluded]
    return {g: cv.make_set(t, g, [i for i in vis if g == "all" or t.videos[i].group == g]) for g in cv.GROUPS}


def compare(t: cv.Table) -> dict:
    default = cv.default_config(t.comps)
    multi = next(i for i, c in enumerate(t.comps) if c.name == "multi")
    cand = tuple(len(c.options) - 1 if i == multi else d for i, (c, d) in enumerate(zip(t.comps, default)))
    out = {"candidate": cv.describe(t.comps, cand)}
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
