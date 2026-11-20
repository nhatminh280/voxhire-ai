"""Follow-up to latency_bench.py: the whole-turn request as the worker would send it, over a kept-alive connection.

latency_bench.py opened a new connection per call (TLS from Vietnam each time); the worker's OpenAI client keeps
connections for 120 s. This times, prompted only, over one httpx client:

  opus-ff   ffmpeg libopus 32 kbit/s (latency_bench's opus, default complexity)
  opus-c0   PyAV libopus 32 kbit/s, 16 kHz, complexity 0, encoded in-process (what the worker can do; encode time kept)
  wav       16-bit wav (today)

Accuracy as in latency_bench.py. Keys from env only (never printed). Run from ai-services/:
  .venv/bin/python evaluation/stt_live/latency_warm.py [--reps 2]
"""
import argparse
import io
import json
import os
import sys
import time
import wave
from pathlib import Path

import av
import httpx
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import latency_bench as lb  # noqa: E402

FORMS = ("opus-ff", "opus-c0", "wav")


def opus_c0(path: Path) -> bytes:
    with wave.open(str(path)) as w:
        sr, pcm = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    buf = io.BytesIO()
    with av.open(buf, "w", format="ogg") as c:
        s = c.add_stream("libopus", rate=16000, options={"application": "voip", "compression_level": "0"})
        s.bit_rate, s.layout = 32000, "mono"
        fr = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout="mono")
        fr.sample_rate = sr
        for p in [*s.encode(fr), *s.encode(None)]:
            c.mux(p)
    return buf.getvalue()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--rpm", type=float, default=18.0)
    args = ap.parse_args()
    its = lb.items()
    med = [i for i in its if i["audio_s"] < 10]
    keep = {id(i) for i in med[::max(1, len(med) // 10)][:10]}
    its = [i for i in its if i["audio_s"] >= 10 or id(i) in keep]
    tmp = Path(lb.tempfile.mkdtemp(prefix="warm-"))
    url = os.environ["STT_VI_BASE_URL"].rstrip("/") + "/audio/transcriptions"
    headers = {"Authorization": "Bearer " + os.environ["STT_VI_API_KEY"]}
    results = []
    with httpx.Client(timeout=60, limits=httpx.Limits(keepalive_expiry=120)) as client:
        client.post(url, headers=headers, data={"model": "whisper-large-v3"})  # opens the connection (400 expected)
        for rep in range(args.reps):
            for k, it in enumerate(its):
                for form in FORMS[k % 3:] + FORMS[:k % 3]:
                    time.sleep(60.0 / args.rpm)
                    t0 = time.perf_counter()
                    if form == "opus-c0":
                        body, name, ctype = opus_c0(it["file"]), "a.ogg", "audio/ogg"
                    elif form == "opus-ff":
                        body, name, ctype = lb.encode(it["file"], "opus", tmp).read_bytes(), "a.ogg", "audio/ogg"
                    else:
                        body, name, ctype = it["file"].read_bytes(), "a.wav", "audio/wav"
                    enc = time.perf_counter() - t0 if form == "opus-c0" else 0.0
                    t1 = time.perf_counter()
                    r = client.post(url, headers=headers, files={"file": (name, body, ctype)},
                                    data={"model": "whisper-large-v3", "language": "vi", "temperature": "0",
                                          "response_format": "json",
                                          "prompt": lb.build_whisper_prompt(it["vocab"], "natural")})
                    req = time.perf_counter() - t1
                    if r.status_code != 200:
                        results.append({"id": it["id"], "form": form, "rep": rep, "error": f"HTTP {r.status_code}"})
                        continue
                    results.append({"id": it["id"], "form": form, "rep": rep, "audio_s": it["audio_s"],
                                    "s": round(enc + req, 3), "enc_s": round(enc, 3), "bytes": len(body),
                                    "hyp": r.json().get("text", "").strip()})
    out = HERE / "runs" / f"{time.strftime('%Y-%m-%d-%H%M')}-latency-warm.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1))
    print("saved", out.name)
    by_id = {it["id"]: it for it in its}
    for form in FORMS:
        rows = [r for r in results if r["form"] == form and "s" in r]
        errs = sum(1 for r in results if r["form"] == form and "error" in r)
        lat = [r["s"] for r in rows]
        long_ = [r["s"] for r in rows if r["audio_s"] >= 10]
        encs = [r["enc_s"] for r in rows]
        fit = sum(1 for x in lat if x <= lb.BUDGET_S) / max(1, len(lat))
        scored = [r for r in rows if r["rep"] == 0 and by_id[r["id"]]["text"]]
        w = lb.scored_wer([by_id[r["id"]]["text"] for r in scored], [r["hyp"] for r in scored],
                          [by_id[r["id"]]["terms"] for r in scored])
        tc = [lb.term_counts(by_id[r["id"]]["text"], r["hyp"], by_id[r["id"]]["terms"]) for r in scored]
        print(f"{form:<8} n={len(rows)} err={errs}  p50 {lb.pct(lat, .5):.2f}s p90 {lb.pct(lat, .9):.2f}s  "
              f">=10 s p50 {lb.pct(long_, .5):.2f}s p90 {lb.pct(long_, .9):.2f}s max {max(long_, default=0):.2f}s  "
              f"fits {fit*100:.0f}%  encode p90 {lb.pct(encs, .9)*1000:.0f} ms  WER {w*100:.1f}%  "
              f"terms {sum(t['hit'] for t in tc)}/{sum(t['total'] for t in tc)}")


if __name__ == "__main__":
    main()
