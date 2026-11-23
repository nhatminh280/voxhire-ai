"""Per-output fields and the aggregate metrics of the replay (numbers only, never text)."""

from __future__ import annotations

import statistics
from collections import Counter
from typing import Any

from evaluation.followup_replay.classify import (
    follow_up_kind, is_basis_template, is_verbatim_example, leak_tokens, prompt_examples)
from evaluation.followup_replay.points import Point

FOLLOW_MOVES = ("dig", "clarify", "challenge")  # moves whose line is a follow-up question about the answer
KIND_CODES = ("why_chose", "difficulty", "example", "steps", "how_it_works", "result", "own_role")
KIND_MOVES = ("dig", "clarify")  # the only moves that carry a kind
_EXAMPLES = prompt_examples()
VERSIONS = ("logged", "v7", "v8")
VERSION_LABEL = {"logged": "log gốc (v7 thật)", "v7": "v7 chạy lại", "v8": "v8 chạy lại"}


def derive_fields(point: Point, move: str, question: str) -> dict[str, Any]:
    """Text metrics of one output in the context of its point (None where the move is not a follow-up)."""
    words = len(question.split())
    if move not in FOLLOW_MOVES:
        return {"words": words, "verbatim": None, "template": None, "kind_regex": None, "leak": None, "same_prev": None,
                "same_prev_main": None}
    kind = follow_up_kind(question)
    prev = point.earlier[-1][1] if point.earlier else None
    under_main = [k for n, k in point.earlier if n is not None and n == point.main_number]
    return {
        "words": words,
        "verbatim": is_verbatim_example(question, _EXAMPLES),
        "template": is_basis_template(question),
        "kind_regex": kind,
        "leak": leak_tokens(question, point.parsed.known_text),
        "same_prev": None if prev is None else kind == prev,
        "same_prev_main": None if not under_main else kind == under_main[-1],
    }


def logged_rows(points: list[Point]) -> list[dict[str, Any]]:
    """The question the live v7 agent really drafted at each point, in the same row layout (no guard, no cost)."""
    return [{"point_id": p.id, "version": "logged", "run": 0, "human": p.human, "shared": p.shared, "move": p.logged_move, "kind": "",
             "error": "", "guard_called": False, "guard_ok": True, "guard_reasons": [],
             **derive_fields(p, p.logged_move, p.logged_question)} for p in points]


