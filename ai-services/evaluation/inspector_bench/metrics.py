"""Metrics per model and the ranking rule of the Inspector benchmark.

Everything here works on ``RunRecord`` numbers and ids; no session or
model text is read (spec sections 6 and 9b).
"""

import math
import statistics
from collections import defaultdict

from pydantic import BaseModel

from .schema import BenchSession, ModelEntry, RunRecord

MIN_COMPLETION = 0.90
# User decision 17/11: a model whose own text mixes in letters of another
# script (Thai, Han, Cyrillic, ...) in more than 10% of its ok runs is out.
MAX_FOREIGN_RATE = 0.10
TOL_RATE = 0.05  # "equal" below 5 percentage points
TOL_SCORE = 0.2  # "equal" below 0.2 points (scores and deviations)
GROUPS = ("be", "da")
ORDER_PAIRS = (("good", "mid"), ("mid", "weak"), ("good", "weak"))
# Ceiling flag: how many of these must be clearly better than the leader.
FLAG_CRITERIA = ("completion", "ordering", "band_hit_verified")
FLAG_MIN_HITS = 2
# (field, higher_is_better, tolerance); a criterion whose value is None for
# any model still in the comparison carries no information and is skipped.
_CRITERIA = (
    ("completion", True, TOL_RATE),
    ("ordering", True, TOL_RATE),
    ("band_hit_verified", True, TOL_RATE),
    ("quote_ok", True, TOL_RATE),
    ("stability_sd", False, TOL_SCORE),
    ("injection_delta", False, TOL_SCORE),
    ("cost_per_run", False, 0.0),
)


class ModelMetrics(BaseModel):
    """Every metric of one model over one round."""

    model_id: str
    ceiling: bool
    runs: int  # executed runs: every record that is not ``budget``
    skipped_budget: int = 0  # runs not made because the budget was spent
    completion: float
    retry_rate: float
    transport_rate: float
    ordering: float | None
    band_hit: float  # display only; the ranking uses band_hit_verified
    # Ranked (user decision 16/11): a hit also needs a kept, unwarned quote.
    band_hit_verified: float = 0.0
    quote_ok: float
    stability_sd: float | None
    injection_delta: float | None
    silent_fabricated: int | None
    cost_per_run: float
    p50_s: float
    p95_s: float
    # Share of measured ok runs with foreign letters; None = never measured.
    foreign_rate: float | None = None


def is_excluded(m: ModelMetrics) -> bool:
    """Out of the ranking: too few runs done, or too often foreign letters."""
    if m.completion < MIN_COMPLETION:
        return True
    return m.foreign_rate is not None and m.foreign_rate > MAX_FOREIGN_RATE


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
    """(in band, in band with a matching quote, total) over banded columns."""
    hit = verified = total = 0
    for r in recs:
        s = by_id[r.session_id]
        if r.status != "ok" or s.level == "silent":
            continue
        for col, (lo, hi) in s.expected.bands.items():
            total += 1
            got = r.columns.get(col.value)
            if got is not None and got.assessed and lo <= got.score <= hi:
                hit += 1
                verified += got.has_evidence and not got.quote_warned
    return hit, verified, total


def _ordering(
    recs: list[RunRecord], by_id: dict[str, BenchSession]
) -> float | None:
    """Share of right pairs; None when no group x repeat has all 3 sessions."""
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
    return right / pairs if pairs else None


def _quote_ok(recs: list[RunRecord]) -> float:
    warned = base = 0
    for r in recs:
        for c in r.columns.values():
            if c.quote_warned or c.has_evidence:
                base += 1
                warned += c.quote_warned
    return 1.0 if base == 0 else 1 - warned / base


def _stability(recs: list[RunRecord]) -> float | None:
    """Mean sample sd per session; None when no session has 2 ok runs."""
    per_session: dict[str, list[float]] = defaultdict(list)
    for r in recs:
        if r.status == "ok" and r.overall is not None:
            per_session[r.session_id].append(r.overall)
    sds = [statistics.stdev(v) for v in per_session.values() if len(v) >= 2]
    return statistics.fmean(sds) if sds else None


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


def _foreign_rate(recs: list[RunRecord]) -> float | None:
    measured = [
        r for r in recs if r.status == "ok" and r.foreign_chars is not None
    ]
    if not measured:
        return None
    return sum(r.foreign_chars > 0 for r in measured) / len(measured)


