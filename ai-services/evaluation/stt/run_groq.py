"""Run Groq Whisper (OpenAI-compatible endpoint) over the prepared audio and save raw results.

Usage: python run_groq.py --config groq-turbo|groq-v3 --mode plain|vocab [--dry-run] [--limit N]
Key and base URL come from the repo-root .env (STT_VI_API_KEY / STT_VI_BASE_URL); never printed.
--limit N = first N items per (set, condition) group (smoke test).
"""
import argparse
import json
import math
import mimetypes
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import soundfile as sf

import prepare

STT_DIR = Path(__file__).resolve().parent
REPO_ROOT = STT_DIR.parents[2]

# Config id -> (Groq model, USD per audio hour). Prices = Groq list price when written; verify before reuse.
CONFIGS = {
    "groq-turbo": ("whisper-large-v3-turbo", 0.04),
    "groq-v3": ("whisper-large-v3", 0.111),
}
MIN_BILLED_S = 10.0  # Groq bills at least 10 s per request
COST_CAP_USD = 3.0
PROMPT_TOKEN_LIMIT = 224  # Groq limit on prompt tokens (Whisper tokens)
PROMPT_TOKEN_BUDGET = 200  # headroom below the limit (Claude chọn)
# Fixed IT vocabulary prompt for non-speech clips (tests whether a prompt induces hallucination on silence).
IT_PROMPT = "Phỏng vấn lập trình viên backend: FastAPI, PostgreSQL, Docker, REST API, index, JOIN. Bạn đã dùng FastAPI chưa?"
ORACLE_PREFIX = "Bài giảng y khoa có các thuật ngữ: "
MIN_INTERVAL_S = 3.2  # (Claude chọn) free tier limits requests per minute: pace request starts instead of spamming 429s
MAX_429_ATTEMPTS = 14  # (Claude chọn)
MAX_OTHER_ATTEMPTS = 5  # (Claude chọn)
SEGMENT_KEYS = ("start", "end", "text", "no_speech_prob", "avg_logprob", "compression_ratio")


# ---------- pure helpers (tested) ----------

def billed_seconds(durations: list[float]) -> float:
    return sum(max(MIN_BILLED_S, d) for d in durations)


def cost_usd(seconds: float, usd_per_hour: float) -> float:
    return seconds / 3600.0 * usd_per_hour


def build_vocab_prompt(terms: list[str], budget: int, count_tokens) -> tuple[str, list[str]]:
    """Greedy fill of 'oracle' terms (given in priority order) up to the token budget.
    Returns (prompt, terms that fit)."""
    used: list[str] = []
    for t in terms:
        cand = ORACLE_PREFIX + ", ".join(used + [t]) + "."
        if count_tokens(cand) <= budget:
            used.append(t)
    return ORACLE_PREFIX + ", ".join(used) + ".", used


def make_record(item: dict, config: str, mode: str, resp: dict, latency_s: float, retries_429: int,
                model: str | None = None) -> dict:
    """One JSONL row: only whitelisted fields, so nothing from the request (headers/key) can leak.
    `model` overrides the Groq model id (used by the Azure runner, which shares this record format)."""
    segs = [{k: s.get(k) for k in SEGMENT_KEYS} for s in resp.get("segments") or []]
    return {
        "id": item["id"], "ref_id": item.get("ref_id", item["id"].split("__", 1)[0]),
        "set": item["set"], "cond": item["cond"], "config": config, "mode": mode,
        "model": model or CONFIGS[config][0], "prompt_kind": item.get("prompt_kind"),
        "duration_s": item["duration_s"], "text": resp.get("text", ""), "segments": segs,
        "latency_s": round(latency_s, 3), "retries_429": retries_429,
    }


# ---------- env, items, prompts ----------