def _share(count: int, total: int) -> float | None:
    return count / total if total else None


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate numbers of a set of rows of one version."""
    valid = [r for r in rows if not r["error"]]
    follow = [r for r in valid if r["move"] in FOLLOW_MOVES]
    kinded = [r for r in valid if r["move"] in KIND_MOVES]  # dig/clarify: the moves a kind belongs to
    declared = [r for r in kinded if r["kind"]]
    comparable = [r for r in declared if r["kind_regex"]]
    prev = [r for r in follow if r["same_prev"] is not None]
    prev_main = [r for r in follow if r["same_prev_main"] is not None]
    guarded = [r for r in valid if r["guard_called"]]
    blocked = [r for r in guarded if not r["guard_ok"]]
    f_types = Counter(c.removeprefix("llm:") for r in blocked for c in r["guard_reasons"] if c.startswith("llm:"))
    hard = Counter(c for r in blocked for c in r["guard_reasons"] if not c.startswith("llm"))
    words = [r["words"] for r in follow]
    kinds = Counter(r["kind_regex"] or "other" for r in follow)
    declared_count = Counter(r["kind"] for r in declared)
    top = min(declared_count.items(), key=lambda kv: (-kv[1], kv[0])) if declared_count else None
    return {
        "points": len({r["point_id"] for r in rows}),
        "outputs": len(rows), "errors": len(rows) - len(valid), "valid": len(valid), "follow": len(follow),
        "template_share": _share(sum(bool(r["template"]) for r in follow), len(follow)),
        "kind_share": {k: kinds[k] / len(follow) for k in (*KIND_CODES, "other") if follow and kinds[k]},
        "verbatim_share": _share(sum(bool(r["verbatim"]) for r in follow), len(follow)),
        "model_kind_share": _share(len(declared), len(kinded)),
        "declared_kinds": dict(declared_count),
        "max_declared_kind": (top[0], top[1] / len(declared)) if top else None,  # (kind, share of declared kinds)
        "kind_agree": (sum(r["kind"] == r["kind_regex"] for r in comparable), len(comparable)),
        "same_prev": (sum(bool(r["same_prev"]) for r in prev), len(prev)),
        "same_prev_main": (sum(bool(r["same_prev_main"]) for r in prev_main), len(prev_main)),
        "guard_blocked": (len(blocked), len(guarded)),
        "guard_errors": sum(bool(r.get("guard_error")) for r in guarded),
        "f_types": dict(sorted(f_types.items())), "hard_rules": dict(sorted(hard.items())),
        "leak_rate": _share(sum(bool(r["leak"]) for r in follow), len(follow)),
        "words_mean": statistics.fmean(words) if words else None,
        "words_median": statistics.median(words) if words else None,
        "moves": dict(Counter(r["move"] for r in valid)),
    }


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{100 * x:.0f}%"


def _ratio(pair: tuple[int, int]) -> str:
    n, d = pair
    return f"{n}/{d} ({_pct(n / d)})" if d else "-"


def _counts(d: dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))) or "-"


def _num(x: float | None) -> str:
    return "-" if x is None else f"{x:.1f}"


def _table(rows: list[dict[str, Any]], versions: tuple[str, ...]) -> str:
    sums = {v: summarize([r for r in rows if r["version"] == v]) for v in versions}
    cols = [v for v in versions if sums[v]["outputs"]]
    if not cols:
        return "_(không có dòng nào)_\n"
    lines = [
        "| chỉ số | " + " | ".join(VERSION_LABEL[v] for v in cols) + " |",
        "|---|" + "---|" * len(cols),
    ]

    def add(name: str, fn) -> None:
        lines.append(f"| {name} | " + " | ".join(fn(sums[v]) for v in cols) + " |")

    add("điểm", lambda s: str(s["points"]))
    add("số câu (lỗi gọi)", lambda s: f"{s['outputs']} ({s['errors']})")
    add("câu hỏi tiếp (dig/clarify/challenge)", lambda s: str(s["follow"]))
    add("**khuôn \"dựa vào đâu / tiêu chí / căn cứ\"** (không tính \"vì sao dùng X\")",
        lambda s: _pct(s["template_share"]))
    for k in (*KIND_CODES, "other"):
        add(f"kiểu {k} (regex)", lambda s, k=k: _pct(s["kind_share"].get(k)))
    add("nguyên văn một câu ví dụ trong prompt v8", lambda s: _pct(s["verbatim_share"]))
    if "v8" in cols:  # only v8 asks the model for a kind
        only8 = lambda fn: "| " + " | ".join(fn(sums[v]) if v == "v8" else "-" for v in cols) + " |"  # noqa: E731
        lines.append("| model tự gắn kind (trên dig/clarify) " + only8(lambda s: _pct(s["model_kind_share"])))
        lines.append("| kind model đã chọn (số lượng) " + only8(lambda s: _counts(s["declared_kinds"])))
        lines.append("| kiểu chiếm nhiều nhất (kind model chọn) " + only8(
            lambda s: f"{s['max_declared_kind'][0]} {_pct(s['max_declared_kind'][1])}" if s["max_declared_kind"] else "-"))
        lines.append("| kind model khớp regex (trong số hai bên đều có kiểu) " + only8(lambda s: _ratio(s["kind_agree"])))
    add("cùng kiểu với câu hỏi tiếp trước (buổi)", lambda s: _ratio(s["same_prev"]))
    add("cùng kiểu với câu trước (cùng câu chính)", lambda s: _ratio(s["same_prev_main"]))
    add("guard chặn", lambda s: _ratio(s["guard_blocked"]) if s["guard_blocked"][1] else "-")
    add("guard lỗi (bỏ qua, tin luật cứng)", lambda s: str(s["guard_errors"]) if s["guard_blocked"][1] else "-")
    add("lỗi guard LLM (F)", lambda s: _counts(s["f_types"]))
    add("luật cứng", lambda s: _counts(s["hard_rules"]))
    add("lộ từ kỹ thuật lạ", lambda s: _pct(s["leak_rate"]))
    add("số từ trung bình / trung vị", lambda s: f"{_num(s['words_mean'])} / {_num(s['words_median'])}")
    add("nước đi", lambda s: _counts(s["moves"]))
    return "\n".join(lines) + "\n"


def format_metrics(rows: list[dict[str, Any]], meta: dict[str, Any], sets: tuple[str, ...] = ("human", "all")) -> str:
    """The ``metrics.md`` text: tables per set (người thật, độc lập / kịch bản chung, tất cả), versions as columns."""
    out = [
        "# Replay câu hỏi thêm: v7 so với v8",
        "",
        f"- điểm: {meta['points']} · số lần chạy mỗi điểm: {meta['runs']} · chi phí: {meta['spent_usd']:.4f} USD"
        + (" · **DỪNG vì hết ngân sách**" if meta.get("stopped") else ""),
        "- chỉ agent `interview` (gemma, configs/llm.toml) được chạy lại; không chạy model dự phòng `interview_fallback`.",
        "- guard chỉ thấy dòng kiểu hỏi tiếp ở v8 (v7 không có dòng đó, như khi chạy thật).",
        "- \"lộ từ kỹ thuật lạ\" = câu hỏi có từ kỹ thuật (Latin) mà ứng viên, câu chính, CV và các câu agent đã nói chưa hề dùng.",
        "- số liệu chỉ để so sánh trong cùng một lần chạy; regex cho cỡ của hiệu ứng, không phải con số chính xác.",
    ]
    judge = meta.get("judge")
    if judge:
        out.append(f"- trang chấm mù: {judge['shown']} điểm; bỏ {judge['missing_version']} điểm thiếu câu dig/clarify "
                   f"của một phiên bản, {judge['over_cap']} điểm vượt giới hạn `--judge-points`.")
    out.append("")
    if "human" in sets:
        people = [r for r in rows if r["human"]]
        out += ["## Buổi người thật", "", _table(people, VERSIONS)]
        shared = [r for r in people if r.get("shared")]
        if shared:
            out += ["## Buổi người thật, độc lập (không tính các buổi dùng chung kịch bản)", "",
                    _table([r for r in people if not r.get("shared")], VERSIONS),
                    "## Buổi người thật dùng chung kịch bản (m-stt4, m-stt5b, m-stt6, m-r4c)", "", _table(shared, VERSIONS)]
    if "all" in sets:
        out += ["## Gộp tất cả các buổi", "", _table(rows, VERSIONS)]
    return "\n".join(out)
