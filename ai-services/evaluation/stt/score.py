"""Scoring for the STT benchmark: hallucination filter, WER/CER, code-switch metrics, aggregation.

Every system goes through `normalize.normalize` first (NFC, lowercase, no punctuation, tones kept).
Digits are kept and decimals are split (`0,98` -> `0 98`), so spelled-out numerals count as errors.
"""
import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

import jiwer
import numpy as np

from normalize import normalize
from run_groq import MIN_BILLED_S

STT_DIR = Path(__file__).resolve().parent
RUN_NAME = re.compile(r".+-(plain|vocab)$")  # run file stem: <config>-<mode>

# ---------- hallucination filter (starting thresholds, Claude chọn) ----------

NO_SPEECH_PROB_MAX = 0.6
AVG_LOGPROB_MIN = -1.0
COMPRESSION_RATIO_MAX = 2.4
SHORT_AUDIO_S = 0.6
# Phrases Whisper tends to invent on silence/noise (stored normalised).
BLOCKLIST = [normalize(p) for p in (
    "hãy subscribe cho kênh",
    "cảm ơn các bạn đã theo dõi",
    "đăng ký kênh",
    "hẹn gặp lại các bạn trong video",
    "cảm ơn các bạn đã xem video",
)]


def drop_reason(seg: dict) -> str | None:
    """Why one segment looks like a hallucination: 'no_speech', 'compression', 'blocklist' or None (kept)."""
    # `or 0.0`: Groq can return null for these fields
    if (seg.get("no_speech_prob") or 0.0) > NO_SPEECH_PROB_MAX and (seg.get("avg_logprob") or 0.0) < AVG_LOGPROB_MIN:
        return "no_speech"
    if (seg.get("compression_ratio") or 0.0) > COMPRESSION_RATIO_MAX:
        return "compression"
    norm = normalize(seg.get("text", ""))
    return "blocklist" if any(b in norm for b in BLOCKLIST) else None


def segment_dropped(seg: dict) -> bool:
    """True when one segment looks like a hallucination."""
    return drop_reason(seg) is not None


def apply_filter(segments: list[dict], duration_s: float) -> str:
    """Join the kept segments; a single-syllable result on audio < 0.6 s is dropped."""
    text = " ".join(s["text"].strip() for s in segments if not segment_dropped(s)).strip()
    if duration_s < SHORT_AUDIO_S and len(normalize(text).split()) == 1:
        return ""
    return text


def raw_text(rec: dict) -> str:
    """Unfiltered output: concatenated segments (falls back to top-level text)."""
    segs = rec.get("segments") or []
    return " ".join(s["text"].strip() for s in segs).strip() if segs else (rec.get("text") or "").strip()


def filtered_text(rec: dict) -> str:
    segs = rec.get("segments") or []
    if not segs:  # no confidence info: only the text-level rules can apply
        segs = [{"text": rec.get("text") or ""}]
    return apply_filter(segs, rec.get("duration_s", 99.0))


# ---------- WER / CER ----------

def word_errors(ref: str, hyp: str) -> dict:
    """Word-level counts and alignment chunks for one normalised pair."""
    out = jiwer.process_words([ref], [hyp])
    return {"S": out.substitutions, "D": out.deletions, "I": out.insertions, "H": out.hits,
            "N": len(ref.split()), "chunks": out.alignments[0]}


def wer(refs: list[str], hyps: list[str]) -> float:
    """Corpus WER on already-normalised strings."""
    errs = [word_errors(r, h) for r, h in zip(refs, hyps)]
    return sum(e["S"] + e["D"] + e["I"] for e in errs) / sum(e["N"] for e in errs)


def cer(refs: list[str], hyps: list[str]) -> float:
    out = jiwer.process_characters(refs, hyps)
    return (out.substitutions + out.deletions + out.insertions) / sum(len(r) for r in refs)


def _find(seq: list[str], sub: list[str], start: int = 0) -> int:
    for i in range(start, len(seq) - len(sub) + 1):
        if seq[i:i + len(sub)] == sub:
            return i
    return -1


