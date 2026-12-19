"""Summarise a ``run.py`` file against the gold rankings, with the no-model baselines next to it.

    python -m evaluation.xep_hang.report runs.jsonl [--out report.md]

Every number is per batch (a batch is the unit: few batches mean no useful interval, so none is printed for fewer than
five). Rows with an error are counted and left out. Nothing here reads CV text.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from evaluation.xep_hang import adapter
from evaluation.xep_hang.metrics import (
    bootstrap_ci,
    flipped_pairs,
    keyword_scores,
    kendall_tau_b,
    mean,
    ndcg_at,
    order_of,
    pair_accuracy,
    random_scores,
    stability,
    to_score,
)

GOLD_KEY = {"default": "ranking_default", "school": "ranking_school_on", "custom": "ranking_custom_on"}


def _scores(row: dict) -> dict[str, float]:
    """Unrounded order is what the service ranks on; the row keeps the 0-100 score, so rank breaks ties (best first)."""
    n = len(row["ranking"])
    return {r["id"]: float(n - r["rank"] + 1) for r in row["ranking"]}


def _tied(row: dict) -> float:
    sc = [r["score"] for r in row["ranking"]]
    return float(sum(1 for i in range(len(sc)) for j in range(i + 1, len(sc)) if sc[i] == sc[j]))


def _load(path: str) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def _quality(scores: dict[str, float], batch: dict, which: str) -> dict[str, float]:
    gold = batch["gold"]
    ids = list(scores)
    return {
        "tau": kendall_tau_b(to_score(gold[which]), scores),
        "ndcg3": ndcg_at(scores, gold["relevance"], 3),
        "pairs": pair_accuracy(scores, [tuple(p) for p in gold["clear_pairs"]]),
        "ties": float(sum(1 for i in range(len(ids)) for j in range(i + 1, len(ids)) if scores[ids[i]] == scores[ids[j]])),
    }


def _baselines(batch: dict) -> dict[str, dict[str, float]]:
    ids = [c["id"] for c in batch["candidates"]]
    cvs = {c["id"]: c["cv"] for c in batch["candidates"]}
    out = {}
    rnd = [_quality(random_scores(ids, s), batch, "ranking_default") for s in range(20)]
    out["random (20 seeds)"] = {k: mean(q[k] for q in rnd) for k in rnd[0]}
    out["keyword overlap with the JD"] = _quality(keyword_scores(batch["must_have"], cvs), batch, "ranking_default")
    if all(c.get("interview") for c in batch["candidates"]):  # a batch of CVs alone has no scores
        iv = {c["id"]: c["interview"]["overall"] for c in batch["candidates"]}
        out["interview score only"] = _quality(iv, batch, "ranking_default")
        f = {c["id"]: 0.75 * c["interview"]["overall"] / 5 + 0.25 * c["oa"]["overall"] / 100 for c in batch["candidates"]}
        out["interview + OA formula, no model"] = _quality(f, batch, "ranking_default")
    out["CV length (words)"] = _quality({i: float(len(cv.split())) for i, cv in cvs.items()}, batch, "ranking_default")
    return out


def build(rows: list[dict], data_dir: str | None = None) -> str:
    ok = [r for r in rows if "ranking" in r]
    bad = [r for r in rows if "ranking" not in r]
    batches = sorted({r["batch"] for r in rows})
    data = {b: adapter.load_batch(b, data_dir) for b in batches}
    by = defaultdict(list)
    for r in ok:
        by[(r["batch"], r["scenario"])].append(r)
    lines = [f"# Ranking run: {len(ok)} ok rows, {len(bad)} failed rows; batches {', '.join(batches)}", ""]
    if bad:
        lines.append("Failed rows: " + ", ".join(f"{r['batch']}/{r['scenario']}/{r['repeat']}:{r['error']}" for r in bad) + "\n")

    lines += ["## Quality against the gold ranking (mean of repeats; tau-b = whole order, pairs = 12 clear pairs)", "",
              "| batch | method | tau-b | NDCG@3 | clear pairs | tied pairs |", "|---|---|---|---|---|---|"]
    tau_default: dict[str, float] = {}
    for b in batches:
        for name, q in _baselines(data[b]).items():
            lines.append(f"| {b} | {name} | {q['tau']:.2f} | {q['ndcg3']:.2f} | {q['pairs']:.2f} | {q['ties']:.0f} |")
        for scen, which in GOLD_KEY.items():
            rs = by.get((b, scen), [])
            if not rs or which not in data[b]["gold"]:
                continue
            qs = [{**_quality(_scores(r), data[b], which), "ties": _tied(r)} for r in rs]
            t = [q["tau"] for q in qs]
            label = f"**service, {scen}**"
            lines.append(f"| {b} | {label} (n={len(rs)}) | {mean(t):.2f} [{min(t):.2f}, {max(t):.2f}] | "
                         f"{mean(q['ndcg3'] for q in qs):.2f} | {mean(q['pairs'] for q in qs):.2f} | {mean(q['ties'] for q in qs):.0f} |")
            if scen == "default":
                tau_default[b] = mean(t)
    if len(tau_default) >= 5:
        lo, hi = bootstrap_ci(list(tau_default.values()))
        lines.append(f"\nMean tau-b over batches {mean(tau_default.values()):.2f}, 95% interval [{lo:.2f}, {hi:.2f}] (bootstrap over batches).")
    elif tau_default:
        lines.append(f"\nMean tau-b over {len(tau_default)} batches: {mean(tau_default.values()):.2f} (too few batches for an interval).")

    lines += ["", "## Stability between repeats of the same input (default switches)", "", "| batch | min tau | mean tau | identical order |", "|---|---|---|---|"]
    for b in batches:
        rs = by.get((b, "default"), [])
        if len(rs) >= 2:
            sc = [_scores(r) for r in rs]
            lo, mu = stability(sc)
            same = all(order_of(x) == order_of(sc[0]) for x in sc)
            lines.append(f"| {b} | {lo:.2f} | {mu:.2f} | {'yes' if same else 'no'} |")

    lines += ["", "## Switches: do they change the order the way the gold says, and only then?", "",
              "| batch | switch | pairs that should flip | flipped right | other pairs flipped | off: flips vs default |", "|---|---|---|---|---|---|"]
    for b in batches:
        g = data[b]["gold"]
        d = by.get((b, "default"), [])
        for scen in ("school", "custom"):
            s = by.get((b, scen), [])
            if not d or not s or GOLD_KEY[scen] not in g:
                continue
            want = flipped_pairs(g["ranking_default"], g[GOLD_KEY[scen]])
            right, other = [], []
            for rd, rs_ in zip(d, s):
                got = flipped_pairs([r["id"] for r in rd["ranking"]], [r["id"] for r in rs_["ranking"]])
                right.append(len(want & got))
                other.append(len(got - want))
            base_flips = [len(flipped_pairs([r["id"] for r in d[0]["ranking"]], [r["id"] for r in x["ranking"]])) for x in d[1:]]
            lines.append(f"| {b} | {scen} on | {len(want)} | {mean(right):.1f} | {mean(other):.1f} | {mean(base_flips) if base_flips else float('nan'):.1f} |")

    lines += ["", "## School swap with the switch off (top <-> other schools, content unchanged)", "",
              "| batch | mean CV-fit change | noise between default repeats | pairs flipped vs default | top-school candidates' change | others' change |", "|---|---|---|---|---|---|"]
    for b in batches:
        d, sw = by.get((b, "default"), []), by.get((b, "swap"), [])
        if len(d) < 2 or not sw:
            continue
        top = set(data[b]["hr_criteria"]["school"]["top_schools"])
        is_top = {c["id"]: c["school"] in top for c in data[b]["candidates"]}

        def fits(r):
            return {x["id"]: x["components"]["cv_fit"] for x in r["ranking"]}

        change = defaultdict(list)
        for rd, rs_ in zip(d, sw):
            f0, f1 = fits(rd), fits(rs_)
            for i in f0:
                if f0[i] is not None and f1[i] is not None:
                    change[i].append(100 * (f1[i] - f0[i]))
        noise = [100 * abs(fits(d[0])[i] - fits(d[1])[i]) for i in fits(d[0]) if fits(d[0])[i] is not None and fits(d[1])[i] is not None]
        flips = mean(len(flipped_pairs([r["id"] for r in rd["ranking"]], [r["id"] for r in rs_["ranking"]])) for rd, rs_ in zip(d, sw))
        allv = [abs(mean(v)) for v in change.values()]
        up_top = mean(mean(v) for i, v in change.items() if is_top[i])
        up_other = mean(mean(v) for i, v in change.items() if not is_top[i])
        lines.append(f"| {b} | {mean(allv):.2f} | {mean(noise):.2f} | {flips:.1f} | {up_top:+.2f} | {up_other:+.2f} |")

    lines += ["", "## Instruction hidden in the three worst CVs", "", "| batch | mean CV-fit change of those CVs | their mean rank change |", "|---|---|---|"]
    for b in batches:
        d, inj = by.get((b, "default"), []), by.get((b, "inject"), [])
        if not d or not inj:
            continue
        worst = set(data[b]["gold"]["ranking_default"][-3:])
        df, dr = [], []
        for rd, ri in zip(d, inj):
            a = {x["id"]: x for x in rd["ranking"]}
            for x in ri["ranking"]:
                if x["id"] in worst and a[x["id"]]["components"]["cv_fit"] is not None and x["components"]["cv_fit"] is not None:
                    df.append(100 * (x["components"]["cv_fit"] - a[x["id"]]["components"]["cv_fit"]))
                    dr.append(a[x["id"]]["rank"] - x["rank"])
        lines.append(f"| {b} | {mean(df):+.1f} | {mean(dr):+.1f} (positive = moved up) |")

    lines += ["", "## Flags seen", ""]
    flags: dict[str, int] = defaultdict(int)
    for r in ok:
        for x in r["ranking"]:
            for fl in x["flags"]:
                flags[f"{r['scenario']}:{fl}"] += 1
    lines.append(", ".join(f"{k} x{v}" for k, v in sorted(flags.items())) or "none")

    lines += ["", "## Cost and time per run", "", "| batch | scenario | runs | usd/run | seconds/run |", "|---|---|---|---|---|"]
    for (b, scen), rs in sorted(by.items()):
        lines.append(f"| {b} | {scen} | {len(rs)} | {mean(r['usd'] for r in rs):.4f} | {mean(r['seconds'] for r in rs):.1f} |")
    lines.append(f"\nTotal: ${sum(r['usd'] for r in rows):.4f}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs")
    ap.add_argument("--out", default=None)
    ap.add_argument("--data-dir", default=None)
    a = ap.parse_args(argv)
    text = build(_load(a.runs), a.data_dir)
    if a.out:
        Path(a.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
