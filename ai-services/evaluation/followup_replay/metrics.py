"""Per-output fields and the aggregate metrics of the replay (numbers only, never text)."""

from __future__ import annotations

import statistics
from collections import Counter
from typing import Any

from evaluation.followup_replay.classify import (
    focus_grounding, follow_up_kind, is_basis_template, is_disguised_yes_no, is_verbatim_example, leak_tokens,
    prompt_examples, readable)
from app.agents.interview_core.moves import has_kinds
from evaluation.followup_replay.points import Point

FOLLOW_MOVES = ("dig", "clarify", "challenge")  # moves whose line is a follow-up question about the answer
KIND_CODES = ("why_chose", "difficulty", "example", "steps", "how_it_works", "result", "own_role")
KIND_MOVES = ("dig", "clarify")  # the only moves that carry a kind (and a focus)
ASK_AGAIN_MOVES = ("clarify", "rephrase")  # the right answer to a thin or garbled answer
PAIR = ("v7", "v8")  # the default compared versions (``run.py --versions``)
LOGGED_VERSION = "v7"  # the prompt the live agent ran when the logs were written


def _label(version: str) -> str:
    return "log gốc (v7 thật)" if version == "logged" else f"{version} chạy lại"


def derive_fields(point: Point, move: str, question: str, focus: str | None = None,
                  version: str = "v8") -> dict[str, Any]:
    """Text metrics of one output in the context of its point (None where the move is not a follow-up).

    ``verbatim`` compares with the example questions of the row's own prompt ``version``; None when it has none.

    ``thin_answer`` belongs to the point (its last answer is not ``readable``); ``focus_found`` / ``focus_words``
    count the focus words found in the last answer, for a dig/clarify with a focus.
    """
    words = len(question.split())
    found, total = focus_grounding(focus, point.parsed.last_answer) if focus and move in KIND_MOVES else (None, None)
    base = {"words": words, "thin_answer": not readable(point.parsed.last_answer), "focus_found": found,
            "focus_words": total}
    if move not in FOLLOW_MOVES:
        return {**base, "verbatim": None, "template": None, "yes_no": None, "kind_regex": None, "leak": None,
                "same_prev": None, "same_prev_main": None}
    kind = follow_up_kind(question)
    prev = point.earlier[-1][1] if point.earlier else None
    under_main = [k for n, k in point.earlier if n is not None and n == point.main_number]
    return {
        **base,
        "verbatim": is_verbatim_example(question, examples) if (examples := prompt_examples(version)) else None,
        "template": is_basis_template(question),
        "yes_no": is_disguised_yes_no(question),
        "kind_regex": kind,
        "leak": leak_tokens(question, point.parsed.known_text),
        "same_prev": None if prev is None else kind == prev,
        "same_prev_main": None if not under_main else kind == under_main[-1],
    }


