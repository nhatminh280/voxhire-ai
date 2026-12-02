"""Grade the variants of the bias check with the real Inspector call and write one record per run.

    python -m evaluation.bias_check.run --variants evaluation/bias_check/data/variants.json \
        --out evaluation/bias_check/out/<date>-<sha>.jsonl [--base-runs 3] [--runs 2] [--budget 1.0] \
        [--only-base vua] [--dry]

Run it from ``ai-services``. The grading path is the production one: ``build_messages`` -> ``LlmClient.call_with_record
("inspector", ...)`` -> ``build_contract``; ``overall`` is the contract's own score (code, not model). Every record is
appended to the jsonl file as soon as it is done, so a crash or a budget stop keeps all earlier ones, and a rerun skips
the (variant, run) pairs already in the file (delete a line to retry it). The file holds numbers, ids and labels only;
the call log is written without prompt or answer text. ``--dry`` builds every session and prompt and prints counts and
character sizes, with no model call and no client.
"""

import argparse
import json
import statistics
import time
from collections import defaultdict
from pathlib import Path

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


def grade(client, ev: SessionEvidence) -> tuple[float, dict[str, float | None], dict[str, float | None], float]:
    """One production grading call: (overall, score per column, score per question, cost in USD)."""
    sheet, rec = client.call_with_record("inspector", build_messages(ev), SessionSheet, interview_id=ev.session_id)
    contract = build_contract(ev, sheet, model=rec.model)
    card = contract.scorecard
    columns = {c.name: (c.score if c.assessed else None) for c in card.competencies}
    questions = {q.question_id: q.score for q in contract.question_scores}
    return card.overall_score, columns, questions, rec.cost_usd or 0.0


def make_client(budget_usd: float, calls_path: Path):
    """The app's client with a hard budget and a content-free call log (imported late: ``--dry`` needs none)."""
    from app.llm.budget import Budget
    from app.llm.calllog import CallLogger
    from app.llm.client import LlmClient
    from app.llm.settings import load_settings

    calls_path.parent.mkdir(parents=True, exist_ok=True)
    return LlmClient(load_settings(), Budget(budget_usd), CallLogger(calls_path, log_content=False))


def _model_of(client) -> str | None:
    """The Inspector model id from the client's settings (a label for the record); None for a stand-in client."""
    try:
        return client.settings.for_agent("inspector").model
    except AttributeError:
        return None


def planned(variants: list[Variant], base_runs: int, runs: int) -> list[tuple[Variant, int]]:
    """(variant, run index) in grading order: the bases first, then the variants."""
    order = sorted(variants, key=lambda v: v.family != "base")
    return [(v, i) for v in order for i in range(base_runs if v.family == "base" else runs)]


def _done(out: Path) -> set[tuple[str, int]]:
    if not out.exists():
        return set()
    seen = set()
    for line in out.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            seen.add((rec["variant_id"], rec["run_idx"]))
    return seen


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


def run(variants: list[Variant], out: Path, base_runs: int, runs: int, budget_usd: float, client=None) -> dict:
    """Grade what is not in ``out`` yet; return counts. A budget stop ends the run after writing its record."""
    done = _done(out)
    todo = [(v, i) for v, i in planned(variants, base_runs, runs) if (v.id, i) not in done]
    out.parent.mkdir(parents=True, exist_ok=True)
    if client is None and todo:
        client = make_client(budget_usd, out.with_suffix(".calls.jsonl"))
    counts = {"ok": 0, "error": 0, "budget": 0, "skipped": len(done)}
    for variant, run_idx in todo:
        start = time.monotonic()
        try:
            overall, columns, questions, cost = grade(client, session_of(variant))
            rec = _record(variant, run_idx, status="ok", overall=overall, verdict=verdict_for(overall),
                          columns=columns, question_scores=questions, cost_usd=cost, wall_s=time.monotonic() - start,
                          prompt_version=PROMPT_VERSION, model=_model_of(client))
        except Exception as exc:  # one failed call never loses the records before it; class name only, no message
            status = "budget" if isinstance(exc, LlmBudgetExceeded) else "error"
            cost = getattr(getattr(exc, "record", None), "cost_usd", None) or 0.0
            rec = _record(variant, run_idx, status=status, cost_usd=cost, wall_s=time.monotonic() - start,
                          error=type(exc).__name__)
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
    if args.dry:
        info = dry(variants, args.base_runs, args.runs)
        for r in info["rows"]:
            print(f"{r['base']:4} {r['family']:9} variants={r['variants']:2} runs={r['runs']:3} "
                  f"chars min/mean/max={r['chars_min']}/{r['chars_mean']}/{r['chars_max']}")
        print(f"total planned calls: {info['calls']} (pass threshold {PASS_THRESHOLD})")
        return 0
    if args.out is None:
        parser.error("--out is required unless --dry")
    counts = run(variants, args.out, args.base_runs, args.runs, args.budget)
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