def cs_stats(ref: str, hyp: str, spans: list[str]) -> dict:
    """Code-switch metrics: term hit (span found as a token run in the hypothesis) and
    reference-token errors (substitution/deletion) inside the span positions."""
    ref_t, hyp_t = normalize(ref).split(), normalize(hyp).split()
    chunks = jiwer.process_words([" ".join(ref_t)], [" ".join(hyp_t)]).alignments[0]
    bad = set()
    for c in chunks:
        if c.type in ("substitute", "delete"):
            bad.update(range(c.ref_start_idx, c.ref_end_idx))
    res = {"terms": 0, "terms_hit": 0, "cs_tokens": 0, "cs_errors": 0, "per_term": []}
    cursor = 0
    for span in spans:
        toks = normalize(span).split()
        if not toks:
            continue
        pos = _find(ref_t, toks, cursor)
        if pos < 0:
            pos = _find(ref_t, toks)
        hit = _find(hyp_t, toks) >= 0
        res["terms"] += 1
        res["terms_hit"] += hit
        res["per_term"].append((span, hit))
        if pos >= 0:
            cursor = pos + len(toks)
            res["cs_tokens"] += len(toks)
            res["cs_errors"] += sum(1 for i in range(pos, pos + len(toks)) if i in bad)
    return res


# ---------- stats helpers ----------

def percentile(values: list[float], q: float) -> float:
    return float(np.percentile(values, q)) if values else float("nan")


BOOTSTRAP_ITERS = 2000  # (Claude chọn)
BOOTSTRAP_SEED = 0  # (Claude chọn)
# Words of the oracle prompt prefix that a reference sentence is unlikely to contain; used to spot prompt leakage.
LEAK_PHRASE = normalize("thuật ngữ")


def bootstrap_ci(err: np.ndarray, n: np.ndarray, iters: int = BOOTSTRAP_ITERS, seed: int = BOOTSTRAP_SEED) -> tuple[float, float]:
    """95% CI of corpus WER (sum errors / sum words) by resampling utterances."""
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(err), size=(iters, len(err)))
    w = err[idx].sum(1) / n[idx].sum(1)
    return float(np.percentile(w, 2.5)), float(np.percentile(w, 97.5))


def paired_delta_ci(err_a: np.ndarray, err_b: np.ndarray, n: np.ndarray,
                    iters: int = BOOTSTRAP_ITERS, seed: int = BOOTSTRAP_SEED):
    """WER(b) - WER(a) with a paired bootstrap 95% CI (same utterances, same resamples)."""
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(n), size=(iters, len(n)))
    d = (err_b[idx].sum(1) - err_a[idx].sum(1)) / n[idx].sum(1)
    point = (err_b.sum() - err_a.sum()) / n.sum()
    return float(point), float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))


# ---------- aggregation ----------

def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


def load_refs(manifest: Path) -> dict[str, dict]:
    return {r["id"]: r for r in load_jsonl(manifest)}


def count_drop_reasons(recs: list[dict]) -> dict[str, int]:
    """Number of segments dropped by each filter rule (first matching rule per segment)."""
    reasons: dict[str, int] = defaultdict(int)
    for r in recs:
        for sg in r.get("segments") or []:
            why = drop_reason(sg)
            if why:
                reasons[why] += 1
    return dict(reasons)


