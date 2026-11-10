"""Chạy lớp sửa lỗi trên chữ thô của STT, ghi mỗi lượt một dòng JSONL.

    python evaluation/asr_fix/apply_fix.py --round goc --set kit --source <jsonl thô> --layers none \
        --out evaluation/asr_fix/runs/goc/kit-none.jsonl

`--set kit-text` không cần `--source` (chữ thô = câu đúng). `--layers none`: fixed = raw, added_ms = 0; `--layers 2`:
lớp 2 chạy qua `AsrFixer.fix` (cùng đường code với worker; dò chữ gần âm `app/asr_fix/matcher.py`; `--replace-min`/
`--suspect-min` ghi đè ngưỡng; added_ms = `total_ms` của `fix`, đã khởi động G2P và dựng `Vocabulary` ngoài phép đo). `--split tune|test` chỉ chạy một nửa của tech-test (labels.split_of):
chỉnh ngưỡng trên `tune`, báo cáo trên `test`. Bên cạnh file ra có `<tên>.meta.json` (nguồn, model STT, ngày) để báo cáo
in "Lưu ý". Dòng ra: {"id","raw","fixed","replacements","suspects","added_ms","llm","llm_ms","set"}; ở lớp 2,
`replacements` là danh sách {"original","replacement","score"} và `suspects` là số cụm đáng ngờ.
"""
import argparse
import asyncio
import datetime
import json
import sys
from pathlib import Path

from labels import split_of
from manifests import ASR_FIX_DIR, STT_DIR, AI_SERVICES, kit_rows, kit_text_rows, load_kit, techtest_rows, vocab_for

if str(AI_SERVICES) not in sys.path:  # chạy `python evaluation/asr_fix/apply_fix.py` từ thư mục khác vẫn import được app/
    sys.path.insert(0, str(AI_SERVICES))

