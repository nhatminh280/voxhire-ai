"""Integrity section of the v2 report (API contract v2, section 8.2).

Built by code from the silent proctoring checkpoints, never by the LLM: the
Inspector does not see checkpoints (rule #12) and this section never changes
a score. ``integrity_block`` gives the JSON block, ``integrity_markdown`` the
HR-readable section (vi / en). No recording URL and no checkpoint ``note``
(written in one language by the worker) go into the markdown.
"""

import math

from app.contracts import ProctorCheckpoint

_KIND = {
    "tab_switch": ("Tab switch", "Chuyển tab"),
    "gaze_away": ("Looking away from the screen", "Nhìn ra ngoài màn hình"),
    "multiple_faces": ("Multiple faces", "Nhiều khuôn mặt"),
    "phone_detected": ("Phone detected", "Thấy điện thoại"),
    "secondary_monitor": ("Secondary monitor", "Màn hình phụ"),
    "device_change": ("Mic / camera changed", "Đổi mic / camera"),
    "code_paste": ("Paste into the editor", "Dán vào editor"),
}

_DECISION = {
    "confirmed": ("Confirmed", "Xác nhận"),
    "dismissed": ("Dismissed", "Bỏ qua"),
    None: ("Not reviewed", "Chưa xem"),
}

_L = {
    "en": {
        "title": "Interview Integrity",
        "intro": (
            "_Recorded automatically by silent proctoring; it does not affect"
            " the competency scores. HR reviews the recording and decides on"
            " each checkpoint._"
        ),
        "status": "Status",
        "done": "Review complete",
        "pending": "Pending HR review ({k}/{n} checkpoints decided)",
        "total": "Total",
        "marks": "checkpoints",
        "signals": "signals",
        "none": "No anomalies recorded.",
        "head": (
            "| # | At (from start) | Duration | Behaviour | Signals"
            " | HR decision |"
        ),
    },
    "vi": {
        "title": "Liêm chính buổi phỏng vấn",
        "intro": (
            "_Phần này do hệ thống ghi tự động từ giám sát âm thầm, không ảnh"
            " hưởng điểm năng lực. HR xem lại đoạn ghi hình và xác nhận từng"
            " mốc._"
        ),
        "status": "Trạng thái",
        "done": "Đã xem lại xong",
        "pending": "Chờ HR xem lại ({k}/{n} mốc đã quyết)",
        "total": "Tổng",
        "marks": "mốc",
        "signals": "tín hiệu",
        "none": "Không ghi nhận dấu hiệu bất thường.",
        "head": (
            "| # | Lúc (từ đầu buổi) | Kéo dài | Hành vi | Tín hiệu | HR quyết |"
        ),
    },
}


def integrity_block(
    checkpoints: list[ProctorCheckpoint],
    decisions: dict[str, str] | None = None,
) -> dict:
    """The ``integrity`` block of contract 8.2.

    Superseded marks are skipped, the rest sorted by ``start_s``; ``counts``
    sums ``n_signals`` per kind; ``review`` is ``"done"`` once every kept mark
    has a decision (or there is none). Decisions for unknown ids are ignored.
    ``reviewed_by`` / ``reviewed_at`` are left for the caller to fill.
    """
    decisions = decisions or {}
    kept = sorted(
        (c for c in checkpoints if c.superseded_by is None),
        key=lambda c: c.start_s,
    )
    counts: dict[str, int] = {}
    for c in kept:
        counts[c.kind] = counts.get(c.kind, 0) + c.n_signals
    rows = [
        {
            "checkpoint_id": c.checkpoint_id,
            "kind": c.kind,
            "start_s": c.start_s,
            "end_s": c.end_s,
            "note": c.note,
            # Not in the 8.2 sketch; the markdown table needs it per mark.
            "n_signals": c.n_signals,
            "decision": decisions.get(c.checkpoint_id),
        }
        for c in kept
    ]
    done = all(r["decision"] is not None for r in rows)
    return {
        "review": "done" if done else "pending",
        "reviewed_by": None,
        "reviewed_at": None,
        "counts": counts,
        "checkpoints": rows,
        "affects_score": False,
    }


def _clock(seconds: float) -> str:
    """``m:ss`` (``h:mm:ss`` from one hour), rounded down."""
    s = max(0, math.floor(seconds))
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _kind(kind: str, idx: int) -> str:
    label = _KIND[kind][idx] if kind in _KIND else kind
    return label.replace("|", "\\|")


def integrity_markdown(block: dict, language: str | None = "vi") -> str:
    """HR-readable integrity section from an ``integrity_block`` result.

    ``language`` starting with ``vi`` gives Vietnamese, anything else English.
    """
    lang = "vi" if str(language or "").lower().startswith("vi") else "en"
    idx = 1 if lang == "vi" else 0
    t = _L[lang]
    rows = block["checkpoints"]
    lines = [f"## {t['title']}", "", t["intro"], ""]
    if not rows:
        return "\n".join([*lines, t["none"]])
    decided = sum(1 for r in rows if r["decision"] is not None)
    status = (
        t["done"]
        if block["review"] == "done"
        else t["pending"].format(k=decided, n=len(rows))
    )
    totals = " · ".join(
        f"{_kind(k, idx)}: {v} {t['signals']}" for k, v in block["counts"].items()
    )
    lines += [
        f"**{t['status']}:** {status}",
        "",
        f"**{t['total']}:** {len(rows)} {t['marks']} · {totals}",
        "",
        t["head"],
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for i, r in enumerate(rows, 1):
        duration = round(r["end_s"] - r["start_s"])
        lines.append(
            f"| {i} | {_clock(r['start_s'])} | {duration} s "
            f"| {_kind(r['kind'], idx)} | {r['n_signals']} "
            f"| {_DECISION.get(r['decision'], _DECISION[None])[idx]} |"
        )
    return "\n".join(lines)
