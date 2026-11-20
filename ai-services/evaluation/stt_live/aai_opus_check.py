"""Does AssemblyAI read our ogg/opus turn audio as well as the wav? (gate for the report re-transcription)

The report transcript sends each candidate turn's ogg/opus (``OpusTurnAudio``, 32 kbit/s) to AssemblyAI batch STT. The
benchmarks used wavs. Same items and selection as whole_turn_replay.py / latency_bench.py; each item goes out twice,
(a) the wav bytes, (b) the ogg bytes the worker would produce (frames pushed as the replay does, no real time), both
with the item's vocabulary as keyterms. Reported per form: n, errors, WER and terms (scored as latency_bench.py), and
request time p50/p90/max. At most 2 requests at once. Costs money (~10 min of audio): run on request only.

Key from env only (ASSEMBLYAI_API_KEY; never printed). Run from ai-services/:
  .venv/bin/python evaluation/stt_live/aai_opus_check.py [--medium 10]
"""
import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

from livekit import rtc

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import latency_bench as lb  # noqa: E402
import whole_turn_replay as wtr  # noqa: E402

from app.agents.interview.voice.turn_audio import OpusTurnAudio  # noqa: E402
from app.infra.stt.assemblyai import AssemblyAIClient  # noqa: E402

FORMS = ("wav", "opus")
CONCURRENCY = 2


def opus_bytes(path: Path) -> bytes:
    """The ogg the worker sends for this wav: 1 s pre-roll of silence, then the frames, as ``wtr.one`` pushes them."""
    fr = wtr.frames(path)
    sr = fr[0].sample_rate
    silence = rtc.AudioFrame(bytes(2 * int(sr * wtr.FRAME_S)), sr, 1, int(sr * wtr.FRAME_S))
    audio = OpusTurnAudio()
    for _ in range(int(1.0 / wtr.FRAME_S)):
        audio.push(silence)
    audio.open()
    for f in fr:
        audio.push(f)
    return audio.ogg_bytes()


async def one(client: AssemblyAIClient, sem: asyncio.Semaphore, it: dict, form: str, audio: bytes) -> dict:
    async with sem:
        t0 = time.perf_counter()
        try:
            hyp = await client.transcribe(audio, it["vocab"])
        except Exception as exc:  # noqa: BLE001
            return {"id": it["id"], "form": form, "error": getattr(exc, "code", type(exc).__name__)}
        return {"id": it["id"], "form": form, "s": round(time.perf_counter() - t0, 2), "kb": round(len(audio) / 1024, 1),
                "hyp": hyp}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--medium", type=int, default=10, help="kit items under 10 s kept (every n-th, spread)")
    args = ap.parse_args()
    its = lb.items()
    med = [i for i in its if i["audio_s"] < 10]
    keep = {id(i) for i in med[::max(1, len(med) // args.medium)][:args.medium]}
    its = [i for i in its if i["audio_s"] >= 10 or id(i) in keep]
    by_id = {it["id"]: it for it in its}
    client = AssemblyAIClient(os.environ["ASSEMBLYAI_API_KEY"])
    sem = asyncio.Semaphore(CONCURRENCY)
    try:
        jobs = [one(client, sem, it, form, it["file"].read_bytes() if form == "wav" else opus_bytes(it["file"]))
                for it in its for form in FORMS]
        results = await asyncio.gather(*jobs)
    finally:
        await client.aclose()
    out = HERE / "runs" / f"{time.strftime('%Y-%m-%d-%H%M')}-aai-opus-check.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1))
    print("saved", out.name)
    for form in FORMS:
        rows = [r for r in results if r["form"] == form and "s" in r]
        errs = [r for r in results if r["form"] == form and "error" in r]
        scored = [r for r in rows if by_id[r["id"]]["text"]]
        w = lb.scored_wer([by_id[r["id"]]["text"] for r in scored], [r["hyp"] for r in scored],
                          [by_id[r["id"]]["terms"] for r in scored])
        tc = [lb.term_counts(by_id[r["id"]]["text"], r["hyp"], by_id[r["id"]]["terms"]) for r in scored]
        lat = [r["s"] for r in rows]
        print(f"{form:5} n={len(rows)} errors={len(errs)} {sorted({e['error'] for e in errs})}  WER {w * 100:.1f}%  "
              f"terms {sum(t['hit'] for t in tc)}/{sum(t['total'] for t in tc)}  time p50 {lb.pct(lat, .5):.1f}s "
              f"p90 {lb.pct(lat, .9):.1f}s max {max(lat, default=0):.1f}s")


if __name__ == "__main__":
    asyncio.run(main())
