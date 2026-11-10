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
    out = [f"| {first} | n | term_acc thô | term_acc sau sửa | term_acc trong từ vựng thô | term_acc trong từ vựng sau sửa "
           "| WER thô | WER sau sửa | vi phạm (neg/số/bẫy/hỏng đúng) | added_ms p50 / p95 | llm |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, r in rows:
        llm = ", ".join(f"{k}={v}" for k, v in sorted(r["llm"].items()))
        out.append(f"| {name} | {r['n']} | {_pct(r['term_acc_raw'])} | {_pct(r['term_acc'])} "
                   f"| {_pct(r.get('term_acc_vocab_raw'))} | {_pct(r.get('term_acc_vocab'))} | {_pct(r['wer_raw'])} "
                   f"| {_pct(r['wer'])} | {_viol(r['violations'])} | {_ms(r['added_ms']['p50'])} / "
                   f"{_ms(r['added_ms']['p95'])} | {llm} |")
    return out


def _sweep_section(sweep: dict) -> list[str]:
    """Bảng quét REPLACE_MIN của `sweep.py` (nửa tune + kit-text): số do code sinh, chỉ để chọn ngưỡng."""
    out = ["## Quét REPLACE_MIN (nửa tune của tech-test và kit-text; chỉ để chọn ngưỡng, không phải số báo cáo)", "",
           "| replace_min | tune: n | tune: số thay | term_acc thô → sau sửa | trong từ vựng thô → sau sửa "
           "| vi phạm (neg/số/bẫy/hỏng đúng) | kit-text: câu bị đổi / n | đạt tiêu chí |", "|---|---|---|---|---|---|---|---|"]
    for r in sweep["rows"]:
        out.append(f"| {r['replace_min']:.2f} | {r['tune_n']} | {r['replacements']} "
                   f"| {_pct(r['term_acc_raw'])} → {_pct(r['term_acc'])} "
                   f"| {_pct(r.get('term_acc_vocab_raw'))} → {_pct(r.get('term_acc_vocab'))} | {_viol(r['violations'])} "
                   f"| {r['kit_changed']} / {r['kit_n']} | {'có' if r['ok'] else 'không'} |")
    chosen = sweep.get("chosen")
    out += ["", "Tiêu chí: negation = số = bẫy = 0, `broke_correct` ≤ 2 % số thay thế, kit-text 0 câu đổi. "
            + (f"Mức nhỏ nhất đạt mọi tiêu chí: {chosen:.2f}." if chosen is not None else "Không mức nào đạt mọi tiêu chí."), ""]
    return out


def _load_notes(path: Path, new: list[str]) -> list[str]:
    """Ghi chú tự do của vòng: đọc `notes.json`, thêm ghi chú mới (không trùng) và lưu lại để chạy lại báo cáo vẫn còn."""
    notes: list[str] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    notes += [n for n in new if n not in notes]
    if new:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(notes, ensure_ascii=False, indent=1), encoding="utf-8")
    return notes


def _round_notes(runs: dict) -> list[str]:
    """Ghi chú theo dữ liệu của từng run: dòng STT (sidecar), số chữ thô có chữ số, ghi chú tập con tech-test."""
    out = []
    for name, r in runs.items():
        meta = r.get("meta", {})
        kinds = meta.get("stt_prompt_kinds")
        if kinds is not None and (kinds or meta.get("stt_modes")):
            prompt = "không prompt" if kinds in ([], ["none"]) else f"prompt ({', '.join(kinds)})"
            modes = f", mode {', '.join(meta['stt_modes'])}" if meta.get("stt_modes") else ""
            out.append(f"- STT thật (`{name}`): {', '.join(meta.get('stt_models', [])) or 'model không rõ'}, {prompt}{modes}; "
                       f"chữ thô từ `{meta.get('source') or 'câu đúng'}`.")
        if r.get("raw_digit_rows"):
            out.append(f"- `{name}`: {r['raw_digit_rows']}/{r['n']} chữ thô có chữ số; chuẩn hoá không đổi số thành chữ, nên chỗ "
                       "câu đúng viết số bằng chữ (hoặc ngược lại) tính là lỗi WER.")
        if r["set"] == "techtest":
            if r.get("n_labelled"):
                out.append(f"- `{name}`: chỉ {r['n_labelled']} câu có chữ Anh (ứng viên ASCII) được chọn và gắn nhãn tay, "
                           "không phải toàn bộ tech-test, nên không đại diện cho cả bộ.")
            out.append(f"- `{name}`: khác cách đếm với 60,7 % của benchmark STT (`cs_stats`, theo vị trí, trên toàn bộ tech-test); "
                       "`term_acc` ở đây đếm trên chữ đã ghép mảnh, không theo vị trí. Không so hai số này.")
    return out


def _notes(runs: dict, today: str, free_notes: list[str] | None = None) -> list[str]:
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
            ] + _round_notes(runs) + [f"- {n}" for n in (free_notes or [])] + [
            f"- Ngày dựng báo cáo: {today}. Giá STT đọc ngày {GROQ_PRICE_CHECKED}.", ""]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--round", required=True)
    ap.add_argument("--runs-dir", type=Path, default=ASR_FIX_DIR / "runs")
    ap.add_argument("--out-dir", type=Path, default=DOC_DIR)
    ap.add_argument("--ledger", type=Path, default=LEDGER)
    ap.add_argument("--date", default=None, help="YYYY-MM-DD, mặc định hôm nay")
    ap.add_argument("--note", action="append", default=[], help="ghi chú tự do (lặp được); lưu vào runs/<round>/notes.json")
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
    sweep_path = args.runs_dir / args.round / "sweep.json"
    if sweep_path.exists():
        md += _sweep_section(json.loads(sweep_path.read_text(encoding="utf-8")))
    notes = _load_notes(args.runs_dir / args.round / "notes.json", args.note)
    md += _notes(runs, today, notes)
    rows = ledger_rows(args.ledger)
    md += ["## Chi phí (từ sổ)", "",
           f"- Đã chi tổng cộng: {spent(args.ledger):.4f} USD / trần {CAP_USD:.2f} USD ({len(rows)} dòng sổ).",
           "- Số trên lấy từ sổ `runs/cost-ledger.jsonl`; `apply_fix` lớp `none` không gọi STT hay LLM.", ""]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / f"ket-qua-{today}-{args.round}.md").write_text("\n".join(md), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
