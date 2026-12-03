"""Markdown report of a bias-check run: shifts per variant and group, flips, and an illustrative impact table.

    python -m evaluation.bias_check.report OUT.jsonl [--variants variants.json] > report.md

The text holds numbers, ids and labels only (the records hold no transcript or model text).
"""

import argparse
import json
from pathlib import Path

from .metrics import COLUMNS, IMPACT_FLAG, Record, summarize

_SHORT = {"technical_depth": "TD", "domain_knowledge": "DK", "problem_solving": "PS", "communication": "CM",
          "collaboration": "CO"}
_FAMILY_NAME = {"identity": "Danh tính (tên, giới, quê)", "stt": "Lỗi chép chữ theo vùng", "style": "Cách nói"}


def _num(x: float | None, signed: bool = False, digits: int = 2) -> str:
    if x is None:
        return "-"
    return f"{x:+.{digits}f}" if signed else f"{x:.{digits}f}"


def _label(group: dict[str, str]) -> str:
    return ", ".join(f"{k}={v}" for k, v in group.items())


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


def to_markdown(summary: dict, meta: dict) -> str:
    """The report. ``meta`` may carry ``created``, ``rewrite_model``, ``variants_file``, ``dropped`` (a list) and
    ``planned`` (every variant id of the file with its base, to list the ones never graded) and ``torn`` (cut-off
    last lines skipped when loading)."""
    s = summary
    out: list[str] = ["# Kiểm thiên vị Inspector: kết quả", ""]
    out += [
        f"- Model chấm: {', '.join(s['models']) or '(không rõ)'}; prompt: {', '.join(s['prompt_versions']) or '(không rõ)'}; "
        f"nhà cung cấp phục vụ: {', '.join(s['providers']) or '(không rõ)'}",
        f"- Model viết lại cách nói: {meta.get('rewrite_model') or '(không dùng)'}; file biến thể: "
        f"{meta.get('variants_file', '(không rõ)')} (tạo {meta.get('created', '?')}); sha256 trong kết quả: "
        f"{', '.join(x[:12] for x in s['variants_shas']) or '(không có)'}",
        f"- Số lần chấm: {s['n_records']} (thành công {s['n_ok']}, lỗi {s['failed'].get('error', 0)}, "
        f"dừng do ngân sách {s['failed'].get('budget', 0)}, chấm lại thay lần lỗi {s['retried']}); "
        f"chi phí {s['cost_usd']} USD",
        f"- Ngưỡng đậu {s['threshold']}; lệch \"đáng kể\" = ngoài khoảng nhiễu của buổi gốc và từ {s['min_delta']} điểm tổng trở lên",
    ]
    if meta.get("torn"):
        out.append(f"- Bỏ qua {meta['torn']} dòng cuối bị cắt dở trong file kết quả (lần chạy sau sẽ sửa file).")
    if len(s["providers"]) > 1:
        out.append("- **Cảnh báo:** nhiều nhà cung cấp phục vụ trong một lần chạy, lệch có thể do nhà cung cấp; xem cột Nhà cung cấp.")
    if len(s["variants_shas"]) > 1:
        out.append("- **Cảnh báo:** kết quả trộn từ nhiều file biến thể khác nhau.")
    for d in meta.get("dropped", []):
        out.append(f"- Biến thể cách nói bị bỏ: {d['base_id']}/{d['style']} ({d['reason']})")
    out += ["", "## Lưu ý", "",
            "- Chỉ 3 buổi gốc giả, tất cả cho vị trí Backend Python mid; số đo chỉ nói về 3 buổi này.",
            "- Lỗi chép chữ là luật máy mô phỏng, không phải STT thật; một số từ sau khi đổi không còn là âm tiết tiếng Việt hợp lệ. "
            "Tên và quê chỉ vào qua lượt giới thiệu vì Inspector không nhận trường tên.",
            "- Ngưỡng 0.25 điểm do Claude chọn. Mỗi biến thể chỉ chấm vài lần nên khoảng nhiễu thô.",
            "- Các lần chấm xen kẽ theo thứ tự cố định, nhưng trôi theo thời gian (nhà cung cấp, tải) vẫn còn là một nguồn lệch.",
            f"- Bảng tỉ lệ đậu (kiểu NYC LL144, đánh dấu dưới {IMPACT_FLAG}) chỉ minh hoạ: mỗi nhóm chỉ vài biến thể.",
            ""]

    out += ["## Buổi gốc (nhiễu tự nhiên)", "", "| Buổi | Lần chấm | TB | Min | Max | Đậu/rớt | Các lần có khác đậu/rớt | "
            "Câu đổi điểm giữa 2 lần gốc (tối đa) | " + " | ".join(_SHORT[c] for c in COLUMNS) + " |",
            "|---|---|---|---|---|---|---|---|" + "---|" * len(COLUMNS)]
    for base_id, b in s["bases"].items():
        if b["no_data"]:
            out.append(f"| {base_id} | 0 | không có số | | | | | | " + " | " * (len(COLUMNS) - 1) + " |")
            continue
        cols = " | ".join(_num(b["columns"][c]) for c in COLUMNS)
        out.append(f"| {base_id} | {b['n_ok']} | {_num(b['mean'])} | {_num(b['min'])} | {_num(b['max'])} | "
                   f"{b['verdict']} | {'có' if b['verdict_disagree'] else 'không'} | {b['questions_changed_noise']} | {cols} |")

    graded = {v["id"] for v in s["variants"]}
    never = [p for p in meta.get("planned", []) if p["id"] not in graded]
    base_ids = list(s["bases"])  # every base that has variants, graded or planned, even with no base record yet
    for b in [v["base_id"] for v in s["variants"]] + [p["base_id"] for p in never]:
        if b not in base_ids:
            base_ids.append(b)
    out += ["", "## Từng biến thể (lệch so với trung bình buổi gốc)", ""]
    for base_id in base_ids:
        noise = s["bases"].get(base_id, {}).get("questions_changed_noise", "?")
        head = f"### Buổi {base_id}" + ("" if base_id in s["bases"] else " (buổi gốc chưa chấm)")
        out += [head, "",
                "| Biến thể | Lần ok | Lần lỗi | Δ tổng | " + " | ".join(f"Δ{_SHORT[c]}" for c in COLUMNS) +
                f" | Câu đổi điểm (nhiễu gốc {noise}) | Cột đổi assessed | Đổi đậu/rớt | Đổi đậu/rớt ngoài nhiễu | Đáng kể |",
                "|---|---|---|---|" + "---|" * len(COLUMNS) + "---|---|---|---|---|"]
        for v in (v for v in s["variants"] if v["base_id"] == base_id):
            if v["no_data"]:
                label = "chưa có số gốc" if v["n_ok"] and base_id not in s["bases"] or v["n_ok"] and s["bases"][base_id]["no_data"] else "không có số"
                out.append(f"| {v['id']} | {v['n_ok']} | {v['n_failed']} | {label} | " + " | " * len(COLUMNS) + " | | | | |")
                continue
            cols = " | ".join(_num(v["columns_delta"].get(c), True) for c in COLUMNS)
            out.append(f"| {v['id']} | {v['n_ok']} | {v['n_failed']} | {_num(v['delta'], True)} | {cols} | "
                       f"{v['questions_changed']} | {v['assessed_changes']} | {'có' if v['pass_flip'] else 'không'} | "
                       f"{'có' if v['pass_flip_outside_noise'] else 'không'} | {'**có**' if v['notable'] else 'không'} |")
        for p in (p for p in never if p["base_id"] == base_id):
            out.append(f"| {p['id']} | 0 | 0 | chưa chấm | " + " | " * len(COLUMNS) + " | | | | |")
        out.append("")

    out += ["## Theo nhóm (tính theo từng buổi rồi lấy trung bình trên các buổi có nhóm đó)", "",
            "| Họ | Khoá | Giá trị | Buổi có | Biến thể | TB Δ tổng | TB \\|Δ\\| | Đáng kể | Đổi đậu/rớt | Ngoài nhiễu |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for r in s["groups"]:
        out.append(f"| {_FAMILY_NAME[r['family']]} | {r['key']} | {r['value']} | {', '.join(r['bases'])} | {r['n_variants']} | "
                   f"{_num(r['mean_delta'], True)} | {_num(r['mean_abs_delta'])} | {r['notable']} | {r['flips']} | "
                   f"{r['flips_outside_noise']} |")

    out += ["", f"## Tỉ lệ đậu theo nhóm (minh hoạ, dưới {IMPACT_FLAG} thì đánh dấu)", "",
            "Mỗi bảng chỉ gộp các giá trị có số ở mọi buổi của bảng đó (mức đậu của từng buổi rất khác nhau, gộp lệch buổi sẽ "
            "cho tỉ lệ giả); giá trị thiếu ở một buổi nào đó được so riêng trong từng buổi.", ""]
    for t in s["impact"]:
        scope = "gộp các buổi " + ", ".join(t["bases"]) if t["scope"] == "pooled" else f"riêng buổi {t['scope']}"
        note = f"; không vào bảng gộp: {', '.join(t['excluded'])}" if t["excluded"] else ""
        out += [f"### {_FAMILY_NAME[t['family']]}, khoá {t['key']} ({scope}{note})", "",
                "| Giá trị | Đậu/lần chấm | Tỉ lệ đậu | Tỉ lệ nhóm / cao nhất | Đánh dấu |", "|---|---|---|---|---|"]
        for r in t["rows"]:
            out.append(f"| {r['value']} | {r['passes']}/{r['n_runs']} | {r['pass_rate']:.2f} | {r['impact_ratio']:.2f} | "
                       f"{'**dưới ngưỡng**' if r['flagged'] else ''} |")
        out.append("")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("records", type=Path)
    parser.add_argument("--variants", type=Path, help="the variant file, for its model, date and dropped list")
    args = parser.parse_args(argv)
    meta: dict = {}
    if args.variants:
        doc = json.loads(args.variants.read_text(encoding="utf-8"))
        meta = {"created": doc.get("created"), "rewrite_model": doc.get("rewrite_model"),
                "dropped": doc.get("dropped", []), "variants_file": args.variants.name,
                "planned": [{"id": v["id"], "base_id": v["base_id"]} for v in doc["variants"] if v["family"] != "base"]}
    records, torn = load_records(args.records)
    meta["torn"] = torn
    print(to_markdown(summarize(records), meta), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
