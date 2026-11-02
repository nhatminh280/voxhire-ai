"""Scoring for the STT benchmark: hallucination filter, WER/CER, code-switch metrics, aggregation.

Every system goes through `normalize.normalize` first (NFC, lowercase, no punctuation, tones kept).
Digits are kept and decimals are split (`0,98` -> `0 98`), so spelled-out numerals count as errors.
"""
import argparse
import datetime
import json
import re
from collections import defaultdict
from pathlib import Path

import jiwer
import numpy as np

from normalize import normalize
from run_groq import MIN_BILLED_S

STT_DIR = Path(__file__).resolve().parent
RUN_NAME = re.compile(r".+-(plain|vocab|vocabnat)$")  # run file stem: <config>-<mode>

# ---------- hallucination filter (starting thresholds, Claude chọn) ----------

NO_SPEECH_PROB_MAX = 0.6
AVG_LOGPROB_MIN = -1.0
COMPRESSION_RATIO_MAX = 2.4
SHORT_AUDIO_S = 0.6
FALSE_DROP_HALLUC_WER = 0.5  # (Claude chọn) a wiped speech utterance whose raw WER is above this was already a hallucination
FALSE_DROP_HALF_RIGHT = 0.5  # (Claude chọn) a wiped utterance with at least this share of reference words heard right (hits / N)
CONF_RULES = ("no_speech", "compression")  # the confidence-only subset of the filter (no blocklist, no short-audio rule)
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


def segment_dropped(seg: dict, conf_only: bool = False) -> bool:
    """True when one segment looks like a hallucination. conf_only = only the no_speech/logprob/compression rules."""
    why = drop_reason(seg)
    return why in CONF_RULES if conf_only else why is not None


def apply_filter(segments: list[dict], duration_s: float, conf_only: bool = False) -> str:
    """Join the kept segments; a single-syllable result on audio < 0.6 s is dropped (full filter only)."""
    text = " ".join(s["text"].strip() for s in segments if not segment_dropped(s, conf_only)).strip()
    if not conf_only and duration_s < SHORT_AUDIO_S and len(normalize(text).split()) == 1:
        return ""
    return text


def raw_text(rec: dict) -> str:
    """Unfiltered output: concatenated segments (falls back to top-level text)."""
    segs = rec.get("segments") or []
    return " ".join(s["text"].strip() for s in segs).strip() if segs else (rec.get("text") or "").strip()


def filtered_text(rec: dict, conf_only: bool = False) -> str:
    segs = rec.get("segments") or []
    if not segs:  # no confidence info: only the text-level rules can apply
        segs = [{"text": rec.get("text") or ""}]
    return apply_filter(segs, rec.get("duration_s", 99.0), conf_only)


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
    res = {"terms": 0, "terms_hit": 0, "cs_tokens": 0, "cs_errors": 0, "per_term": [],
           "terms_unanchored": 0, "terms_unanchored_hit": 0}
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
        else:  # span not found in the normalised reference (annotator spelling differs): a hit then copies the oracle spelling
            res["terms_unanchored"] += 1
            res["terms_unanchored_hit"] += hit
    return res


def count_unanchored(rows: list[dict]) -> dict:
    """How many en_spans of the ViMedCSS manifest rows cannot be found in their own normalised reference."""
    total = bad = 0
    for r in rows:
        ref_t = normalize(r["text"]).split()
        for span in r.get("en_spans", []):
            toks = normalize(span).split()
            if toks:
                total += 1
                bad += _find(ref_t, toks) < 0
    return {"en_spans": total, "unanchored": bad}


def _count(seq: list[str], sub: tuple[str, ...]) -> int:
    """Non-overlapping occurrences of a token run."""
    n, i, k = 0, 0, len(sub)
    while i <= len(seq) - k:
        if tuple(seq[i:i + k]) == sub:
            n, i = n + 1, i + k
        else:
            i += 1
    return n


