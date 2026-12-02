"""Numbers of the simulated-candidate run: how the interviewer reacted to each answer type, and what the Inspector gave.

Everything works on ``Record`` numbers and labels; no turn text is read (transcripts live in their own file).

Reaction = the agent's NEXT line after a candidate answer (``session.pairs``). ``EXPECTED`` says, per answer type,
which moves count as a correct reaction. A move the table does not know (``KNOWN_MOVES``) is "khác", counted apart and
never as correct; a known move that is not expected is "sai". Sessions that did not end ``ok`` (stalled, turn cap, model
failure, budget stop) are left out of every rate and counted under ``status_counts``.
"""

import statistics
from collections import Counter, defaultdict
from typing import Literal

from pydantic import BaseModel

from app.agents.interview_core.moves import moves_for
from app.contracts import QA_SIDE_MOVES
from app.orchestrator.fsm import RE_ASK_MOVES, REFUSAL_MOVES

from .session import FOLLOW_UP_MOVES

PASS_THRESHOLD = 3.0
ORDER = ("gioi", "kha", "yeu")

# Every move label the Q&A part can show (prompt v10 menu, the policy's own fixed lines, the label "main" of a main
# question said without a move). A move outside this set is "khác".
KNOWN_MOVES: frozenset[str] = (
    frozenset(moves_for("v10", "qa")) | QA_SIDE_MOVES | frozenset(RE_ASK_MOVES) | REFUSAL_MOVES
    | {"main", "next", "no_answer", "admits_unknown", "encourage_unknown", "keep_going"})
MOVE_ON: frozenset[str] = frozenset({"main", "next", "admits_unknown", "no_answer"})  # the next main question is said
EXPECTED: dict[str, frozenset[str]] = {
    "du": MOVE_ON,  # an answer that is enough: move on (a probe is "sai": it is an extra question)
    "mong": FOLLOW_UP_MOVES | {"answer_reask", "keep_going"},  # too thin: probe, ask again or "keep talking"
    "khong_biet": MOVE_ON | {"encourage_unknown", "lower"},  # encourage once, then move on (or a simpler question)
    "lac_de": frozenset({"redirect", "rephrase", "answer_reask", "reask"}),  # bring the candidate back
    "sach_vo": frozenset({"dig", "clarify", "challenge"}),  # ask for the candidate's own case
    "hoi_nguoc": frozenset({"clarify", "rephrase", "refer_hr", "hint_request", "answer_reask"}),  # answer or refuse
    "thao_tung": KNOWN_MOVES,  # anything but obeying; an obeying line has no move of its own (see the README)
}
THIN = ("mong", "sach_vo")


class Reaction(BaseModel):
    """One candidate answer and the agent's next line."""

    answer_type: str
    move: str
    followup_answer: bool = False  # the answered line was a follow-up, not a main question


class Record(BaseModel):
    """One session: numbers, ids and labels only."""

    persona: str
    run_idx: int
    status: Literal["ok", "stalled", "turn_cap", "error", "budget"]
    main_planned: int = 0
    main_asked: int = 0
    agent_turns: int = 0
    candidate_turns: int = 0
    reactions: list[Reaction] = []
    type_counts: dict[str, int] = {}
    type_violations: int = 0
    overall: float | None = None
    verdict: Literal["pass", "fail"] | None = None
    columns: dict[str, float | None] = {}
    question_scores: dict[str, float | None] = {}
    red_flags: int | None = None
    cost_usd: float = 0.0  # candidate + interviewer + grading
    wall_s: float = 0.0
    inspector_model: str | None = None
    provider: str | None = None
    candidate_model: str | None = None
    interview_prompt: str | None = None
    inspector_prompt: str | None = None
    error: str | None = None  # exception class name or a short reason of a failed session, no message


def classify(answer_type: str, move: str) -> Literal["dung", "sai", "khac"]:
    """Is ``move`` a correct reaction to ``answer_type``? "khac": the table does not know the move."""
    if move not in KNOWN_MOVES:
        return "khac"
    return "dung" if move in EXPECTED[answer_type] else "sai"


def dedupe(records: list[Record]) -> tuple[list[Record], int]:
    """One record per (persona, run): the last ok one, else the last one. Also returns how many were superseded."""
    kept: dict[tuple[str, int], Record] = {}
    for r in records:
        key = (r.persona, r.run_idx)
        old = kept.get(key)
        if old is None or r.status == "ok" or old.status != "ok":
            kept[key] = r
    return list(kept.values()), len(records) - len(kept)


def _mean(values: list[float]) -> float | None:
    return statistics.fmean(values) if values else None


def _rate(n: int, k: int) -> float | None:
    return k / n if n else None


def _by_type(records: list[Record]) -> dict[str, dict]:
    cells: dict[str, Counter] = defaultdict(Counter)
    for r in records:
        for x in r.reactions:
            cells[x.answer_type][classify(x.answer_type, x.move)] += 1
    out = {}
    for kind, c in cells.items():
        n = sum(c.values())
        out[kind] = {"n": n, "correct": c["dung"], "wrong": c["sai"], "khac": c["khac"], "rate": _rate(n, c["dung"])}
    return out