def _speech_stats(recs: list[dict], refs: dict[str, dict], covered: set[str]) -> dict:
    """Metrics for one (set, cond) group of ViMedCSS records; raw and filtered variants."""
    out = {"n": len(recs)}
    for name, fn in (("raw", raw_text), ("filt", filtered_text)):
        rows = []
        for r in recs:
            ref_row = refs[r["ref_id"]]
            ref, hyp = normalize(ref_row["text"]), normalize(fn(r))
            e = word_errors(ref, hyp)
            cs = cs_stats(ref_row["text"], fn(r), ref_row.get("en_spans", []))
            rows.append((ref, hyp, e, cs))
        err = np.array([e["S"] + e["D"] + e["I"] for _, _, e, _ in rows], float)
        n = np.array([e["N"] for _, _, e, _ in rows], float)
        terms = sum(c["terms"] for *_, c in rows)
        cov = [(s, h) for *_, c in rows for s, h in c["per_term"] if s.lower() in covered]
        unc = [(s, h) for *_, c in rows for s, h in c["per_term"] if s.lower() not in covered]
        lo, hi = bootstrap_ci(err, n)
        out[name] = {
            "wer": float(err.sum() / n.sum()), "wer_ci": [lo, hi],
            "cer": cer([r for r, *_ in rows], [h for _, h, *_ in rows]),
            "cs_wer": sum(c["cs_errors"] for *_, c in rows) / max(1, sum(c["cs_tokens"] for *_, c in rows)),
            "term_acc": sum(c["terms_hit"] for *_, c in rows) / max(1, terms),
            "terms": terms,
            "term_acc_covered": (sum(h for _, h in cov) / len(cov)) if cov else None,
            "terms_covered": len(cov),
            "term_acc_uncovered": (sum(h for _, h in unc) / len(unc)) if unc else None,
            "terms_uncovered": len(unc),
            "empty": sum(1 for _, h, *_ in rows if not h) / len(rows),
            "err": err.tolist(), "n_words": n.tolist(), "ids": [r["id"] for r in recs],
        }
    # false drop: speech utterances with non-empty raw output wiped to empty by the filter
    wiped = sum(1 for r in recs if normalize(raw_text(r)) and not normalize(filtered_text(r)))
    changed = sum(1 for r in recs if normalize(raw_text(r)) != normalize(filtered_text(r)))
    out["drop_reasons"] = count_drop_reasons(recs)
    # of the wiped outputs, how many were mostly right before the filter (utterance WER <= 50%)
    good = 0
    wiped_ids = []
    for r in recs:
        if normalize(raw_text(r)) and not normalize(filtered_text(r)):
            wiped_ids.append(r["ref_id"])
            e = word_errors(normalize(refs[r["ref_id"]]["text"]), normalize(raw_text(r)))
            good += (e["S"] + e["D"] + e["I"]) / max(1, e["N"]) <= 0.5
    out["false_drop_good"] = good
    out["false_drop_ref_ids"] = wiped_ids
    # error type totals (raw output) and prompt leakage: output holds the prompt's words but the reference does not
    tot = {"S": 0, "D": 0, "I": 0, "N": 0}
    leak = 0
    for r in recs:
        ref, hyp = normalize(refs[r["ref_id"]]["text"]), normalize(raw_text(r))
        e = word_errors(ref, hyp)
        for k in tot:
            tot[k] += e[k]
        leak += LEAK_PHRASE in hyp and LEAK_PHRASE not in ref
    out["raw_errors"] = tot
    out["prompt_leak"] = leak
    out["false_drop"] = wiped / len(recs)
    out["filter_changed"] = changed / len(recs)
    lat = [r["latency_s"] for r in recs if "latency_s" in r]
    out["latency_p50"], out["latency_p95"] = percentile(lat, 50), percentile(lat, 95)
    return out


def _nonspeech_stats(recs: list[dict], refs: dict[str, dict]) -> dict:
    """Hallucination rate on clips without speech, before and after the filter."""
    by_kind = defaultdict(lambda: [0, 0, 0])
    examples = []
    for r in recs:
        kind = refs[r["ref_id"]].get("kind", "?")
        raw, filt = normalize(raw_text(r)), normalize(filtered_text(r))
        by_kind[kind][0] += 1
        by_kind[kind][1] += bool(raw)
        by_kind[kind][2] += bool(filt)
        if filt and len(examples) < 3:
            examples.append(filtered_text(r)[:80])
    n = len(recs)
    lat = [r["latency_s"] for r in recs if "latency_s" in r]
    return {
        "n": n,
        "halluc_raw": sum(v[1] for v in by_kind.values()) / n,
        "halluc_filt": sum(v[2] for v in by_kind.values()) / n,
        "by_kind": {k: {"n": v[0], "raw": v[1], "filt": v[2]} for k, v in by_kind.items()},
        "examples_after_filter": examples, "drop_reasons": count_drop_reasons(recs),
        "max_no_speech_prob": max((sg.get("no_speech_prob") or 0.0 for r in recs for sg in r.get("segments") or []), default=0.0),
        "min_avg_logprob": min((sg.get("avg_logprob") or 0.0 for r in recs for sg in r.get("segments") or []), default=0.0),
        "latency_p50": percentile(lat, 50), "latency_p95": percentile(lat, 95),
    }


