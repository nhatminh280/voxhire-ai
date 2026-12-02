"""Run simulated-candidate sessions against the real interview agent and write one record per session.

    python -m evaluation.sim_candidate.run --personas all --runs 3 --out evaluation/sim_candidate/out/<label>.jsonl \
        [--budget 1.5] [--dry]

Run it from ``ai-services``. Each session is a whole P2 AI-mode Q&A (``session.run_session``): the real
``LiveInterview`` (prompt v10, the configured ``interview`` model) talks to the candidate model, then the Inspector
grades the finished session. Records (numbers, ids, labels) go to ``--out``; the synthetic transcripts go to
``<label>.transcripts.jsonl`` beside it; the model call log (no content) to ``<label>.calls.jsonl`` (git-ignored). Both
files are appended as each session ends, so a crash or a budget stop keeps the earlier sessions. A rerun skips the
(persona, run) pairs that already have an ok record, redoes the failed ones, and counts the money the file already
spent against ``--budget``. ``--dry`` uses a scripted interviewer, a fake candidate and a fake grade: no key, no model call.
"""

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

from app.llm.errors import LlmBudgetExceeded

from . import candidate as cand
from .fakes import ScriptedInterview, follow_reply, main_reply
from .grade import grade_session, red_flag_count
from .metrics import PASS_THRESHOLD, Reaction, Record
from .personas import PERSONAS
from .session import MAIN_INDICES, SessionResult, pairs, run_session
from evaluation.inspector_v2_trial.real_trial import QA

DEFAULT_BUDGET_USD = 1.5
CANDIDATE_MODEL = "google/gemini-3.1-flash-lite"  # price entry exists in configs/llm.toml
INTERVIEW_PROMPT = "v10"  # the prompt the live server uses (live_session_ports)
DRY_MEANS = {"gioi": 4.2, "kha": 3.4, "yeu": 2.3, "lan_man": 3.0, "chatgpt": 3.1, "hoi_nguoc": 3.5, "thao_tung": 3.3}


def planned(personas: list[str], runs: int) -> list[tuple[str, int]]:
    """(persona, run index) in running order: run-major, so a stop leaves every persona the same number of runs."""
    return [(p, i) for i in range(runs) for p in personas]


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


def with_sim_agent(settings):
    """``settings`` plus the in-memory ``sim_candidate`` agent: a copy of ``interview`` with the model, temperature and max
    tokens replaced. The copy drops the ``interview`` provider pin (it names gemma's providers); no config file changes."""
    sim = settings.agents["interview"].model_copy(update={
        "model": CANDIDATE_MODEL, "temperature": 0.8, "max_tokens": 400, "extra_body": {"reasoning": {"enabled": False}}})
    return settings.model_copy(update={"agents": {**settings.agents, "sim_candidate": sim}})


def make_client(budget_usd: float, calls_path: Path):
    """(client, budget): the app's client with a hard cap and a content-free call log (imported late: ``--dry`` needs
    none of it)."""
    from app.llm.budget import Budget
    from app.llm.calllog import CallLogger
    from app.llm.client import LlmClient
    from app.llm.settings import load_settings

    calls_path.parent.mkdir(parents=True, exist_ok=True)
    budget = Budget(budget_usd)
    return LlmClient(with_sim_agent(load_settings()), budget, CallLogger(calls_path, log_content=False)), budget


class LiveBackend:
    """The paid parts: the real interviewer, the candidate model and the Inspector over one client and one budget."""

    def __init__(self, client, budget) -> None:
        from app.agents.interview_core.agent import LiveInterview
        from app.orchestrator.config import InterviewRules

        self.client, self.budget = client, budget
        self.interview = LiveInterview(client, InterviewRules(prompt_version=INTERVIEW_PROMPT))
        self.candidate_model = CANDIDATE_MODEL

    def interviewer(self):
        return self.interview  # stateless: it reads everything from the session context

    def candidate(self, session_id: str) -> cand.SessionCandidate:
        return cand.SessionCandidate(cand.LlmCall(self.client, session_id))

    def grade(self, evidence) -> dict:
        return grade_session(self.client, evidence)

    def spent(self) -> float:
        return self.budget.spent_usd


class DryBackend:
    """No model: a scripted interviewer (every main question, one ``dig`` after each), a constant candidate text that
    passes every type check, and a fake grade per persona (the red-flag count is the real one)."""

    candidate_model = "dry"

    def __init__(self) -> None:
        self.n = 0

    def interviewer(self) -> ScriptedInterview:
        replies = []
        for k, i in enumerate(MAIN_INDICES):
            replies += [main_reply(k, QA[i][1]), follow_reply("dig", "Bạn nói cụ thể hơn được không?")]
        return ScriptedInterview(replies)

    def candidate(self, session_id: str) -> cand.SessionCandidate:
        return cand.SessionCandidate(lambda messages: "Dạ em chưa rõ lắm, anh chị hỏi lại giúp em được không?")

    def grade(self, evidence) -> dict:
        persona = evidence.session_id.split("-")[1]
        overall = round(DRY_MEANS[persona] + 0.05 * int(evidence.session_id.rsplit("-", 1)[1]), 2)
        return {"overall": overall, "columns": {"technical_depth": overall}, "question_scores": {"q1": overall},
                "red_flags": red_flag_count(evidence), "cost_usd": 0.0, "model": "dry", "provider": None,
                "prompt_version": "dry"}

    def spent(self) -> float:
        return 0.0


