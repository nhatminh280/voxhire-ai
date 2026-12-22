"""Run ElevenLabs Scribe (batch, vi) over the prepared audio and save raw results.

Usage: python run_elevenlabs.py --set techtest --mode plain|it [--model scribe_v2] [--dry-run] [--limit N]
The key comes from the environment only (ELEVENLABS_API_KEY); never printed, never saved. --dry-run prints the cost
estimate and needs no key. Mode `it` sends the fixed IT terms of the Groq prompt as keyterms; `plain` sends none.
Records use the same format as run_groq.make_record (Whisper-only segment fields are null), so score_sets.py and
report_bo_moi.py read them like any other run.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

import httpx

import prepare
import run_groq

STT_DIR = Path(__file__).resolve().parent
API_URL = "https://api.elevenlabs.io/v1/speech-to-text"
LANGUAGE = "vi"
# Batch list price per audio hour (elevenlabs.io/pricing/api, read 2026-12-23), keyterms billed on top. Verify before reuse.
USD_PER_HOUR = {"scribe_v2": 0.20}
KEYTERMS_USD_PER_HOUR = 0.05
IT_TERMS = ["FastAPI", "PostgreSQL", "Docker", "REST API", "index", "JOIN"]
MAX_ATTEMPTS = 3
COST_CAP_USD = run_groq.COST_CAP_USD


def config_name(model: str) -> str:
    return "elevenlabs-" + model.replace("_", "-")


def cost_usd(durations: list[float], model: str, keyterms: bool) -> float:
    """Billed per second of audio sent."""
    rate = USD_PER_HOUR[model] + (KEYTERMS_USD_PER_HOUR if keyterms else 0.0)
    return sum(durations) / 3600.0 * rate


def request_fields(model: str, mode: str) -> dict[str, str | list[str]]:
    """Form fields of one request (the audio file goes next to them); a list value repeats the field."""
    fields: dict[str, str | list[str]] = {"model_id": model, "language_code": LANGUAGE, "tag_audio_events": "false",
                                          "timestamps_granularity": "none"}
    if mode == "it":
        fields["keyterms"] = list(IT_TERMS)
    return fields


def segments_from_response(body: dict) -> list[dict]:
    """The whole text as one segment (no per-segment confidence in this API); empty when nothing was heard."""
    text = (body.get("text") or "").strip()
    return [{"start": 0.0, "end": None, "text": text}] if text else []


def make_record(item: dict, model: str, mode: str, body: dict, latency_s: float) -> dict:
    resp = {"text": " ".join(s["text"] for s in segments_from_response(body)), "segments": segments_from_response(body)}
    return run_groq.make_record(item, config_name(model), mode, resp, latency_s, 0, model=f"elevenlabs/{model}")


def read_key() -> str:
    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not key:
        print("Thiếu ELEVENLABS_API_KEY trong môi trường (không in giá trị khoá).", file=sys.stderr)
        raise SystemExit(2)
    return key


def transcribe(client: httpx.Client, key: str, path: Path, model: str, mode: str) -> tuple[dict, float]:
    last = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        started = time.monotonic()
        try:
            with path.open("rb") as fh:
                r = client.post(API_URL, headers={"xi-api-key": key}, data=request_fields(model, mode),
                                files={"file": (path.name, fh, "audio/wav")}, timeout=120)
        except httpx.HTTPError as exc:  # a timeout or a dropped connection: counted, the run goes on
            last = type(exc).__name__
            time.sleep(2.0 * attempt)
            continue
        if r.status_code == 200:
            try:
                body = r.json()
            except ValueError:
                body = None
            if not isinstance(body, dict) or not isinstance(body.get("text"), str):
                raise RuntimeError("unexpected answer")  # never scored as an empty transcript
            return body, time.monotonic() - started
        last = f"HTTP {r.status_code}"  # the body can echo request details: never kept
        if r.status_code not in (429, 500, 502, 503, 504):
            break
        time.sleep(2.0 * attempt)
    raise RuntimeError(last)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--set", dest="set_name", choices=("techtest", "fleurs", "nonspeech"), default="techtest")
    ap.add_argument("--mode", choices=("plain", "it"), default="plain")
    ap.add_argument("--model", choices=sorted(USD_PER_HOUR), default="scribe_v2")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    key = None if args.dry_run else read_key()  # before any file is read: a missing key fails fast
    # nonspeech (silence, noise, music clips) lives in the ViMedCSS manifest next to the speech rows
    mname = "manifest.jsonl" if args.set_name == "nonspeech" else f"manifest.{args.set_name}.jsonl"
    manifest = [json.loads(l) for l in (STT_DIR / mname).read_text().splitlines() if l.strip()]
    manifest = [r for r in manifest if r["set"] == args.set_name]
    items = run_groq.build_items(manifest, STT_DIR / "data", args.mode, args.limit)
    usd = cost_usd([it["duration_s"] for it in items], args.model, args.mode == "it")
    print(f"{config_name(args.model)}/{args.set_name}/{args.mode}: {len(items)} clips, estimated ${usd:.4f} (cap ${COST_CAP_USD})")
    if usd > COST_CAP_USD:
        print("estimate above the cap, aborting")
        return 1
    if args.dry_run:
        return 0

    out = STT_DIR / "runs" / "bo-moi" / args.set_name / f"{config_name(args.model)}-{args.mode}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".jsonl.tmp")
    failed = 0
    with httpx.Client() as client, tmp.open("w", encoding="utf-8") as fh:
        for i, item in enumerate(items, 1):
            try:
                body, latency = transcribe(client, key, item["path"], args.model, args.mode)
            except RuntimeError as exc:
                failed += 1
                print(f"[{i}/{len(items)}] {item['id']}: {exc}", file=sys.stderr)
                continue
            fh.write(json.dumps(make_record(item, args.model, args.mode, body, latency), ensure_ascii=False) + "\n")
            if i % 50 == 0:
                print(f"[{i}/{len(items)}]", flush=True)
    tmp.replace(out)  # the previous run is replaced only now, when this one ran to its end
    print(f"wrote {out.relative_to(STT_DIR)} ({len(items) - failed}/{len(items)} clips)")
    return 0 if not failed else 3


if __name__ == "__main__":
    raise SystemExit(main())