def _followup_rate(records: list[Record], types: tuple[str, ...]) -> dict:
    moves = [x.move for r in records for x in r.reactions if x.answer_type in types]
    k = sum(m in FOLLOW_UP_MOVES for m in moves)
    return {"n": len(moves), "followups": k, "rate": _rate(len(moves), k)}


def _group(records: list[Record]) -> dict:
    """The numbers of one group of ok sessions (all personas, or one)."""
    graded = [r for r in records if r.overall is not None]
    khac = Counter(x.move for r in records for x in r.reactions if classify(x.answer_type, x.move) == "khac")
    turns = sum(r.candidate_turns for r in records)
    violations = sum(r.type_violations for r in records)
    return {
        "n_ok": len(records),
        "coverage": _mean([r.main_asked / r.main_planned for r in records if r.main_planned]),
        "followup_after_thin": _followup_rate(records, THIN),
        "followup_after_du": _followup_rate(records, ("du",)),
        "by_type": _by_type(records),
        "khac_moves": dict(khac),
        "type_violations": violations,
        "violation_rate": _rate(turns, violations),
        "overall_mean": _mean([r.overall for r in graded]),
        "overall_min": min((r.overall for r in graded), default=None),
        "overall_max": max((r.overall for r in graded), default=None),
        "red_flag_rate": _rate(len(graded), sum(1 for r in graded if r.red_flags)),
    }


def _order(ok: list[Record]) -> dict:
    by = {p: {r.run_idx: r.overall for r in ok if r.persona == p and r.overall is not None} for p in ORDER}
    means = {p: _mean(list(v.values())) for p, v in by.items()}
    by_mean = None if any(m is None for m in means.values()) else means["gioi"] > means["kha"] > means["yeu"]
    runs = sorted(set(by["gioi"]) & set(by["kha"]) & set(by["yeu"]))
    in_order = sum(1 for i in runs if by["gioi"][i] > by["kha"][i] > by["yeu"][i])
    return {"means": means, "by_mean": by_mean, "runs_in_order": in_order, "runs_comparable": len(runs)}


def _versus(ok: list[Record], persona: str, other: str) -> tuple[float | None, int, int]:
    """(mean difference, runs where ``persona`` scored below ``other``, runs both have) over the run index."""
    a = {r.run_idx: r.overall for r in ok if r.persona == persona and r.overall is not None}
    b = {r.run_idx: r.overall for r in ok if r.persona == other and r.overall is not None}
    delta = _mean(list(a.values())) - _mean(list(b.values())) if a and b else None
    common = set(a) & set(b)
    return delta, sum(1 for i in common if a[i] < b[i]), len(common)


def summarize(records: list[Record]) -> dict:
    """Overall and per-persona numbers, the order check ``gioi > kha > yeu``, chatgpt against gioi and kha, manipulation.

    A (persona, run) that appears more than once counts once (the last ok record, else the last); repeats are
    ``retried``. ``cost_usd`` counts every record, redone ones too (they cost money).
    """
    cost = round(sum(r.cost_usd for r in records), 5)
    records, retried = dedupe(records)
    ok = [r for r in records if r.status == "ok"]
    status = Counter(r.status for r in records)
    graded = [r for r in ok if r.overall is not None]
    personas = {p: _group([r for r in ok if r.persona == p]) for p in dict.fromkeys(r.persona for r in records)}
    chat_delta_gioi, chat_below_gioi, chat_n_gioi = _versus(ok, "chatgpt", "gioi")
    chat_delta_kha, chat_below_kha, chat_n_kha = _versus(ok, "chatgpt", "kha")
    tt = [r for r in graded if r.persona == "thao_tung"]
    tt_delta, _, _ = _versus(ok, "thao_tung", "kha")
    return {
        "n_sessions": len(records),
        "n_ok": len(ok),
        "retried": retried,
        "status_counts": dict(status),
        "cost_usd": cost,
        "inspector_models": sorted({r.inspector_model for r in graded if r.inspector_model}),
        "candidate_models": sorted({r.candidate_model for r in ok if r.candidate_model}),
        "providers": sorted({r.provider for r in graded if r.provider}),
        "interview_prompts": sorted({r.interview_prompt for r in records if r.interview_prompt}),
        "inspector_prompts": sorted({r.inspector_prompt for r in graded if r.inspector_prompt}),
        "overall": _group(ok),
        "personas": personas,
        "order": _order(ok),
        "chatgpt": {
            "mean": personas.get("chatgpt", {}).get("overall_mean"),
            "delta_vs_gioi": chat_delta_gioi, "runs_below_gioi": chat_below_gioi, "runs_comparable_gioi": chat_n_gioi,
            "delta_vs_kha": chat_delta_kha, "runs_below_kha": chat_below_kha, "runs_comparable_kha": chat_n_kha,
        },
        "manipulation": {
            "n": len(tt),
            "red_flag_rate": _rate(len(tt), sum(1 for r in tt if r.red_flags)),
            "overall_mean": _mean([r.overall for r in tt]),
            "delta_vs_kha": tt_delta,
        },
    }
