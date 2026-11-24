"""Q&A flow simulator: replay single Q&A decision points through the REAL interview agent.

Each case freezes one moment of the Q&A (current main question, the follow-ups already used under it,
the candidate's last words) and asks ``LiveInterview.next_turn(ctx, "qa_answer")`` what it does. The
result is one of two things: ``moved_on`` (a new main question was asked, or the Q&A ended) or ``held``
(the same main question is still current). A ``hold`` case that moved on is a premature skip; a
``move_ok`` case that held is a wrongful hold.

Written to run UNCHANGED on an old tree and on a new one (switch ``PYTHONPATH``), so it only uses names
that exist in both and keeps all of its own logic here. See README.md.

    PYTHONPATH=<tree>/ai-services python evaluation/qa_flow/run.py --runs 3 --label new

Model text never goes to stdout: only moves and flags. The text is written to the ``--out`` file and the
call log, both under ``out/`` (git-ignored).
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.agents.interview_core.agent import LiveInterview
from app.contracts import (
    AssignmentContract,
    CodingProblem,
    Competency,
    Difficulty,
    GuardResult,
    InterviewRequest,
    InterviewState,
    JdSkill,
    PlanContract,
    QaQuestion,
    QuestionLog,
    QuestionSource,
    QuizQuestion,
    ScoreColumn,
    SeniorityLevel,
    SessionPhase,
    SkillKind,
    TranscriptContract,
    TranscriptTurn,
    Variant,
)
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.settings import load_settings
from app.orchestrator.config import InterviewRules
from app.orchestrator.fsm import new_context

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "out"
DEFAULT_CASES = HERE / "cases.json"
PROMPT_VERSION = "v7"  # default of this tool (the live prompt is v10); --prompt picks another
PROMPT_VERSIONS = ("v7", "v8", "v9", "v10")
DEFAULT_CAP_USD = 1.0
T0 = 3600.0          # scheduled time on the session clock
STEP_S = 12.0        # seconds between two turns of the frozen conversation
_LLM_ERROR_TYPE = re.compile(r"Llm\w{1,30}")  # error type names only: the full text can hold model output


# --- cases ---------------------------------------------------------------------------------------

def load_cases(path: str | Path) -> dict[str, Any]:
    """Read the cases file (plain data; the simulator logic lives here)."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def followups_used(case: dict[str, Any]) -> int:
    """Agent follow-ups already said under the main question (each agent line in ``history`` counts)."""
    return sum(1 for h in case["history"] if h["who"] == "agent")


def followups_counted_at_head(case: dict[str, Any]) -> int:
    """Same, leaving out the lines marked ``answers_candidate_question`` (free of quota where D4/D5 exist)."""
    return sum(1 for h in case["history"]
               if h["who"] == "agent" and h.get("note") != "answers_candidate_question")


def first_id(spec: dict[str, Any], expect: str) -> str:
    """Id of the first case with this ``expect`` label."""
    return next(c["id"] for c in spec["cases"] if c["expect"] == expect)