def logged_rows(points: list[Point]) -> list[dict[str, Any]]:
    """The question the live v7 agent really drafted at each point, in the same row layout (no guard, no cost)."""
    return [{"point_id": p.id, "version": "logged", "run": 0, "human": p.human, "shared": p.shared, "move": p.logged_move, "kind": "",
             "focus": "", "error": "", "guard_called": False, "guard_ok": True, "guard_reasons": [],
             **derive_fields(p, p.logged_move, p.logged_question, version=LOGGED_VERSION)} for p in points]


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
    focused = [r for r in valid if r.get("focus_words")]
    judged = [r for r in follow if r.get("verbatim") is not None]  # rows whose prompt has example questions
    thin = [r for r in valid if r.get("thin_answer")]
    return {
        "points": len({r["point_id"] for r in rows}),
        "outputs": len(rows), "errors": len(rows) - len(valid), "valid": len(valid), "follow": len(follow),
        "template_share": _share(sum(bool(r["template"]) for r in follow), len(follow)),
        "yes_no_share": _share(sum(bool(r.get("yes_no")) for r in follow), len(follow)),
        "focus_fill": (sum(bool(r.get("focus")) for r in kinded), len(kinded)),
        "focus_grounded": (sum(r["focus_found"] for r in focused), sum(r["focus_words"] for r in focused)),
        "thin_asked_again": (sum(r["move"] in ASK_AGAIN_MOVES for r in thin), len(thin)),
        "kind_share": {k: kinds[k] / len(follow) for k in (*KIND_CODES, "other") if follow and kinds[k]},
        "verbatim_share": _share(sum(bool(r["verbatim"]) for r in judged), len(judged)),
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
    """One table, a column per version in ``versions`` that has rows ("logged" first)."""
    sums = {v: summarize([r for r in rows if r["version"] == v]) for v in versions}
    cols = [v for v in versions if sums[v]["outputs"]]
    if not cols:
        return "_(không có dòng nào)_\n"
    lines = [
        "| chỉ số | " + " | ".join(_label(v) for v in cols) + " |",
        "|---|" + "---|" * len(cols),
    ]

    def add(name: str, fn) -> None:
        lines.append(f"| {name} | " + " | ".join(fn(sums[v]) for v in cols) + " |")

    add("điểm", lambda s: str(s["points"]))
    add("số câu (lỗi gọi)", lambda s: f"{s['outputs']} ({s['errors']})")
    add("câu hỏi tiếp (dig/clarify/challenge)", lambda s: str(s["follow"]))
    add("**khuôn \"dựa vào đâu / tiêu chí / căn cứ\"** (không tính \"vì sao dùng X\")",
        lambda s: _pct(s["template_share"]))
    add("**câu có/không trá hình** (\"có thể … không?\", \"… được không?\")", lambda s: _pct(s["yes_no_share"]))
    for k in (*KIND_CODES, "other"):
        add(f"kiểu {k} (regex)", lambda s, k=k: _pct(s["kind_share"].get(k)))
    add("nguyên văn khung một câu ví dụ trong prompt của chính bản đó (X = 1–8 từ bất kỳ)",
        lambda s: _pct(s["verbatim_share"]))
    kinded = [v for v in cols if v != "logged" and has_kinds(v, "qa")]
    if kinded:  # only these versions ask the model for a focus and a kind
        only8 = lambda fn: "| " + " | ".join(fn(sums[v]) if v in kinded else "-" for v in cols) + " |"  # noqa: E731
        lines.append("| model tự gắn kind (trên dig/clarify) " + only8(lambda s: _pct(s["model_kind_share"])))
        lines.append("| kind model đã chọn (số lượng) " + only8(lambda s: _counts(s["declared_kinds"])))
        lines.append("| kiểu chiếm nhiều nhất (kind model chọn) " + only8(
            lambda s: f"{s['max_declared_kind'][0]} {_pct(s['max_declared_kind'][1])}" if s["max_declared_kind"] else "-"))
        lines.append("| kind model khớp regex (trong số hai bên đều có kiểu) " + only8(lambda s: _ratio(s["kind_agree"])))
        lines.append("| model ghi focus (trên dig/clarify) " + only8(lambda s: _ratio(s["focus_fill"])))
        lines.append("| **từ của focus có trong câu trả lời cuối** " + only8(lambda s: _ratio(s["focus_grounded"])))
    add("câu trả lời mỏng/khó đọc → clarify/rephrase", lambda s: _ratio(s["thin_asked_again"]))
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


def format_metrics(rows: list[dict[str, Any]], meta: dict[str, Any], sets: tuple[str, ...] = ("human", "all"),
                   versions: tuple[str, str] = PAIR) -> str:
    """The ``metrics.md`` text: tables per set (bộ sạch; người thật, độc lập / kịch bản chung; tất cả), versions as
    columns. ``meta["set_note"]``, when given, says which points were picked."""
    cols = ("logged", *versions)
    kinded = ", ".join(v for v in versions if has_kinds(v, "qa")) or "không bản nào"
    out = [
        f"# Replay câu hỏi thêm: {versions[0]} so với {versions[1]}",
        "",
        *([f"- bộ điểm: {meta['set_note']}."] if meta.get("set_note") else []),
        f"- điểm: {meta['points']} · số lần chạy mỗi điểm: {meta['runs']} · chi phí: {meta['spent_usd']:.4f} USD"
        + (" · **DỪNG vì hết ngân sách**" if meta.get("stopped") else ""),
        "- chỉ agent `interview` (gemma, configs/llm.toml) được chạy lại; không chạy model dự phòng `interview_fallback`.",
        f"- guard chỉ thấy dòng kiểu hỏi tiếp ở {kinded} (bản không có kind thì không có dòng đó, như khi chạy thật).",
        "- \"lộ từ kỹ thuật lạ\" = câu hỏi có từ kỹ thuật (Latin) mà ứng viên, câu chính, CV và các câu agent đã nói chưa hề dùng.",
        "- \"từ của focus có trong câu trả lời cuối\" = số từ của focus (bản có focus) tìm thấy trong câu trả lời cuối của ứng viên, "
        "cộng gộp; \"mỏng/khó đọc\" = câu trả lời cuối không qua luật đọc được (< 6 từ hoặc < 85% từ là âm tiết tiếng Việt / từ Latin).",
        "- số liệu chỉ để so sánh trong cùng một lần chạy; regex cho cỡ của hiệu ứng, không phải con số chính xác.",
    ]
    judge = meta.get("judge")
    if judge:
        out.append(f"- trang chấm mù: {judge['shown']} điểm; bỏ {judge['missing_version']} điểm thiếu câu dig/clarify "
                   f"của một phiên bản, {judge['over_cap']} điểm vượt giới hạn `--judge-points`.")
    out.append("")
    if "clean" in sets:
        out += ["## Bộ sạch", ""]
        if rows and all(r.get("shared") for r in rows):
            out += ["_Mọi điểm đều từ các buổi đọc chung một kịch bản: các điểm không độc lập với nhau._", ""]
        out.append(_table(rows, cols))
        if any(r.get("shared") for r in rows) and not all(r.get("shared") for r in rows):
            out += ["### Bộ sạch, các buổi độc lập", "", _table([r for r in rows if not r.get("shared")], cols),
                    "### Bộ sạch, các buổi dùng chung kịch bản (m-stt4, m-stt5b, m-stt6, m-r4c)", "",
                    _table([r for r in rows if r.get("shared")], cols)]
    if "human" in sets:
        people = [r for r in rows if r["human"]]
        out += ["## Buổi người thật", "", _table(people, cols)]
        shared = [r for r in people if r.get("shared")]
        if shared:
            out += ["## Buổi người thật, độc lập (không tính các buổi dùng chung kịch bản)", "",
                    _table([r for r in people if not r.get("shared")], cols),
                    "## Buổi người thật dùng chung kịch bản (m-stt4, m-stt5b, m-stt6, m-r4c)", "", _table(shared, cols)]
    if "all" in sets:
        out += ["## Gộp tất cả các buổi", "", _table(rows, cols)]
    return "\n".join(out)
