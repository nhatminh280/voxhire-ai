"""Run Azure Speech (vi-VN, continuous recognition) over the prepared audio and save raw results.

Usage: python run_azure.py --mode plain|vocab|vocabnat [--dry-run] [--limit N]
Key and region come from the environment only (AZURE_SPEECH_KEY, AZURE_SPEECH_REGION); never printed, never saved.
--dry-run prints the cost estimate and needs no key. vocab = Phrase List (oracle terms / fixed IT terms);
vocabnat = Phrase List with exactly the terms used in the natural passage (Azure has no prompt, so a list is all it can take).
Records use the same format as run_groq.make_record; Whisper-only segment fields are null.
"""
import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

import prepare
import run_groq

STT_DIR = Path(__file__).resolve().parent
CONFIG = "azure-vi"
MODEL = "azure-speech-vi-VN"
# Real-time (S1) Speech to Text, Standard: 1.00 USD per audio hour in southeastasia, billed per second, no per-request
# minimum. Source: Azure Retail Prices API (prices.azure.com, meter "S1 Speech To Text", queried 2026-11-02);
# the pricing page also lists 5 free audio hours/month, ignored here (Claude chọn: cost is shown without the free tier).
# Phrase List is not listed as a separate charge (not verified beyond that). Verify before reuse.
AZURE_USD_PER_HOUR = 1.0
COST_CAP_USD = run_groq.COST_CAP_USD
LANGUAGE = "vi-VN"
MAX_ATTEMPTS = 3  # (Claude chọn) per clip, transient errors only
# Same terms the Groq IT_PROMPT mentions (test_azure checks this stays true).
IT_TERMS = ["FastAPI", "PostgreSQL", "Docker", "REST API", "index", "JOIN"]


# ---------- pure helpers (tested) ----------

def azure_cost_usd(durations: list[float]) -> float:
    """Billed per second of audio sent, no minimum per request."""
    return sum(durations) / 3600.0 * AZURE_USD_PER_HOUR


def segment_from_result(result) -> dict | None:
    """One recognised utterance -> segment dict (SDK offset/duration are 100 ns ticks); None for NoMatch/empty."""
    text = (result.text or "").strip()
    if not text:
        return None
    start = result.offset / 1e7
    return {"start": start, "end": start + result.duration / 1e7, "text": text}


def make_azure_record(item: dict, mode: str, segments: list[dict], latency_s: float) -> dict:
    """Same JSONL row as the Groq runs; no_speech_prob / avg_logprob / compression_ratio stay None."""
    resp = {"text": " ".join(s["text"] for s in segments), "segments": segments}
    return run_groq.make_record(item, CONFIG, mode, resp, latency_s, 0, model=MODEL)


def phrases_for(item: dict, mode: str, prompts: dict) -> list[str]:
    """Phrase List for one clip: same terms as the Groq prompt of that mode, fixed IT terms for non-ViMedCSS audio."""
    if mode == "plain":
        return []
    if item["set"] != "vimedcss":
        return list(IT_TERMS)
    return list(prompts["vocabnat_terms" if mode == "vocabnat" else "oracle_terms_in_prompt"])


def read_azure_env() -> tuple[str, str]:
    """(key, region) from the environment; exits with code 2 and a Vietnamese message if missing (no network yet)."""
    key, region = os.environ.get("AZURE_SPEECH_KEY", ""), os.environ.get("AZURE_SPEECH_REGION", "")
    missing = [n for n, v in (("AZURE_SPEECH_KEY", key), ("AZURE_SPEECH_REGION", region)) if not v]
    if missing:
        print(f"Thiếu biến môi trường: {', '.join(missing)}. Cần cả AZURE_SPEECH_KEY và AZURE_SPEECH_REGION "
              "(ví dụ southeastasia). Đặt trong shell rồi chạy lại: export AZURE_SPEECH_KEY=... ; "
              "export AZURE_SPEECH_REGION=... Chưa gửi request nào.", file=sys.stderr)
        raise SystemExit(2)
    return key, region


def missing_audio(manifest: Path, data_dir: Path) -> list[Path]:
    """Expected wav files (every set x condition from the manifest) that are not on disk."""
    rows = [json.loads(l) for l in manifest.read_text().splitlines() if l.strip()]
    paths = [prepare.wav_path(r["set"], r["id"], c, data_dir)
             for r in rows for c in (prepare.CONDITIONS if r["set"] == "vimedcss" else ("clean",))]
    return [p for p in paths if not p.exists()]


# ---------- recognition ----------