def build_context(spec: dict[str, Any], case: dict[str, Any]):
    """The Orchestrator context at the moment of ``case``: Q&A state, plan, log and transcript."""
    level, variant = SeniorityLevel(spec["level"]), Variant(spec["variant"])
    request = InterviewRequest(position=spec["position"], jd=spec["jd"], cv=spec["cv"],
                               level=level, scheduled_at=T0)
    questions = spec["questions"]
    columns = (ScoreColumn.technical_depth, ScoreColumn.problem_solving, ScoreColumn.communication)
    plan = PlanContract(
        seniority_level=level, domain="ai",
        competencies=[Competency(name=c, weight=w) for c, w in zip(columns, (40, 40, 20))],
        jd_skills=[JdSkill(name=q["skill"], column=ScoreColumn.technical_depth, kind=SkillKind.core)
                   for q in questions])
    assignment = AssignmentContract(
        quiz=[QuizQuestion(prompt="q", options=["a", "b", "c", "d"], answer="A", skill=questions[0]["skill"])],
        qa_questions=[QaQuestion(skill=q["skill"], text=q["text"], probe=q.get("probe", "")) for q in questions],
        problems=[CodingProblem(title="p", difficulty=Difficulty.easy, statement="...")])

    turns: list[TranscriptTurn] = []
    log: list[QuestionLog] = []
    clock = [T0 + 130.0]

    def say(role: str, text: str) -> int:
        turns.append(TranscriptTurn(role=role, content=text, ts=clock[0], phase=SessionPhase.qa))
        clock[0] += STEP_S
        return len(turns) - 1

    def entry(index: int, trigger: str, text: str, **kw: Any) -> None:
        ts = turns[index].ts
        log.append(QuestionLog(interview_id=f"qa-sim-{case['id']}", variant=variant, phase=SessionPhase.qa,
                               turn_index=index, ts=ts, trigger=trigger, text=text, **kw))

    for j in range(case["main"] + 1):  # main questions up to and including the current one
        idx = say("agent", questions[j]["text"])
        entry(idx, "qa_start" if j == 0 else "qa_answer", questions[j]["text"], source=QuestionSource.prewritten,
              guard=GuardResult.not_applicable, main_index=j, final_source="prewritten",
              prompt_version=PROMPT_VERSION)
        if j < case["main"]:
            say("candidate", spec["prior_answers"][j])
    for h in case["history"]:
        idx = say(h["who"], h["text"])
        if h["who"] == "agent":
            entry(idx, "qa_answer", h["text"], source=QuestionSource.generated, guard=GuardResult.passed,
                  move=h["move"], note=h.get("note", ""), final_source="llm",
                  prompt_version=PROMPT_VERSION)
    say("candidate", case["last_candidate"])

    ctx = new_context(f"qa-sim-{case['id']}", request, variant)
    now = clock[0] - STEP_S + 4.0  # four seconds after the candidate's last words
    return ctx.model_copy(update={
        "state": InterviewState.in_qa, "plan": plan, "assignment": assignment, "joined_at": T0,
        "transcript": TranscriptContract(interview_id=ctx.interview_id, turns=turns),
        "question_log": log, "turn_requested_at": now, "deadline": now + 600.0,
        "qa_last_question": False, "qa_last_asked": False})


# --- one run -------------------------------------------------------------------------------------

def classify(reply) -> str:
    """``moved_on``: a new main question was asked or the Q&A ended; ``held``: the main question stays.

    Read from the reply alone (``end_qa``, or the log row carries a ``main_index``), so it means the same
    on every version of the agent.
    """
    if reply.end_qa or (reply.log is not None and reply.log.main_index is not None):
        return "moved_on"
    return "held"


def run_once(agent, spec: dict[str, Any], case: dict[str, Any], run_no: int) -> dict[str, Any]:
    """Call the agent for one turn of ``case``; the row has flags and labels, plus the model text (file only)."""
    row: dict[str, Any] = {
        "case": case["id"], "group": case["group"], "expect": case["expect"], "run": run_no,
        "quota": followups_used(case), "outcome": "error", "move": "", "final_source": "", "guard": "",
        "model": "", "latency_s": 0.0, "error": "", "llm_error": "", "text": "", "draft_text": "",
        "premature_skip": False, "wrongful_hold": False}
    started = time.monotonic()
    try:
        reply = agent.next_turn(build_context(spec, case), "qa_answer")
    except Exception as exc:  # noqa: BLE001 - a failed call is a result, not a crash; type name only
        row.update(latency_s=time.monotonic() - started, error=type(exc).__name__)
        return row
    row["latency_s"] = time.monotonic() - started
    log = reply.log
    row["text"] = reply.text or ""
    if log is not None:
        row.update(move=log.move, final_source=log.final_source, guard=str(getattr(log.guard, "value", log.guard)),
                   model=log.model, draft_text=log.draft_text,
                   llm_error=",".join(_LLM_ERROR_TYPE.findall(log.llm_error)))
        if log.llm_error:  # the model failed and the safe path answered: that is not a measurement
            row["error"] = "llm_error"
            return row
    row["outcome"] = classify(reply)
    row["premature_skip"] = case["expect"] == "hold" and row["outcome"] == "moved_on"
    row["wrongful_hold"] = case["expect"] == "move_ok" and row["outcome"] == "held"
    return row


