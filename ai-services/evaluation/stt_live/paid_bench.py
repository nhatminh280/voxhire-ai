"""Groq vs Deepgram nova-3 vs AssemblyAI on the same audio: the 50 kit sentences (nguoi1, Gradio, 13/11) and the live
segments of 20/11 (`diag.py`). Batch (pre-recorded) calls only: this measures accuracy, not streaming latency.

Each system runs plain and with the session vocabulary (`manifests.vocab_for`, the builder used live): Groq as a
Whisper prompt (layer 1, natural), Deepgram as `keyterm`, AssemblyAI as `keyterms_prompt`.

Keys come from the process env only (never printed): STT_VI_BASE_URL / STT_VI_API_KEY (Groq), DEEPGRAM_API_KEY,
ASSEMBLYAI_API_KEY. Run from ai-services/:  .venv/bin/python evaluation/stt_live/paid_bench.py [--only kit|live]
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ASR = HERE.parent / "asr_fix"
sys.path[:0] = [str(ASR), str(HERE), str(HERE.parents[1])]
from manifests import kit_rows, load_kit, vocab_for  # noqa: E402
from metrics import normalize, scored_wer, term_counts, word_errors  # noqa: E402
from stt_call import transcribe  # noqa: E402

from app.asr_fix.prompt import build_whisper_prompt  # noqa: E402

LIVE = Path("/tmp/v2check/audio")
JOINED = Path("/tmp/v2check/audio-joined")  # diag.py output: each answer's segments joined
OUT = HERE / "runs"


def _http(req: urllib.request.Request, timeout: float = 120) -> dict:
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and attempt < 4:
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError(f"HTTP {e.code}") from None  # never the body: it may echo the request
    raise RuntimeError("retries exhausted")


def groq(path: Path, terms: list[str] | None) -> tuple[str, dict]:
    prompt = build_whisper_prompt(terms, "natural") if terms else None
    data, _, _ = transcribe(os.environ["STT_VI_BASE_URL"], os.environ["STT_VI_API_KEY"], "whisper-large-v3", path, prompt)
    return data.get("text", "").strip(), {}


def deepgram(path: Path, terms: list[str] | None) -> tuple[str, dict]:
    q = [("model", "nova-3"), ("language", "vi"), ("smart_format", "true"), ("punctuate", "true")]
    q += [("keyterm", t) for t in (terms or [])[:100]]
    req = urllib.request.Request(
        "https://api.deepgram.com/v1/listen?" + urllib.parse.urlencode(q), data=path.read_bytes(), method="POST",
        headers={"Authorization": "Token " + os.environ["DEEPGRAM_API_KEY"], "Content-Type": "audio/wav"})
    d = _http(req)
    alt = d["results"]["channels"][0]["alternatives"][0]
    return alt.get("transcript", "").strip(), {"model": (d.get("metadata") or {}).get("model_info", {})}


def assemblyai(path: Path, terms: list[str] | None) -> tuple[str, dict]:
    key = os.environ["ASSEMBLYAI_API_KEY"]
    up = _http(urllib.request.Request("https://api.assemblyai.com/v2/upload", data=path.read_bytes(), method="POST",
                                      headers={"authorization": key, "Content-Type": "application/octet-stream"}))
    body = {"audio_url": up["upload_url"], "language_code": "vi",
            "speech_models": ["assemblyai-stt-3-7", "universal-2"]}
    if terms:
        body["keyterms_prompt"] = list(terms)[:200]
    job = _http(urllib.request.Request("https://api.assemblyai.com/v2/transcript", data=json.dumps(body).encode(),
                                       method="POST", headers={"authorization": key, "Content-Type": "application/json"}))
    while True:
        time.sleep(2)
        j = _http(urllib.request.Request(f"https://api.assemblyai.com/v2/transcript/{job['id']}",
                                         headers={"authorization": key}))
        if j["status"] == "completed":
            return (j.get("text") or "").strip(), {"model": j.get("speech_model_used") or j.get("speech_model")}
        if j["status"] == "error":
            raise RuntimeError("assemblyai error: " + str(j.get("error"))[:120])


SYSTEMS = {"groq": groq, "deepgram": deepgram, "assemblyai": assemblyai}


def live_items(ref_text: dict[str, str]) -> list[dict]:
    """Live 20/11: each answer's segments one by one (joined text) and the joined wav from diag.py."""
    segs = sorted(LIVE.glob("*.wav"))
    groups = {"A1": segs[0:4], "A2": segs[4:6], "A3": segs[7:10]}
    out = []
    for a, files in groups.items():
        out.append({"id": f"live-{a}-joined", "files": [str(JOINED / f"live_{a}_joined.wav")], "text": ref_text[a]})
        out.append({"id": f"live-{a}-segments", "files": [str(f) for f in files], "text": ref_text[a]})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["kit", "live"])
    ap.add_argument("--systems", default="groq,deepgram,assemblyai")
    args = ap.parse_args()
    kit, profiles = load_kit(ASR / "kit")
    texts = {r["id"]: r["text"] for r in kit}
    items = []
    if args.only != "live":
        for r in kit_rows(ASR / "kit", ASR / "data"):
            items.append({"id": r["id"], "files": [r["audio"]], "text": r["text"], "terms": r["terms"],
                          "vocab": vocab_for(r, profiles, [])})
    if args.only != "kit":
        p01 = vocab_for({"profile": "p01"}, profiles, [])
        ref = {"A1": texts["s01"] + " " + texts["s02"], "A2": texts["s05"], "A3": texts["l01"]}
        terms = {"A1": ["FastAPI", "API", "Swagger", "PostgreSQL", "index"], "A2": ["cache", "Redis"],
                 "A3": ["API", "log", "SQL", "PostgreSQL", "index", "cache", "Redis"]}
        for it in live_items(ref):
            a = it["id"].split("-")[1]
            items.append({**it, "terms": terms[a], "vocab": p01})
    jobs = [(s, mode, it) for s in args.systems.split(",") for mode in ("plain", "vocab") for it in items]

    def run(job):
        s, mode, it = job
        t0 = time.perf_counter()
        try:
            parts, meta = [], {}
            for f in it["files"]:
                text, meta = SYSTEMS[s](Path(f), it["vocab"] if mode == "vocab" else None)
                parts.append(text)
            return {"system": s, "mode": mode, "id": it["id"], "hyp": " ".join(parts), "meta": meta,
                    "s": round(time.perf_counter() - t0, 2)}
        except Exception as exc:  # noqa: BLE001
            return {"system": s, "mode": mode, "id": it["id"], "error": str(exc)[:160]}

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(run, jobs))
    by_id = {it["id"]: it for it in items}
    OUT.mkdir(exist_ok=True)
    stamp = time.strftime("%Y-%m-%d-%H%M")
    (OUT / f"{stamp}-paid-bench.json").write_text(json.dumps(results, ensure_ascii=False, indent=1))
    print(f"saved runs/{stamp}-paid-bench.json")
    for subset in ("kit", "live-joined", "live-segments"):
        print(f"\n== {subset} ==")
        for s in args.systems.split(","):
            for mode in ("plain", "vocab"):
                rows = [r for r in results if r["system"] == s and r["mode"] == mode and
                        (r["id"].startswith("live-") is (subset != "kit")) and
                        (subset == "kit" or r["id"].endswith(subset.split("-")[1]))]
                ok = [r for r in rows if "hyp" in r]
                if not rows:
                    continue
                refs = [by_id[r["id"]]["text"] for r in ok]
                hyps = [r["hyp"] for r in ok]
                tc = [term_counts(by_id[r["id"]]["text"], r["hyp"], by_id[r["id"]]["terms"]) for r in ok]
                tot, hit = sum(t["total"] for t in tc), sum(t["hit"] for t in tc)
                w = scored_wer(refs, hyps, [by_id[r["id"]]["terms"] for r in ok]) if ok else float("nan")
                models = sorted({json.dumps(r["meta"].get("model")) for r in ok if r.get("meta")})
                print(f"{s:<11} {mode:<6} n={len(ok)}/{len(rows)} WER {w*100:5.1f}%  terms {hit}/{tot} "
                      f"({(hit/tot*100 if tot else float('nan')):.0f}%)  errors={len(rows)-len(ok)} models={models[:2]}")


if __name__ == "__main__":
    main()
