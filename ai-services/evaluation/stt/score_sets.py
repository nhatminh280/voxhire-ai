"""Scoring for the FLEURS / tech-test sets: per-set runs plus an ASCII-word accuracy in place of the ViMedCSS English spans.

These sets have no annotated English spans, so the "foreign word" set is derived from the reference itself.
ASCII-term rule: a word of `normalize(ref)` is scored when
  (a) it is only a-z0-9,
  (b) it has at least one letter (pure numbers such as `2024` are dropped), and
  (c) it has a digit or one of f j w z, or it is NOT a valid unaccented Vietnamese syllable
      (onset + vowel nucleus + coda, see is_vi_syllable).
Limit: English words that look like a Vietnamese syllable (`in`, `net`, `mac`, `pin`, `ai`) are dropped, so the count
is lower than the real number of English words. The report prints kept/dropped counts and the 15 commonest of each.
Accuracy = 1 - cs_wer from score.score_run (aligned by score.cs_stats), None when no term is scored.
"""
import argparse
import json
import re
from collections import Counter
from pathlib import Path

from normalize import normalize
from run_groq import IT_PROMPT
from score import load_jsonl, load_refs, score_run

STT_DIR = Path(__file__).resolve().parent
RUN_NAME = re.compile(r".+-(plain|it)$")  # run file stem: <config>-<mode>
SETS = ("fleurs", "techtest")
TOP_N = 15

# Unaccented Vietnamese syllable: [onset] nucleus [coda]. Longest onsets first so the alternation is greedy.
ONSETS = ("ngh", "gh", "kh", "nh", "ng", "ph", "th", "tr", "ch", "gi", "qu",
          "b", "c", "d", "g", "h", "k", "l", "m", "n", "p", "q", "r", "s", "t", "v", "x")
NUCLEI = ("ai", "ao", "au", "ay", "eo", "ia", "iu", "oa", "oe", "oi", "ua", "ui", "uy", "a", "e", "i", "o", "u", "y")
CODAS = ("ch", "ng", "nh", "c", "m", "n", "p", "t")
VI_SYLLABLE = re.compile(f"(?:{'|'.join(ONSETS)})?(?:{'|'.join(NUCLEI)})(?:{'|'.join(CODAS)})?")
FOREIGN_LETTERS = set("fjwz")  # not Vietnamese letters: a word holding one is kept whatever its shape
_ASCII_WORD = re.compile(r"[a-z0-9]*[a-z][a-z0-9]*")


def is_vi_syllable(tok: str) -> bool:
    """True when `tok` is a valid unaccented Vietnamese syllable."""
    return VI_SYLLABLE.fullmatch(tok) is not None


def _is_ascii_candidate(tok: str) -> bool:
    return _ASCII_WORD.fullmatch(tok) is not None


def _kept(tok: str) -> bool:
    """An ASCII candidate (rules a, b) that passes rule c."""
    return any(c.isdigit() or c in FOREIGN_LETTERS for c in tok) or not is_vi_syllable(tok)


def ascii_terms(ref_text: str) -> list[str]:
    """Scored ASCII words of the reference, in order, repeats kept."""
    return [t for t in normalize(ref_text).split() if _is_ascii_candidate(t) and _kept(t)]


def load_refs_with_terms(manifest: Path) -> dict[str, dict]:
    """score.load_refs plus `en_spans = ascii_terms(text)` on every row (in memory only)."""
    refs = load_refs(manifest)
    for r in refs.values():
        r["en_spans"] = ascii_terms(r["text"])
    return refs


def _facts(refs: dict[str, dict]) -> dict:
    toks = [t for r in refs.values() for t in normalize(r["text"]).split()]
    cand = [t for t in toks if _is_ascii_candidate(t)]
    kept = Counter(t for t in cand if _kept(t))
    dropped = Counter(t for t in cand if not _kept(t))
    return {
        "utts": len(refs), "minutes": sum(r["duration_s"] for r in refs.values()) / 60,
        "ascii_tokens_kept": sum(kept.values()), "ascii_tokens_dropped": sum(dropped.values()),
        "top_kept": [[w, c] for w, c in kept.most_common(TOP_N)],
        "top_dropped": [[w, c] for w, c in dropped.most_common(TOP_N)],
        "digit_token_share": sum(any(c.isdigit() for c in t) for t in toks) / len(toks) if toks else None,
    }


def _add_ascii_acc(res: dict) -> None:
    """Next to term_acc: ascii_terms (tokens scored) and ascii_acc = 1 - cs_wer, None when nothing was scored."""
    for v in res.values():
        if isinstance(v, dict) and "raw" in v:
            for block in ("raw", "filt"):
                b = v[block]
                b["ascii_terms"] = b["terms"]
                b["ascii_acc"] = 1 - b["cs_wer"] if b["terms"] > 0 else None


def score_set(set_dir: Path, manifest: Path) -> dict:
    """Score every <config>-<mode>.jsonl (mode plain or it) in `set_dir`; other files are ignored."""
    refs = load_refs_with_terms(manifest)
    out = {"facts": _facts(refs), "runs": {}}
    for p in sorted(set_dir.glob("*.jsonl")):
        if not RUN_NAME.match(p.stem):
            continue
        recs = load_jsonl(p)
        for r in recs:
            r.setdefault("ref_id", r["id"].split("__", 1)[0])
        it = p.stem.endswith("-it")
        res = score_run(recs, refs, set(), None, IT_PROMPT if it else None)
        _add_ascii_acc(res)
        out["runs"][p.stem] = res
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--runs", type=Path, default=None, help="default: runs/bo-moi")
    args = ap.parse_args(argv)
    runs = args.runs or STT_DIR / "runs" / "bo-moi"
    out = {"sets": {}, "meta": {}}
    for s in SETS:
        manifest = STT_DIR / f"manifest.{s}.jsonl"
        if (runs / s).is_dir() and manifest.exists():
            out["sets"][s] = score_set(runs / s, manifest)
    meta = runs / "fw-meta.json"  # written by the Kaggle notebook: versions, GPU, HF revisions
    if meta.exists():
        out["meta"]["fw"] = json.loads(meta.read_text())
    (runs / "scores.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for s, r in out["sets"].items():
        for name, run in r["runs"].items():
            g = run.get(f"{s}/clean")
            if g:
                acc = g["raw"]["ascii_acc"]
                print(f"{s:9s} {name:20s} WER raw {g['raw']['wer']:.3f} filt {g['filt']['wer']:.3f} "
                      f"ascii {'n/a' if acc is None else f'{acc:.3f}'} (n={g['raw']['ascii_terms']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
