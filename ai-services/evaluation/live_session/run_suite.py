"""Run the live-session suite and write its run file.

    cd ai-services
    .venv/bin/python -m evaluation.live_session.run_suite run --tag base1          # sessions A and B
    .venv/bin/python -m evaluation.live_session.run_suite run --tag dev --sessions A --only S1,S5
    .venv/bin/python -m evaluation.live_session.run_suite rescore base1            # re-score saved evidence
    .venv/bin/python -m evaluation.live_session.run_suite report base1 base2       # -> runs/<date>-<head>.md

``run`` makes one session per kind (A: S1-S9, B: S10), plays the scenarios, waits 30 s, collects the
evidence (worker + orchestrator logs, the interview's conversation history, the orchestrator checkpoint
numbers, the bot timeline), scores each scenario, computes the session metrics, reads the OpenRouter spend
around the session, and ends the session. Raw evidence stays in ``out/<tag>/`` (git-ignored); only numbers
go into the run file. The suite never edits app code, compose or configs.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import pathlib
import subprocess
import sys
import time

from . import api, clips, cost, scenarios
from . import metrics as M
from . import scoring
from .bot import Bot

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE / "out"
RUNS = HERE / "runs"
REPO = api.REPO
SETTLE_S = 30
UUID_OK = set("0123456789abcdef-")


def _sh(cmd: list[str], stdin: str | None = None, timeout: int = 120) -> str:
    return subprocess.run(cmd, cwd=REPO, input=stdin, capture_output=True, text=True, timeout=timeout).stdout


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def collect_logs(since: str, until: str) -> str:
    return _sh(["docker", "compose", "logs", "-t", "--since", since, "--until", until,
                "interview-agent", "orchestrator"], timeout=180)


def collect_history(iid: str) -> list[dict]:
    assert set(iid) <= UUID_OK  # goes into a SQL string
    sql = f"select conversation_history from interviews where id='{iid}'"
    out = _sh(["docker", "compose", "exec", "-T", "postgres", "sh", "-c",
               f'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c "{sql}"']).strip()
    try:
        return json.loads(out) or []
    except ValueError:
        return []


def collect_checkpoint(iid: str) -> dict | None:
    script = (HERE / "checkpoint_dump.py").read_text()
    out = _sh(["docker", "compose", "exec", "-T", "orchestrator", "python", "-", iid], stdin=script).strip()
    try:
        data = json.loads(out.splitlines()[-1])
    except (ValueError, IndexError):
        return None
    return None if "error" in data else data


def head() -> str:
    return _sh(["git", "rev-parse", "--short", "HEAD"]).strip() or "unknown"


def run_session(kind: str, tag: str, only: set[str] | None) -> dict:
    """One live session of config ``kind``; returns its result dict (also written to out/<tag>/<kind>/)."""
    chosen = [s for s in scenarios.for_session(kind) if not only or s.id in only]
    if sum(s.reminders for s in chosen) > 3:
        raise SystemExit("more than 3 reminders in one session: five violations end the interview")
    out = OUT / tag / kind
    out.mkdir(parents=True, exist_ok=True)
    clips.ensure_all()
    usage_before = cost.read_usage()
    since = _now_iso()
    iid = api.create_interview(kind)
    print(f"[{kind}] interview {iid[:8]} created", flush=True)
    try:
        asyncio.run(Bot(iid, out / "timeline.jsonl").run(chosen))
        time.sleep(SETTLE_S)
        history = collect_history(iid)
        checkpoint = collect_checkpoint(iid)  # before the session is ended: the state is the real one
        until = _now_iso()
        logs = collect_logs(since, until)
    finally:
        print(f"[{kind}] end -> {api.end_interview(iid)}", flush=True)
    usage = cost.usage_after(usage_before)
    spent = cost.delta_usd(usage_before, usage)
    (out / "logs.txt").write_text(logs)
    (out / "history.json").write_text(json.dumps(history, ensure_ascii=False))
    (out / "checkpoint.json").write_text(json.dumps(checkpoint, ensure_ascii=False))
    (out / "meta.json").write_text(json.dumps({"interview": iid[:8], "cost_usd": spent,
                                                "scenarios": [s.id for s in chosen]}))
    return score_saved(kind, tag)


def score_saved(kind: str, tag: str) -> dict:
    """Score and measure a session from its saved evidence in out/<tag>/<kind>/ (also used to re-score)."""
    out = OUT / tag / kind
    meta = json.loads((out / "meta.json").read_text())
    timeline = M.load_timeline((out / "timeline.jsonl").read_text())
    ev = M.Evidence(M.parse_logs((out / "logs.txt").read_text()),
                    history=json.loads((out / "history.json").read_text()), timeline=timeline,
                    checkpoint=json.loads((out / "checkpoint.json").read_text()), cost_usd=meta["cost_usd"])
    results = scoring.score_session(meta["scenarios"], ev)
    result = {
        "session": kind, "interview": meta["interview"], "scenarios": [
            {"id": r.id, "title": r.title, "passed": r.passed, "failed": r.failed_checks, "facts": r.facts}
            for r in results],
        "metrics": M.compute(ev),
    }
    (out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    return result


def cmd_rescore(args: argparse.Namespace) -> None:
    """Recompute result.json and run.json of a tag from the saved evidence (no session is made)."""
    run = json.loads((OUT / args.tag / "run.json").read_text())
    run["sessions"] = [score_saved(s["session"], args.tag) for s in run["sessions"]]
    (OUT / args.tag / "run.json").write_text(json.dumps(run, ensure_ascii=False, indent=1))
    for r in run["sessions"]:
        bad = [f"{s['id']}({','.join(s['failed'])})" for s in r["scenarios"] if not s["passed"]]
        print(f"[{r['session']}] unacceptable_total={r['metrics']['unacceptable_total']} fail={bad or 'none'}")


def cmd_run(args: argparse.Namespace) -> None:
    only = set(args.only.split(",")) if args.only else None
    sessions = [k for k in args.sessions.split(",") if k]
    results = [run_session(k, args.tag, only) for k in sessions]
    (OUT / args.tag).mkdir(parents=True, exist_ok=True)
    (OUT / args.tag / "run.json").write_text(json.dumps({"head": head(), "date": _now_iso(), "sessions": results},
                                                        ensure_ascii=False, indent=1))
    for r in results:
        bad = [f"{s['id']}({','.join(s['failed'])})" for s in r["scenarios"] if not s["passed"]]
        print(f"[{r['session']}] unacceptable_total={r['metrics']['unacceptable_total']} "
              f"fail={bad or 'none'} cost={r['metrics']['compare']['cost_usd']}")


# ------------------------------------------------------------------------------------------------ report


def _mark(passed: bool) -> str:
    return "pass" if passed else "FAIL"


def build_report(runs: list[dict], names: list[str], head_sha: str, date: str, rulings: list[str],
                 concerns: list[str]) -> str:
    """The run file: scenario table over all runs, the metrics per run, rulings and concerns."""
    ids = [s.id for s in scenarios.SCENARIOS]
    by_run: list[dict[str, dict]] = [{s["id"]: s for sess in r["sessions"] for s in sess["scenarios"]} for r in runs]
    lines = [f"# Live-session baseline {date} (HEAD {head_sha})", "",
             f"Runs: {', '.join(names)}. Each run = session A (S1-S9) + session B (S10); worker `interview-agent-minh`,",
             "Vietnamese interview, junior AI engineer plan. Config A: technical Q&A, 10 AI questions, 30 min, "
             "no candidate questions, no test. Config B: 1 AI question, candidate-questions part on, no test. "
             f"Orchestrator Q&A silence {30} s, STT = the stack's vi STT endpoint. Definitions: `metrics.py` docstring.",
             "", "## Scenarios", "", "| Scenario | " + " | ".join(names) + " | Failed checks |",
             "|---|" + "---|" * (len(names) + 1)]
    for sid in ids:
        cells, failed = [], []
        for run in by_run:
            s = run.get(sid)
            cells.append("not run" if s is None else _mark(s["passed"]))
            if s and not s["passed"]:
                failed.append(f"{names[by_run.index(run)]}: {', '.join(s['failed'])}")
        lines.append(f"| {sid} {scenarios.BY_ID[sid].title} | " + " | ".join(cells) + f" | {'; '.join(failed) or '-'} |")
    lines += ["", "## Metrics per run", ""]
    for name, r in zip(names, runs):
        m = M.combine([s["metrics"] for s in r["sessions"]])
        lines.append(M.to_markdown(m, f"Run {name}"))
        for s in r["sessions"]:
            c = s["metrics"]["compare"]["cost_usd"]
            lines.append(f"- session {s['session']} ({s['interview']}): unacceptable total "
                         f"{s['metrics']['unacceptable_total']}, cost USD {c}")
        lines.append("")
    if rulings:
        lines += ["## RULINGs", ""] + [f"- {x}" for x in rulings] + [""]
    if concerns:
        lines += ["## Concerns", ""] + [f"- {x}" for x in concerns] + [""]
    return "\n".join(lines)


def cmd_report(args: argparse.Namespace) -> None:
    runs = [json.loads((OUT / t / "run.json").read_text()) for t in args.tags]
    sha = runs[0]["head"]
    date = dt.datetime.fromisoformat(runs[0]["date"].replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d")  # local
    text = build_report(runs, args.tags, sha, date, args.ruling or [], args.concern or [])
    RUNS.mkdir(exist_ok=True)
    path = RUNS / f"{date}-{sha}.md"
    path.write_text(text + "\n")
    print(path)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--tag", required=True)
    r.add_argument("--sessions", default="A,B")
    r.add_argument("--only", default="", help="comma list of scenario ids")
    r.set_defaults(fn=cmd_run)
    rs = sub.add_parser("rescore")
    rs.add_argument("tag")
    rs.set_defaults(fn=cmd_rescore)
    p = sub.add_parser("report")
    p.add_argument("tags", nargs="+")
    p.add_argument("--ruling", action="append")
    p.add_argument("--concern", action="append")
    p.set_defaults(fn=cmd_report)
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
