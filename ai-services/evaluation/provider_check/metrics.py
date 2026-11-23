"""Per-arm numbers of the provider check (counts, seconds, shares; never question text)."""

from __future__ import annotations

import math
import statistics
from collections import Counter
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


def summarize(rows: list[Row], arm: str) -> dict[str, Any]:
    """Numbers of one arm. Latency spreads cover only calls that answered; failures are counted by type."""
    mine = [r for r in rows if r["arm"] == arm]
    answered = [r for r in mine if not r["error"]]
    follow = [r for r in answered if r["move"] in FOLLOW_MOVES and r["question"]]
    guarded = [r for r in answered if r["guard_called"]]
    blocked = [r for r in guarded if not r["guard_ok"]]
    words = [len(r["question"].split()) for r in follow]
    errors = Counter(r["error"] for r in mine if r["error"])
    return {
        "outputs": len(mine),
        "errors": dict(errors),
        "timeouts": errors.get("LlmTimeout", 0),
        "providers": _provider_counts(mine, "provider"),
        "guard_providers": _provider_counts([r for r in mine if r["guard_called"]], "guard_provider"),
        "ttft": _spread([r["ttft_s"] for r in answered if r["ttft_s"] is not None]),
        "total": _spread([r["total_s"] for r in answered]),
        "guard_total": _spread([r["guard_total_s"] for r in guarded if r.get("guard_total_s") is not None]),
        "moves": dict(Counter(r["move"] for r in answered)),
        "guard_blocked": (len(blocked), len(guarded)),
        "guard_errors": sum(bool(r["guard_error"]) for r in guarded),
        "f_types": dict(sorted(Counter(c.removeprefix("llm:") for r in blocked for c in r["guard_reasons"]
                                       if c.startswith("llm:")).items())),
        "hard_rules": dict(sorted(Counter(c for r in blocked for c in r["guard_reasons"]
                                          if not c.startswith("llm")).items())),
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


def format_metrics(rows: list[Row], meta: dict[str, Any]) -> str:
    """The ``metrics.md`` text: one column per arm."""
    sums = {arm: summarize(rows, arm) for arm in ARMS}
    out = ["# So gemma: nơi chạy mặc định và nơi chạy đã ghim", ""]
    pinned = sums["pinned"]
    if pinned["outputs"] and set(pinned["providers"]) <= {UNKNOWN}:
        out += ["> **KHÔNG CÓ tên nơi chạy nào trong câu trả lời của nhánh ghim**: luồng SSE thật không mang trường "
                "`provider`, hoặc log không ghi được. Số liệu nơi chạy bên dưới vô nghĩa cho tới khi sửa.", ""]
    out += [f"- điểm: {meta['points']} · số lần chạy mỗi điểm và nhánh: {meta['runs']} · chi phí: "
            f"{meta['spent_usd']:.4f} USD" + (" · **DỪNG vì hết ngân sách**" if meta.get("stopped") else ""),
            "- mỗi điểm gửi nguyên tin nhắn đã ghi (system + user), xen kẽ các nhánh: default, pinned, default, pinned.",
            "- một lần gọi, không thử lại (thấy rõ kẹt/lỗi); guard chạy trên cùng nhánh với câu vừa sinh.",
            "- thời gian tính bằng giây: trung vị / p90 / lớn nhất, chỉ các lần gọi có trả lời.", "",
            "| chỉ số | default | pinned |", "|---|---|---|"]

    def add(name: str, fn) -> None:
        out.append(f"| {name} | " + " | ".join(fn(sums[a]) for a in ARMS) + " |")

    add("số lần sinh", lambda s: str(s["outputs"]))
    add("lỗi / quá giờ", lambda s: f"{_counts(s['errors'])} (quá giờ {s['timeouts']})")
    add("nơi chạy phục vụ (câu hỏi)", lambda s: _counts(s["providers"]))
    add("nơi chạy phục vụ (guard)", lambda s: _counts(s["guard_providers"]))
    add("ttft", lambda s: _spread_text(s["ttft"]))
    add("tổng thời gian sinh", lambda s: _spread_text(s["total"]))
    add("tổng thời gian guard", lambda s: _spread_text(s["guard_total"]))
    add("nước đi", lambda s: _counts(s["moves"]))
    add("guard chặn", lambda s: _ratio(s["guard_blocked"]))
    add("guard lỗi (bỏ qua, tin luật cứng)", lambda s: str(s["guard_errors"]))
    add("lỗi guard LLM (F)", lambda s: _counts(s["f_types"]))
    add("luật cứng", lambda s: _counts(s["hard_rules"]))
    add("câu hỏi tiếp (dig/clarify)", lambda s: str(s["follow"]))
    add("số từ trung vị / trung bình", lambda s: f"{_num(s['words_median'])} / {_num(s['words_mean'])}")
    add("khuôn \"dựa vào đâu / tiêu chí / vì sao chọn\"", lambda s: _pct(s["template_share"]))
    add("chi phí (USD)", lambda s: f"{s['cost_usd']:.4f}")
    return "\n".join(out) + "\n"
