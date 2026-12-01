"""Show the JD and CV lines of the interview prompt before and after the CV analysis.

For each benchmark case and each of its HR questions, the live ``build_context``
renders the Q&A prompt twice: with no plan (before) and with the plan the Planning
Agent's CV analysis returns (after). Only the ``Vị trí/JD`` and ``CV`` lines are kept.
The text goes to the output file only; the terminal gets the path and counts.

    python -m evaluation.planning_cv.show_context [--case id] \
        --out __document__/planning-cv/truoc-sau-<date>.md

Run it from ``ai-services``; the output folder is created before the first model call.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.agents.interview_core.context import _names, build_context
from app.agents.planning.cv_analysis import (
    CvGrounding,
    analysis_messages,
    plan_from_grounding,
)
from app.contracts import (
    GuardResult,
    InterviewRequest,
    InterviewState,
    PlanContract,
    QuestionLog,
    QuestionSource,
    SessionCreate,
    SessionPhase,
    session_body_hash,
)
from app.orchestrator.config import InterviewRules, TimingRules
from app.orchestrator.store.v2_build import context_from_spec
from evaluation.planning_cv.score import CASES_DIR, load_cases

AGENT = "cv_analysis"
_START = 1_794_600_000.0  # a valid v2 scheduled_at (epoch seconds, inside 1e9..1e10)

# (case id, request) -> (plan or None, quotes dropped or None when not counted)
Analyzer = Callable[[str, InterviewRequest], tuple[PlanContract | None, int | None]]


def _spec(case: dict[str, Any]) -> SessionCreate:
    """A screening/ai v2 body built from the case (the way ``make_spec`` does in the tests)."""
    return SessionCreate.model_validate(
        {
            "session_id": f"show-{case['id']}",
            "application_id": "show-app",
            "session_type": "screening",
            "mode": "ai",
            "language": case.get("lang", "vi"),
            "scheduled_at": _START,
            "duration_minutes": 25,
            "candidate": {"name": "Ứng viên", "cv_text": case["cv"]},
            "job": {"position": case["position"], "level": case["level"], "jd_text": case["jd"]},
            "screening": {
                "questions": [
                    {"id": q["id"], "text": q["text"], "competency": q["competency"]}
                    for q in case["questions"]
                ]
            },
        }
    )


def _context(case: dict[str, Any], plan: PlanContract | None, main_index: int | None = None):
    """The v2 context in Q&A, question ``main_index`` current (none yet when None)."""
    spec = _spec(case)
    ctx = context_from_spec(spec, session_body_hash(spec), TimingRules())
    log = []
    if main_index is not None:
        log.append(
            QuestionLog(
                interview_id=ctx.interview_id,
                variant=ctx.variant,
                phase=SessionPhase.qa,
                ts=_START,
                trigger="qa_start",
                text=case["questions"][main_index]["text"],
                source=QuestionSource.prewritten,
                guard=GuardResult.not_applicable,
                main_index=main_index,
            )
        )
    return ctx.model_copy(update={"state": InterviewState.in_qa, "plan": plan, "question_log": log})


def _line(text: str, label: str) -> str:
    return next((ln for ln in text.splitlines() if ln.startswith(label)), "")


def render_case(case: dict[str, Any], plan: PlanContract | None) -> list[dict[str, Any]]:
    """One row per HR question: its JD line, its CV line and whether the CV line is matched evidence.

    ``matched`` is True when a plan evidence item names a skill the question text
    names (step 1 of the CV line; the competency and summary fallbacks do not count).
    """
    rules = InterviewRules()
    rows = []
    for i, q in enumerate(case["questions"]):
        ctx = _context(case, plan, i)
        text = build_context(ctx, "qa_start", rules)
        matched = bool(
            plan and any(e.name.strip() and _names(q["text"], e.name) for e in plan.skill_evidence)
        )
        rows.append(
            {
                "id": q["id"],
                "question": q["text"],
                "jd": _line(text, "- **Vị trí:**"),
                "cv": _line(text, "- **CV:**") or "(no CV line)",
                "matched": matched,
            }
        )
    return rows


def write_report(path: Path, results: list[dict[str, Any]], *, model_note: str = "") -> None:
    """The markdown file: a metrics header, then each case with its before/after lines."""
    total = sum(len(r["after"]) for r in results)
    matched = sum(sum(1 for x in r["after"] if x["matched"]) for r in results)
    counted = [r["dropped"] for r in results if r["dropped"] is not None]
    skipped = len(results) - len(counted)
    lines = [
        "# Interview context before and after the CV analysis",
        "",
        f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Cases are fictional or a repo fixture.",
        model_note,
        "",
        "## Metrics",
        "",
        f"- cases: {len(results)}; matched questions overall: {matched}/{total}",
        f"- quotes dropped: {sum(counted) if counted else 'not counted'}"
        + (f" ({skipped} case(s) not counted)" if counted and skipped else ""),
        "",
        "| case | plan attached | analysis seconds | matched questions | quotes dropped |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        m = sum(1 for x in r["after"] if x["matched"])
        lines.append(
            f"| {r['id']} | {'yes' if r['plan'] else 'no'} | {r['seconds']:.1f} | {m}/{len(r['after'])} "
            f"| {'-' if r['dropped'] is None else r['dropped']} |"
        )
    for r in results:
        lines += ["", f"## {r['id']}", ""]
        lines.append(
            f"plan attached: {'yes' if r['plan'] else 'no'}; analysis seconds: {r['seconds']:.1f}; "
            f"matched questions: {sum(1 for x in r['after'] if x['matched'])}/{len(r['after'])}; "
            f"quotes dropped: {'-' if r['dropped'] is None else r['dropped']}"
        )
        for b, a in zip(r["before"], r["after"]):
            lines += [
                "",
                f"### {b['id']}: {b['question']}",
                "",
                "Before (no plan):",
                "",
                f"    {b['jd']}",
                f"    {b['cv']}",
                "",
                f"After (CV analysis plan){' - matched evidence' if a['matched'] else ''}:",
                "",
                f"    {a['jd']}",
                f"    {a['cv']}",
            ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _live_analyzer() -> Analyzer:
    """The real analysis: one ``cv_analysis`` model call per case, counting the dropped quotes.

    Same steps as ``analyze_cv`` (messages, client, ``plan_from_grounding``) but kept
    here so the number of dropped quotes is not lost. Any failure gives ``(None, None)``.
    """
    from app.llm.budget import Budget
    from app.llm.client import LlmClient
    from app.llm.settings import load_settings
    from app.orchestrator.adapters.live.session_ports import shared_call_logger

    def analyze(case_id: str, request: InterviewRequest) -> tuple[PlanContract | None, int | None]:
        if not request.cv.strip():
            return None, None
        try:
            settings = load_settings()
            client = LlmClient(settings, Budget(settings.budget_usd), shared_call_logger())
            g = client.call(AGENT, analysis_messages(request), CvGrounding, interview_id=case_id)
            return plan_from_grounding(g, request)
        except Exception as exc:  # noqa: BLE001 - one failed case must not stop the run
            print(f"case {case_id}: analysis failed ({type(exc).__name__})", file=sys.stderr)
            return None, None

    return analyze


def _model_note() -> str:
    """The line that names the ``cv_analysis`` model of the run (config only; no key, no network)."""
    from app.llm.settings import load_settings

    try:
        return f"CV analysis model: {load_settings().for_agent(AGENT).model}"
    except Exception as exc:  # noqa: BLE001 - the note must never stop the run
        return f"CV analysis model: unknown ({type(exc).__name__})"


def main(
    argv: list[str] | None = None,
    *,
    analyze: Analyzer | None = None,
    model_note: str | None = None,
) -> int:
    """CLI entry; returns the process exit code. Prints the output path and counts only."""
    ap = argparse.ArgumentParser(
        prog="python -m evaluation.planning_cv.show_context",
        description=__doc__.split("\n")[0],
    )
    ap.add_argument("--case", help="run only this case id")
    ap.add_argument("--out", required=True, type=Path, help="markdown file to write")
    ap.add_argument("--cases-dir", type=Path, default=CASES_DIR, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    cases = [c for c in load_cases(args.cases_dir) if args.case in (None, c["id"])]
    if not cases:
        print("error: no case matches", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)  # before any paid call
    analyze = analyze or _live_analyzer()
    results = []
    for case in cases:
        request = _context(case, None).request
        start = time.monotonic()
        plan, dropped = analyze(case["id"], request)
        seconds = time.monotonic() - start
        results.append(
            {
                "id": case["id"],
                "plan": plan,
                "seconds": seconds,
                "dropped": dropped,
                "before": render_case(case, None),
                "after": render_case(case, plan),
            }
        )
    write_report(args.out, results, model_note=model_note or _model_note())
    print(f"wrote {args.out}: {len(results)} cases, {sum(1 for r in results if r['plan'])} with a plan")
    return 0


if __name__ == "__main__":
    sys.exit(main())
