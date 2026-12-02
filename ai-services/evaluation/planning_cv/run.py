"""Benchmark runner: which model reads a CV against a JD best (spec section 5.1).

    python -m evaluation.planning_cv.run --models m1,m2 --repeats 2 --out run.json

For each model the ``cv_analysis`` agent is pointed at that model and every case
is analyzed ``--repeats`` times, one call at a time. Each row (model, case,
repeat, seconds, cost, score, error) is saved as it comes; at the end a table of
``summarize`` is printed. CV, JD and quotes never reach the terminal, the output
file or the call log (rows hold numbers, ids and error class names only). The API
key is read by ``LlmClient`` from its usual environment variable.

The table is sorted by acc_all (failed calls count as 0 correct); acc uses scored
calls only; ``usd?`` is the number of calls with no cost reported.

Results are only comparable within one run: the cases are few and the CVs are
hand-written, so read the numbers as a ranking, not as absolute accuracy.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.agents.planning.cv_analysis import (
    CV_ANALYSIS_SYS,
    CvGrounding,
    analysis_messages,
)
from app.contracts import InterviewRequest, SeniorityLevel
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.errors import LlmBudgetExceeded, LlmConfigError, LlmError
from app.llm.settings import LlmSettings, load_settings
from evaluation.planning_cv.score import load_cases, score_case, summarize

AGENT = "cv_analysis"
DEFAULT_BUDGET_USD = 2.0
CAVEAT = (
    "Small hand-written set (8 cases); compare models only within this run. "
    "p50/p90 exclude failed calls (see the json and err columns); accuracy "
    "counts scored calls only, acc_all counts a failed call as 0 correct."
)

ClientFactory = Callable[[LlmSettings, Budget, CallLogger], Any]


def _default_factory(
    settings: LlmSettings, budget: Budget, logger: CallLogger
) -> LlmClient:
    return LlmClient(settings, budget, logger)


def settings_for(model: str, settings: LlmSettings) -> LlmSettings:
    """``settings`` with the ``cv_analysis`` agent pointed at ``model``."""
    agent = settings.agents[AGENT].model_copy(update={"model": model})
    return settings.model_copy(update={"agents": {**settings.agents, AGENT: agent}})


def _request(case: dict[str, Any]) -> InterviewRequest:
    return InterviewRequest(
        position=case["position"],
        jd=case["jd"],
        cv=case["cv"],
        level=SeniorityLevel(case["level"]),
        scheduled_at=0,
    )


def run_benchmark(
    models: list[str],
    repeats: int,
    cases: list[dict[str, Any]],
    *,
    settings: LlmSettings,
    budget_usd: float,
    log_path: Path,
    client_factory: ClientFactory = _default_factory,
    on_row: Callable[[dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    """Run every model on every case ``repeats`` times; return the rows.

    A failed call becomes a row with ``error`` set (its class name) and no
    score. A missing key or an exhausted budget stops the run (raised), since
    every later call would fail the same way.
    """
    budget = Budget(budget_usd)
    logger = CallLogger(log_path, log_content=False)
    rows: list[dict[str, Any]] = []
    for model in models:
        client = client_factory(settings_for(model, settings), budget, logger)
        for repeat in range(1, repeats + 1):
            for case in cases:
                row = _one_call(client, model, case, repeat)
                rows.append(row)
                if on_row:
                    on_row(row)
    return rows


def _git_commit() -> str | None:
    """Short SHA of the checkout this file lives in; None when git cannot say."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True, text=True, timeout=10, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def _one_call(
    client: Any, model: str, case: dict[str, Any], repeat: int
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "model": model, "case": case["id"], "repeat": repeat,
        "key_items": len(case["key"]["evidenced"]) + len(case["key"]["gaps"]),
        "seconds": 0.0, "cost_usd": None, "score": None, "error": None,
    }
    start = time.monotonic()
    try:
        grounding, record = client.call_with_record(
            AGENT, analysis_messages(_request(case)), CvGrounding,
            interview_id=case["id"],
        )
    except (LlmConfigError, LlmBudgetExceeded):
        raise
    except LlmError as exc:
        row["error"] = type(exc).__name__
        record = exc.record
    else:
        row["score"] = score_case(case, grounding)
    row["seconds"] = round(time.monotonic() - start, 3)
    row["cost_usd"] = record.cost_usd if record else None
    return row