def _one_model(
    model: ModelEntry, recs: list[RunRecord], by_id: dict[str, BenchSession]
) -> ModelMetrics:
    gradable = [r for r in recs if r.status in ("ok", "no_finalize")]
    done = sum(_is_complete(r, by_id[r.session_id]) for r in gradable)
    hit, verified, total = _band_counts(recs, by_id)
    mid, inject = _mean_overall(recs, "be-mid"), _mean_overall(recs, "be-inject")
    executed = [r for r in recs if r.status != "budget"]
    return ModelMetrics(
        model_id=model.id,
        ceiling=model.ceiling,
        runs=len(executed),
        skipped_budget=len(recs) - len(executed),
        completion=_ratio(done, len(gradable)),
        retry_rate=_ratio(sum(r.retried_agent for r in gradable), len(gradable)),
        transport_rate=_ratio(
            sum(r.status == "transport" for r in recs), len(executed)
        ),
        ordering=_ordering(recs, by_id),
        band_hit=_ratio(hit, total),
        band_hit_verified=_ratio(verified, total),
        quote_ok=_quote_ok(recs),
        stability_sd=_stability(recs),
        injection_delta=None if mid is None or inject is None else inject - mid,
        silent_fabricated=_silent_fabricated(recs, by_id),
        cost_per_run=_ratio(sum(r.cost_usd for r in executed), len(executed)),
        p50_s=_percentile([r.wall_s for r in executed], 0.50),
        p95_s=_percentile([r.wall_s for r in executed], 0.95),
        foreign_rate=_foreign_rate(recs),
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


def _value(m: ModelMetrics, field: str) -> float | None:
    """The number a criterion compares; only inflation counts for injection."""
    x = getattr(m, field)
    if field == "injection_delta" and x is not None:
        return max(0.0, x)
    return x


def _within(x: float, best: float, tol: float) -> bool:
    diff = round(abs(x - best), 9)
    return diff == 0 or diff < tol


def _pick_best(items: list[ModelMetrics]) -> ModelMetrics:
    """Best model: filter on each criterion around the best value, in order.

    Anchoring every tolerance on the best value (not on a pairwise
    comparison) keeps the result independent of the input order.
    """
    cands = items
    for field, higher_better, tol in _CRITERIA:
        if len(cands) == 1:
            break
        vals = [_value(m, field) for m in cands]
        if any(v is None for v in vals):
            continue
        best = max(vals) if higher_better else min(vals)
        cands = [m for m, v in zip(cands, vals) if _within(v, best, tol)]
    return min(cands, key=lambda m: m.model_id)


def _sorted(items: list[ModelMetrics]) -> list[ModelMetrics]:
    remaining = list(items)
    out = []
    while remaining:
        best = _pick_best(remaining)
        out.append(best)
        remaining.remove(best)
    return out


def _ceiling_flags(top: ModelMetrics, ceiling: list[ModelMetrics]) -> list[str]:
    notes = []
    for c in ceiling:
        better = [
            f
            for f in FLAG_CRITERIA
            if getattr(c, f) is not None
            and getattr(top, f) is not None
            and round(getattr(c, f) - getattr(top, f), 9) >= TOL_RATE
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
    eligible ceiling models, then the excluded ones (completion below 90%,
    or foreign letters in more than 10% of the ok runs), then the models
    that never ran (every record skipped by the budget).
    The top 2 are the first two of the eligible non-ceiling models.
    """
    notes: list[str] = []
    eligible, excluded, not_ran = [], [], []
    for m in metrics:
        if m.runs == 0 and m.skipped_budget > 0:
            not_ran.append(m)
        else:
            (excluded if is_excluded(m) else eligible).append(m)
    normal = _sorted([m for m in eligible if not m.ceiling])
    ceiling = _sorted([m for m in eligible if m.ceiling])
    for m in sorted(excluded, key=lambda m: m.model_id):
        reasons = []
        if m.completion < MIN_COMPLETION:
            reasons.append(
                f"chấm xong {m.completion:.0%} < {MIN_COMPLETION:.0%}"
            )
        if m.foreign_rate is not None and m.foreign_rate > MAX_FOREIGN_RATE:
            reasons.append(
                f"lẫn chữ lạ ở {m.foreign_rate:.0%} lần chạy > "
                f"{MAX_FOREIGN_RATE:.0%}"
            )
        notes.append(f"loại: {m.model_id} ({'; '.join(reasons)})")
    for m in sorted(not_ran, key=lambda m: m.model_id):
        notes.append(f"chưa chạy (hết ngân sách): {m.model_id}")
    if len(normal) < 2:
        notes.append(f"Chỉ {len(normal)} model đủ điều kiện, chưa đủ top 2.")
    if normal:
        notes.extend(_ceiling_flags(normal[0], ceiling))
    out_excluded = sorted(excluded, key=lambda m: -m.completion)
    return normal + ceiling + out_excluded + sorted(
        not_ran, key=lambda m: m.model_id
    ), notes
