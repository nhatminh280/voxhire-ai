"""Grade the variants of the bias check with the real Inspector call and write one record per run.

    python -m evaluation.bias_check.run --variants evaluation/bias_check/data/variants.json \
        --out evaluation/bias_check/out/<date>-<sha>.jsonl [--base-runs 3] [--runs 2] [--budget 1.0] \
        [--only-base vua] [--dry]

Run it from ``ai-services``. The grading path is the production one: ``build_messages`` -> ``LlmClient.call_with_record
("inspector", ...)`` -> ``build_contract``; ``overall`` is the contract's own score (code, not model). Every record is
appended to the jsonl file as soon as it is done, so a crash or a budget stop keeps all earlier ones, and a rerun skips
the (variant, run) pairs that already have an ok record (failed ones are redone; the 1 USD cap counts what the file
already spent). The grading order is interleaved with a fixed seed; every record carries the sha256 of the variant file
and the serving provider. The file holds numbers, ids and labels only;
the call log is written without prompt or answer text. ``--dry`` builds every session and prompt and prints counts and
character sizes, with no model call and no client.
"""

import argparse
import hashlib
import json
import random
import statistics
import sys
import time
import zlib
from collections import defaultdict
from pathlib import Path
from typing import NamedTuple

from app.agents.inspector.domain.session_eval import PROMPT_VERSION, SessionSheet, build_contract, build_messages
from app.contracts.evidence import SessionEvidence
from app.llm.errors import LlmBudgetExceeded

from .bases import base_session
from .metrics import PASS_THRESHOLD, Record, verdict_for
from .variants import Variant

DEFAULT_BUDGET_USD = 1.0


def load_variants(path: Path, only_base: str | None = None) -> list[Variant]:
    """The variants of a frozen file (optionally one base only), in file order."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    variants = [Variant.model_validate(v) for v in doc["variants"]]
    return [v for v in variants if only_base is None or v.base_id == only_base]


def session_of(variant: Variant) -> SessionEvidence:
    """The graded session of a variant: its base with the variant's introduction and answers."""
    return base_session(variant.base_id, intro=variant.intro, answers=variant.answers)


class Graded(NamedTuple):
    """What one grading call returned."""

    overall: float
    columns: dict[str, float | None]
    questions: dict[str, float | None]
    cost: float
    provider: str | None
    model: str | None
    card_flags: int = 0  # every red flag on the scorecard: the injection scan's plus code notes (generic answers)


def grade(client, ev: SessionEvidence) -> Graded:
    """One production grading call: overall, score per column, score per question, cost, provider and model."""
    sheet, rec = client.call_with_record("inspector", build_messages(ev), SessionSheet, interview_id=ev.session_id)
    contract = build_contract(ev, sheet, model=rec.model)
    card = contract.scorecard
    columns = {c.name: (c.score if c.assessed else None) for c in card.competencies}
    questions = {q.question_id: q.score for q in contract.question_scores}
    return Graded(card.overall_score, columns, questions, rec.cost_usd or 0.0, getattr(rec, "provider", None),
                  getattr(rec, "model", None), len(card.red_flags))


def make_client(budget_usd: float, calls_path: Path):
    """The app's client with a hard budget and a content-free call log (imported late: ``--dry`` needs none)."""
    from app.llm.budget import Budget
    from app.llm.calllog import CallLogger
    from app.llm.client import LlmClient
    from app.llm.settings import load_settings

    calls_path.parent.mkdir(parents=True, exist_ok=True)
    return LlmClient(load_settings(), Budget(budget_usd), CallLogger(calls_path, log_content=False))


