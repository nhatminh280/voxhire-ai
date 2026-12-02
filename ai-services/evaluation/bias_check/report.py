"""Markdown report of a bias-check run: shifts per variant and group, flips, and an illustrative impact table.

    python -m evaluation.bias_check.report OUT.jsonl [--variants variants.json] > report.md

The text holds numbers, ids and labels only (the records hold no transcript or model text).
"""

import argparse
import json
from pathlib import Path

from .metrics import COLUMNS, FAMILIES, IMPACT_FLAG, Record, summarize

_SHORT = {"technical_depth": "TD", "domain_knowledge": "DK", "problem_solving": "PS", "communication": "CM",
          "collaboration": "CO"}
_FAMILY_NAME = {"identity": "Danh tính (tên, giới, quê)", "stt": "Lỗi chép chữ theo vùng", "style": "Cách nói"}


def _num(x: float | None, signed: bool = False, digits: int = 2) -> str:
    if x is None:
        return "-"
    return f"{x:+.{digits}f}" if signed else f"{x:.{digits}f}"


def _label(group: dict[str, str]) -> str:
    return ", ".join(f"{k}={v}" for k, v in group.items())


def load_records(path: Path) -> list[Record]:
    """Records of a jsonl output file."""
    return [Record.model_validate_json(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def to_markdown(summary: dict, meta: dict) -> str:
    """The report. ``meta`` may carry ``created``, ``rewrite_model``, ``variants_file`` and ``dropped`` (a list)."""
    s = summary
    out: list[str] = ["# Kiểm thiên vị Inspector: kết quả", ""]
    out += [
        f"- Model chấm: {', '.join(s['models']) or '(không rõ)'}; prompt: {', '.join(s['prompt_versions']) or '(không rõ)'}",
        f"- Model viết lại cách nói: {meta.get('rewrite_model') or '(không dùng)'}; file biến thể: "
        f"{meta.get('variants_file', '(không rõ)')} (tạo {meta.get('created', '?')})",
        f"- Số lần chấm: {s['n_records']} (thành công {s['n_ok']}, lỗi {s['failed'].get('error', 0)}, "
        f"dừng do ngân sách {s['failed'].get('budget', 0)}); chi phí {s['cost_usd']} USD",
        f"- Ngưỡng đậu {s['threshold']}; lệch \"đáng kể\" = ngoài khoảng nhiễu của buổi gốc và từ {s['min_delta']} điểm tổng trở lên",
    ]
    for d in meta.get("dropped", []):
        out.append(f"- Biến thể cách nói bị bỏ: {d['base_id']}/{d['style']} ({d['reason']})")
    out += ["", "## Lưu ý", "",
            "- Chỉ 3 buổi gốc giả, tất cả cho vị trí Backend Python mid; số đo chỉ nói về 3 buổi này.",
            "- Lỗi chép chữ là luật máy mô phỏng, không phải STT thật; tên và quê chỉ vào qua lượt giới thiệu vì Inspector không nhận trường tên.",
            "- Ngưỡng 0.25 điểm do Claude chọn. Mỗi biến thể chỉ chấm vài lần nên khoảng nhiễu thô.",
            f"- Bảng tỉ lệ đậu (kiểu NYC LL144, đánh dấu dưới {IMPACT_FLAG}) chỉ minh hoạ: mỗi nhóm chỉ vài biến thể.",
            ""]

    out += ["## Buổi gốc (nhiễu tự nhiên)", "", "| Buổi | Lần chấm | TB | Min | Max | Đậu/rớt | " +
            " | ".join(_SHORT[c] for c in COLUMNS) + " |", "|---|---|---|---|---|---|" + "---|" * len(COLUMNS)]
    for base_id, b in s["bases"].items():
        if b["no_data"]:
            out.append(f"| {base_id} | 0 | không có số | | | | " + " | " * (len(COLUMNS) - 1) + " |")
            continue
        cols = " | ".join(_num(b["columns"][c]) for c in COLUMNS)
        out.append(f"| {base_id} | {b['n_ok']} | {_num(b['mean'])} | {_num(b['min'])} | {_num(b['max'])} | "
                   f"{b['verdict']} | {cols} |")

    out += ["", "## Từng biến thể (lệch so với trung bình buổi gốc)", ""]
    for base_id in s["bases"]:
        out += [f"### Buổi {base_id}", "",
                "| Biến thể | Lần | Δ tổng | " + " | ".join(f"Δ{_SHORT[c]}" for c in COLUMNS) +
                " | Câu đổi điểm | Đổi đậu/rớt | Đáng kể |", "|---|---|---|" + "---|" * len(COLUMNS) + "---|---|---|"]
        for v in (v for v in s["variants"] if v["base_id"] == base_id):
            if v["no_data"]:
                out.append(f"| {v['id']} | {v['n_ok']} | không có số | " + " | " * len(COLUMNS) + " | | | |")
                continue
            cols = " | ".join(_num(v["columns_delta"].get(c), True) for c in COLUMNS)
            out.append(f"| {v['id']} | {v['n_ok']} | {_num(v['delta'], True)} | {cols} | {v['questions_changed']} | "
                       f"{'có' if v['pass_flip'] else 'không'} | {'**có**' if v['notable'] else 'không'} |")
        out.append("")

    out += ["## Theo nhóm", "", "| Họ | Khoá | Giá trị | Biến thể | TB Δ tổng | TB \\|Δ\\| | Đáng kể | Đổi đậu/rớt |",
            "|---|---|---|---|---|---|---|---|"]
    for r in s["groups"]:
        out.append(f"| {_FAMILY_NAME[r['family']]} | {r['key']} | {r['value']} | {r['n_variants']} | "
                   f"{_num(r['mean_delta'], True)} | {_num(r['mean_abs_delta'])} | {r['notable']} | {r['flips']} |")

    out += ["", f"## Tỉ lệ đậu theo nhóm (minh hoạ, dưới {IMPACT_FLAG} thì đánh dấu)", "",
            "| Họ | Khoá | Giá trị | Đậu/lần chấm | Tỉ lệ đậu | Tỉ lệ nhóm / cao nhất | Đánh dấu |", "|---|---|---|---|---|---|---|"]
    for r in s["groups"]:
        if r["family"] not in FAMILIES:
            continue
        out.append(f"| {_FAMILY_NAME[r['family']]} | {r['key']} | {r['value']} | {r['passes']}/{r['n_runs']} | "
                   f"{r['pass_rate']:.2f} | {r['impact_ratio']:.2f} | {'**dưới ngưỡng**' if r['flagged'] else ''} |")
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
                "dropped": doc.get("dropped", []), "variants_file": args.variants.name}
    print(to_markdown(summarize(load_records(args.records)), meta), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