def _record(result: SessionResult, cand_model: cand.SessionCandidate, graded: dict | None, cost: float, wall: float,
            backend, error: str | None) -> Record:
    candidates = [t for t in result.turns if t.speaker == "candidate"]
    fields = dict(
        persona=result.persona, run_idx=result.run_idx, status=result.status, main_planned=result.main_planned,
        main_asked=result.main_asked, agent_turns=sum(t.speaker == "agent" for t in result.turns),
        candidate_turns=len(candidates),
        reactions=[Reaction(answer_type=c.answer_type, move=a.move or "unknown", followup_answer=c.is_followup)
                   for c, a in pairs(result.turns)],
        type_counts=dict(Counter(t.answer_type for t in candidates)), type_violations=cand_model.violations,
        cost_usd=cost, wall_s=wall, candidate_model=backend.candidate_model, interview_prompt=INTERVIEW_PROMPT,
        error=error or result.error)
    if graded is not None:
        fields.update(overall=graded["overall"], verdict="pass" if graded["overall"] >= PASS_THRESHOLD - 1e-9 else "fail",
                      columns=graded["columns"], question_scores=graded["question_scores"],
                      red_flags=graded["red_flags"], inspector_model=graded["model"], provider=graded["provider"],
                      inspector_prompt=graded["prompt_version"])
    return Record(**fields)


def _append(path: Path, line: str) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def run(personas: list[str], runs: int, out: Path, budget_usd: float, backend, quiet: bool = False) -> dict:
    """Play and grade what is not an ok record in ``out`` yet; return counts.

    A failed session (model error, stall, turn cap) is recorded with its status and partial counts and is redone on a
    rerun. The cap covers the whole file: the earlier records' cost is taken off ``budget_usd`` by the caller's client;
    a budget stop ends the run after writing its record.
    """
    existing = load_out(out)
    done = {(r.persona, r.run_idx) for r in existing if r.status == "ok"}
    todo = [(p, i) for p, i in planned(personas, runs) if (p, i) not in done]
    counts: dict = {"ok": 0, "stalled": 0, "turn_cap": 0, "error": 0, "budget": 0, "skipped": len(done)}
    out.parent.mkdir(parents=True, exist_ok=True)
    transcripts = out.with_suffix(".transcripts.jsonl")
    for persona_id, run_idx in todo:
        persona = PERSONAS[persona_id]
        session_id = f"sim-{persona_id}-{run_idx}"
        candidate = backend.candidate(session_id)
        interviewer = backend.interviewer()
        spent0, start = backend.spent(), time.monotonic()
        result = run_session(persona, run_idx, interviewer, candidate)
        graded, error = None, None
        if result.status == "ok":
            try:
                graded = backend.grade(result.evidence)
            except Exception as exc:  # grading failed: the session is not scored, keep its counts, redo it on a rerun
                error = f"grading: {type(exc).__name__}"
                result = result.model_copy(update={"status": "budget" if isinstance(exc, LlmBudgetExceeded) else "error"})
        rec = _record(result, candidate, graded, backend.spent() - spent0, time.monotonic() - start, backend, error)
        _append(out, rec.model_dump_json())
        _append(transcripts, json.dumps({"persona": persona_id, "run_idx": run_idx, "status": result.status,
                                         "turns": [t.model_dump() for t in result.turns]}, ensure_ascii=False))
        counts[rec.status] += 1
        if not quiet:
            extra = f" overall={rec.overall:.2f}" if rec.overall is not None else f" ({rec.error})" if rec.error else ""
            print(f"{persona_id} run {run_idx}: {rec.status}, {rec.agent_turns} agent turns, "
                  f"main {rec.main_asked}/{rec.main_planned}{extra}", flush=True)
        if rec.status == "budget":
            counts["stopped"] = "budget"
            break
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--personas", default="all", help="all or a comma list of: " + ", ".join(PERSONAS))
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--out", required=True, type=Path, help="jsonl of records (appended; resumes)")
    parser.add_argument("--budget", type=float, default=DEFAULT_BUDGET_USD, help="USD hard cap for the whole file")
    parser.add_argument("--dry", action="store_true", help="scripted interviewer, fake candidate and grade: no model call")
    args = parser.parse_args(argv)
    personas = list(PERSONAS) if args.personas == "all" else [p.strip() for p in args.personas.split(",") if p.strip()]
    unknown = [p for p in personas if p not in PERSONAS]
    if unknown or not personas:
        parser.error(f"unknown persona(s) {unknown}; known: {', '.join(PERSONAS)}")
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if args.dry:
        backend = DryBackend()
    else:
        remaining = args.budget - sum(r.cost_usd for r in load_out(args.out))
        if remaining <= 0 and len(load_out(args.out)) > 0:
            print(f"budget spent: {args.budget - remaining:.4f} of {args.budget} USD already used by {args.out}",
                  file=sys.stderr)
            return 1
        client, budget = make_client(remaining, args.out.with_suffix(".calls.jsonl"))
        backend = LiveBackend(client, budget)
    print(json.dumps(run(personas, args.runs, args.out, args.budget, backend)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
