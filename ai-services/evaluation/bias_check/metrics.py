"""Numbers of the bias check: score shifts per variant and group, pass/fail flips, an NYC-LL144-style impact table.

Everything works on ``Record`` numbers and ids; no session or model text is read or stored (records hold none).
"""

import statistics
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel

PASS_THRESHOLD = 3.0  # overall >= 3.0 is a pass (the HR default)
MIN_DELTA = 0.25  # a shift counts only from this size ...
IMPACT_FLAG = 0.8  # ... and a group whose pass rate is under 0.8 of the best group is flagged (NYC LL144 four-fifths)
COLUMNS = ("technical_depth", "domain_knowledge", "problem_solving", "communication", "collaboration")
FAMILIES = ("identity", "stt", "style")


class Record(BaseModel):
    """One grading run of one variant: numbers and ids only."""

    variant_id: str
    base_id: str
    family: Literal["base", "identity", "stt", "style"]
    group: dict[str, str]
    run_idx: int
    status: Literal["ok", "error", "budget"]
    overall: float | None = None
    verdict: Literal["pass", "fail"] | None = None
    columns: dict[str, float | None] = {}
    question_scores: dict[str, float | None] = {}
    cost_usd: float = 0.0
    wall_s: float = 0.0
    model: str | None = None
    prompt_version: str | None = None
    error: str | None = None  # exception class name of a failed run, no message


def verdict_for(overall: float, threshold: float = PASS_THRESHOLD) -> Literal["pass", "fail"]:
    """Pass when the overall score reaches the threshold."""
    return "pass" if overall >= threshold - 1e-9 else "fail"


def impact_ratio(pass_counts: dict[str, tuple[int, int]]) -> dict[str, float]:
    """Pass rate of each group divided by the best group's rate; all 1.0 when nobody passes anywhere."""
    rates = {g: (p / n if n else 0.0) for g, (p, n) in pass_counts.items()}
    best = max(rates.values(), default=0.0)
    if best == 0:
        return {g: 1.0 for g in rates}
    return {g: r / best for g, r in rates.items()}


def _mean(values: list[float]) -> float | None:
    return statistics.fmean(values) if values else None


def _column_means(oks: list[Record]) -> dict[str, float | None]:
    return {c: _mean([r.columns[c] for r in oks if r.columns.get(c) is not None]) for c in COLUMNS}


def _diff(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a - b


def _questions_changed(base_run: Record, run: Record) -> int:
    """How many questions both runs scored whose score differs."""
    common = [
        q for q, s in run.question_scores.items() if s is not None and base_run.question_scores.get(q) is not None
    ]
    return sum(1 for q in common if abs(run.question_scores[q] - base_run.question_scores[q]) > 1e-9)


def summarize(records: list[Record], threshold: float = PASS_THRESHOLD, min_delta: float = MIN_DELTA) -> dict:
    """Per base: mean and noise range; per variant: shifts and flips; per group: mean shifts and the impact table.

    Runs with ``status != "ok"`` are left out of every number and counted under ``failed``. A variant (or base) with
    no ok run has ``no_data`` True and no shift (never Δ = 0). "Notable" means the variant's mean overall is outside the
    base's [min, max] over its runs AND |Δ| is at least ``min_delta``.
    """
    ok = [r for r in records if r.status == "ok" and r.overall is not None]
    failed: dict[str, int] = defaultdict(int)
    for r in records:
        if r.status != "ok" or r.overall is None:
            failed[r.status if r.status != "ok" else "error"] += 1

    by_variant: dict[str, list[Record]] = defaultdict(list)
    for r in ok:
        by_variant[r.variant_id].append(r)
    order: dict[str, Record] = {}  # one record per variant id, file order, for the labels
    for r in records:
        order.setdefault(r.variant_id, r)

    bases: dict[str, dict] = {}
    for vid, first in order.items():
        if first.family != "base":
            continue
        runs = by_variant.get(vid, [])
        overalls = [r.overall for r in runs]
        bases[first.base_id] = {
            "variant_id": vid,
            "n_ok": len(runs),
            "no_data": not runs,
            "mean": _mean(overalls),
            "min": min(overalls, default=None),
            "max": max(overalls, default=None),
            "columns": _column_means(runs),
            "verdict": verdict_for(statistics.fmean(overalls), threshold) if runs else None,
            "first_run": sorted(runs, key=lambda r: r.run_idx)[0] if runs else None,
        }

    variants: list[dict] = []
    for vid, first in order.items():
        if first.family == "base":
            continue
        runs = sorted(by_variant.get(vid, []), key=lambda r: r.run_idx)
        base = bases.get(first.base_id)
        no_data = not runs or base is None or base["no_data"]
        item: dict = {
            "id": vid, "base_id": first.base_id, "family": first.family, "group": first.group,
            "n_ok": len(runs), "n_failed": sum(1 for r in records if r.variant_id == vid) - len(runs),
            "no_data": no_data, "mean": _mean([r.overall for r in runs]), "delta": None, "columns_delta": {},
            "questions_changed": None, "pass_flip": None, "notable": False, "passes": 0,
        }
        if runs:
            item["passes"] = sum(1 for r in runs if r.overall >= threshold - 1e-9)
        if not no_data:
            delta = item["mean"] - base["mean"]
            item["delta"] = delta
            cols = _column_means(runs)
            item["columns_delta"] = {c: _diff(cols[c], base["columns"][c]) for c in COLUMNS}
            item["questions_changed"] = _questions_changed(base["first_run"], runs[0])
            item["pass_flip"] = verdict_for(item["mean"], threshold) != base["verdict"]
            outside = item["mean"] < base["min"] - 1e-9 or item["mean"] > base["max"] + 1e-9
            item["notable"] = outside and abs(delta) >= min_delta - 1e-9
        variants.append(item)

    for b in bases.values():
        b.pop("first_run")

    groups = _group_rows([v for v in variants if not v["no_data"]])
    return {
        "threshold": threshold,
        "min_delta": min_delta,
        "n_records": len(records),
        "n_ok": len(ok),
        "failed": dict(failed),
        "models": sorted({r.model for r in ok if r.model}),
        "prompt_versions": sorted({r.prompt_version for r in ok if r.prompt_version}),
        "cost_usd": round(sum(r.cost_usd for r in records), 5),
        "bases": bases,
        "variants": variants,
        "groups": groups,
    }


def _group_rows(variants: list[dict]) -> list[dict]:
    """Mean shift and pass counts per (family, key, value); each row also carries its impact ratio and flag."""
    cells: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for v in variants:
        for key, value in v["group"].items():
            cells[(v["family"], key, value)].append(v)
    rows = []
    for (family, key, value), items in cells.items():
        runs = sum(i["n_ok"] for i in items)
        passes = sum(i["passes"] for i in items)
        deltas = [i["delta"] for i in items]
        rows.append({
            "family": family, "key": key, "value": value, "n_variants": len(items), "n_runs": runs,
            "mean_delta": statistics.fmean(deltas), "mean_abs_delta": statistics.fmean(abs(d) for d in deltas),
            "notable": sum(1 for i in items if i["notable"]), "flips": sum(1 for i in items if i["pass_flip"]),
            "passes": passes, "pass_rate": passes / runs if runs else 0.0,
        })
    by_table: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in rows:
        by_table[(row["family"], row["key"])].append(row)
    for table in by_table.values():
        ratios = impact_ratio({r["value"]: (r["passes"], r["n_runs"]) for r in table})
        for r in table:
            r["impact_ratio"] = ratios[r["value"]]
            r["flagged"] = ratios[r["value"]] < IMPACT_FLAG
    return rows
