"""Quét `--replace-min` của lớp 2 trên nửa `tune` của tech-test và trên kit-text, ghi `runs/<round>/sweep.json`.

    python evaluation/asr_fix/sweep.py --round lop2 --source runs/source/groq-v3-plain.techtest.jsonl

Mỗi mức: chạy `apply_fix --layers 2 --split tune` (tech-test) và `--set kit-text`, chấm bằng `score_fix.score_run`, rồi
ghi một dòng số. Tiêu chí chọn (plan Task 5): negation = number = trap = 0, `broke_correct` <= 2 % số thay thế, và
kit-text (câu đúng) 0 câu bị đổi; ngưỡng được chọn là mức nhỏ nhất đạt cả ba. `report.py` in bảng này vào báo cáo.
Run trung gian nằm ở `runs/<round>-tune/`. Số trên nửa tune chỉ để chọn ngưỡng, không phải số báo cáo.
"""
import argparse
import json
from pathlib import Path

import apply_fix
import score_fix
from manifests import ASR_FIX_DIR, STT_DIR

DEFAULT_VALUES = (0.75, 0.80, 0.85, 0.90)
MAX_BROKEN_RATE = 0.02  # broke_correct <= 2 % số thay thế (Claude chọn, plan Task 5)


def _recs(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def run_sweep(round_name: str, source: Path, values, *, runs_dir: Path, kit_dir: Path, stt_manifest: Path,
              labels: Path | None) -> dict:
    """Chạy và chấm từng mức `replace_min`; ghi và trả `sweep.json`."""
    work = runs_dir / f"{round_name}-tune"
    rows = []
    for rm in values:
        tag = f"rm{rm:.2f}"
        tune_out, kit_out = work / f"techtest-2-{tag}.jsonl", work / f"kit-text-2-{tag}.jsonl"
        common = ["--round", f"{round_name}-tune", "--layers", "2", "--replace-min", str(rm), "--kit-dir", str(kit_dir)]
        apply_fix.main([*common, "--set", "techtest", "--source", str(source), "--split", "tune", "--out", str(tune_out),
                        "--stt-manifest", str(stt_manifest), *(["--labels", str(labels)] if labels else [])])
        apply_fix.main([*common, "--set", "kit-text", "--out", str(kit_out)])
        tune = score_fix.score_run(tune_out, kit_dir, stt_manifest, labels)
        kit_recs = _recs(kit_out)
        n_rep = sum(len(r["replacements"]) for r in _recs(tune_out))
        kit_changed = sum(r["fixed"] != r["raw"] for r in kit_recs)
        v = tune["violations"]
        ok = (v["negation"] == 0 and v["number"] == 0 and v["trap"] == 0
              and v["broke_correct"] <= MAX_BROKEN_RATE * n_rep and kit_changed == 0)
        rows.append({"replace_min": rm, "tune_n": tune["n"], "replacements": n_rep, "term_acc_raw": tune["term_acc_raw"],
                     "term_acc": tune["term_acc"], "term_acc_vocab_raw": tune["term_acc_vocab_raw"],
                     "term_acc_vocab": tune["term_acc_vocab"], "violations": v, "kit_n": len(kit_recs),
                     "kit_changed": kit_changed, "ok": ok})
    chosen = min((r["replace_min"] for r in rows if r["ok"]), default=None)
    res = {"round": round_name, "split": "tune", "rows": rows, "chosen": chosen}
    out = runs_dir / round_name / "sweep.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--round", required=True)
    ap.add_argument("--source", type=Path, required=True, help="jsonl thô của STT (như apply_fix --source)")
    ap.add_argument("--values", default=",".join(f"{v:.2f}" for v in DEFAULT_VALUES), help="các mức, cách nhau dấu phẩy")
    ap.add_argument("--runs-dir", type=Path, default=ASR_FIX_DIR / "runs")
    ap.add_argument("--kit-dir", type=Path, default=ASR_FIX_DIR / "kit")
    ap.add_argument("--stt-manifest", type=Path, default=STT_DIR / "manifest.techtest.jsonl")
    ap.add_argument("--labels", type=Path, default=ASR_FIX_DIR / "data" / "techtest-terms.jsonl")
    args = ap.parse_args(argv)
    res = run_sweep(args.round, args.source, [float(x) for x in args.values.split(",")], runs_dir=args.runs_dir,
                    kit_dir=args.kit_dir, stt_manifest=args.stt_manifest, labels=args.labels)
    for r in res["rows"]:
        print(f"replace_min={r['replace_min']:.2f} thay={r['replacements']} kit_changed={r['kit_changed']} ok={r['ok']}")
    print(f"chosen={res['chosen']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
