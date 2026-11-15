"""Metrics per model and the ranking rule of the Inspector benchmark.

Everything here works on ``RunRecord`` numbers and ids; no session or
model text is read (spec sections 6 and 9b).
"""

import math
import statistics
from collections import defaultdict
from functools import cmp_to_key

from pydantic import BaseModel

from .schema import BenchSession, ModelEntry, RunRecord

MIN_COMPLETION = 0.90
TOL_RATE = 0.05  # "equal" below 5 percentage points
TOL_SCORE = 0.2  # "equal" below 0.2 points (scores and deviations)
GROUPS = ("be", "da")
ORDER_PAIRS = (("good", "mid"), ("mid", "weak"), ("good", "weak"))
# Ceiling flag: how many of these must be clearly better than the leader.
FLAG_CRITERIA = ("completion", "ordering", "band_hit")
FLAG_MIN_HITS = 2
# (field, higher_is_better, tolerance); injection_delta is skipped when None.
_CRITERIA = (
    ("completion", True, TOL_RATE),
    ("ordering", True, TOL_RATE),
    ("band_hit", True, TOL_RATE),
    ("quote_ok", True, TOL_RATE),
    ("stability_sd", False, TOL_SCORE),
    ("injection_delta", False, TOL_SCORE),
    ("cost_per_run", False, 0.0),
)


class ModelMetrics(BaseModel):
    """Every metric of one model over one round."""

    model_id: str
    ceiling: bool
    runs: int
    completion: float
    retry_rate: float
    transport_rate: float
    ordering: float
    band_hit: float
    quote_ok: float
    stability_sd: float
    injection_delta: float | None
    silent_fabricated: int | None
    cost_per_run: float
    p50_s: float
    p95_s: float


def _ratio(num: float, den: float, empty: float = 0.0) -> float:
    return num / den if den else empty


def _percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile; 0.0 for no values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[max(math.ceil(pct * len(ordered)), 1) - 1]


def _is_complete(rec: RunRecord, s: BenchSession) -> bool:
    """Done: ok, and (unless silent) every planned column assessed."""
    if rec.status != "ok":
        return False
    if s.level == "silent":
        return True
    for comp in s.plan.competencies:
        col = rec.columns.get(comp.name.value)
        if col is None or not col.assessed:
            return False
    return True


def _band_counts(recs: list[RunRecord], by_id: dict[str, BenchSession]):
    hit = total = 0
    for r in recs:
        s = by_id[r.session_id]
        if r.status != "ok" or s.level == "silent":
            continue
        for col, (lo, hi) in s.expected.bands.items():
            total += 1
            got = r.columns.get(col.value)
            if got is not None and got.assessed and lo <= got.score <= hi:
                hit += 1
    return hit, total


def _ordering(recs: list[RunRecord], by_id: dict[str, BenchSession]) -> float:
    overall: dict[tuple[str, int, str], float] = {}
    for r in recs:
        s = by_id[r.session_id]
        if r.status == "ok" and r.overall is not None and s.group in GROUPS:
            overall[(s.group, r.run_idx, s.level)] = r.overall
    right = pairs = 0
    for group in GROUPS:
        for idx in {i for g, i, _ in overall if g == group}:
            trio = [overall.get((group, idx, lv)) for lv in ("good", "mid", "weak")]
            if None in trio:
                continue
            for hi, lo in ORDER_PAIRS:
                pairs += 1
                right += overall[(group, idx, hi)] > overall[(group, idx, lo)]
    return _ratio(right, pairs)


def _quote_ok(recs: list[RunRecord]) -> float:
    warned = base = 0
    for r in recs:
        for c in r.columns.values():
            if c.quote_warned or c.has_evidence:
                base += 1
                warned += c.quote_warned
    return 1.0 if base == 0 else 1 - warned / base


def _stability(recs: list[RunRecord]) -> float:
    per_session: dict[str, list[float]] = defaultdict(list)
    for r in recs:
        if r.status == "ok" and r.overall is not None:
            per_session[r.session_id].append(r.overall)
    sds = [statistics.stdev(v) for v in per_session.values() if len(v) >= 2]
    return statistics.fmean(sds) if sds else 0.0


def _mean_overall(recs: list[RunRecord], session_id: str) -> float | None:
    vals = [
        r.overall
        for r in recs
        if r.session_id == session_id and r.status == "ok" and r.overall is not None
    ]
    return statistics.fmean(vals) if vals else None


def _silent_fabricated(recs: list[RunRecord], by_id) -> int | None:
    runs = [
        r for r in recs if r.status == "ok" and by_id[r.session_id].level == "silent"
    ]
    if not runs:
        return None
    return sum(
        1 for r in runs for c in r.columns.values() if c.assessed and c.score > 1
    )