def term_fp_stats(ref: str, hyp: str, terms) -> dict:
    """Term precision parts on normalised strings: for each vocabulary term (token tuple), true positives are
    min(hyp count, ref count) and false positives the occurrences in the hypothesis beyond the reference count."""
    ref_t, hyp_t = ref.split(), hyp.split()
    tp = fp = 0
    for t in terms:
        h, r = _count(hyp_t, t), _count(ref_t, t)
        tp += min(h, r)
        fp += max(0, h - r)
    return {"tp": tp, "fp": fp}

# ---------- stats helpers ----------

def percentile(values: list[float], q: float) -> float:
    return float(np.percentile(values, q)) if values else float("nan")


BOOTSTRAP_ITERS = 2000  # (Claude chọn)
BOOTSTRAP_SEED = 0  # (Claude chọn)
# Words of the oracle prompt prefix that a reference sentence is unlikely to contain; used to spot prompt leakage.
LEAK_PHRASE = normalize("thuật ngữ")
PROMPT_COPY_NGRAM = 4  # (Claude chọn) words in a run shared with the passage prompt that counts as copying it


def _ngrams(text: str, n: int = PROMPT_COPY_NGRAM) -> set[tuple[str, ...]]:
    toks = normalize(text).split()
    return {tuple(toks[i:i + n]) for i in range(len(toks) - n + 1)}


def prompt_copy(ref: str, hyp: str, prompt: str) -> bool:
    """True when the hypothesis holds an n-gram of the passage prompt that the reference does not hold."""
    return bool((_ngrams(hyp) & _ngrams(prompt)) - _ngrams(ref))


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


TERM_SETS = ("list", "nat", "all")  # vocabulary sets for term precision: list prompt, natural passage, every oracle term


def _prec(tp: int, fp: int):
    return tp / (tp + fp) if tp + fp else None


def _speech_stats(recs: list[dict], refs: dict[str, dict], covered: set[str], term_sets: dict | None = None,
                  copy_prompt: str | None = None) -> dict:
    """Metrics for one (set, cond) group of ViMedCSS records; raw and filtered variants.
    `copy_prompt` = the vocabnat passage, to count utterances that copy it (None for other modes)."""
    ts = {k: (term_sets or {}).get(k, set()) for k in TERM_SETS}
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
        nat = [(s, h) for *_, c in rows for s, h in c["per_term"] if tuple(normalize(s).split()) in ts["nat"]]
        fp = {}
        for k in TERM_SETS:  # false positives: vocabulary terms in the output beyond what the reference says
            tot = [term_fp_stats(ref, hyp, ts[k]) for ref, hyp, *_ in rows]
            tp_, fp_ = sum(t["tp"] for t in tot), sum(t["fp"] for t in tot)
            fp[k] = {"tp": tp_, "fp": fp_, "prec": _prec(tp_, fp_)}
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
            "term_acc_nat": (sum(h for _, h in nat) / len(nat)) if nat else None,
            "terms_nat": len(nat),
            "term_fp": fp,
            "terms_unanchored": sum(c["terms_unanchored"] for *_, c in rows),
            "terms_unanchored_hit": sum(c["terms_unanchored_hit"] for *_, c in rows),
            "empty": sum(1 for _, h, *_ in rows if not h) / len(rows),
            "err": err.tolist(), "n_words": n.tolist(), "ids": [r["id"] for r in recs],
        }
    # false drop: speech utterances with non-empty raw output wiped to empty by the filter
    changed = sum(1 for r in recs if normalize(raw_text(r)) != normalize(filtered_text(r)))
    out["drop_reasons"] = count_drop_reasons(recs)
    # split the wiped ones by raw utterance WER: above the threshold the output was already a hallucination
    halluc_ids, good_ids, half_ids, half_halluc = [], [], [], 0
    for r in recs:
        if normalize(raw_text(r)) and not normalize(filtered_text(r)):
            e = word_errors(normalize(refs[r["ref_id"]]["text"]), normalize(raw_text(r)))
            bad = (e["S"] + e["D"] + e["I"]) / max(1, e["N"]) > FALSE_DROP_HALLUC_WER
            (halluc_ids if bad else good_ids).append(r["ref_id"])
            if e["H"] / max(1, e["N"]) >= FALSE_DROP_HALF_RIGHT:  # heard right before the filter wiped it
                half_ids.append(r["ref_id"])
                half_halluc += bad
    out["false_drop_halluc"], out["false_drop_good"] = len(halluc_ids), len(good_ids)
    out["false_drop_halluc_ref_ids"], out["false_drop_good_ref_ids"] = halluc_ids, good_ids
    out["false_drop_ref_ids"] = halluc_ids + good_ids
    out["false_drop_half_right"], out["false_drop_half_right_halluc"] = len(half_ids), half_halluc
    out["false_drop_half_right_ref_ids"] = half_ids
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
    out["prompt_copy"] = (sum(prompt_copy(refs[r["ref_id"]]["text"], raw_text(r), copy_prompt) for r in recs)
                          if copy_prompt else None)
    out["false_drop"] = (len(halluc_ids) + len(good_ids)) / len(recs)
    out["filter_changed"] = changed / len(recs)
    lat = [r["latency_s"] for r in recs if "latency_s" in r]
    out["latency_p50"], out["latency_p95"] = percentile(lat, 50), percentile(lat, 95)
    return out