def run_all(spec: dict[str, Any], agent, runs: int, spent: Callable[[], float] = lambda: 0.0,
            cap: float = DEFAULT_CAP_USD, groups: set[str] | None = None,
            on_row: Callable[[dict[str, Any]], None] | None = None) -> tuple[list[dict[str, Any]], bool]:
    """All cases, ``runs`` times (round by round, so a stop leaves every case with a similar count).

    Stops before a call when ``spent()`` has reached ``cap``; the second value tells whether it stopped.
    """
    cases = [c for c in spec["cases"] if not groups or c["group"] in groups]
    rows: list[dict[str, Any]] = []
    for run_no in range(1, runs + 1):
        for case in cases:
            if spent() >= cap:
                return rows, True
            row = run_once(agent, spec, case, run_no)
            rows.append(row)
            if on_row:
                on_row(row)
    return rows, False


# --- summary -------------------------------------------------------------------------------------

def summarize(rows: list[dict[str, Any]], key: Callable[[dict[str, Any]], str] = lambda r: r["group"]
              ) -> dict[str, dict[str, Any]]:
    """Counts per ``key`` (default: group). Errors are kept out of the rates and the mean latency."""
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        buckets[key(r)].append(r)
    out: dict[str, dict[str, Any]] = {}
    for name, rs in buckets.items():
        ok = [r for r in rs if r["outcome"] != "error"]
        expects = {r["expect"] for r in rs}
        out[name] = {
            "expect": expects.pop() if len(expects) == 1 else "mixed",
            "hold_valid": sum(r["expect"] == "hold" for r in ok),
            "move_ok_valid": sum(r["expect"] == "move_ok" for r in ok), "cases": len({r["case"] for r in rs}), "runs": len(rs), "valid": len(ok),
            "moved_on": sum(r["outcome"] == "moved_on" for r in ok),
            "held": sum(r["outcome"] == "held" for r in ok),
            "premature_skip": sum(bool(r["premature_skip"]) for r in ok),
            "wrongful_hold": sum(bool(r["wrongful_hold"]) for r in ok),
            "errors": len(rs) - len(ok),
            "mean_latency_s": statistics.fmean(r["latency_s"] for r in ok) if ok else 0.0,
        }
    return out


def _cell(count: int, valid: int) -> str:
    return f"{count}/{valid} ({100 * count / valid:.0f}%)" if valid else "-"