LAYERS = ("none", "2")
SETS = ("kit", "kit-text", "techtest")
SPLITS = ("all", "tune", "test")
VOCAB_SOURCE = {"kit": "build_vocabulary từ JD + CV của hồ sơ trong kit (không lấy từ đáp án)",
                "kit-text": "build_vocabulary từ JD + CV của hồ sơ trong kit (không lấy từ đáp án)",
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


def fix_record(row_id: str, raw: str, set_name: str, vocab: list[str] | None = None) -> dict:
    """Bản ghi một lượt sửa với lớp `none`: không đổi chữ, không thêm thời gian. `vocab` = từ vựng của dòng (score_fix
    dùng để đếm term_acc trong từ vựng)."""
    return {"id": row_id, "raw": raw, "fixed": raw, "replacements": [], "suspects": 0, "added_ms": 0.0,
            "llm": "none", "llm_ms": None, "set": set_name, "vocab": vocab}


async def fix_record_layer2(row_id: str, raw: str, set_name: str, fixer, vocab_terms: list[str] | None = None) -> dict:
    """Bản ghi một lượt sửa với lớp 2, qua `AsrFixer.fix` (cùng đường code với worker): `added_ms` là `total_ms` của
    `fix` (`fixer` đã `set_vocabulary`, G2P đã khởi động)."""
    res = await fixer.fix(raw)
    reps = [{"original": r.original, "replacement": r.replacement, "score": r.score} for r in res.segment.replacements]
    return {"id": row_id, "raw": raw, "fixed": res.text, "replacements": reps, "suspects": res.suspects,
            "added_ms": float(res.total_ms), "llm": "none", "llm_ms": None, "set": set_name, "vocab": vocab_terms,
            "failed": res.failed}


async def fix_rows_layer2(items: list[tuple[str, str, str]], set_name: str, terms_of_key: dict[str, list[str]],
                          **thresholds) -> list[dict]:
    """Lớp 2 cho `items` = [(id, chữ thô, khoá từ vựng)]: một `AsrFixer` cho mỗi khoá (dựng từ vựng một lần, ngoài
    added_ms); `terms_of_key` = {khoá: từ vựng}."""
    from app.asr_fix import phonetic  # nạp lười: lớp `none` không cần sea_g2p
    from app.asr_fix.fixer import AsrFixer

    await asyncio.to_thread(phonetic.keys, ["khởi động"])  # như worker: G2P khởi động trước lượt đầu
    fixers: dict[str, AsrFixer] = {}
    recs = []
    for row_id, raw, key in items:
        if key not in fixers:
            fixers[key] = AsrFixer(**thresholds)
            await fixers[key].set_vocabulary(terms_of_key[key])
        recs.append(await fix_record_layer2(row_id, raw, set_name, fixers[key], terms_of_key[key]))
    return recs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--round", required=True, help="tên vòng đo; chỉ so số trong cùng một vòng")
    ap.add_argument("--set", required=True, choices=SETS, dest="set_name")
    ap.add_argument("--source", type=Path, help="jsonl thô của STT (bắt buộc trừ kit-text)")
    ap.add_argument("--layers", default="none", choices=LAYERS)
    ap.add_argument("--replace-min", type=float, default=None, help="lớp 2: ngưỡng thay (mặc định matcher.REPLACE_MIN)")
    ap.add_argument("--suspect-min", type=float, default=None, help="lớp 2: ngưỡng đáng ngờ (mặc định matcher.SUSPECT_MIN)")
    ap.add_argument("--split", default="all", choices=SPLITS, help="tech-test: chỉ nửa tune hoặc test (labels.split_of)")
    ap.add_argument("--out", type=Path, help="mặc định runs/<round>/<set>-<layers>.jsonl")
    ap.add_argument("--kit-dir", type=Path, default=ASR_FIX_DIR / "kit")
    ap.add_argument("--data-dir", type=Path, default=ASR_FIX_DIR / "data")
    ap.add_argument("--stt-manifest", type=Path, default=STT_DIR / "manifest.techtest.jsonl")
    ap.add_argument("--labels", type=Path, default=ASR_FIX_DIR / "data" / "techtest-terms.jsonl")
    args = ap.parse_args(argv)
    if args.set_name != "kit-text" and args.source is None:
        ap.error("--source là bắt buộc với --set kit và techtest")
    if args.layers == "none" and (args.replace_min is not None or args.suspect_min is not None):
        ap.error("--replace-min và --suspect-min chỉ có nghĩa với --layers 2")
    if args.split != "all" and args.set_name != "techtest":
        ap.error("--split chỉ dùng với --set techtest")
    suffix = "" if args.split == "all" else f"-{args.split}"
    out = args.out or ASR_FIX_DIR / "runs" / args.round / f"{args.set_name}-{args.layers}{suffix}.jsonl"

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
        if args.split != "all":
            rows = [r for r in rows if split_of(r["id"]) == args.split]
            rows_used += f", chỉ nửa {args.split} (chia theo sha256 của id)"

    thresholds = {k: v for k, v in (("replace_min", args.replace_min), ("suspect_min", args.suspect_min)) if v is not None}
    _, profiles = load_kit(args.kit_dir)
    pool = sorted({t for r in techtest_rows(args.stt_manifest, args.labels) if r["labelled"] for t in r["terms"]})
    terms_cache: dict[str, list[str]] = {}

    def terms_of(row: dict) -> list[str]:
        """Từ vựng của dòng, dựng một lần cho mỗi hồ sơ (kit) hay mỗi câu (tech-test)."""
        key = row.get("profile") or row["id"]
        if key not in terms_cache:
            terms_cache[key] = vocab_for(row, profiles, pool)
        return terms_cache[key]

    if args.layers == "2":
        from app.asr_fix import matcher  # nạp lười: lớp `none` không cần sea_g2p

        thresholds = {"replace_min": matcher.REPLACE_MIN, "suspect_min": matcher.SUSPECT_MIN, **thresholds}  # ghi số thật dùng

    recs, missing = [], 0
    layer2_items: list[tuple[str, str, str]] = []  # (id, chữ thô, khoá từ vựng)
    layer2_terms: dict[str, list[str]] = {}
    for r in rows:
        if args.set_name == "kit-text":
            raw = r["text"]
        elif r["id"] in texts:
            raw = texts[r["id"]]
        else:
            missing += 1
            continue
        if args.layers == "none":
            recs.append(fix_record(r["id"], raw, args.set_name, terms_of(r)))
        else:
            key = r.get("profile") or r["id"]
            layer2_terms[key] = terms_of(r)
            layer2_items.append((r["id"], raw, key))
    if args.layers == "2":
        recs = asyncio.run(fix_rows_layer2(layer2_items, args.set_name, layer2_terms, **thresholds))
        if failed := sum(1 for r in recs if r["failed"]):
            print(f"cảnh báo: {failed} dòng `fix` quá trần thời gian hoặc lỗi (giữ chữ thô); số không so được với vòng trước",
                  file=sys.stderr)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8")
    meta = {"round": args.round, "set": args.set_name, "layers": args.layers, "split": args.split, **thresholds, "n": len(recs), "missing_in_source": missing, "rows_used": rows_used,
            "source": args.source.name if args.source else None, "vocab_source": VOCAB_SOURCE[args.set_name],
            "applied_on": datetime.date.today().isoformat(), **info}
    out.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{out}: {len(recs)} dòng, {missing} dòng không có chữ thô trong nguồn", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
