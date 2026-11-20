"""The whole-turn path as the worker runs it, on recorded answers: OpusTurnAudio + WholeTurnClient (Task 5).

Each wav is pushed as 20 ms rtc.AudioFrames in real time (1 s pre-roll pushed before ``open()``, as the turn's first
START does); at the end (= VAD END) the clock starts: ``ogg_bytes()`` + ``transcribe()`` with the session vocabulary
prompt. Reported: END -> text (what must fit the ~0.95 s budget), per-frame encode cost while pushing, WER and terms
(same items and scoring as latency_bench.py / latency_warm.py). Real time is skipped with --fast (encode cost then
measured back to back).

Keys from env only (STT_VI_BASE_URL, STT_VI_API_KEY; never printed). Run from ai-services/:
  .venv/bin/python evaluation/stt_live/whole_turn_replay.py [--reps 2] [--fast]
"""
import argparse
import asyncio
import json
import sys
import time
import wave
from pathlib import Path

import numpy as np
from livekit import rtc

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import latency_bench as lb  # noqa: E402

from app.agents.interview.voice.turn_audio import OpusTurnAudio  # noqa: E402
from app.agents.interview.voice.turn_client import build_whole_turn_client  # noqa: E402
from app.config import settings  # noqa: E402

FRAME_S = 0.02


def frames(path: Path) -> list[rtc.AudioFrame]:
    with wave.open(str(path)) as w:
        sr, pcm = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    n = int(sr * FRAME_S)
    return [rtc.AudioFrame(pcm[i:i + n].tobytes(), sr, 1, len(pcm[i:i + n])) for i in range(0, len(pcm) - n + 1, n)]


async def one(client, it: dict, fast: bool) -> dict:
    fr = frames(it["file"])
    sr = fr[0].sample_rate
    silence = rtc.AudioFrame(bytes(2 * int(sr * FRAME_S)), sr, 1, int(sr * FRAME_S))
    audio = OpusTurnAudio()
    for _ in range(int(1.0 / FRAME_S)):  # pre-roll before START
        audio.push(silence)
    audio.open()
    costs = []
    t_start = time.perf_counter()
    for k, f in enumerate(fr):
        t = time.perf_counter()
        audio.push(f)
        costs.append(time.perf_counter() - t)
        if not fast:
            await asyncio.sleep(max(0.0, t_start + (k + 1) * FRAME_S - time.perf_counter()))
    client.set_prompt(lb.build_whisper_prompt(it["vocab"], "natural"))
    t0 = time.perf_counter()
    ogg = audio.ogg_bytes()
    t_ogg = time.perf_counter() - t0
    text = await client.transcribe(ogg)
    return {"id": it["id"], "audio_s": it["audio_s"], "s": round(time.perf_counter() - t0, 3),
            "ogg_ms": round(t_ogg * 1000, 2), "kb": round(len(ogg) / 1024, 1),
            "frame_ms_p99": round(lb.pct(costs, .99) * 1000, 3), "frame_ms_max": round(max(costs) * 1000, 3),
            "hyp": text.strip()}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--rpm", type=float, default=18.0)
    ap.add_argument("--fast", action="store_true")
    args = ap.parse_args()
    its = lb.items()
    med = [i for i in its if i["audio_s"] < 10]
    keep = {id(i) for i in med[::max(1, len(med) // 10)][:10]}
    its = [i for i in its if i["audio_s"] >= 10 or id(i) in keep]
    client = build_whole_turn_client(settings, "vi")
    results = []
    try:
        for rep in range(args.reps):
            for it in its:
                t = time.perf_counter()
                try:
                    results.append({**await one(client, it, args.fast), "rep": rep})
                except Exception as exc:  # noqa: BLE001
                    results.append({"id": it["id"], "rep": rep, "error": type(exc).__name__})
                await asyncio.sleep(max(0.0, 60.0 / args.rpm - (time.perf_counter() - t)))
    finally:
        await client.aclose()
    out = HERE / "runs" / f"{time.strftime('%Y-%m-%d-%H%M')}-whole-turn-replay.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1))
    print("saved", out.name)
    by_id = {it["id"]: it for it in its}
    rows = [r for r in results if "s" in r]
    errs = [r for r in results if "error" in r]
    lat, long_ = [r["s"] for r in rows], [r["s"] for r in rows if r["audio_s"] >= 10]
    for b in (0.95, 1.05, 1.15):
        print(f"fits {b}s: all {sum(x <= b for x in lat) * 100 // max(1, len(lat))}%  "
              f">=10 s {sum(x <= b for x in long_) * 100 // max(1, len(long_))}%")
    scored = [r for r in rows if r["rep"] == 0 and by_id[r["id"]]["text"]]
    w = lb.scored_wer([by_id[r["id"]]["text"] for r in scored], [r["hyp"] for r in scored],
                      [by_id[r["id"]]["terms"] for r in scored])
    tc = [lb.term_counts(by_id[r["id"]]["text"], r["hyp"], by_id[r["id"]]["terms"]) for r in scored]
    print(f"n={len(rows)} errors={len(errs)} {sorted({e['error'] for e in errs})}  END->text p50 {lb.pct(lat, .5):.2f}s "
          f"p90 {lb.pct(lat, .9):.2f}s; >=10 s p50 {lb.pct(long_, .5):.2f}s p90 {lb.pct(long_, .9):.2f}s "
          f"max {max(long_, default=0):.2f}s")
    print(f"ogg_bytes p90 {lb.pct([r['ogg_ms'] for r in rows], .9):.1f} ms; push per frame p99 max "
          f"{max(r['frame_ms_p99'] for r in rows):.3f} ms, worst {max(r['frame_ms_max'] for r in rows):.2f} ms; "
          f"WER {w * 100:.1f}%  terms {sum(t['hit'] for t in tc)}/{sum(t['total'] for t in tc)}")


if __name__ == "__main__":
    asyncio.run(main())
