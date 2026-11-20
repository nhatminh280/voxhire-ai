"""Whole-turn latency on Groq whisper-large-v3: does the re-transcription fit LiveKit's endpointing wait?

Live 20/11 (session m-stt3): VAD END fires ~0.55 s after speech stops and LiveKit commits 1.5 s after speech stops, so
the whole-turn run (started at END) has ~0.95 s; both long turns missed it. This times the same request in the forms we
could send, on long answers (kit sentences >= 4 s, the 20/11 joined answers, the m-stt3 turns):

  wav       16-bit PCM wav, prompted (what one whole-turn request sends today)
  dual-wav  prompted + plain wav at once, time of the slower (DualPromptSTT today)
  flac      lossless, prompted
  opus      ogg/opus 32 kbit/s, prompted (lossy: checked for WER)

Each item x form runs REPS times, forms interleaved. Accuracy (WER, terms) on items with a reference.
Keys from env only (STT_VI_BASE_URL, STT_VI_API_KEY; never printed). Run from ai-services/:
  .venv/bin/python evaluation/stt_live/latency_bench.py [--reps 3]
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ASR = HERE.parent / "asr_fix"
sys.path[:0] = [str(ASR), str(HERE), str(HERE.parents[1])]
from manifests import kit_rows, load_kit, vocab_for  # noqa: E402
from metrics import scored_wer, term_counts  # noqa: E402
from stt_call import transcribe  # noqa: E402

from app.asr_fix.prompt import build_whisper_prompt  # noqa: E402

JOINED = Path("/tmp/v2check/audio-joined")
LIVE3 = Path("/tmp/v2check/audio3")
BUDGET_S = 0.95
FORMS = ("wav", "dual-wav", "flac", "opus")


def seconds(path: Path) -> float:
    with wave.open(str(path)) as w:
        return w.getnframes() / w.getframerate()


def concat(files: list[Path], out: Path) -> Path:
    with wave.open(str(files[0])) as w0:
        params = w0.getparams()
    with wave.open(str(out), "wb") as o:
        o.setparams(params)
        for f in files:
            with wave.open(str(f)) as w:
                o.writeframes(w.readframes(w.getnframes()))
    return out


def encode(src: Path, form: str, tmp: Path) -> Path:
    if form in ("wav", "dual-wav"):
        return src
    out = tmp / f"{src.stem}.{'flac' if form == 'flac' else 'ogg'}"
    if not out.exists():
        codec = ["-c:a", "flac"] if form == "flac" else ["-c:a", "libopus", "-b:a", "32k", "-application", "voip"]
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), *codec, str(out)], check=True)
    return out


def call(path: Path, prompt: str | None) -> tuple[str, float]:
    data, lat, n429 = transcribe(os.environ["STT_VI_BASE_URL"], os.environ["STT_VI_API_KEY"], "whisper-large-v3",
                                 path, prompt)
    return data.get("text", "").strip(), (float("nan") if n429 else lat)  # a 429 wait is not request time


def run(item: dict, form: str, tmp: Path, pool: ThreadPoolExecutor) -> dict:
    path = encode(item["file"], form, tmp)
    prompt = build_whisper_prompt(item["vocab"], "natural")
    t0 = time.perf_counter()
    if form == "dual-wav":
        a, b = pool.submit(call, path, prompt), pool.submit(call, path, None)
        text, _ = a.result()
        b.result()
        lat = time.perf_counter() - t0
    else:
        text, lat = call(path, prompt)
    return {"id": item["id"], "form": form, "s": round(lat, 3), "bytes": path.stat().st_size, "hyp": text}


def items() -> list[dict]:
    kit, profiles = load_kit(ASR / "kit")
    texts = {r["id"]: r["text"] for r in kit}
    out = [{"id": r["id"], "file": Path(r["audio"]), "text": r["text"], "terms": r["terms"],
            "vocab": vocab_for(r, profiles, [])} for r in kit_rows(ASR / "kit", ASR / "data")]
    out = [it for it in out if seconds(it["file"]) >= 4.0]
    p01 = vocab_for({"profile": "p01"}, profiles, [])
    ref = {"A1": texts["s01"] + " " + texts["s02"], "A2": texts["s05"], "A3": texts["l01"]}
    terms = {"A1": ["FastAPI", "API", "Swagger", "PostgreSQL", "index"], "A2": ["cache", "Redis"],
             "A3": ["API", "log", "SQL", "PostgreSQL", "index", "cache", "Redis"]}
    out += [{"id": f"live-{a}", "file": JOINED / f"live_{a}_joined.wav", "text": ref[a], "terms": terms[a],
             "vocab": p01} for a in ref]
    segs = sorted(LIVE3.glob("*.wav"))
    if len(segs) >= 5:  # m-stt3: turn 1 = segments 1-4, turn 2 = segment 5; read off-script, timing only
        tmpd = Path(tempfile.mkdtemp(prefix="m3-"))
        out += [{"id": "m3-T1", "file": concat(segs[0:4], tmpd / "m3_T1.wav"), "text": None, "terms": [], "vocab": p01},
                {"id": "m3-T2", "file": segs[4], "text": None, "terms": [], "vocab": p01}]
    for it in out:
        it["audio_s"] = round(seconds(it["file"]), 2)
    return out


def pct(xs: list[float], q: float) -> float:
    xs = sorted(x for x in xs if x == x)
    return xs[min(len(xs) - 1, int(len(xs) * q))] if xs else float("nan")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--medium", type=int, default=10, help="kit items under 10 s kept (every n-th, spread)")
    ap.add_argument("--rpm", type=float, default=18.0, help="request pace; Groq's limit here is ~20/min")
    args = ap.parse_args()
    its = items()
    med = [i for i in its if i["audio_s"] < 10]
    keep = {id(i) for i in med[::max(1, len(med) // args.medium)][:args.medium]}
    its = [i for i in its if i["audio_s"] >= 10 or id(i) in keep]
    print(f"{len(its)} items, audio {min(i['audio_s'] for i in its)}-{max(i['audio_s'] for i in its)} s, reps {args.reps}")
    tmp = Path(tempfile.mkdtemp(prefix="lat-"))
    results = []
    with ThreadPoolExecutor(2) as pool:
        for rep in range(args.reps):
            for k, it in enumerate(its):
                order = FORMS[(k + rep) % 4:] + FORMS[:(k + rep) % 4]  # rotate so no form always goes first
                for form in order:
                    time.sleep((2 if form == "dual-wav" else 1) * 60.0 / args.rpm)
                    try:
                        results.append({**run(it, form, tmp, pool), "rep": rep, "audio_s": it["audio_s"]})
                    except Exception as exc:  # noqa: BLE001
                        results.append({"id": it["id"], "form": form, "rep": rep, "error": str(exc)[:120]})
    stamp = time.strftime("%Y-%m-%d-%H%M")
    out = HERE / "runs" / f"{stamp}-latency-bench.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1))
    print("saved", out.name)
    by_id = {it["id"]: it for it in its}
    for form in FORMS:
        rows = [r for r in results if r["form"] == form and "s" in r]
        errs = sum(1 for r in results if r["form"] == form and "error" in r)
        lat = [r["s"] for r in rows]
        long_ = [r["s"] for r in rows if r["audio_s"] >= 10]
        fit = sum(1 for x in lat if x <= BUDGET_S) / max(1, len(lat))
        scored = [r for r in rows if r["rep"] == 0 and by_id[r["id"]]["text"]]
        w = scored_wer([by_id[r["id"]]["text"] for r in scored], [r["hyp"] for r in scored],
                       [by_id[r["id"]]["terms"] for r in scored])
        tc = [term_counts(by_id[r["id"]]["text"], r["hyp"], by_id[r["id"]]["terms"]) for r in scored]
        kb = sum(r["bytes"] for r in rows) / max(1, len(rows)) / 1024
        print(f"{form:<9} n={len(rows)} err={errs}  p50 {pct(lat, .5):.2f}s p90 {pct(lat, .9):.2f}s  "
              f">=10 s audio p50 {pct(long_, .5):.2f}s p90 {pct(long_, .9):.2f}s  fits {BUDGET_S}s {fit*100:.0f}%  "
              f"avg {kb:.0f} KB  WER {w*100:.1f}%  terms {sum(t['hit'] for t in tc)}/{sum(t['total'] for t in tc)}")


if __name__ == "__main__":
    main()