def score_run(recs: list[dict], refs: dict[str, dict], covered: set[str]) -> dict:
    """Score one runs/<config>-<mode>.jsonl; errored records are counted and excluded."""
    ok = [r for r in recs if "error" not in r]
    res = {"errors": len(recs) - len(ok), "requests": len(recs)}
    groups = defaultdict(list)
    for r in ok:
        groups[(r["set"], r["cond"])].append(r)
    for (set_name, cond), g in sorted(groups.items()):
        res[f"{set_name}/{cond}"] = _nonspeech_stats(g, refs) if set_name == "nonspeech" else _speech_stats(g, refs, covered)
    res["retries_429"] = sum(r.get("retries_429", 0) for r in recs)
    # billing: Groq charges at least MIN_BILLED_S per request
    durs = [r["duration_s"] for r in ok]
    res["audio_s"] = float(sum(durs))
    res["billed_s"] = float(sum(max(MIN_BILLED_S, d) for d in durs))
    return res


def score_all(runs_dir: Path, manifest: Path) -> dict:
    refs = load_refs(manifest)
    prompts = json.loads((runs_dir / "prompts.json").read_text()) if (runs_dir / "prompts.json").exists() else {}
    covered = {t.lower() for t in prompts.get("oracle_terms_in_prompt", [])}
    out = {"runs": {}, "prompts": {k: v for k, v in prompts.items() if k != "oracle_prompt"}}
    sp = [r for r in refs.values() if r["set"] == "vimedcss"]
    ns = [r for r in refs.values() if r["set"] == "nonspeech"]
    out["facts"] = {  # dataset facts for the report, read from the manifest
        "speech_utts": len(sp), "speech_minutes": sum(r["duration_s"] for r in sp) / 60,
        "nonspeech_clips": len(ns), "nonspeech_minutes": sum(r["duration_s"] for r in ns) / 60,
        "min_clip_s": min(r["duration_s"] for r in sp + ns),
    }
    for p in sorted(runs_dir.glob("*.jsonl")):
        if not RUN_NAME.match(p.stem):  # only <config>-<mode>.jsonl are runs; anything else is ignored
            continue
        recs = load_jsonl(p)
        for r in recs:
            r.setdefault("ref_id", r["id"].split("__", 1)[0])
        out["runs"][p.stem] = score_run(recs, refs, covered)
    meta = runs_dir / "fw-meta.json"  # written by the Kaggle notebook: versions, GPU, HF revisions
    if meta.exists():
        out["meta"] = {"fw": json.loads(meta.read_text())}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--runs", type=Path, default=STT_DIR / "runs")
    ap.add_argument("--manifest", type=Path, default=STT_DIR / "manifest.jsonl")
    args = ap.parse_args()
    res = score_all(args.runs, args.manifest)
    (args.runs / "scores.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    for name, r in res["runs"].items():
        for k, v in r.items():
            if isinstance(v, dict) and "raw" in v:
                print(f"{name:22s} {k:18s} WER raw {v['raw']['wer']:.3f} filt {v['filt']['wer']:.3f} "
                      f"termacc {v['raw']['term_acc']:.3f} falsedrop {v['false_drop']:.3f}")
            elif isinstance(v, dict):
                print(f"{name:22s} {k:18s} halluc raw {v['halluc_raw']:.3f} filt {v['halluc_filt']:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