def recognize(key: str, region: str, path: Path, phrases: list[str], duration_s: float) -> tuple[list[dict], float]:
    """One clip with continuous recognition (clips can exceed 15 s). Returns (segments, wall time).
    Raises RuntimeError (error code only, never the key) on a service error."""
    import azure.cognitiveservices.speech as speechsdk  # lazy: tests and --dry-run do not need the SDK

    cfg = speechsdk.SpeechConfig(subscription=key, region=region)
    cfg.speech_recognition_language = LANGUAGE
    rec = speechsdk.SpeechRecognizer(speech_config=cfg, audio_config=speechsdk.audio.AudioConfig(filename=str(path)))
    if phrases:
        grammar = speechsdk.PhraseListGrammar.from_recognizer(rec)
        for p in phrases:
            grammar.addPhrase(p)
    segs: list[dict] = []
    done, err = threading.Event(), []

    def on_recognized(evt):
        seg = segment_from_result(evt.result)
        if seg:
            segs.append(seg)

    def on_canceled(evt):
        # SDK swallows exceptions raised in callbacks, so never let one escape: a silent failure would look like an empty result
        try:
            d = evt.cancellation_details
            if d.reason == speechsdk.CancellationReason.Error:
                err.append(str(d.code).split(".")[-1])
        except Exception:  # noqa: BLE001
            err.append("CallbackFailure")
        done.set()  # EndOfStream also lands here: normal end of a file

    rec.recognized.connect(on_recognized)
    rec.session_stopped.connect(lambda evt: done.set())
    rec.canceled.connect(on_canceled)
    t0 = time.perf_counter()
    rec.start_continuous_recognition()
    finished = done.wait(timeout=duration_s + 60)
    rec.stop_continuous_recognition()
    lat = time.perf_counter() - t0
    if err:
        raise RuntimeError(f"Azure error: {err[0]}")
    if not finished:
        raise RuntimeError("Azure timeout")
    return segs, lat


# ---------- main ----------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", required=True, choices=run_groq.MODES)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--manifest", type=Path, default=STT_DIR / "manifest.jsonl")
    ap.add_argument("--data", type=Path, default=STT_DIR / "data")
    ap.add_argument("--out", type=Path, default=STT_DIR / "runs")
    args = ap.parse_args(argv)

    key = region = None
    if not args.dry_run:
        key, region = read_azure_env()  # before any manifest read or network call

    if not args.manifest.exists() or missing_audio(args.manifest, args.data):
        print("Thiếu manifest hoặc file âm thanh trong data/. Chạy `python prepare.py` trước (xem README.md).", file=sys.stderr)
        return 2
    if not args.dry_run:
        try:
            import azure.cognitiveservices.speech  # noqa: F401  fail early with a clear message
        except ImportError:
            print("Chưa cài Azure Speech SDK. Chạy: .venv/bin/pip install -r requirements.txt", file=sys.stderr)
            return 2

    rows = [json.loads(l) for l in args.manifest.read_text().splitlines() if l.strip()]
    items = run_groq.build_items(rows, args.data, args.mode, args.limit)
    durs = [it["duration_s"] for it in items]
    est = azure_cost_usd(durs)
    print(f"{CONFIG}/{args.mode}: {len(items)} clip, audio {sum(durs):.0f}s, "
          f"ước tính ${est:.4f} ({AZURE_USD_PER_HOUR:.2f} USD/giờ âm thanh, tính theo giây, chưa trừ 5 giờ miễn phí/tháng; "
          f"trần ${COST_CAP_USD:.0f})")
    if est > COST_CAP_USD:
        print("Ước tính vượt trần chi phí, dừng.")
        return 1
    if args.dry_run:
        return 0

    args.out.mkdir(exist_ok=True)
    prompts = run_groq.build_prompts(rows) if args.mode != "plain" else {}
    run_groq.require_vocabnat(prompts, args.mode)
    out_path = args.out / f"{CONFIG}-{args.mode}.jsonl"
    done = {}  # resume: keep successful rows from an interrupted run
    if out_path.exists():
        for l in out_path.read_text().splitlines():
            if not l.strip():
                continue
            r = json.loads(l)
            if "error" not in r:
                done[r["id"]] = r
    with out_path.open("w") as f:
        for r in done.values():
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        todo = [it for it in items if it["id"] not in done]
        print(f"resuming: {len(done)} done, {len(todo)} to do", flush=True)
        for i, it in enumerate(todo, 1):
            phrases = phrases_for(it, args.mode, prompts)
            rec = None
            for attempt in range(1, MAX_ATTEMPTS + 1):
                try:
                    segs, lat = recognize(key, region, it["path"], phrases, it["duration_s"])
                    rec = make_azure_record(it, args.mode, segs, lat)
                    break
                except RuntimeError as e:
                    msg = str(e).replace(key, "***")
                    if attempt == MAX_ATTEMPTS or "Authentication" in msg:
                        rec = {"id": it["id"], "set": it["set"], "cond": it["cond"], "config": CONFIG,
                               "mode": args.mode, "error": msg}
                        print(f"  error on {it['id']}: {msg}", flush=True)
                        break
                    time.sleep(2.0 ** attempt)
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            if "error" in rec and "Authentication" in rec["error"]:
                print("Khoá hoặc vùng Azure bị từ chối, dừng để không gọi thêm.")
                return 1
            if i % 25 == 0 or i == len(todo):
                print(f"  {i}/{len(todo)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
