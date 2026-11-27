"""AssemblyAI streaming (v3 websocket, as livekit-plugins-assemblyai 1.6.9 connects) on the same audio as paid_bench.py.

Audio is sent in 50 ms chunks at real-time pace, then 2.5 s of silence; we keep every end-of-turn transcript and time
how long after the last speech sample the final (formatted) transcript arrives. Accuracy is comparable with
paid_bench.py (same refs, terms, scoring); latency is from Vietnam, one stream per clip, one at a time.

Key from env only (ASSEMBLYAI_API_KEY, never printed). Run from ai-services/:
  .venv/bin/python evaluation/stt_live/aai_stream_bench.py [--model universal-3-5-pro] [--vocab]
"""
import argparse
import asyncio
import json
import os
import sys
import time
import wave
from pathlib import Path
from urllib.parse import urlencode

import aiohttp

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "asr_fix"), str(HERE), str(HERE.parents[1])]
from manifests import kit_rows, load_kit, vocab_for  # noqa: E402
from metrics import scored_wer, term_counts  # noqa: E402

JOINED = Path("/tmp/v2check/audio-joined")
CHUNK_S = 0.05


def pcm(path: Path) -> tuple[int, bytes]:
    with wave.open(str(path)) as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 2
        return w.getframerate(), w.readframes(w.getnframes())


async def stream(session: aiohttp.ClientSession, path: Path, model: str, terms: list[str] | None) -> dict:
    sr, data = pcm(path)
    q = {"sample_rate": sr, "encoding": "pcm_s16le", "speech_model": model, "format_turns": "true",
         "language_codes": json.dumps(["vi"])}
    if terms:
        q["keyterms_prompt"] = json.dumps(list(terms)[:100])
    url = "wss://streaming.assemblyai.com/v3/ws?" + urlencode(q)
    finals, last_speech_sent, final_at, lang = [], None, None, None
    async with session.ws_connect(url, headers={"Authorization": os.environ["ASSEMBLYAI_API_KEY"]}) as ws:
        async def send() -> None:
            nonlocal last_speech_sent
            step = int(sr * CHUNK_S) * 2
            t0 = time.perf_counter()
            for i in range(0, len(data), step):
                await ws.send_bytes(data[i:i + step])
                await asyncio.sleep(max(0.0, t0 + (i // step + 1) * CHUNK_S - time.perf_counter()))
            last_speech_sent = time.perf_counter()
            silence = bytes(step)
            for _ in range(int(2.5 / CHUNK_S)):
                await ws.send_bytes(silence)
                await asyncio.sleep(CHUNK_S)
            await ws.send_str(json.dumps({"type": "Terminate"}))

        sender = asyncio.create_task(send())
        try:
            await _receive(ws, finals_box := {"finals": finals, "final_at": None, "lang": None})
        finally:
            if not sender.done():
                sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        final_at, lang = finals_box["final_at"], finals_box["lang"]
    lag = None if final_at is None or last_speech_sent is None else round(final_at - last_speech_sent, 2)
    return {"hyp": " ".join(finals), "n_turns": len(finals), "final_after_speech_s": lag, "language": lang}


async def _receive(ws, box: dict) -> None:
    """Collect formatted end-of-turn transcripts until Termination; raise on an error message."""
    async for msg in ws:
        if msg.type != aiohttp.WSMsgType.TEXT:
            break
        d = json.loads(msg.data)
        if d.get("type") == "Turn" and d.get("end_of_turn") and d.get("turn_is_formatted"):
            box["finals"].append(d.get("transcript", ""))
            box["lang"] = d.get("language_code", box["lang"])
            box["final_at"] = time.perf_counter()
        if d.get("type") == "Termination":
            break
        if d.get("type") == "Error" or "error" in d:
            raise RuntimeError(str(d.get("error"))[:120])
    if ws.close_code not in (None, 1000):
        raise RuntimeError(f"closed {ws.close_code}: {str(ws.exception() or '')[:100]}")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="universal-3-5-pro")
    ap.add_argument("--vocab", action="store_true")
    ap.add_argument("--concurrency", type=int, default=1)  # a trial account allows few concurrent streams
    args = ap.parse_args()
    asr = HERE.parent / "asr_fix"
    kit, profiles = load_kit(asr / "kit")
    texts = {r["id"]: r["text"] for r in kit}
    items = [{"id": r["id"], "file": Path(r["audio"]), "text": r["text"], "terms": r["terms"],
              "vocab": vocab_for(r, profiles, [])} for r in kit_rows(asr / "kit", asr / "data")]
    p01 = vocab_for({"profile": "p01"}, profiles, [])
    ref = {"A1": texts["s01"] + " " + texts["s02"], "A2": texts["s05"], "A3": texts["l01"]}
    terms = {"A1": ["FastAPI", "API", "Swagger", "PostgreSQL", "index"], "A2": ["cache", "Redis"],
             "A3": ["API", "log", "SQL", "PostgreSQL", "index", "cache", "Redis"]}
    items += [{"id": f"live-{a}-joined", "file": JOINED / f"live_{a}_joined.wav", "text": ref[a], "terms": terms[a],
               "vocab": p01} for a in ref]
    sem = asyncio.Semaphore(args.concurrency)
    async with aiohttp.ClientSession() as session:
        async def one(it):
            async with sem:
                try:
                    return {"id": it["id"], **await stream(session, it["file"], args.model,
                                                            it["vocab"] if args.vocab else None)}
                except Exception as exc:  # noqa: BLE001
                    return {"id": it["id"], "error": str(exc)[:160]}
        results = await asyncio.gather(*(one(it) for it in items))
    by_id = {it["id"]: it for it in items}
    label = f"aai-stream-{args.model}-{'vocab' if args.vocab else 'plain'}"
    out = HERE / "runs" / f"{time.strftime('%Y-%m-%d-%H%M')}-{label}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1))
    print("saved", out.name)
    for subset, pick in (("kit", lambda i: not i.startswith("live-")), ("live-joined", lambda i: i.startswith("live-"))):
        ok = [r for r in results if pick(r["id"]) and "hyp" in r]
        errs = [r for r in results if pick(r["id"]) and "error" in r]
        refs = [by_id[r["id"]]["text"] for r in ok]
        tc = [term_counts(by_id[r["id"]]["text"], r["hyp"], by_id[r["id"]]["terms"]) for r in ok]
        tot, hit = sum(t["total"] for t in tc), sum(t["hit"] for t in tc)
        w = scored_wer(refs, [r["hyp"] for r in ok], [by_id[r["id"]]["terms"] for r in ok]) if ok else float("nan")
        lags = sorted(r["final_after_speech_s"] for r in ok if r["final_after_speech_s"] is not None)
        p50 = lags[len(lags) // 2] if lags else None
        p90 = lags[int(len(lags) * 0.9)] if lags else None
        langs = sorted({str(r.get("language")) for r in ok})
        print(f"{label} {subset}: n={len(ok)} errors={len(errs)} WER {w*100:.1f}%  terms {hit}/{tot}  "
              f"final after speech p50 {p50}s p90 {p90}s  languages {langs}")
        if errs:
            print("   first error:", errs[0]["error"])


if __name__ == "__main__":
    asyncio.run(main())
