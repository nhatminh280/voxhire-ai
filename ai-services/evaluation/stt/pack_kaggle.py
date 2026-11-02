"""Pack the audio, manifest and Groq vocab prompts into one zip for a (private) Kaggle Dataset.

Usage: python pack_kaggle.py [--out kaggle_bundle.zip]
       python pack_kaggle.py --sets fleurs,techtest [--out kaggle_bundle_bo_moi.zip]   (new benchmark sets, clean audio only)
The zip holds transcripts (manifest.jsonl) and transcript-derived prompts (prompts.json): never commit it.
prompts.json comes from run_groq.build_prompts, so the notebook uses byte-identical vocab prompts to the Groq runs.
"""
import argparse
import json
import zipfile
from pathlib import Path

import run_groq

STT_DIR = Path(__file__).resolve().parent
BUNDLE_NAME = "kaggle_bundle.zip"
BUNDLE_NAME_BO_MOI = "kaggle_bundle_bo_moi.zip"
DEFAULT_SETS = "fleurs,techtest"
AUDIO_SETS = ("vimedcss", "nonspeech")  # data/_noise (the MUSAN mixing pool) is not needed to transcribe


def build_bundle(stt_dir: Path, out: Path, prompts_fn=run_groq.build_prompts) -> list[str]:
    """Write the zip; returns the names stored. `prompts_fn` is injectable so tests need no tokenizer download."""
    missing = [n for n in ("manifest.jsonl", "data") if not (stt_dir / n).exists()]
    if missing:
        raise SystemExit(f"Thiếu {', '.join(missing)} trong {stt_dir}. Chạy `python prepare.py` trước (xem README.md), rồi chạy lại pack_kaggle.py.")
    rows = [json.loads(l) for l in (stt_dir / "manifest.jsonl").read_text().splitlines() if l.strip()]
    prompts = prompts_fn(rows)
    names = []
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(stt_dir / "manifest.jsonl", "manifest.jsonl")
        z.writestr("prompts.json", json.dumps(prompts, ensure_ascii=False, indent=1))
        names += ["manifest.jsonl", "prompts.json"]
        for s in AUDIO_SETS:
            for wav in sorted((stt_dir / "data" / s).rglob("*.wav")):
                arc = wav.relative_to(stt_dir).as_posix()
                z.write(wav, arc)
                names.append(arc)
    return names


def build_bundle_sets(stt_dir: Path, out: Path, sets: tuple[str, ...]) -> list[str]:
    """Zip for the new sets: manifest.<set>.jsonl, the fixed IT prompt and data/<set>/clean/*.wav (clean audio only)."""
    missing = [n for s in sets for n in (f"manifest.{s}.jsonl", f"data/{s}") if not (stt_dir / n).exists()]
    if missing:
        raise SystemExit(f"Thiếu {', '.join(missing)} trong {stt_dir}. Chạy `python prepare.py` trước (xem README.md), rồi chạy lại pack_kaggle.py.")
    names = []
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for s in sets:
            z.write(stt_dir / f"manifest.{s}.jsonl", f"manifest.{s}.jsonl")
            names.append(f"manifest.{s}.jsonl")
        z.writestr("prompts.json", json.dumps({"it_prompt": run_groq.IT_PROMPT}, ensure_ascii=False, indent=1))
        names.append("prompts.json")
        for s in sets:
            for wav in sorted((stt_dir / "data" / s / "clean").rglob("*.wav")):
                arc = wav.relative_to(stt_dir).as_posix()
                z.write(wav, arc)
                names.append(arc)
    return names


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--sets", default=None, help=f"bộ mới cần đóng gói, cách nhau bằng dấu phẩy (ví dụ {DEFAULT_SETS}); bỏ trống = gói cũ")
    args = ap.parse_args()
    if args.sets:
        args.out = args.out or STT_DIR / BUNDLE_NAME_BO_MOI
        names = build_bundle_sets(STT_DIR, args.out, tuple(s.strip() for s in args.sets.split(",") if s.strip()))
    else:
        args.out = args.out or STT_DIR / BUNDLE_NAME
        names = build_bundle(STT_DIR, args.out)
    mb = args.out.stat().st_size / 1e6
    print(f"{args.out}: {len(names)} files, {mb:.0f} MB (private Kaggle Dataset only, do not commit)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