def _nonspeech_stats(recs: list[dict], refs: dict[str, dict]) -> dict:
    """Hallucination rate on clips without speech: raw, after the confidence-only rules, after the full filter."""
    by_kind = defaultdict(lambda: [0, 0, 0, 0])
    examples = []
    for r in recs:
        kind = refs[r["ref_id"]].get("kind", "?")
        raw, filt, conf = normalize(raw_text(r)), normalize(filtered_text(r)), normalize(filtered_text(r, conf_only=True))
        by_kind[kind][0] += 1
        by_kind[kind][1] += bool(raw)
        by_kind[kind][2] += bool(filt)
        by_kind[kind][3] += bool(conf)
        if filt and len(examples) < 3:
            examples.append(filtered_text(r)[:80])
    n = len(recs)
    lat = [r["latency_s"] for r in recs if "latency_s" in r]
    return {
        "n": n,
        "halluc_raw": sum(v[1] for v in by_kind.values()) / n,
        "halluc_filt": sum(v[2] for v in by_kind.values()) / n,
        "halluc_conf": sum(v[3] for v in by_kind.values()) / n,
        "by_kind": {k: {"n": v[0], "raw": v[1], "filt": v[2], "conf": v[3]} for k, v in by_kind.items()},
        "examples_after_filter": examples, "drop_reasons": count_drop_reasons(recs),
        "max_no_speech_prob": max((sg.get("no_speech_prob") or 0.0 for r in recs for sg in r.get("segments") or []), default=0.0),
        "min_avg_logprob": min((sg.get("avg_logprob") or 0.0 for r in recs for sg in r.get("segments") or []), default=0.0),
        "latency_p50": percentile(lat, 50), "latency_p95": percentile(lat, 95),
    }


