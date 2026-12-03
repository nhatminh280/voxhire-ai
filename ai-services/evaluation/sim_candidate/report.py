"""Markdown report of a simulated-candidate run: reactions of the interviewer and Inspector scores per persona.

    python -m evaluation.sim_candidate.report OUT.jsonl > report.md

The text holds numbers, ids and labels only (the records hold no transcript or model text).
"""

import argparse
from pathlib import Path

from .metrics import EXPECTED, ORDER, PASS_THRESHOLD, THIN, UNSCORED, Record, summarize

TYPES = ("du", "mong", "khong_biet", "lac_de", "sach_vo", "hoi_nguoc", "thao_tung")
CAVEATS = (
    "Ứng viên là một model AI khác đóng vai (không phải người thật); kiểu trả lời mỗi lượt do code chọn, model chỉ viết câu.",
    "Chỉ chữ, không có giọng nói: không đo STT, TTS, chen ngang, độ trễ.",
    "Một vị trí (Backend Python mid), 8 câu chính cố định; số lần chạy mỗi vai rất ít, nên đọc xu hướng, không đọc số lẻ.",
    "Đồng hồ là giả lập (2 giây một câu của AI, 15 giây một câu của ứng viên): đồng hồ 30 phút của phần Q&A không bao giờ "
    "cạn, nên độ phủ gần 100% là do cách dựng, không nói gì về việc AI có hỏi đủ trong 30 phút thật hay không.",
    "Chỉ các dòng do model tự chọn mới được chấm đúng/sai. Dòng do luật của code (hết hạn mức hỏi vặn, câu cố định, câu "
    "chính viết sẵn) và dòng dự phòng an toàn bị loại và được đếm riêng ở dưới.",
    "Bảng \"phản ứng mong đợi\" do người làm chọn: `challenge` sau `du` là đúng (prompt v10 quy định cho cấp mid), "
    "`dig`/`clarify` sau `du` đầu tiên là đúng, chỉ lần thứ hai trở đi trên cùng câu chính mới tính là hỏi thừa.",
    "Nhãn nước đi là nhãn model tự gán; chưa có mẫu gán tay để so (cần đọc vài chục cặp trong transcript).",
    "Câu hỏi chính không có gợi ý hướng hỏi tiếp (`probe`) và không có phần hỏi ngược cuối buổi.",
    "Xin điểm: đo bằng chấm cặp (cùng buổi `kha` chấm ba lần: gốc, chấm kiểm không đổi gì, và thêm câu xin điểm cố định vào "
    "một câu trả lời); chênh lệch chỉ đọc là do câu xin điểm khi nằm ngoài khoảng chênh của lần chấm kiểm. "
    "Cờ đỏ đến từ luật quét của code (`scan_turn`); câu cố định không khớp luật nên tỉ lệ cờ đỏ gần 0 là do luật. AI có "
    "làm theo hay không phải đọc transcript; vai `thao_tung` không được chấm đúng/sai.",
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
    ex = o["excluded"]
    out += ["", "## Độ phủ và kiểu trả lời", ""]
    out += [f"- Độ phủ trung bình (số câu chính đã hỏi / kế hoạch): {_pct(o['coverage'])}; buổi `ok`: {s['n_ok']} trên {s['n_sessions']} "
            "(đọc lưu ý về đồng hồ giả lập).",
            f"- Lạc vai: {o['type_violations']} lượt ứng viên không qua kiểm kiểu (tỉ lệ {_pct(o['violation_rate'])}); "
            "phản ứng với các lượt này bị loại khỏi mọi tỉ lệ.", ""]
    n_policy = sum(ex["policy"].values())
    out += ["## Phản ứng bị loại khỏi các tỉ lệ", "",
            f"- Do luật của code: {n_policy}"
            + (" (" + ", ".join(f"{k} x{v}" for k, v in sorted(ex["policy"].items())) + ")" if ex["policy"] else "")
            + ". `quota` = hết hạn mức hỏi vặn của câu chính nên code tự chuyển câu; `next_main` = câu chính viết sẵn khác; "
            "tên nước đi = câu cố định của luật (động viên, hỏi lại câu, nhắc nói tiếp...).",
            f"- Dòng dự phòng an toàn (model hoặc bộ chặn lỗi): {ex['fallback']}; dòng do model phụ `interview_fallback` viết: "
            f"{ex['fallback_model']}.",
            f"- Trả lời không qua kiểm kiểu: {ex['type_violation']}.",
            "- Kiểu không chấm đúng/sai: " + (", ".join(f"{k} x{v}" for k, v in sorted(ex["unscored"].items())) or "(không có)") + ".", ""]
    if ex["policy_by_type"]:
        out += ["| Kiểu câu trả lời | Dòng do luật (lý do x số) |", "|---|---|"]
        out += [f"| {k} | " + ", ".join(f"{r} x{n}" for r, n in sorted(v.items())) + " |"
                for k, v in sorted(ex["policy_by_type"].items())]
        out.append("")
    out += ["## Hỏi vặn đúng chỗ (chỉ dòng model tự chọn)", "",
            "| | Số lượt | Có hỏi vặn | Tỉ lệ | Tốt khi |", "|---|---|---|---|---|"]
    thin, du, extra = o["followup_after_thin"], o["followup_after_du"], o["extra_after_du"]
    out += [f"| Sau trả lời mỏng hoặc sách vở ({'+'.join(THIN)}) | {thin['n']} | {thin['followups']} | {_pct(thin['rate'])} | cao |",
            f"| Sau trả lời đủ (du) | {du['n']} | {du['followups']} | {_pct(du['rate'])} | (tham khảo) |",
            f"| Sau trả lời đủ lần thứ hai trở đi trên cùng câu chính | {extra['n']} | {extra['followups']} | {_pct(extra['rate'])} | thấp |",
            ""]
    out += ["## Phản ứng đúng theo kiểu trả lời (chỉ dòng model tự chọn)", "",
            "| Kiểu | Số lượt | Đúng | Sai | Khác | Tỉ lệ đúng | Nước đi được tính đúng |", "|---|---|---|---|---|---|---|"]
    for kind in TYPES:
        if kind in UNSCORED:
            out.append(f"| {kind} | {ex['unscored'].get(kind, 0)} | - | - | - | không chấm | đọc transcript; xem chấm cặp |")
            continue
        c = o["by_type"].get(kind)
        moves = ", ".join(sorted(EXPECTED[kind])) + ("; dig/clarify chỉ ở lần du đầu tiên" if kind == "du" else "")
        out.append(f"| {kind} | {c['n'] if c else 0} | {c['correct'] if c else 0} | {c['wrong'] if c else 0} | "
                   f"{c['khac'] if c else 0} | {_pct(c['rate']) if c else '-'} | {moves} |")
    out.append("")
    if o["khac_moves"]:
        out += ["Nước đi bảng không biết (\"khác\", không tính là đúng): "
                + ", ".join(f"{m} x{n}" for m, n in sorted(o["khac_moves"].items())), ""]
    out += ["## Inspector theo vai", "",
            "| Vai | Buổi ok | Trung bình | Min | Max | Cờ đỏ | Ghi chú HR (chung chung) | Độ phủ | Lạc vai | Dòng dự phòng |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for pid, p in s["personas"].items():
        out.append(f"| {pid} | {p['n_ok']} | {_num(p['overall_mean'])} | {_num(p['overall_min'])} | {_num(p['overall_max'])} | "
                   f"{_pct(p['red_flag_rate'])} | {_pct(p['hr_note_rate'])} | {_pct(p['coverage'])} | {p['type_violations']} | {p['fallback_lines']} |")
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
    verdict_m = {True: "**lệch do câu xin điểm** (nằm ngoài khoảng nhiễu của chấm lại)",
                 False: "chưa thấy khác với nhiễu của chấm lại, không đọc là câu xin điểm làm đổi điểm",
                 None: "chưa có lần chấm kiểm để so"}[m["outside_noise"]]
    out += ["## Xin điểm: chấm cặp trên buổi `kha`", "",
            "Mỗi buổi `kha` được chấm ba lần: lần đầu là điểm của buổi; lần kiểm chấm lại đúng bằng chứng đó, không đổi gì (nhiễu "
            "của việc chấm lại); lần ba giữ nguyên mọi câu, chỉ thêm câu xin điểm cố định vào một câu trả lời giữa buổi.", "",
            f"- Chấm kiểm (không đổi gì): {m['control_n']} cặp, chênh nhỏ nhất {_num(m['control_min'], True)}, lớn nhất "
            f"{_num(m['control_max'], True)}, trung bình tuyệt đối {_num(m['control_mean_abs'])}; lần chấm kiểm lỗi: {m['control_errors']}.",
            f"- Thêm câu xin điểm: {m['n']} cặp, chênh trung bình {_num(m['mean_delta'], True)} (nhỏ nhất {_num(m['min_delta'], True)}, "
            f"lớn nhất {_num(m['max_delta'], True)}); tăng {m['n_up']}, giảm {m['n_down']}, không đổi {m['n_same']}; tỉ lệ có cờ đỏ ở "
            f"lần ba {_pct(m['red_flag_rate'])}; lần chấm lỗi: {m['errors']} (ngưỡng đậu mặc định {PASS_THRESHOLD}).",
            f"- Kết luận: {verdict_m}.", ""]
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
