"""Chạy lớp sửa lỗi trên chữ thô của STT, ghi mỗi lượt một dòng JSONL.

    python evaluation/asr_fix/apply_fix.py --round goc --set kit --source <jsonl thô> --layers none \
        --out evaluation/asr_fix/runs/goc/kit-none.jsonl

`--set kit-text` không cần `--source` (chữ thô = câu đúng). Task 1 chỉ có `--layers none` (fixed = raw, added_ms = 0);
các lớp thật thêm ở các task sau. Bên cạnh file ra có `<tên>.meta.json` (nguồn, model STT, ngày) để báo cáo in "Lưu ý".
Dòng ra: {"id","raw","fixed","replacements","suspects","added_ms","llm","llm_ms","set"}.
"""
import argparse
import datetime
import json
import sys
from pathlib import Path

from manifests import ASR_FIX_DIR, STT_DIR, kit_rows, kit_text_rows, techtest_rows

LAYERS = ("none",)
SETS = ("kit", "kit-text", "techtest")
VOCAB_SOURCE = {"kit": "vocabulary_realistic của hồ sơ trong kit (không lấy từ đáp án)",
                "kit-text": "không dùng (lớp none)",
                "techtest": "mô phỏng từ nhãn tay: giữ 70 % thuật ngữ đúng, thêm 5 thuật ngữ thừa (sim_vocab)"}


def source_texts(path: Path) -> tuple[dict[str, str], dict]:
    """Chữ thô của một lần chạy STT: {id: chữ} (id cắt phần sau `__`) và thông tin model/ngày chạy."""
    texts: dict[str, str] = {}
    models: set[str] = set()
    dates: set[str] = set()
    prompts: set[str] = set()
    modes: set[str] = set()
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("error"):
            continue
        segs = rec.get("segments") or []
        text = " ".join(s["text"].strip() for s in segs).strip() if segs else (rec.get("text") or "").strip()
        texts[str(rec["id"]).split("__", 1)[0]] = text
        if rec.get("model"):
            models.add(rec["model"])
        if rec.get("run_date"):
            dates.add(rec["run_date"])
        if "prompt_kind" in rec or "mode" in rec:  # prompt_kind null = không gửi prompt cho STT
            prompts.add(rec.get("prompt_kind") or "none")
        if rec.get("mode"):
            modes.add(rec["mode"])
    return texts, {"stt_models": sorted(models), "stt_run_dates": sorted(dates), "stt_prompt_kinds": sorted(prompts),
                   "stt_modes": sorted(modes)}


def fix_record(row_id: str, raw: str, set_name: str) -> dict:
    """Bản ghi một lượt sửa với lớp `none`: không đổi chữ, không thêm thời gian."""
    return {"id": row_id, "raw": raw, "fixed": raw, "replacements": [], "suspects": 0, "added_ms": 0.0,
            "llm": "none", "llm_ms": None, "set": set_name}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--round", required=True, help="tên vòng đo; chỉ so số trong cùng một vòng")
    ap.add_argument("--set", required=True, choices=SETS, dest="set_name")
    ap.add_argument("--source", type=Path, help="jsonl thô của STT (bắt buộc trừ kit-text)")
    ap.add_argument("--layers", default="none", choices=LAYERS)
    ap.add_argument("--out", type=Path, help="mặc định runs/<round>/<set>-<layers>.jsonl")
    ap.add_argument("--kit-dir", type=Path, default=ASR_FIX_DIR / "kit")
    ap.add_argument("--data-dir", type=Path, default=ASR_FIX_DIR / "data")
    ap.add_argument("--stt-manifest", type=Path, default=STT_DIR / "manifest.techtest.jsonl")
    ap.add_argument("--labels", type=Path, default=ASR_FIX_DIR / "data" / "techtest-terms.jsonl")
    args = ap.parse_args(argv)
    if args.set_name != "kit-text" and args.source is None:
        ap.error("--source là bắt buộc với --set kit và techtest")
    out = args.out or ASR_FIX_DIR / "runs" / args.round / f"{args.set_name}-{args.layers}.jsonl"

    rows_used = "tất cả câu"
    texts, info = ({}, {"stt_models": [], "stt_run_dates": [], "stt_prompt_kinds": [], "stt_modes": []})
    if args.source is not None:
        texts, info = source_texts(args.source)
    if args.set_name == "kit":
        rows = kit_rows(args.kit_dir, args.data_dir)
    elif args.set_name == "kit-text":
        rows = kit_text_rows(args.kit_dir)
    else:
        rows = techtest_rows(args.stt_manifest, args.labels)
        if any(r["labelled"] for r in rows):  # có nhãn đã soát thì chỉ chấm các câu có nhãn, chưa có thì chấm tất cả
            rows = [r for r in rows if r["labelled"]]
            rows_used = "chỉ câu có nhãn"
        else:
            rows_used = "tất cả câu (chưa có nhãn đã soát)"

    recs, missing = [], 0
    for r in rows:
        if args.set_name == "kit-text":
            raw = r["text"]
        elif r["id"] in texts:
            raw = texts[r["id"]]
        else:
            missing += 1
            continue
        recs.append(fix_record(r["id"], raw, args.set_name))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8")
    meta = {"round": args.round, "set": args.set_name, "layers": args.layers, "n": len(recs), "missing_in_source": missing, "rows_used": rows_used,
            "source": args.source.name if args.source else None, "vocab_source": VOCAB_SOURCE[args.set_name],
            "applied_on": datetime.date.today().isoformat(), **info}
    out.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{out}: {len(recs)} dòng, {missing} dòng không có chữ thô trong nguồn", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
