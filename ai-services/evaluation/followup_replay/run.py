"""Offline replay of logged Q&A follow-up decisions through two prompt versions (``--versions``, default v7 and v8),
with metrics and a blind page.

Each logged decision point keeps its exact user message (the context); only the system prompt changes. A version
with kinds (v8, v9, v10) also gets the "kinds used" line the live agent would have shown, built from the session's earlier follow-ups in the
log. Every output goes through the real guard (hard rules, then the guard model) with the same context.

    cd ai-services
    python -m evaluation.followup_replay.run --set human --runs 3 --budget 0.8

Everything with candidate words (``results.jsonl``, ``judge.html``, ``calls.jsonl``) goes to ``out/`` (git-ignored).
Stdout carries counts and USD only. See README.md.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from app.agents.interview_core.guard import run_guard
from app.agents.interview_core.moves import has_focus, has_kinds, moves_for, turn_model
from app.agents.interview_core.prompts import load_interview_prompt
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.errors import LlmBudgetExceeded, LlmConfigError, LlmOutputError, LlmTimeout, LlmTransportError
from app.llm.settings import load_settings
from app.orchestrator.config import InterviewRules

from evaluation.followup_replay import classify, judge, metrics, points as pts

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "out"
REPO = HERE.parents[2]  # the checkout this file lives in
DEFAULT_LOGS = (REPO / "ai-services" / "logs" / "llm-calls.jsonl",
                Path.home() / "Desktop" / "VoxHire" / "ai-services" / "logs" / "llm-calls.jsonl")
VERSIONS = metrics.PAIR  # the compared prompt versions unless ``--versions`` says otherwise
ATTEMPTS = 2  # a timeout or a bad reply is tried once more (the live agent retries too); same for both versions
_RETRYABLE = (LlmTimeout, LlmTransportError, LlmOutputError)
NO_GUARD_MOVES = ("next", "hint_request")  # the live agent answers these without the guard
DEFAULT_BUDGET_USD = 0.8
Row = dict[str, Any]


def _new_run_dir(base: Path) -> Path:
    """``base/run-<date>-<time>`` (a ``-2``, ``-3`` suffix if that name is taken): a run never reuses a folder."""
    stamp = time.strftime("run-%Y%m%d-%H%M%S")
    path, n = base / stamp, 1
    while path.exists():
        n += 1
        path = base / f"{stamp}-{n}"
    return path


def _earlier_questions(point: pts.Point) -> list[str]:
    """Agent lines from the current main question on (what ``agent._earlier_questions`` hands to the guard)."""
    lines = point.parsed.agent_lines
    start = next((i for i, text in enumerate(lines) if point.parsed.main_question and point.parsed.main_question in text), 0)
    return lines[start:]


def replay_one(client, point: pts.Point, version: str, run_no: int) -> Row:
    """One generation (and its guard check) of ``point`` under prompt ``version``.

    An output error (bad JSON, timeout, transport) is a row with ``error`` set; config and budget errors raise.
    """
    kinds = has_kinds(version, "qa")
    user = pts.insert_kinds_line(point.user_message, point.earlier_kinds) if kinds else point.user_message
    messages = [{"role": "system", "content": load_interview_prompt(version, "qa")}, {"role": "user", "content": user}]
    moves = moves_for(version, "qa")
    interview_id = f"replay-{point.id}"
    row: Row = {"point_id": point.id, "version": version, "run": run_no, "human": point.human,
                "shared": point.shared, "move": "", "focus": "", "kind": "",
                "question": "", "error": "", "guard_called": False, "guard_ok": True, "guard_reasons": [],
                "guard_reason": "", "guard_error": "", "latency_s": 0.0}
    for attempt in range(1, ATTEMPTS + 1):
        row["attempts"] = attempt
        try:
            answer, record = client.call_with_record("interview", messages, turn_model(moves, kinds, has_focus(version, "qa")),
                                                     interview_id=interview_id)
            row["error"] = ""
            break
        except (LlmConfigError, LlmBudgetExceeded):
            raise
        except Exception as exc:  # noqa: BLE001 - a failed call is a result; the type name only (text may hold output)
            row["error"] = type(exc).__name__
            if not isinstance(exc, _RETRYABLE):
                return row
    else:
        return row
    row.update(move=answer.move, focus=getattr(answer, "focus", None) or "", kind=getattr(answer, "kind", None) or "",
               question=answer.question, latency_s=record.total_s)
    row.update(metrics.derive_fields(point, row["move"], row["question"], row["focus"], version))
    if row["move"] in NO_GUARD_MOVES:
        return row
    context = pts.insert_kinds_line(point.context, point.earlier_kinds) if kinds else point.context
    rules = InterviewRules(prompt_version=version)
    outcome = run_guard(row["question"], row["move"], moves, _earlier_questions(point), context, client, rules, interview_id)
    row.update(guard_called=True, guard_ok=outcome.ok, guard_reasons=list(outcome.reasons),
               guard_reason=outcome.llm_reason, guard_error=outcome.error.split(":")[0])
    return row


def replay(points: list[pts.Point], runs: int, client, spent: Callable[[], float], cap: float, workers: int = 4,
           on_row: Callable[[Row], None] | None = None,
           versions: tuple[str, str] = VERSIONS) -> tuple[list[Row], bool]:
    """Every point under every version, ``runs`` times, round by round so a stop leaves similar counts.

    Stops before a call when ``spent()`` has reached ``cap`` or the client refuses on budget; the second value says so.
    """
    stop = threading.Event()
    rows: list[Row] = []
    lock = threading.Lock()

    def task(point: pts.Point, version: str, run_no: int) -> None:
        if stop.is_set() or spent() >= cap:
            stop.set()
            return
        try:
            row = replay_one(client, point, version, run_no)
        except LlmBudgetExceeded:
            stop.set()
            return
        with lock:
            rows.append(row)
            if on_row:
                on_row(row)

    jobs = [(p, v, n) for n in range(1, runs + 1) for p in points for v in versions]
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for future in [pool.submit(task, *job) for job in jobs]:
            future.result()  # a config error (no key) surfaces here and aborts the run
    return rows, stop.is_set()


def pick_for_judge(points: list[pts.Point], rows: list[Row], seed: int,
                   versions: tuple[str, str] = VERSIONS) -> dict[str, dict[str, str]]:
    """One follow-up per point and version for the page: a random successful dig/clarify run (same rule for both)."""
    by: dict[tuple[str, str], list[Row]] = {}
    for r in rows:
        if not r["error"] and r["move"] in pts.FOLLOW_MOVES and r["question"]:
            by.setdefault((r["point_id"], r["version"]), []).append(r)
    picks: dict[str, dict[str, str]] = {}
    for p in points:
        for v in versions:
            options = by.get((p.id, v))
            if options:
                picks.setdefault(p.id, {})[v] = random.Random(f"{seed}:{p.id}:{v}").choice(options)["question"]
    return picks


def _pair(text: str) -> tuple[str, str]:
    """``--versions``: two different known interview prompt versions, e.g. ``v7,v9``."""
    pair = tuple(v.strip() for v in text.split(","))
    if len(pair) != 2 or pair[0] == pair[1]:
        raise argparse.ArgumentTypeError("give two different versions, e.g. v7,v9")
    for v in pair:
        try:
            load_interview_prompt(v, "qa")
            moves_for(v, "qa")
        except ValueError as exc:
            raise argparse.ArgumentTypeError(str(exc)) from exc
    return pair  # type: ignore[return-value]


def make_live_client(out_dir: Path, cap_usd: float):
    """``LlmClient`` on configs/llm.toml with its own budget; the call log (it holds contexts) goes under ``out/``."""
    settings = load_settings()
    budget = Budget(cap_usd)
    logger = CallLogger(out_dir / "calls.jsonl", log_content=settings.log_content)
    return LlmClient(settings, budget, logger), lambda: budget.spent_usd


def main(argv: list[str] | None = None, client_factory=None) -> int:
    parser = argparse.ArgumentParser(description="Replay logged Q&A follow-up points through prompts v7 and v8.")
    parser.add_argument("--set", choices=("human", "clean", "all"), default="human", dest="which",
                        help="human: points from sessions a person took part in; clean: shared-script and recent person "
                             "sessions with a readable last answer (README); all: also simulated sessions")
    parser.add_argument("--versions", type=_pair, default=VERSIONS,
                        help="the two prompt versions to compare, comma-separated (default v7,v8)")
    parser.add_argument("--runs", type=int, default=3, help="generations per point and version (default 3)")
    parser.add_argument("--budget", type=float, default=DEFAULT_BUDGET_USD, help="USD cap for all calls (default 0.8)")
    parser.add_argument("--limit", type=int, default=None, help="only the first N points (spread across sessions)")
    parser.add_argument("--judge-points", type=int, default=40, help="points on the blind page (default 40)")
    parser.add_argument("--workers", type=int, default=4, help="parallel calls (default 4)")
    parser.add_argument("--seed", type=int, default=7, help="seed of the page shuffle and run picks (default 7)")
    parser.add_argument("--log", action="append", default=None,
                        help="llm-calls.jsonl to read (repeatable; default: this checkout's and the main one's)")
    parser.add_argument("--human-prefix", action="append", default=[], help="extra interview-id prefix counted as a person")
    parser.add_argument("--out", default=None,
                        help="output folder (default: a new out/run-<timestamp>/, git-ignored); never overwritten")
    args = parser.parse_args(argv)

    logs = [Path(p) for p in (args.log or DEFAULT_LOGS)]
    missing = [str(p) for p in logs if not p.is_file()]
    for m in missing:
        print(f"log not found, skipped: {m}")
    logs = [p for p in logs if p.is_file()]
    out = Path(args.out) if args.out else _new_run_dir(OUT_DIR)
    if (out / "results.jsonl").is_file() and (out / "results.jsonl").stat().st_size:
        print(f"{out / 'results.jsonl'} already holds a run: pick another --out (nothing was changed)")
        return 2
    out.mkdir(parents=True, exist_ok=True)

    if args.which == "clean" and not classify.VI_WORDS_PATH.is_file():
        print(f"--set clean needs the ASR-fix word list (vi_words): {classify.VI_WORDS_PATH} is missing")
        return 1
    all_points = pts.build_points(logs, (*pts.HUMAN_PREFIXES, *args.human_prefix))
    if args.which == "clean":
        chosen = [p for p in all_points if pts.is_clean(p)]
    else:
        chosen = [p for p in all_points if p.human or args.which == "all"]
    chosen = judge.spread(chosen, args.limit)
    sessions = len({p.interview_id for p in chosen})
    print(f"points in logs: {len(all_points)} (person sessions {sum(p.human for p in all_points)}); "
          f"replaying {len(chosen)} from {sessions} sessions, set={args.which}, versions={','.join(args.versions)}, "
          f"runs={args.runs}, budget ${args.budget:.2f}")
    if not chosen:
        print("nothing to replay")
        return 1

    client, spent = (client_factory or make_live_client)(out, args.budget)
    results = out / "results.jsonl"
    results.write_text("", encoding="utf-8")
    done = [0]

    def on_row(row: Row) -> None:
        with results.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        done[0] += 1
        if done[0] % 50 == 0:
            print(f"  {done[0]} outputs, spent ${spent():.4f}", flush=True)

    pair = args.versions
    rows, stopped = replay(chosen, args.runs, client, spent, args.budget, args.workers, on_row, pair)

    picks = pick_for_judge(chosen, rows, args.seed, pair)
    eligible = [p for p in chosen if set(pair) <= set(picks.get(p.id, {}))]
    items, key = judge.assign(eligible[:args.judge_points], picks, args.seed, pair)
    every = rows + metrics.logged_rows(chosen)
    sets = {"all": ("human", "all"), "clean": ("clean",)}.get(args.which, ("human",))
    meta = {"points": len(chosen), "runs": args.runs, "spent_usd": spent(), "stopped": stopped,
            "set_note": pts.CLEAN_RULE if args.which == "clean" else "",
            "judge": {"shown": len(items), "missing_version": len(chosen) - len(eligible),
                      "over_cap": max(0, len(eligible) - args.judge_points)}}
    (out / "metrics.md").write_text(metrics.format_metrics(every, meta, sets, pair), encoding="utf-8")
    (out / "judge.html").write_text(judge.build_html(items, "Chấm mù: câu hỏi tiếp"), encoding="utf-8")
    (out / "key.json").write_text(json.dumps({"seed": args.seed, "versions": list(pair), "pairs": "A = dòng 1, B = dòng 2", "points": key},
                                             indent=2, ensure_ascii=False), encoding="utf-8")
    with (out / "pairs.jsonl").open("w", encoding="utf-8") as f:
        for entry in judge.pairs(items):
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    errors = sum(bool(r["error"]) for r in rows)
    print(f"{len(rows)} outputs ({errors} errors), spent ${spent():.4f} of ${args.budget:.2f}"
          + ("  STOPPED: budget reached" if stopped else ""))
    print(f"judge page: {len(items)} points; files in {out}: results.jsonl metrics.md judge.html pairs.jsonl key.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
