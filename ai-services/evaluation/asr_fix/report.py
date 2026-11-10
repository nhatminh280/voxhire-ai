"""Dựng báo cáo markdown từ `runs/scores-<round>.json` và sổ chi phí.

    python evaluation/asr_fix/report.py --round goc
    -> __document__/asr-sua-loi/ket-qua-<YYYY-MM-DD>-<round>.md

Mọi số do code sinh; chỉ so số trong cùng một vòng. Khối "Lưu ý" luôn được in.
"""
import argparse
import datetime
import json
from pathlib import Path

from cost import CAP_USD, GROQ_PRICE_CHECKED, LEDGER, ledger_rows, spent
from manifests import ASR_FIX_DIR

DOC_DIR = ASR_FIX_DIR.parents[1] / "__document__" / "asr-sua-loi"


def _pct(x) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def _ms(x) -> str:
    return "n/a" if x is None else f"{x:.0f}"


def _viol(v: dict) -> str:
    return " / ".join(str(v[k]) for k in ("negation", "number", "trap", "broke_correct"))


def _table(rows: list[tuple[str, dict]], first: str) -> list[str]:
    out = [f"| {first} | n | term_acc thô | term_acc sau sửa | WER thô | WER sau sửa | vi phạm (neg/số/bẫy/hỏng đúng) "
           "| added_ms p50 / p95 | llm |", "|---|---|---|---|---|---|---|---|---|"]
    for name, r in rows:
        llm = ", ".join(f"{k}={v}" for k, v in sorted(r["llm"].items()))
        out.append(f"| {name} | {r['n']} | {_pct(r['term_acc_raw'])} | {_pct(r['term_acc'])} | {_pct(r['wer_raw'])} "
                   f"| {_pct(r['wer'])} | {_viol(r['violations'])} | {_ms(r['added_ms']['p50'])} / "
                   f"{_ms(r['added_ms']['p95'])} | {llm} |")
    return out


def _notes(runs: dict, today: str) -> list[str]:
    out = ["## Lưu ý", ""]
    for name, r in runs.items():
        meta = r.get("meta", {})
        speakers = r.get("speakers")
        if speakers:
            who = f"{len(speakers)} người nói ({', '.join(speakers)})"
        elif r["set"] == "kit-text":
            who = "không có âm thanh (chữ đúng làm chữ thô)"
        else:
            who = "nhiều người nói (bộ ngoài, không do nhóm ghi)"
        extra = f", trong đó {r['n_labelled']} câu có nhãn thuật ngữ" if "n_labelled" in r else ""
        missing = meta.get("missing_in_source")
        extra += f"; {missing if missing is not None else 'không rõ số'} câu thiếu chữ thô trong nguồn nên không được chấm"
        if meta.get("rows_used"):
            extra += f"; dòng được dùng: {meta['rows_used']}"
        models = ", ".join(meta.get("stt_models", [])) or "không có trong file nguồn"
        runs_on = ", ".join(meta.get("stt_run_dates", [])) or "không rõ"
        out += [f"- `{name}`: bộ `{r['set']}`, {r['n']} câu{extra}; {who}. Model STT thật: {models} (STT chạy ngày {runs_on}; "
                f"chữ thô lấy từ `{meta.get('source') or 'câu đúng'}`). Từ vựng: {meta.get('vocab_source', 'không rõ')}. "
                f"Lớp sửa: `{meta.get('layers', 'không rõ')}`."]
    out += ["- Cỡ bộ nhỏ: chênh vài điểm phần trăm có thể chỉ là nhiễu; chỉ so số trong cùng một vòng.",
            "- `term_acc` đếm trên chữ đã ghép mảnh thuật ngữ (`fast api` = `fastapi`), không theo vị trí, nên không so thẳng với "
            "con số của benchmark STT (`cs_stats`).",
            "- Vi phạm = tổng số chỗ đổi nghĩa so với chữ thô: phủ định / số / từ bẫy / chữ đang đúng bị làm sai.",
            f"- Ngày dựng báo cáo: {today}. Giá STT đọc ngày {GROQ_PRICE_CHECKED}.", ""]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--round", required=True)
    ap.add_argument("--runs-dir", type=Path, default=ASR_FIX_DIR / "runs")
    ap.add_argument("--out-dir", type=Path, default=DOC_DIR)
    ap.add_argument("--ledger", type=Path, default=LEDGER)
    ap.add_argument("--date", default=None, help="YYYY-MM-DD, mặc định hôm nay")
    args = ap.parse_args(argv)
    today = args.date or datetime.date.today().isoformat()
    scores = json.loads((args.runs_dir / f"scores-{args.round}.json").read_text(encoding="utf-8"))
    runs = scores["runs"]

    md = [f"# Kết quả lớp sửa lỗi ASR, vòng `{args.round}` ({today})", ""]
    md += ["## Tổng hợp", ""] + _table(list(runs.items()), "run") + [""]
    for name, r in runs.items():
        if r.get("by_kind"):
            md += [f"## `{name}` theo kind", ""] + _table(list(r["by_kind"].items()), "kind") + [""]
        if r.get("by_speaker"):
            md += [f"## `{name}` theo người nói", ""] + _table(list(r["by_speaker"].items()), "người nói") + [""]
    md += _notes(runs, today)
    rows = ledger_rows(args.ledger)
    md += ["## Chi phí (từ sổ)", "",
           f"- Đã chi tổng cộng: {spent(args.ledger):.4f} USD / trần {CAP_USD:.2f} USD ({len(rows)} dòng sổ).",
           "- Số trên lấy từ sổ `runs/cost-ledger.jsonl`; `apply_fix` lớp `none` không gọi STT hay LLM.", ""]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / f"ket-qua-{today}-{args.round}.md").write_text("\n".join(md), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
