"""Chấm các lần chạy `apply_fix` thành `runs/scores-<round>.json`.

    python evaluation/asr_fix/score_fix.py --round goc --run runs/goc/kit-none.jsonl runs/goc/techtest-none.jsonl

Mỗi run: n, term_acc (và bản thô `term_acc_raw`; `term_acc_vocab` chỉ tính thuật ngữ có trong từ vựng của dòng), wer (và `wer_raw`), tổng violations, added_ms p50/p95, đếm llm;
bộ kit thêm theo `kind` (gồm `long`) và theo `speaker`. Thuật ngữ đếm trên chữ đã ghép mảnh (metrics.term_counts).
"""
import argparse
import json
import re
from collections import Counter
from pathlib import Path

from manifests import ASR_FIX_DIR, STT_DIR, kit_text_rows, techtest_rows
from metrics import compact, percentile, scored_wer, term_counts, violations

VIOLATION_KEYS = ("negation", "number", "trap", "broke_correct")


def _num(x: float):
    """NaN -> None để JSON hợp lệ."""
    return None if x != x else x


def _ratio(num: int, den: int):
    return num / den if den else None


def aggregate(items: list[tuple[dict, dict]]) -> dict:
    """Số liệu một nhóm dòng; mỗi phần tử là (bản ghi sửa, dòng đo có `text`/`terms`)."""
    refs = [row["text"] for _, row in items]
    terms = [row["terms"] for _, row in items]
    raw = [rec["raw"] for rec, _ in items]
    fixed = [rec["fixed"] for rec, _ in items]
    tot = {"total": 0, "hit": 0, "extra": 0}
    tot_raw = {"total": 0, "hit": 0, "extra": 0}
    viol = dict.fromkeys(VIOLATION_KEYS, 0)
    for (rec, row), t in zip(items, terms):
        for dst, hyp in ((tot, rec["fixed"]), (tot_raw, rec["raw"])):
            for k, v in term_counts(row["text"], hyp, t).items():
                dst[k] += v
        for k, v in violations(rec["raw"], rec["fixed"], ref=row["text"]).items():
            viol[k] += v
    # term_acc chỉ trên thuật ngữ của dòng có trong từ vựng của dòng đó (rec["vocab"]; run cũ không ghi thì không có số)
    voc = {"total": 0, "hit": 0}
    voc_raw = {"total": 0, "hit": 0}
    for rec, row in items:
        if rec.get("vocab") is None:
            continue
        have = {compact(v) for v in rec["vocab"]}
        in_vocab = [t for t in row["terms"] if compact(t) in have]
        for dst, hyp in ((voc, rec["fixed"]), (voc_raw, rec["raw"])):
            c = term_counts(row["text"], hyp, in_vocab)
            dst["total"] += c["total"]
            dst["hit"] += c["hit"]
    added = [rec["added_ms"] for rec, _ in items]
    return {
        "n": len(items),
        "terms": tot["total"],
        "term_acc": _ratio(tot["hit"], tot["total"]), "term_acc_raw": _ratio(tot_raw["hit"], tot_raw["total"]),
        "terms_vocab": voc["total"],
        "term_acc_vocab": _ratio(voc["hit"], voc["total"]), "term_acc_vocab_raw": _ratio(voc_raw["hit"], voc_raw["total"]),
        "term_extra": tot["extra"], "term_extra_raw": tot_raw["extra"],
        "wer": _num(scored_wer(refs, fixed, terms)), "wer_raw": _num(scored_wer(refs, raw, terms)),
        "violations": viol,
        "added_ms": {"p50": _num(percentile(added, 50)), "p95": _num(percentile(added, 95))},
        "llm": dict(Counter(rec["llm"] for rec, _ in items)),
    }


def reference_lookup(set_name: str, kit_dir: Path, stt_manifest: Path, labels: Path | None):
    """Hàm id bản ghi -> dòng đo (chữ đúng, thuật ngữ, kind, người nói), dựng lại từ kit/manifest, không cần âm thanh."""
    if set_name == "techtest":
        rows = {r["id"]: r for r in techtest_rows(stt_manifest, labels)}
        return rows.__getitem__
    by_sid = {r["id"]: r for r in kit_text_rows(kit_dir)}
    if set_name == "kit-text":
        return by_sid.__getitem__

    def kit_row(rid: str) -> dict:  # kit: id bản ghi = <người>_<mã câu>; người nói lấy từ id
        speaker, sid = rid.rsplit("_", 1)
        return {**by_sid[sid], "id": rid, "speaker": speaker}

    return kit_row


def score_run(path: Path, kit_dir: Path, stt_manifest: Path, labels: Path | None) -> dict:
    """Chấm một file run; thêm khối `meta` nếu có `<run>.meta.json` bên cạnh."""
    recs = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    set_name = recs[0]["set"] if recs else "kit"
    ref = reference_lookup(set_name, kit_dir, stt_manifest, labels)
    items = [(rec, ref(rec["id"])) for rec in recs]
    res = {"file": str(path), "set": set_name, **aggregate(items),
           "raw_digit_rows": sum(bool(re.search(r"\d", rec["raw"])) for rec, _ in items)}  # chữ thô có chữ số (báo cáo in)
    if set_name == "techtest":
        res["n_labelled"] = sum(1 for _, row in items if row["labelled"])
    if set_name != "techtest":
        kinds = sorted({row["kind"] for _, row in items})
        res["by_kind"] = {k: aggregate([(r, row) for r, row in items if row["kind"] == k]) for k in kinds}
    speakers = sorted({row["speaker"] for _, row in items if row.get("speaker")})
    if speakers:
        res["speakers"] = speakers
        res["by_speaker"] = {s: aggregate([(r, row) for r, row in items if row.get("speaker") == s]) for s in speakers}
    meta = Path(path).with_suffix(".meta.json")
    if meta.exists():
        res["meta"] = json.loads(meta.read_text(encoding="utf-8"))
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--round", required=True)
    ap.add_argument("--run", type=Path, nargs="+", required=True, help="file jsonl do apply_fix ghi")
    ap.add_argument("--runs-dir", type=Path, default=ASR_FIX_DIR / "runs")
    ap.add_argument("--kit-dir", type=Path, default=ASR_FIX_DIR / "kit")
    ap.add_argument("--stt-manifest", type=Path, default=STT_DIR / "manifest.techtest.jsonl")
    ap.add_argument("--labels", type=Path, default=ASR_FIX_DIR / "data" / "techtest-terms.jsonl")
    args = ap.parse_args(argv)
    runs = {p.stem: score_run(p, args.kit_dir, args.stt_manifest, args.labels) for p in args.run}
    args.runs_dir.mkdir(parents=True, exist_ok=True)
    out = args.runs_dir / f"scores-{args.round}.json"
    out.write_text(json.dumps({"round": args.round, "runs": runs}, ensure_ascii=False, indent=1), encoding="utf-8")
    for name, r in runs.items():
        acc = "n/a" if r["term_acc"] is None else f"{r['term_acc']:.3f}"
        print(f"{name:24s} n={r['n']} term_acc={acc} wer={r['wer']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