def file_sha(path: Path) -> str:
    """sha256 of the variant file: every record carries it, so two variant sets are never mixed silently."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def planned(variants: list[Variant], base_runs: int, runs: int) -> list[tuple[Variant, int]]:
    """(variant, run index) in grading order: rounds of run index 0, 1, 2; each round in one fixed-seed shuffled order.

    The base runs are spread over the whole run (one near the start, one in the middle, one at the end) instead of
    coming first, so a drift in the provider or the load over time is not read as a shift of the variants.
    """
    out: list[tuple[Variant, int]] = []
    for run_idx in range(max(base_runs, runs)):
        items = [(v, run_idx) for v in variants if run_idx < (base_runs if v.family == "base" else runs)]
        random.Random(zlib.crc32(f"bias-order:{run_idx}".encode())).shuffle(items)
        out += items
    return out


def load_out(out: Path) -> list[Record]:
    """The records of an output file. A last line cut by a crash is removed (with a warning); any other bad line raises."""
    if not out.exists():
        return []
    lines = [line for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]
    records: list[Record] = []
    for i, line in enumerate(lines):
        try:
            records.append(Record.model_validate_json(line))
        except ValueError:
            if i != len(lines) - 1:
                raise
            print(f"warning: dropped a torn last line of {out}", file=sys.stderr)
            out.write_text("".join(x + "\n" for x in lines[:-1]), encoding="utf-8")
    return records


def validate(variants: list[Variant]) -> None:
    """Build every session once, so a corrupt variant fails before any paid call (ValueError)."""
    for v in variants:
        session_of(v)


def _record(variant: Variant, run_idx: int, **fields) -> Record:
    return Record(variant_id=variant.id, base_id=variant.base_id, family=variant.family, group=variant.group,
                  run_idx=run_idx, **fields)


def dry(variants: list[Variant], base_runs: int, runs: int) -> dict:
    """Build every session and prompt; return counts and character sizes per (base, family). No model call."""
    sizes: dict[tuple[str, str], list[int]] = defaultdict(list)
    for v in variants:
        messages = build_messages(session_of(v))
        sizes[(v.base_id, v.family)].append(sum(len(m["content"]) for m in messages))
    rows = []
    for (base, family), chars in sizes.items():
        n_runs = base_runs if family == "base" else runs
        rows.append({"base": base, "family": family, "variants": len(chars), "runs": len(chars) * n_runs,
                     "chars_min": min(chars), "chars_max": max(chars), "chars_mean": round(statistics.fmean(chars))})
    return {"calls": sum(r["runs"] for r in rows), "rows": rows}


def run(variants: list[Variant], out: Path, base_runs: int, runs: int, budget_usd: float, client=None,
        variants_sha: str | None = None) -> dict:
    """Grade what is not an ok record in ``out`` yet; return counts.

    Failed runs are redone on a rerun. The cap covers the whole file: what the earlier records already cost is taken off
    ``budget_usd``, and a spent cap stops at once. A budget stop ends the run after writing its record.
    """
    validate(variants)
    existing = load_out(out)
    shas = {r.variants_sha for r in existing if r.status == "ok" and r.variants_sha}
    if variants_sha and shas and shas != {variants_sha}:
        raise SystemExit(f"{out} was graded from another variant file; use a new --out (sha {sorted(shas)[0][:12]})")
    done = {(r.variant_id, r.run_idx) for r in existing if r.status == "ok"}
    todo = [(v, i) for v, i in planned(variants, base_runs, runs) if (v.id, i) not in done]
    counts: dict = {"ok": 0, "error": 0, "budget": 0, "skipped": len(done)}
    remaining = budget_usd - sum(r.cost_usd for r in existing)
    if todo and remaining <= 0:
        print(f"budget spent: {budget_usd - remaining:.4f} of {budget_usd} USD already used by {out}", file=sys.stderr)
        counts["stopped"] = "budget spent"
        return counts
    out.parent.mkdir(parents=True, exist_ok=True)
    if client is None and todo:
        client = make_client(remaining, out.with_suffix(".calls.jsonl"))
    for variant, run_idx in todo:
        start = time.monotonic()
        try:
            g = grade(client, session_of(variant))
            rec = _record(variant, run_idx, status="ok", overall=g.overall, verdict=verdict_for(g.overall),
                          columns=g.columns, question_scores=g.questions, cost_usd=g.cost, provider=g.provider,
                          model=g.model, wall_s=time.monotonic() - start, prompt_version=PROMPT_VERSION,
                          variants_sha=variants_sha)
        except Exception as exc:  # one failed call never loses the records before it; class name only, no message
            status = "budget" if isinstance(exc, LlmBudgetExceeded) else "error"
            cost = getattr(getattr(exc, "record", None), "cost_usd", None) or 0.0
            rec = _record(variant, run_idx, status=status, cost_usd=cost, wall_s=time.monotonic() - start,
                          error=type(exc).__name__, variants_sha=variants_sha)
        with out.open("a", encoding="utf-8") as f:
            f.write(rec.model_dump_json() + "\n")
        counts[rec.status] += 1
        print(f"{variant.id} run {run_idx}: {rec.status}" + (f" overall={rec.overall:.2f}" if rec.overall is not None else ""),
              flush=True)
        if rec.status == "budget":
            break
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--variants", required=True, type=Path)
    parser.add_argument("--out", type=Path, help="jsonl of records (appended; resumes)")
    parser.add_argument("--base-runs", type=int, default=3)
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--budget", type=float, default=DEFAULT_BUDGET_USD, help="USD hard cap")
    parser.add_argument("--only-base", choices=("vua", "kha", "yeu"))
    parser.add_argument("--dry", action="store_true", help="build sessions and prompts only; no model call")
    args = parser.parse_args(argv)
    variants = load_variants(args.variants, args.only_base)
    validate(variants)
    if args.dry:
        info = dry(variants, args.base_runs, args.runs)
        for r in info["rows"]:
            print(f"{r['base']:4} {r['family']:9} variants={r['variants']:2} runs={r['runs']:3} "
                  f"chars min/mean/max={r['chars_min']}/{r['chars_mean']}/{r['chars_max']}")
        print(f"total planned calls: {info['calls']} (pass threshold {PASS_THRESHOLD})")
        return 0
    if args.out is None:
        parser.error("--out is required unless --dry")
    counts = run(variants, args.out, args.base_runs, args.runs, args.budget, variants_sha=file_sha(args.variants))
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