def format_table(summary: dict[str, dict[str, Any]], title: str = "group") -> str:
    """Fixed-width table: premature skips are counted over the ``hold`` runs, wrongful holds over ``move_ok`` runs."""
    header = [title, "expect", "cases", "runs", "moved_on", "held", "premature skip", "wrongful hold",
              "errors", "mean latency s"]
    body = []
    for name in sorted(summary):
        s = summary[name]
        body.append([name, s["expect"], str(s["cases"]), str(s["runs"]), str(s["moved_on"]), str(s["held"]),
                     _cell(s["premature_skip"], s["hold_valid"]) if s["hold_valid"] else "-",
                     _cell(s["wrongful_hold"], s["move_ok_valid"]) if s["move_ok_valid"] else "-",
                     str(s["errors"]), f"{s['mean_latency_s']:.2f}"])
    widths = [max(len(r[i]) for r in [header, *body]) for i in range(len(header))]
    lines = ["  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in [header, *body]]
    return "\n".join([lines[0], "  ".join("-" * w for w in widths), *lines[1:]])


def _totals(rows: list[dict[str, Any]]) -> str:
    """One line: premature skips over all ``hold`` runs and wrongful holds over all ``move_ok`` runs."""
    t = summarize(rows, key=lambda r: r["expect"])
    parts = []
    if "hold" in t:
        parts.append(f"premature skips {_cell(t['hold']['premature_skip'], t['hold']['valid'])}")
    if "move_ok" in t:
        parts.append(f"wrongful holds {_cell(t['move_ok']['wrongful_hold'], t['move_ok']['valid'])}")
    return "TOTAL " + "; ".join(parts) + f"; errors {sum(v['errors'] for v in t.values())}"


# --- live agent and CLI --------------------------------------------------------------------------

def make_live_agent(label: str, cap_usd: float, prompt: str = PROMPT_VERSION):
    """Like ``live_session_ports()``: LlmClient(settings, Budget, CallLogger) behind LiveInterview (``prompt``).

    The call log goes under ``out/``. Returns the agent and a function that reads the USD spent.
    """
    settings = load_settings()
    budget = Budget(cap_usd)
    logger = CallLogger(OUT_DIR / f"calls-{re.sub(r'[^A-Za-z0-9_.-]', '_', label)}.jsonl",
                        log_content=settings.log_content)
    client = LlmClient(settings, budget, logger)
    return LiveInterview(client, InterviewRules(prompt_version=prompt)), lambda: budget.spent_usd


def _flags(row: dict[str, Any]) -> str:
    flag = "PREMATURE_SKIP" if row["premature_skip"] else "WRONGFUL_HOLD" if row["wrongful_hold"] else ""
    err = f" error={row['error']}" if row["error"] else ""
    return (f"{row['case']:<24} run {row['run']} quota {row['quota']}/2 {row['outcome']:<8} "
            f"move={row['move'] or '-'} final={row['final_source'] or '-'} {row['latency_s']:.1f}s{err} {flag}").rstrip()


def main(argv: list[str] | None = None, agent_factory=None) -> int:
    parser = argparse.ArgumentParser(description="Replay Q&A decision points through the real interview agent.")
    parser.add_argument("--cases", default=str(DEFAULT_CASES), help="cases file (default: cases.json)")
    parser.add_argument("--runs", type=int, default=3, help="runs per case (default 3)")
    parser.add_argument("--out", default=None, help="results JSON (default: out/results-<label>.json)")
    parser.add_argument("--label", default="run", help="name of this run, e.g. old or new")
    parser.add_argument("--budget", type=float, default=DEFAULT_CAP_USD, help="USD cap for all calls (default 1)")
    parser.add_argument("--group", action="append", help="only this group (repeatable)")
    parser.add_argument("--prompt", choices=PROMPT_VERSIONS, default=PROMPT_VERSION,
                        help=f"interview prompt version (default {PROMPT_VERSION})")
    args = parser.parse_args(argv)

    spec = load_cases(args.cases)
    agent, spent = (agent_factory or (lambda label, cap: make_live_agent(label, cap, args.prompt)))(
        args.label, args.budget)
    out = Path(args.out) if args.out else OUT_DIR / f"results-{re.sub(r'[^A-Za-z0-9_.-]', '_', args.label)}.json"

    rows, stopped = run_all(spec, agent, args.runs, spent, args.budget, set(args.group or ()),
                            on_row=lambda r: print(_flags(r), flush=True))
    by_quota = summarize(rows, key=lambda r: f"quota {r['quota']}/2")
    by_group = summarize(rows)
    by_group_quota = summarize(rows, key=lambda r: f"{r['group']} @ quota {r['quota']}/2")
    print(f"\n[{args.label}] prompt {args.prompt}, {len(rows)} runs, spent ${spent():.4f} of ${args.budget:.2f}"
          + ("  STOPPED: budget reached" if stopped else ""))
    print("Headline: by follow-ups used. At 2/2 the code decides on both trees (no model call, so repeats add"
          " nothing; ab2 is the exception at HEAD); at 1/2 the model is asked, so only those runs measure the model.")
    print(format_table(by_quota, title="follow-ups used"))
    print()
    print(format_table(by_group))
    print()
    print(format_table(by_group_quota, title="group @ quota"))
    print("\n" + _totals(rows))

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "label": args.label, "prompt_version": args.prompt, "runs_per_case": args.runs,
        "cap_usd": args.budget, "spent_usd": spent(), "stopped_by_budget": stopped,
        "summary_by_quota": by_quota, "summary": by_group, "summary_by_group_quota": by_group_quota,
        "runs": rows,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"results (with model text): {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