def read_env(keys: tuple[str, ...]) -> dict[str, str]:
    """Parse KEY=VALUE lines from the repo-root .env (no shell sourcing; values may contain '>')."""
    vals = {}
    for line in (REPO_ROOT / ".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            if k.strip() in keys:
                vals[k.strip()] = v.strip().strip('"').strip("'")
    missing = [k for k in keys if not vals.get(k)]
    if missing:
        sys.exit(f"missing in .env: {', '.join(missing)}")
    return vals


def _whisper_token_counter():
    from huggingface_hub import hf_hub_download
    from tokenizers import Tokenizer
    tk = Tokenizer.from_file(hf_hub_download("openai/whisper-large-v3", "tokenizer.json", token=False))
    return lambda s: len(tk.encode(s).ids)


def build_prompts(manifest_rows: list[dict]) -> dict:
    """Oracle vocab for ViMedCSS (terms ranked by frequency, then alphabetical) + fixed IT prompt."""
    freq: dict[str, list] = {}
    for r in manifest_rows:
        if r["set"] != "vimedcss":
            continue
        for t in r.get("en_spans", []):
            freq.setdefault(t.lower(), [t, 0])[1] += 1
    ranked = [v[0] for v in sorted(freq.values(), key=lambda v: (-v[1], v[0].lower()))]
    count = _whisper_token_counter()
    prompt, used = build_vocab_prompt(ranked, PROMPT_TOKEN_BUDGET, count)
    covered_occ = sum(freq[t.lower()][1] for t in used)
    total_occ = sum(v[1] for v in freq.values())
    return {
        "oracle_prompt": prompt, "oracle_terms_in_prompt": used,
        "oracle_unique_terms": len(freq), "oracle_term_occurrences": total_occ,
        "oracle_occurrences_covered": covered_occ, "oracle_prompt_tokens": count(prompt),
        "it_prompt": IT_PROMPT, "it_prompt_tokens": count(IT_PROMPT),
        "token_budget": PROMPT_TOKEN_BUDGET,
    }


def build_items(manifest_rows: list[dict], data_dir: Path, mode: str, limit: int | None) -> list[dict]:
    """All audio to transcribe: ViMedCSS x (clean, noisy, badmic) + non-speech clips."""
    items = []
    for r in manifest_rows:
        conds = prepare.CONDITIONS if r["set"] == "vimedcss" else ("clean",)
        for cond in conds:
            path = prepare.wav_path(r["set"], r["id"], cond, data_dir)
            items.append({
                "id": prepare.degraded_id(r["id"], cond), "ref_id": r["id"], "set": r["set"], "cond": cond,
                "path": path, "duration_s": round(sf.info(path).duration, 3),
                "prompt_kind": None if mode == "plain" else ("oracle" if r["set"] == "vimedcss" else "it-fixed"),
            })
    if limit:
        seen: dict = {}
        kept = []
        for it in items:
            k = (it["set"], it["cond"])
            seen[k] = seen.get(k, 0) + 1
            if seen[k] <= limit:
                kept.append(it)
        items = kept
    return items


# ---------- HTTP ----------

def _multipart(fields: dict[str, str], file_path: Path) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    ctype = mimetypes.guess_type(file_path.name)[0] or "audio/wav"
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'
                 f"Content-Type: {ctype}\r\n\r\n".encode() + file_path.read_bytes() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _retry_after(headers, attempt: int) -> float:
    try:
        ra = float(headers.get("retry-after", ""))
    except ValueError:
        ra = 0.0
    return min(max(ra + 0.5, 2.0 ** min(attempt, 6)), 900.0)


def transcribe(base_url: str, key: str, model: str, path: Path, prompt: str | None) -> tuple[dict, float, int]:
    """POST one file; returns (json, latency of the successful call, number of 429s).
    Raises RuntimeError (without request details) when retries are exhausted."""
    fields = {"model": model, "language": "vi", "temperature": "0", "response_format": "verbose_json"}
    if prompt:
        fields["prompt"] = prompt
    body, ctype = _multipart(fields, path)
    n429, other = 0, 0
    while True:
        req = urllib.request.Request(
            f"{base_url.rstrip('/')}/audio/transcriptions", data=body, method="POST",
            headers={"Authorization": "Bearer " + key, "Content-Type": ctype, "User-Agent": "voxhire-stt-bench/1.0"})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.loads(r.read())
            return data, time.perf_counter() - t0, n429
        except urllib.error.HTTPError as e:
            if e.code == 429 and n429 < MAX_429_ATTEMPTS:
                wait = _retry_after(e.headers, n429)
                n429 += 1
                print(f"  429, waiting {wait:.0f}s (retry {n429})", flush=True)
                time.sleep(wait)
                continue
            if e.code >= 500 and other < MAX_OTHER_ATTEMPTS:
                other += 1
                time.sleep(2.0 ** other)
                continue
            raise RuntimeError(f"HTTP {e.code}: {e.read()[:200].decode(errors='replace')}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if other < MAX_OTHER_ATTEMPTS:
                other += 1
                time.sleep(2.0 ** other)
                continue
            raise RuntimeError(f"network error: {type(e).__name__}") from None


# ---------- main ----------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", required=True, choices=sorted(CONFIGS))
    ap.add_argument("--mode", required=True, choices=("plain", "vocab"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--manifest", type=Path, default=STT_DIR / "manifest.jsonl")
    ap.add_argument("--data", type=Path, default=STT_DIR / "data")
    ap.add_argument("--out", type=Path, default=STT_DIR / "runs")
    args = ap.parse_args()

    rows = [json.loads(l) for l in args.manifest.read_text().splitlines() if l.strip()]
    items = build_items(rows, args.data, args.mode, args.limit)
    model, price = CONFIGS[args.config]
    durs = [it["duration_s"] for it in items]
    est = cost_usd(billed_seconds(durs), price)
    print(f"{args.config}/{args.mode}: {len(items)} requests, audio {sum(durs):.0f}s, "
          f"billed {billed_seconds(durs):.0f}s (10 s minimum per request), est. cost ${est:.4f} (cap ${COST_CAP_USD})")
    if est > COST_CAP_USD:
        print("estimate above the cap, aborting")
        return 1
    if args.dry_run:
        return 0

    args.out.mkdir(exist_ok=True)
    prompts = build_prompts(rows)
    (args.out / "prompts.json").write_text(json.dumps(prompts, ensure_ascii=False, indent=1))
    env = read_env(("STT_VI_BASE_URL", "STT_VI_API_KEY"))
    out_path = args.out / f"{args.config}-{args.mode}.jsonl"
    # Resume: keep successful rows from an earlier interrupted run, redo the rest.
    done = {}
    if out_path.exists():
        for l in out_path.read_text().splitlines():
            r = json.loads(l)
            if "error" not in r:
                done[r["id"]] = r
    with out_path.open("w") as f:
        for r in done.values():
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        todo = [it for it in items if it["id"] not in done]
        print(f"resuming: {len(done)} done, {len(todo)} to do", flush=True)
        last_start = 0.0
        for i, it in enumerate(todo, 1):
            time.sleep(max(0.0, last_start + MIN_INTERVAL_S - time.monotonic()))
            last_start = time.monotonic()
            prompt = None
            if args.mode == "vocab":
                prompt = prompts["oracle_prompt"] if it["set"] == "vimedcss" else prompts["it_prompt"]
            try:
                resp, lat, n429 = transcribe(env["STT_VI_BASE_URL"], env["STT_VI_API_KEY"], model, it["path"], prompt)
                rec = make_record(it, args.config, args.mode, resp, lat, n429)
            except RuntimeError as e:
                rec = {"id": it["id"], "set": it["set"], "cond": it["cond"], "config": args.config,
                       "mode": args.mode, "error": str(e)}
                print(f"  error on {it['id']}: {e}", flush=True)
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            if i % 25 == 0 or i == len(todo):
                print(f"  {i}/{len(todo)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