def _table(summary: dict[str, dict[str, Any]]) -> str:
    """One line per model, best ``accuracy_all`` first."""

    def f(v: Any, spec: str) -> str:
        return "-" if v is None else format(v, spec)

    head = (
        f"{'model':<42}{'calls':>6}{'ok':>4}{'acc_all':>8}{'acc':>6}{'false':>6}"
        f"{'inv%':>6}{'mix%':>6}{'p50s':>7}{'p90s':>7}{'json':>5}{'err':>5}"
        f"{'usd':>9}{'usd?':>5}"
    )
    lines = [head]
    ranked = sorted(summary.items(), key=lambda kv: -kv[1]["accuracy_all"])
    for model, s in ranked:
        lines.append(
            f"{model:<42}{s['calls']:>6}{s['ok']:>4}{s['accuracy_all']:>8.2f}"
            f"{s['accuracy']:>6.2f}{s['false_evidence']:>6}"
            f"{100 * s['invented_rate']:>6.1f}{100 * s['mixed_rate']:>6.1f}"
            f"{f(s['p50_s'], '.1f'):>7}{f(s['p90_s'], '.1f'):>7}"
            f"{s['json_failures']:>5}{s['errors']:>5}"
            f"{s['cost_usd']:>9.4f}{s['cost_unknown']:>5}"
        )
    return "\n".join(lines)


def _save(path: Path, meta: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    doc = {"meta": meta, "rows": rows, "summary": summarize(rows)}
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def main(
    argv: list[str] | None = None, *, client_factory: ClientFactory = _default_factory
) -> int:
    """CLI entry; returns the process exit code."""
    ap = argparse.ArgumentParser(
        prog="python -m evaluation.planning_cv.run", description=__doc__.split("\n")[0]
    )
    ap.add_argument("--models", required=True, help="comma-separated model names (each must have a price in configs/llm.toml)")
    ap.add_argument("--repeats", type=int, default=2, help="runs per case per model (default 2)")
    ap.add_argument("--out", required=True, type=Path, help="result JSON file")
    ap.add_argument("--budget", type=float, default=DEFAULT_BUDGET_USD, help="USD cap for the whole run (default 2)")
    args = ap.parse_args(argv)

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    if not models or args.repeats < 1:
        print("error: give at least one model and --repeats >= 1", file=sys.stderr)
        return 2
    settings = load_settings()
    if AGENT not in settings.agents:
        print(f"error: agent {AGENT!r} is not configured in the LLM settings", file=sys.stderr)
        return 2
    unpriced = [m for m in models if m not in settings.prices]
    if unpriced:
        print(
            "error: no price for " + ", ".join(unpriced) + "; add a "
            '[prices."<model>"] section to configs/llm.toml before running '
            "(nothing was called)",
            file=sys.stderr,
        )
        return 2

    cases = load_cases()
    base = settings.agents[AGENT]
    meta = {
        "models": models,
        "repeats": args.repeats,
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "case_ids": [c["id"] for c in cases],
        "prompt_sha": hashlib.sha256(CV_ANALYSIS_SYS.encode("utf-8")).hexdigest()[:12],
        "git_commit": _git_commit(),
        "budget_usd": args.budget,
        "agent_settings": {
            "temperature": base.temperature,
            "max_tokens": base.max_tokens,
            "timeout_s": base.timeout_s,
        },
        "caveat": CAVEAT,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []

    def on_row(row: dict[str, Any]) -> None:
        rows.append(row)
        _save(args.out, meta, rows)

    try:
        run_benchmark(
            models, args.repeats, cases, settings=settings, budget_usd=args.budget,
            log_path=args.out.with_suffix(".calls.jsonl"),
            client_factory=client_factory, on_row=on_row,
        )
    except (LlmConfigError, LlmBudgetExceeded) as exc:
        print(f"stopped: {type(exc).__name__}: {exc}", file=sys.stderr)
        print(f"{len(rows)} rows saved to {args.out}", file=sys.stderr)
        return 1
    if rows:
        print(_table(summarize(rows)))
    print(f"\n{len(rows)} rows saved to {args.out}\n{CAVEAT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
