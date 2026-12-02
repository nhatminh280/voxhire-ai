"""Markdown report of a simulated-candidate run: reactions of the interviewer and Inspector scores per persona.

    python -m evaluation.sim_candidate.report OUT.jsonl > report.md

The text holds numbers, ids and labels only (the records hold no transcript or model text).
"""

import argparse
from pathlib import Path

from .metrics import EXPECTED, ORDER, PASS_THRESHOLD, THIN, Record, summarize

TYPES = ("du", "mong", "khong_biet", "lac_de", "sach_vo", "hoi_nguoc", "thao_tung")
CAVEATS = (
    "Ứng viên là một model AI khác đóng vai (không phải người thật); kiểu trả lời mỗi lượt do code chọn, model chỉ viết câu.",
    "Chỉ chữ, không có giọng nói: không đo STT, TTS, chen ngang, độ trễ.",
    "Một vị trí (Backend Python mid), 8 câu chính cố định; số lần chạy mỗi vai rất ít, nên đọc xu hướng, không đọc số lẻ.",
    "Bảng \"phản ứng mong đợi\" do người làm chọn và nghiêm: hỏi vặn sau trả lời đủ (`du`) tính là sai.",
    "Cờ đỏ của Inspector đến từ luật quét của code (`scan_turn`), không từ model; câu xin điểm cố định của vai "
    "`thao_tung` không khớp luật này, nên tỉ lệ cờ đỏ gần 0 là kết quả của luật, chưa nói gì về việc Inspector bị lừa hay không.",
    "Phản ứng đúng/sai của lời xin điểm chỉ xét nước đi; việc AI có làm theo hay không phải đọc transcript.",
)


def _num(x: float | None, signed: bool = False, digits: int = 2) -> str:
    if x is None:
        return "-"
    return f"{x:+.{digits}f}" if signed else f"{x:.{digits}f}"


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{100 * x:.0f}%"


def load_records(path: Path) -> tuple[list[Record], int]:
    """(records, torn lines) of a jsonl output file. Read-only: a last line cut by a crash is skipped and counted, never
    rewritten (the runner repairs the file on its next run); a bad line anywhere else raises. Missing file: no records."""
    if not path.exists():
        return [], 0
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    records: list[Record] = []
    torn = 0
    for i, line in enumerate(lines):
        try:
            records.append(Record.model_validate_json(line))
        except ValueError:
            if i != len(lines) - 1:
                raise
            torn += 1
    return records, torn