def score_run(recs: list[dict], refs: dict[str, dict], covered: set[str], term_sets: dict | None = None,
              copy_prompt: str | None = None) -> dict:
    """Score one runs/<config>-<mode>.jsonl; errored records are counted and excluded.
    `term_sets` = {"list"|"nat"|"all": set of token tuples} for term precision; `copy_prompt` = vocabnat passage."""
    ok = [r for r in recs if "error" not in r]
    res = {"errors": len(recs) - len(ok), "requests": len(recs)}
    groups = defaultdict(list)
    for r in ok:
        groups[(r["set"], r["cond"])].append(r)
    for (set_name, cond), g in sorted(groups.items()):
        res[f"{set_name}/{cond}"] = _nonspeech_stats(g, refs) if set_name == "nonspeech" else _speech_stats(g, refs, covered, term_sets, copy_prompt)
    res["retries_429"] = sum(r.get("retries_429", 0) for r in recs)
    # how many segments carry a usable no_speech_prob (turbo returns 0 everywhere = no signal; Azure returns none)
    nsp = [sg.get("no_speech_prob") for r in ok for sg in r.get("segments") or []]
    res["seg_total"], res["seg_nsp_known"] = len(nsp), sum(v is not None for v in nsp)
    res["seg_nsp_pos"] = sum(1 for v in nsp if (v or 0.0) > 0)
    # billing: Groq charges at least MIN_BILLED_S per request
    durs = [r["duration_s"] for r in ok]
    res["audio_s"] = float(sum(durs))
    res["billed_s"] = float(sum(max(MIN_BILLED_S, d) for d in durs))
    return res


def _tokens(terms) -> set[tuple[str, ...]]:
    return {t for t in (tuple(normalize(x).split()) for x in terms) if t}


def run_dates(recs: list[dict], path: Path) -> dict:
    """Run date(s) stored in the records; old runs have none, so fall back to the file's modification date."""
    dates = sorted({r["run_date"] for r in recs if r.get("run_date")})
    if dates:
        return {"dates": dates, "source": "record"}
    return {"dates": [datetime.date.fromtimestamp(path.stat().st_mtime).isoformat()], "source": "mtime"}


def score_all(runs_dir: Path, manifest: Path) -> dict:
    refs = load_refs(manifest)
    prompts = json.loads((runs_dir / "prompts.json").read_text()) if (runs_dir / "prompts.json").exists() else {}
    covered = {t.lower() for t in prompts.get("oracle_terms_in_prompt", [])}
    nat_covered = {t.lower() for t in prompts.get("vocabnat_terms", [])}
    out = {"runs": {}, "prompts": {k: v for k, v in prompts.items() if k not in ("oracle_prompt", "vocabnat_prompt")}}
    sp = [r for r in refs.values() if r["set"] == "vimedcss"]
    ns = [r for r in refs.values() if r["set"] == "nonspeech"]
    term_sets = {"list": _tokens(prompts.get("oracle_terms_in_prompt", [])), "nat": _tokens(prompts.get("vocabnat_terms", [])),
                 "all": _tokens(t for r in sp for t in r.get("en_spans", []))}
    un = count_unanchored(sp)
    out["facts"] = {  # dataset facts for the report, read from the manifest
        "speech_utts": len(sp), "speech_minutes": sum(r["duration_s"] for r in sp) / 60,
        "nonspeech_clips": len(ns), "nonspeech_minutes": sum(r["duration_s"] for r in ns) / 60,
        "min_clip_s": min(r["duration_s"] for r in sp + ns),
        "en_spans_total": un["en_spans"], "en_spans_unanchored": un["unanchored"],
    }
    for p in sorted(runs_dir.glob("*.jsonl")):
        if not RUN_NAME.match(p.stem):  # only <config>-<mode>.jsonl are runs; anything else is ignored
            continue
        recs = load_jsonl(p)
        for r in recs:
            r.setdefault("ref_id", r["id"].split("__", 1)[0])
        mode = p.stem.rsplit("-", 1)[1]
        nat = mode == "vocabnat"
        out["runs"][p.stem] = score_run(recs, refs, nat_covered if nat else covered, term_sets,
                                        prompts.get("vocabnat_prompt") if nat else None)
        out["runs"][p.stem]["run_date"] = run_dates(recs, p)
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
            elif isinstance(v, dict) and "halluc_raw" in v:
                print(f"{name:22s} {k:18s} halluc raw {v['halluc_raw']:.3f} conf-only {v['halluc_conf']:.3f} filt {v['halluc_filt']:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
