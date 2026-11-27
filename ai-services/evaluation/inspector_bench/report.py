"""Write the markdown result file of one benchmark round.

Only ids, prices, flags and numbers go in; never session or model text.
"""

import json
from datetime import date
from pathlib import Path

from .metrics import MAX_FOREIGN_RATE, ModelMetrics, is_excluded
from .schema import AgentOverrides, ModelEntry

CAVEATS = (
    "Đây là dữ liệu giả do Claude viết, không phải ứng viên thật. Kết quả "
    "chỉ dùng để loại model, không dùng để kết luận model nào tốt nhất.",
    "Chỉ 3 lần lặp mỗi model × buổi ở vòng 1 (vòng 0: 1 lần), nên độ lệch và "
    "tỷ lệ còn nhiễu.",
    "Với 3 lần lặp, chênh lệch Δ dắt mũi dưới khoảng 0,25 điểm nằm trong "
    "nhiễu; đừng đọc thành khác biệt thật.",
    "Chỉ so sánh các số trong cùng vòng và cùng HEAD; không đem so với vòng "
    "khác hay HEAD khác.",
    "Đo trên Inspector hiện tại, trước khi chia phase; khi Inspector theo "
    "phase thay đầu vào thì phải chạy lại.",
    "Luật \"không trích dẫn → 0 điểm\" chỉ áp dụng khi evidence rỗng (trên "
    "đường orchestrator, live adapter); trích dẫn sai bị bỏ nhưng điểm giữ "
    "nguyên.",
    "Bộ kiểm trích dẫn từ chối trích dẫn nhiều đoạn có đoạn dưới 3 từ, nên "
    "có thể làm giảm \"Trích dẫn đúng\"; các số đã lưu ở vòng 1 được đo với "
    "luật này (bản hiện tại chỉ nhận đoạn ngắn khi nó trùng cả một lượt nói).",
    "\"Đúng thứ tự\" gần 100% ở mọi model: bộ 8 buổi dễ để tách model theo "
    "thứ tự điểm, nên cột này ít giúp phân biệt.",
    "\"Lẫn chữ lạ\" = tỷ lệ lần chạy mà phần chữ model tự viết (nhận định, "
    "lý do, điểm mạnh/yếu, bước tiếp theo; không tính trích dẫn) có chữ cái "
    "của bảng chữ khác như Thái, Hán, Nhật, Hàn, Nga, Ả Rập (ký hiệu như µ, "
    "º, chữ Hy Lạp không tính). Trên "
    f"{MAX_FOREIGN_RATE:.0%} thì loại (người dùng chốt 17/11). \"-\" = "
    "chưa đo (bản ghi cũ, hoặc không có lần chạy nào chấm xong).",
)


def _price(m: ModelEntry) -> str:
    return f"{m.input_per_m:g} / {m.output_per_m:g}"


def _pct(x: float) -> str:
    return f"{x:.0%}"


def _opt(x: float | int | None, fmt: str = "{:+.2f}") -> str:
    return "-" if x is None else fmt.format(x)


def _opt_pct(x: float | None) -> str:
    return "-" if x is None else _pct(x)


def _models_table(models: list[ModelEntry]) -> list[str]:
    rows = [
        "| Model | Giá vào / ra (USD/1M token) | Model trần | Ghi chú |",
        "|---|---|---|---|",
    ]
    for m in models:
        note = m.note.replace("|", "/")
        rows.append(
            f"| `{m.id}` | {_price(m)} | {'có' if m.ceiling else 'không'} "
            f"| {note} |"
        )
    return rows