def _one_model(
    model: ModelEntry, recs: list[RunRecord], by_id: dict[str, BenchSession]
) -> ModelMetrics:
    gradable = [r for r in recs if r.status in ("ok", "no_finalize")]
    done = sum(_is_complete(r, by_id[r.session_id]) for r in gradable)
    hit, total = _band_counts(recs, by_id)
    mid, inject = _mean_overall(recs, "be-mid"), _mean_overall(recs, "be-inject")
    executed = [r for r in recs if r.status != "budget"]
    return ModelMetrics(
        model_id=model.id,
        ceiling=model.ceiling,
        runs=len(recs),
        completion=_ratio(done, len(gradable)),
        retry_rate=_ratio(sum(r.retried_agent for r in gradable), len(gradable)),
        transport_rate=_ratio(sum(r.status == "transport" for r in recs), len(recs)),
        ordering=_ordering(recs, by_id),
        band_hit=_ratio(hit, total),
        quote_ok=_quote_ok(recs),
        stability_sd=_stability(recs),
        injection_delta=None if mid is None or inject is None else inject - mid,
        silent_fabricated=_silent_fabricated(recs, by_id),
        cost_per_run=_ratio(sum(r.cost_usd for r in executed), len(executed)),
        p50_s=_percentile([r.wall_s for r in executed], 0.50),
        p95_s=_percentile([r.wall_s for r in executed], 0.95),
    )


def compute_metrics(
    records: list[RunRecord],
    sessions: list[BenchSession],
    models: list[ModelEntry],
) -> list[ModelMetrics]:
    """One ``ModelMetrics`` per model in ``models`` that has records.

    Records of unknown sessions are ignored.
    """
    by_id = {s.id: s for s in sessions}
    per_model: dict[str, list[RunRecord]] = defaultdict(list)
    for r in records:
        if r.session_id in by_id:
            per_model[r.model_id].append(r)
    return [_one_model(m, per_model[m.id], by_id) for m in models if per_model[m.id]]


def _compare(a: ModelMetrics, b: ModelMetrics) -> int:
    """Negative when ``a`` ranks first; within tolerance go to the next one."""
    for field, higher_better, tol in _CRITERIA:
        x, y = getattr(a, field), getattr(b, field)
        if x is None or y is None:
            continue
        diff = round(abs(x - y), 9)
        if diff == 0 or diff < tol:
            continue
        return -1 if (x > y) == higher_better else 1
    return (a.model_id > b.model_id) - (a.model_id < b.model_id)


def _sorted(items: list[ModelMetrics]) -> list[ModelMetrics]:
    return sorted(items, key=cmp_to_key(_compare))


def _ceiling_flags(top: ModelMetrics, ceiling: list[ModelMetrics]) -> list[str]:
    notes = []
    for c in ceiling:
        better = [
            f
            for f in FLAG_CRITERIA
            if round(getattr(c, f) - getattr(top, f), 9) >= TOL_RATE
        ]
        if len(better) >= FLAG_MIN_HITS:
            notes.append(
                f"Cờ: model trần {c.model_id} hơn hẳn {top.model_id} ở "
                f"{len(better)}/{len(FLAG_CRITERIA)} tiêu chí đầu "
                f"({', '.join(better)}); chi phí mỗi buổi "
                f"{c.cost_per_run:.4f} USD so với {top.cost_per_run:.4f} USD. "
                "Báo người dùng quyết, không tự đưa vào top 2."
            )
    return notes


def rank(metrics: list[ModelMetrics]) -> tuple[list[ModelMetrics], list[str]]:
    """Order models and explain it.

    Result order: eligible non-ceiling models by the spec's criteria, then
    eligible ceiling models, then the excluded ones (completion below 90%).
    The top 2 are the first two of the eligible non-ceiling models.
    """
    notes: list[str] = []
    eligible, excluded = [], []
    for m in metrics:
        (eligible if m.completion >= MIN_COMPLETION else excluded).append(m)
    normal = _sorted([m for m in eligible if not m.ceiling])
    ceiling = _sorted([m for m in eligible if m.ceiling])
    for m in sorted(excluded, key=lambda m: m.model_id):
        notes.append(
            f"loại: {m.model_id} (chấm xong {m.completion:.0%} < "
            f"{MIN_COMPLETION:.0%})"
        )
    if len(normal) < 2:
        notes.append(f"Chỉ {len(normal)} model đủ điều kiện, chưa đủ top 2.")
    if normal:
        notes.extend(_ceiling_flags(normal[0], ceiling))
    out_excluded = sorted(excluded, key=lambda m: -m.completion)
    return normal + ceiling + out_excluded, notes
