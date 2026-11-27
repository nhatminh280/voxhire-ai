"""Spot-check of gemma on OpenRouter: default routing against the pinned providers (configs/llm.toml).

Each point is a logged ``interview`` call. Its exact request (system + user messages, whatever prompt version it
was logged with) is sent again, ``--runs`` times per arm, interleaved default, pinned, default, pinned, ... so
time-of-day effects fall on both arms. The guard checks every output on the same arm as the generation.
The two arms differ only in ``extra_body.provider``.

    cd ai-services
    python -m evaluation.provider_check.run --points 30 --runs 2 --budget 0.1

Texts (``results.jsonl``, call logs) go to ``out/run-<timestamp>/`` (git-ignored); ``metrics.md`` and stdout hold
numbers only. See README.md.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from app.agents.interview_core.guard import run_guard
from app.agents.interview_core.moves import moves_for, turn_model
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.errors import LlmBudgetExceeded, LlmConfigError, LlmError
from app.llm.settings import load_settings
from app.orchestrator.config import InterviewRules

from evaluation.followup_replay import points as fpts
from evaluation.followup_replay.run import DEFAULT_LOGS, NO_GUARD_MOVES, _new_run_dir
from evaluation.provider_check import arms, metrics
from evaluation.provider_check.picks import CheckPoint, pick_points

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "out"
PROMPT_VERSION = "v7"  # the live prompt of the logged calls; only sets the allowed moves and the guard's rules
DEFAULT_BUDGET_USD = 0.1
Row = dict[str, Any]
Clients = dict[str, Any]


class _Tap:
    """Wraps a client and remembers each call's record (also a failed one's) by ``call_id``."""

    def __init__(self, client):
        self._client = client
        self.records: dict[str, Any] = {}

    def call_with_record(self, agent, messages, result_type, **kw):
        try:
            result, record = self._client.call_with_record(agent, messages, result_type, **kw)
        except LlmError as exc:
            self._keep(exc.record)
            raise
        self._keep(record)
        return result, record

    def _keep(self, record) -> None:
        if record is not None:
            self.records[record.call_id] = record


def _earlier_questions(point: CheckPoint) -> list[str]:
    """Agent lines from the current main question on (what the live agent hands to the guard)."""
    lines = point.parsed.agent_lines
    start = next((i for i, text in enumerate(lines) if point.parsed.main_question and point.parsed.main_question in text), 0)
    return lines[start:]


def _one(tap: _Tap, arm: str, point: CheckPoint, run_no: int, order: int) -> Row:
    """One generation and its guard check on one arm. A failed call is a row with ``error`` set (the type name)."""
    moves = moves_for(PROMPT_VERSION, "qa")
    interview_id = f"provider-check-{point.id}"
    row: Row = {"point_id": point.id, "session": point.interview_id, "human": point.human, "arm": arm, "run": run_no,
                "order": order, "logged_move": point.logged_move, "move": "", "question": "", "error": "",
                "provider": None, "ttft_s": None, "total_s": 0.0, "cost_usd": None, "guard_called": False,
                "guard_ok": True, "guard_reasons": [], "guard_reason": "", "guard_error": "", "guard_provider": None,
                "guard_total_s": None}
    try:
        answer, record = tap.call_with_record("interview", list(point.messages), turn_model(moves), interview_id=interview_id)
    except (LlmConfigError, LlmBudgetExceeded):
        raise
    except LlmError as exc:  # a timeout or a bad reply is a result; the type name only (text may hold output)
        row["error"] = type(exc).__name__
        record = exc.record
        answer = None
    if record is not None:
        row.update(provider=record.provider, ttft_s=record.ttft_s, total_s=record.total_s, cost_usd=record.cost_usd)
    if answer is None:
        return row
    row.update(move=answer.move, question=answer.question)
    if answer.move in NO_GUARD_MOVES:
        return row
    outcome = run_guard(answer.question, answer.move, moves, _earlier_questions(point), point.context, tap,
                        InterviewRules(prompt_version=PROMPT_VERSION), interview_id)
    guard_record = tap.records.get(outcome.call_id)
    row.update(guard_called=outcome.called_llm, guard_ok=outcome.ok, guard_reasons=list(outcome.reasons),
               guard_reason=outcome.llm_reason, guard_error=outcome.error.split(":")[0],
               guard_provider=getattr(guard_record, "provider", None), guard_total_s=outcome.latency_s)
    return row


def replay_point(clients: Clients, point: CheckPoint, runs: int, spent: Callable[[], float], cap: float) -> Iterator[Row]:
    """Rows of one point: run 1 default, pinned, then run 2 default, pinned, ... Raises ``LlmBudgetExceeded``
    (after yielding the rows done so far) when ``spent()`` has reached ``cap`` or the client refuses on budget.
    """
    taps = {arm: _Tap(clients[arm]) for arm in arms.ARMS}
    order = 0
    for run_no in range(1, runs + 1):
        for arm in arms.ARMS:
            if spent() >= cap:
                raise LlmBudgetExceeded(f"cap ${cap:.2f} reached")
            order += 1
            yield _one(taps[arm], arm, point, run_no, order)


def replay(points: list[CheckPoint], runs: int, clients: Clients, spent: Callable[[], float], cap: float,
           workers: int = 3, on_row: Callable[[Row], None] | None = None) -> tuple[list[Row], bool]:
    """Every point on both arms; points in parallel, each point's calls one after the other.

    Returns the rows and whether the run stopped on the budget.
    """
    stop = threading.Event()
    rows: list[Row] = []
    lock = threading.Lock()

    def task(point: CheckPoint) -> None:
        if stop.is_set():
            return
        try:
            for row in replay_point(clients, point, runs, spent, cap):
                with lock:
                    rows.append(row)
                    if on_row:
                        on_row(row)
                if stop.is_set():
                    return
        except LlmBudgetExceeded:
            stop.set()

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for future in [pool.submit(task, p) for p in points]:
            future.result()  # a config error (no key) surfaces here and aborts the run
    return rows, stop.is_set()


def make_live_clients(out_dir: Path, cap_usd: float) -> tuple[Clients, Callable[[], float]]:
    """One ``LlmClient`` per arm on the loaded configs/llm.toml, sharing one budget; call logs go under ``out/``."""
    settings = load_settings()
    budget = Budget(cap_usd)
    clients = {arm: LlmClient(arms.arm_settings(settings, arm), budget,
                              CallLogger(out_dir / f"calls-{arm}.jsonl", log_content=False)) for arm in arms.ARMS}
    return clients, lambda: budget.spent_usd


def main(argv: list[str] | None = None, client_factory=None) -> int:
    parser = argparse.ArgumentParser(description="Replay logged interview calls on default routing and on the pinned providers.")
    parser.add_argument("--points", type=int, default=30, help="logged interview calls to replay (default 30)")
    parser.add_argument("--runs", type=int, default=2, help="generations per point and arm (default 2)")
    parser.add_argument("--budget", type=float, default=DEFAULT_BUDGET_USD, help="USD cap for all calls (default 0.1)")
    parser.add_argument("--workers", type=int, default=3, help="points in parallel (default 3)")
    parser.add_argument("--log", action="append", default=None,
                        help="llm-calls.jsonl to read (repeatable; default: this checkout's and the main one's)")
    parser.add_argument("--human-prefix", action="append", default=[], help="extra interview-id prefix counted as a person")
    parser.add_argument("--out", default=None,
                        help="output folder (default: a new out/run-<timestamp>/, git-ignored); never overwritten")
    args = parser.parse_args(argv)

    logs = [Path(p) for p in (args.log or DEFAULT_LOGS)]
    for missing in (p for p in logs if not p.is_file()):
        print(f"log not found, skipped: {missing}")
    logs = [p for p in logs if p.is_file()]
    out = Path(args.out) if args.out else _new_run_dir(OUT_DIR)
    if (out / "results.jsonl").is_file() and (out / "results.jsonl").stat().st_size:
        print(f"{out / 'results.jsonl'} already holds a run: pick another --out (nothing was changed)")
        return 2

    chosen = pick_points(logs, args.points, (*fpts.HUMAN_PREFIXES, *args.human_prefix))
    sessions = len({p.interview_id for p in chosen})
    print(f"replaying {len(chosen)} points ({sum(p.human for p in chosen)} from person sessions) from {sessions} "
          f"sessions, runs={args.runs} per arm, budget ${args.budget:.2f}")
    if not chosen:
        print("nothing to replay")
        return 1
    out.mkdir(parents=True, exist_ok=True)

    clients, spent = (client_factory or make_live_clients)(out, args.budget)
    results = out / "results.jsonl"
    results.write_text("", encoding="utf-8")
    done = [0]

    def on_row(row: Row) -> None:
        with results.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        done[0] += 1
        if done[0] % 20 == 0:
            print(f"  {done[0]} outputs, spent ${spent():.4f}", flush=True)

    rows, stopped = replay(chosen, args.runs, clients, spent, args.budget, args.workers, on_row)
    meta = {"points": len(chosen), "runs": args.runs, "spent_usd": spent(), "stopped": stopped}
    (out / "metrics.md").write_text(metrics.format_metrics(rows, meta), encoding="utf-8")

    errors = sum(bool(r["error"]) for r in rows)
    print(f"{len(rows)} outputs ({errors} errors), spent ${spent():.4f} of ${args.budget:.2f}"
          + ("  STOPPED: budget reached" if stopped else ""))
    pinned = metrics.summarize(rows, "pinned")
    if pinned["outputs"] and set(pinned["providers"]) <= {metrics.UNKNOWN}:
        print("WARNING: no provider name seen on any pinned call (see metrics.md)")
    print(f"files in {out}: results.jsonl metrics.md calls-default.jsonl calls-pinned.jsonl")
    return 0


if __name__ == "__main__":
    sys.exit(main())
