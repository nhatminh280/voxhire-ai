"""Per-arm numbers of the provider check (counts, seconds, shares; never question text)."""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from evaluation.followup_replay.classify import is_basis_template
from evaluation.provider_check.arms import ARMS

FOLLOW_MOVES = ("dig", "clarify")
UNKNOWN = "(không rõ)"
Row = dict[str, Any]


def percentile(values: list[float], p: float) -> float | None:
    """Nearest-rank percentile (``p`` in 0..1); None for an empty list."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p * len(ordered)) - 1)]


def _spread(values: list[float]) -> dict[str, Any]:
    return {"median": statistics.median(values) if values else None, "p90": percentile(values, 0.9),
            "max": max(values) if values else None, "n": len(values)}


def _provider_counts(rows: list[Row], key: str) -> dict[str, int]:
    return dict(Counter(r.get(key) or UNKNOWN for r in rows))


def _is_hard_block(row: Row) -> bool:
    """Blocked by the hard rules alone (no guard LLM call). Also true of older rows that said guard_called."""
    reasons = row["guard_reasons"]
    return not row["guard_ok"] and bool(reasons) and not any(c.startswith("llm") for c in reasons)


def _f_type(code: str) -> str:
    return code.removeprefix("llm:") if code.startswith("llm:") else "llm (không rõ F)"


def summarize(rows: list[Row], arm: str, run: int | None = None) -> dict[str, Any]:
    """Numbers of one arm (of one run when ``run`` is given).

    ``ttft`` and ``total`` cover only calls that answered; ``total_all`` also counts failed calls (a stalled call
    that timed out is the slowest of all). Failures are counted by type.
    """
    mine = [r for r in rows if r["arm"] == arm and (run is None or r["run"] == run)]
    answered = [r for r in mine if not r["error"]]
    follow = [r for r in answered if r["move"] in FOLLOW_MOVES and r["question"]]
    hard = [r for r in answered if _is_hard_block(r)]
    guarded = [r for r in answered if r["guard_called"] and not _is_hard_block(r)]  # a guard LLM call was made
    blocked = [r for r in guarded if not r["guard_ok"]]
    looked_at = len(guarded) + len(hard)  # outputs the guard stage saw (``next`` skips it)
    words = [len(r["question"].split()) for r in follow]
    errors = Counter(r["error"] for r in mine if r["error"])
    return {
        "outputs": len(mine),
        "errors": dict(errors),
        "timeouts": errors.get("LlmTimeout", 0),
        "providers": _provider_counts(mine, "provider"),
        "guard_providers": _provider_counts([r for r in mine if r["guard_called"] and not _is_hard_block(r)],
                                            "guard_provider"),
        "ttft": _spread([r["ttft_s"] for r in answered if r["ttft_s"] is not None]),
        "total": _spread([r["total_s"] for r in answered]),
        "total_all": _spread([r["total_s"] for r in mine if not r["error"] or r["total_s"] > 0]),
        "guard_total": _spread([r["guard_total_s"] for r in guarded if r.get("guard_total_s") is not None]),
        "moves": dict(Counter(r["move"] for r in answered)),
        "guard_blocked": (len(blocked), len(guarded)),
        "hard_blocked": (len(hard), looked_at),
        "guard_errors": sum(bool(r["guard_error"]) for r in guarded),
        "f_types": dict(sorted(Counter(_f_type(c) for r in blocked for c in r["guard_reasons"]
                                       if c.startswith("llm")).items())),
        "hard_rules": dict(sorted(Counter(c for r in hard for c in r["guard_reasons"]).items())),
        "follow": len(follow),
        "template_share": sum(is_basis_template(r["question"]) for r in follow) / len(follow) if follow else None,
        "words_median": statistics.median(words) if words else None,
        "words_mean": statistics.fmean(words) if words else None,
        "cost_usd": sum(r["cost_usd"] or 0.0 for r in mine),
    }


def _counts(d: dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))) or "-"


def _sec(x: float | None) -> str:
    return "-" if x is None else f"{x:.2f}"


def _spread_text(s: dict[str, Any]) -> str:
    return f"{_sec(s['median'])} / {_sec(s['p90'])} / {_sec(s['max'])} (n={s['n']})"


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{100 * x:.0f}%"


def _num(x: float | None) -> str:
    return "-" if x is None else f"{x:.1f}"


def _ratio(pair: tuple[int, int]) -> str:
    n, d = pair
    return f"{n}/{d} ({_pct(n / d)})" if d else "-"


def _all_text(s: dict[str, Any]) -> str:
    return f"{_sec(s['p90'])} / {_sec(s['max'])} (n={s['n']})"


def format_metrics(rows: list[Row], meta: dict[str, Any]) -> str:
    """The ``metrics.md`` text: one column per arm."""
    sums = {arm: summarize(rows, arm) for arm in ARMS}
    run_numbers = sorted({r["run"] for r in rows})
    out = ["# So gemma: nơi chạy mặc định và nơi chạy đã ghim", ""]
    pinned = sums["pinned"]
    if pinned["outputs"] and set(pinned["providers"]) <= {UNKNOWN}:
        out += ["> **KHÔNG CÓ tên nơi chạy nào trong câu trả lời của nhánh ghim**: luồng SSE thật không mang trường "
                "`provider`, hoặc log không ghi được. Số liệu nơi chạy bên dưới vô nghĩa cho tới khi sửa.", ""]
    out += [f"- điểm: {meta['points']} · số lần chạy mỗi điểm và nhánh: {meta['runs']} · chi phí: "
            f"{meta['spent_usd']:.4f} USD" + (" · **DỪNG vì hết ngân sách**" if meta.get("stopped") else "")]
    if meta.get("stopped"):
        counts = ", ".join(f"{arm} {sums[arm]['outputs']}" for arm in ARMS)
        out.append(f"- **DỪNG vì hết ngân sách**: số lần sinh đã có mỗi nhánh: {counts} (hai nhánh có thể lệch nhau).")
    out += ["- mỗi điểm gửi nguyên tin nhắn đã ghi (system + user), xen kẽ các nhánh: default, pinned, default, pinned.",
            "- một lần gọi, không thử lại (thấy rõ kẹt/lỗi); guard chạy trên cùng nhánh với câu vừa sinh.",
            "- thời gian tính bằng giây: trung vị / p90 / lớn nhất. Dòng thường chỉ tính lần gọi có trả lời; dòng "
            "\"kể cả lần lỗi\" thêm cả lần quá giờ/lỗi (p90 / lớn nhất), vì nhánh hay kẹt không được trông nhanh hơn.",
            "- lần 1 là lần nguội, so sánh hai nhánh công bằng nhất. Từ lần 2, cùng một prompt được gửi lại, nên bộ "
            "nhớ đệm prompt của nơi chạy (nhánh ghim ổn định về một nơi nên dễ trúng hơn) có thể làm lần đó nhanh "
            "hơn; đừng so tốc độ hai nhánh ở lần 2.", "",
            "| chỉ số | default | pinned |", "|---|---|---|"]

    def add(name: str, fn) -> None:
        out.append(f"| {name} | " + " | ".join(fn(sums[a]) for a in ARMS) + " |")

    def add_latency(label: str, run: int | None) -> None:
        by = {a: sums[a] if run is None else summarize(rows, a, run) for a in ARMS}
        out.append(f"| ttft{label} | " + " | ".join(_spread_text(by[a]["ttft"]) for a in ARMS) + " |")
        out.append(f"| tổng thời gian sinh{label} | " + " | ".join(_spread_text(by[a]["total"]) for a in ARMS) + " |")
        out.append(f"| tổng thời gian sinh{label}, kể cả lần lỗi (p90 / lớn nhất) | "
                   + " | ".join(_all_text(by[a]["total_all"]) for a in ARMS) + " |")

    add("số lần sinh", lambda s: str(s["outputs"]))
    add("lỗi / quá giờ", lambda s: f"{_counts(s['errors'])} (quá giờ {s['timeouts']})")
    add("nơi chạy phục vụ (câu hỏi)", lambda s: _counts(s["providers"]))
    add("nơi chạy phục vụ (guard)", lambda s: _counts(s["guard_providers"]))
    add_latency("", None)
    if len(run_numbers) > 1:
        for n in run_numbers:
            add_latency(f", lần {n}" + (" (nguội)" if n == run_numbers[0] else ""), n)
    add("tổng thời gian guard", lambda s: _spread_text(s["guard_total"]))
    add("nước đi", lambda s: _counts(s["moves"]))
    add("guard LLM chặn (trên số lần gọi guard LLM)", lambda s: _ratio(s["guard_blocked"]))
    add("luật cứng chặn (không gọi guard LLM; trên số câu guard xem)", lambda s: _ratio(s["hard_blocked"]))
    add("guard lỗi (bỏ qua, tin luật cứng)", lambda s: str(s["guard_errors"]))
    add("lỗi guard LLM (F)", lambda s: _counts(s["f_types"]))
    add("luật cứng", lambda s: _counts(s["hard_rules"]))
    add("câu hỏi tiếp (dig/clarify)", lambda s: str(s["follow"]))
    add("số từ trung vị / trung bình", lambda s: f"{_num(s['words_median'])} / {_num(s['words_mean'])}")
    add("khuôn \"dựa vào đâu / tiêu chí / vì sao chọn\"", lambda s: _pct(s["template_share"]))
    add("chi phí (USD)", lambda s: f"{s['cost_usd']:.4f}")
    return "\n".join(out) + "\n"


def _spent_usd(run_dir: Path, rows: list[Row]) -> float:
    """Total of the client call logs (generation and guard) when present, else of the generation rows."""
    logs = sorted(run_dir.glob("calls-*.jsonl"))
    if not logs:
        return sum(r["cost_usd"] or 0.0 for r in rows)
    total = 0.0
    for log in logs:
        for line in log.read_text(encoding="utf-8").splitlines():
            if line.strip():
                total += json.loads(line).get("cost_usd") or 0.0
    return total


def main(argv: list[str] | None = None) -> int:
    """``python -m evaluation.provider_check.metrics <run_dir>``: rewrite metrics.md from results.jsonl (numbers only)."""
    parser = argparse.ArgumentParser(description="Rebuild metrics.md of a provider-check run from its results.jsonl.")
    parser.add_argument("run_dir", help="out/run-<timestamp>/ folder holding results.jsonl")
    args = parser.parse_args(argv)
    run_dir = Path(args.run_dir)
    results = run_dir / "results.jsonl"
    if not results.is_file():
        print(f"{results} not found (nothing was changed)")
        return 2
    rows = [json.loads(line) for line in results.read_text(encoding="utf-8").splitlines() if line.strip()]
    meta = {"points": len({r["point_id"] for r in rows}), "runs": max((r["run"] for r in rows), default=0),
            "spent_usd": _spent_usd(run_dir, rows), "stopped": False}
    (run_dir / "metrics.md").write_text(format_metrics(rows, meta), encoding="utf-8")
    print(f"{len(rows)} rows, spent ${meta['spent_usd']:.4f}; wrote {run_dir / 'metrics.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