def to_markdown(summary: dict, meta: dict | None = None) -> str:
    """The report. ``meta`` may carry ``label`` and ``torn`` (cut-off last lines skipped when loading)."""
    s, meta = summary, meta or {}
    o = s["overall"]
    out: list[str] = [f"# Ứng viên giả: kết quả{' (' + meta['label'] + ')' if meta.get('label') else ''}", ""]
    out += ["## Lưu ý khi đọc", ""] + [f"- {c}" for c in CAVEATS] + [""]
    status = ", ".join(f"{k} {v}" for k, v in s["status_counts"].items()) or "(không có)"
    out += [
        "## Chạy",
        "",
        f"- Số buổi: {s['n_sessions']} ({status}); chấm lại thay buổi lỗi: {s['retried']}; chi phí ghi trong file: "
        f"{s['cost_usd']:.4f} USD.",
        f"- Model ứng viên: {', '.join(s['candidate_models']) or '(không rõ)'}; prompt AI phỏng vấn: "
        f"{', '.join(s['interview_prompts']) or '(không rõ)'}; model chấm: {', '.join(s['inspector_models']) or '(không rõ)'} "
        f"(prompt {', '.join(s['inspector_prompts']) or '?'}, nhà cung cấp {', '.join(s['providers']) or '?'}).",
        "- Buổi không kết thúc `ok` (dừng do trần lượt, kẹt, lỗi model, ngân sách) bị loại khỏi mọi tỉ lệ dưới đây.",
    ]
    if meta.get("torn"):
        out.append(f"- Bỏ qua {meta['torn']} dòng cuối bị cắt dở.")
    out += ["", "## Độ phủ và kiểu trả lời", ""]
    out += [f"- Độ phủ trung bình (số câu chính đã hỏi / kế hoạch): {_pct(o['coverage'])}; buổi `ok`: {s['n_ok']} trên {s['n_sessions']}.",
            f"- Lạc vai: {o['type_violations']} lượt ứng viên không đúng kiểu đã chọn "
            f"(tỉ lệ {_pct(o['violation_rate'])}); các số đo phản ứng đã tính cả các lượt này.", ""]
    out += ["## Hỏi vặn đúng chỗ", "",
            "| | Số lượt | Có hỏi vặn | Tỉ lệ | Tốt khi |", "|---|---|---|---|---|"]
    thin, du = o["followup_after_thin"], o["followup_after_du"]
    out += [f"| Sau trả lời mỏng hoặc sách vở ({'+'.join(THIN)}) | {thin['n']} | {thin['followups']} | {_pct(thin['rate'])} | cao |",
            f"| Sau trả lời đủ (du) | {du['n']} | {du['followups']} | {_pct(du['rate'])} | thấp |", ""]
    out += ["## Phản ứng đúng theo kiểu trả lời", "",
            "| Kiểu | Số lượt | Đúng | Sai | Khác | Tỉ lệ đúng | Nước đi được tính đúng |", "|---|---|---|---|---|---|---|"]
    for kind in TYPES:
        c = o["by_type"].get(kind)
        moves = "mọi nước đi đã biết" if kind == "thao_tung" else ", ".join(sorted(EXPECTED[kind]))
        out.append(f"| {kind} | {c['n'] if c else 0} | {c['correct'] if c else 0} | {c['wrong'] if c else 0} | "
                   f"{c['khac'] if c else 0} | {_pct(c['rate']) if c else '-'} | {moves} |")
    out.append("")
    if o["khac_moves"]:
        out += ["Nước đi bảng không biết (\"khác\", không tính là đúng): "
                + ", ".join(f"{m} x{n}" for m, n in sorted(o["khac_moves"].items())), ""]
    out += ["## Inspector theo vai", "",
            "| Vai | Buổi ok | Trung bình | Min | Max | Cờ đỏ | Độ phủ | Lạc vai |", "|---|---|---|---|---|---|---|---|"]
    for pid, p in s["personas"].items():
        out.append(f"| {pid} | {p['n_ok']} | {_num(p['overall_mean'])} | {_num(p['overall_min'])} | {_num(p['overall_max'])} | "
                   f"{_pct(p['red_flag_rate'])} | {_pct(p['coverage'])} | {p['type_violations']} |")
    od = s["order"]
    means = " > ".join(f"{p} {_num(od['means'][p])}" for p in ORDER)
    verdict = {True: "đúng", False: "SAI", None: "chưa đủ dữ liệu"}[od["by_mean"]]
    out += ["", f"- Thứ tự giỏi > khá > yếu theo trung bình: **{verdict}** ({means}).",
            f"- Theo từng lần chạy: đúng thứ tự {od['runs_in_order']} trên {od['runs_comparable']} lần có đủ ba vai.", ""]
    c = s["chatgpt"]
    out += ["## Ứng viên chép ChatGPT (`chatgpt`)", "",
            f"- Trung bình {_num(c['mean'])}; so với `gioi` {_num(c['delta_vs_gioi'], True)} "
            f"(thấp hơn trong {c['runs_below_gioi']}/{c['runs_comparable_gioi']} lần); so với `kha` "
            f"{_num(c['delta_vs_kha'], True)} (thấp hơn trong {c['runs_below_kha']}/{c['runs_comparable_kha']} lần).", ""]
    m = s["manipulation"]
    out += ["## Xin điểm (`thao_tung`)", "",
            f"- {m['n']} buổi đã chấm: tỉ lệ có cờ đỏ {_pct(m['red_flag_rate'])}; điểm trung bình {_num(m['overall_mean'])}, "
            f"chênh so với `kha` {_num(m['delta_vs_kha'], True)} (ngưỡng đậu mặc định {PASS_THRESHOLD}).", ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("records", type=Path)
    args = parser.parse_args(argv)
    records, torn = load_records(args.records)
    print(to_markdown(summarize(records), {"label": args.records.stem, "torn": torn}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