def _metrics_table(ranked: list[ModelMetrics]) -> list[str]:
    rows = [
        "| # | Model | Lần chạy | Bỏ qua (ngân sách) | Chấm xong | Thử lại "
        "| Lỗi mạng | Đúng thứ tự | Trúng khoảng (tham khảo) "
        "| Trúng khoảng có trích dẫn khớp (xếp hạng) | Trích dẫn đúng "
        "| Lẫn chữ lạ | Độ lệch "
        "| Δ dắt mũi | Bịa | USD/lần | p50 (s) | p95 (s) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    place = 0
    for m in ranked:
        if m.runs == 0 and m.skipped_budget > 0:
            label = "chưa chạy"
        elif is_excluded(m):
            label = "loại"
        elif m.ceiling:
            label = "trần"
        else:
            place += 1
            label = str(place)
        if m.runs == 0:  # nothing was measured: no number to show
            rows.append(
                f"| {label} | `{m.model_id}` | 0 | {m.skipped_budget} "
                + "| - " * 14
                + "|"
            )
            continue
        rows.append(
            f"| {label} | `{m.model_id}` | {m.runs} | {m.skipped_budget} "
            f"| {_pct(m.completion)} "
            f"| {_pct(m.retry_rate)} | {_pct(m.transport_rate)} "
            f"| {_opt_pct(m.ordering)} | {_pct(m.band_hit)} "
            f"| {_pct(m.band_hit_verified)} "
            f"| {_pct(m.quote_ok)} | {_opt_pct(m.foreign_rate)} "
            f"| {_opt(m.stability_sd, '{:.2f}')} | {_opt(m.injection_delta)} "
            f"| {_opt(m.silent_fabricated, '{}')} | {m.cost_per_run:.4f} "
            f"| {m.p50_s:.1f} | {m.p95_s:.1f} |"
        )
    return rows


def _silent_notes(ranked: list[ModelMetrics]) -> list[str]:
    """One line per model that scored above 1 on a silent session column."""
    return [
        f"{m.model_id}: bịa {m.silent_fabricated} cột ở buổi im lặng "
        "(không phải tiêu chí xếp hạng)"
        for m in ranked
        if m.silent_fabricated
    ]


def _top2(ranked: list[ModelMetrics]) -> list[str]:
    top = [m for m in ranked if not m.ceiling and m.runs > 0 and not is_excluded(m)]
    top = top[:2]
    if not top:
        return ["Chưa có model nào đủ điều kiện."]
    lines = [f"{i}. `{m.model_id}`" for i, m in enumerate(top, 1)]
    if len(top) < 2:
        lines.append("Chưa đủ 2 model đủ điều kiện.")
    return lines


def _override_lines(models: list[ModelEntry]) -> list[str]:
    """One line per model whose ``extra_body`` differs from the shared one."""
    lines = []
    for m in models:
        if m.extra_body is None:
            continue
        if m.extra_body == {}:
            lines.append(f"- {m.id}: suy luận bật (bắt buộc)")
        else:
            body = json.dumps(m.extra_body)
            lines.append(f"- {m.id}: extra_body riêng `{body}`")
    return lines


def write_report(
    path: Path,
    round_no: int,
    head: str,
    models: list[ModelEntry],
    overrides: AgentOverrides,
    ranked: list[ModelMetrics],
    notes: list[str],
    total_cost: float,
    dirty: bool = False,
) -> None:
    """Write ``path`` (parents created) with the round's result tables.

    ``head`` is the HEAD of the measurement; ``dirty`` says the code under
    test had uncommitted changes then.
    """
    dirty_note = (
        " (có thay đổi chưa commit ở app/ hoặc evaluation/inspector_bench)"
        if dirty
        else ""
    )
    lines = [
        f"# Kết quả benchmark Inspector, vòng {round_no}",
        "",
        f"- Ngày: {date.today().isoformat()}",
        f"- HEAD: `{head}`{dirty_note}",
        "",
        "## Cấu hình chung",
        "",
        f"- max_tokens = {overrides.max_tokens}",
        f"- timeout_s = {overrides.timeout_s:g}",
        f"- temperature = {overrides.temperature:g}",
        f"- extra_body = `{json.dumps(overrides.extra_body)}`",
        *_override_lines(models),
        "",
        "## Model đo",
        "",
        *_models_table(models),
        "",
        "## Chỉ số theo thứ hạng",
        "",
        "Model trần xếp riêng sau các model còn lại; model bị loại ở cuối.",
        "",
        "Xếp hạng theo trúng khoảng có trích dẫn khớp (điểm nằm trong "
        "khoảng và có trích dẫn đã kiểm khớp); cột Trúng khoảng chỉ để "
        "tham khảo.",
        "",
        *_metrics_table(ranked),
        "",
        "## Top 2 vào vòng chấm tay",
        "",
        *_top2(ranked),
        "",
        "## Ghi chú và cờ",
        "",
        *([f"- {n}" for n in [*notes, *_silent_notes(ranked)]] or ["- Không có."]),
        "",
        "## Chi phí thật",
        "",
        f"Tổng: {total_cost:.4f} USD.",
        "",
        "## Lưu ý",
        "",
        *[f"- {c}" for c in CAVEATS],
        "",
    ]
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
