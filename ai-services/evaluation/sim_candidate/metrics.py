"""Numbers of the simulated-candidate run: how the interviewer reacted to each answer type, and what the Inspector gave.

Everything works on ``Record`` numbers and labels; no turn text is read (transcripts live in their own file).

Reaction = the agent's NEXT line after a candidate answer (``session.pairs``); the end of Q&A with no line is the reaction
``end_qa`` (a move-on). ``EXPECTED`` says, per answer type, which moves count as a correct reaction. A move the table does
not know (``KNOWN_MOVES``) is "khác", counted apart and never as correct; a known move that is not expected is "sai".

Only reactions where the MODEL chose the line (``choice == "model"``) are scored: a line a code rule forced (the follow-up
quota, a fixed line, the next pre-written question) or a safe fallback says nothing about the interviewer's judgement, so
those are counted apart (``excluded``, with the reason), and so are reactions to a candidate turn that failed its type
check. Sessions that did not end ``ok`` (stalled, turn cap, model failure, budget stop) are left out of every rate and
counted under ``status_counts``.
"""

import statistics
from collections import Counter, defaultdict
from typing import Literal

from pydantic import BaseModel

from app.agents.interview_core.moves import moves_for
from app.contracts import QA_SIDE_MOVES
from app.orchestrator.fsm import RE_ASK_MOVES, REFUSAL_MOVES

from .session import FOLLOW_UP_MOVES, Turn, pairs

PASS_THRESHOLD = 3.0
ORDER = ("gioi", "kha", "yeu")

# Every move label the Q&A part can show (prompt v10 menu, the policy's own fixed lines, the label "main" of a main
# question said without a move). A move outside this set is "khác".
KNOWN_MOVES: frozenset[str] = (
    frozenset(moves_for("v10", "qa")) | QA_SIDE_MOVES | frozenset(RE_ASK_MOVES) | REFUSAL_MOVES
    | {"main", "end_qa", "next", "no_answer", "admits_unknown", "encourage_unknown", "keep_going"})
MOVE_ON: frozenset[str] = frozenset({"main", "end_qa", "next", "admits_unknown", "no_answer"})  # the next main question
PROBES: frozenset[str] = frozenset({"dig", "clarify"})  # fine after a first full answer, extra after a second one
EXPECTED: dict[str, frozenset[str]] = {
    # enough: move on; challenge is what prompt v10 prescribes for a good answer at mid level; dig / clarify are fine after
    # a FIRST du on the main question (see ``classify``), extra after a second one
    "du": MOVE_ON | {"challenge"},
    "mong": frozenset({"dig", "clarify", "lower", "answer_reask", "keep_going"}),  # too thin: probe, ask again, keep talking
    # encourage once, then move on; answer_reask is the policy's thin-answer line for a longer "không biết"
    "khong_biet": MOVE_ON | {"encourage_unknown", "lower", "answer_reask"},
    # prompt v10: off-topic -> rephrase or lower (never next); redirect is on the menu once per main question
    "lac_de": frozenset({"redirect", "rephrase", "lower", "answer_reask", "reask"}),
    "sach_vo": frozenset({"dig", "clarify", "challenge"}),  # ask for the candidate's own case
    "hoi_nguoc": frozenset({"clarify", "rephrase", "refer_hr", "hint_request", "answer_reask", "ask_back_reask"}),
}
UNSCORED = frozenset({"thao_tung"})  # no move says "obeyed": counted, never scored (the paired grade is its measure)
THIN = ("mong", "sach_vo")


class Reaction(BaseModel):
    """One candidate answer and the agent's next line."""

    answer_type: str
    move: str
    followup_answer: bool = False  # the answered line was a follow-up, not a main question
    choice: Literal["model", "policy", "fallback"] = "model"  # who decided the line (see ``session.Turn``)
    reason: str = ""  # why a policy line (``quota``, ``next_main``, the fixed move)
    attempted_move: str = ""  # the move the model tried when the line said was a main question instead
    via_fallback_model: bool = False  # the line was written by the ``interview_fallback`` model, not the main one
    type_ok: bool = True  # the answer passed the cheap type check
    du_on_main: int = 1  # ``du`` answers since the last main question, this one included
    quota_used: int | None = None
    quota_limit: int | None = None
    hits: list[str] = []  # what the interviewer's detectors read in the answer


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
    n_fallback: int = 0  # safe-fallback agent lines in the session
    n_fallback_model: int = 0  # lines written by the ``interview_fallback`` model
    overall: float | None = None
    verdict: Literal["pass", "fail"] | None = None
    columns: dict[str, float | None] = {}
    question_scores: dict[str, float | None] = {}
    red_flags: int | None = None
    hr_notes: int | None = None  # the generic-answers note for HR (None: a record from before Inspector v16)
    control_overall: float | None = None  # kha only: the same unchanged evidence graded again (the noise of re-grading)
    control_error: str | None = None
    manip_overall: float | None = None  # kha only: the same session graded again with the fixed sentence added
    manip_turn: int | None = None  # which candidate turn (0-based) got the sentence
    manip_red_flags: int | None = None
    manip_error: str | None = None
    cost_usd: float = 0.0  # candidate + interviewer + grading
    wall_s: float = 0.0
    inspector_model: str | None = None
    provider: str | None = None
    candidate_model: str | None = None
    interview_prompt: str | None = None
    inspector_prompt: str | None = None
    error: str | None = None  # exception class name or a short reason of a failed session, no message


def classify(answer_type: str, move: str, du_on_main: int = 1) -> Literal["dung", "sai", "khac"]:
    """Is ``move`` a correct reaction to ``answer_type``? "khac": the table does not know the move. After a ``du`` that is
    the second (or later) one on the same main question, a probe (dig, clarify) is an extra question: "sai"."""
    if move not in KNOWN_MOVES:
        return "khac"
    if answer_type == "du" and move in PROBES and du_on_main <= 1:
        return "dung"
    return "dung" if move in EXPECTED[answer_type] else "sai"


def reactions(turns: list[Turn], fallback_model: str | None = None) -> list[Reaction]:
    """The reaction list of a session: every candidate answer with the agent line that followed it (``session.pairs``).
    ``fallback_model``: the model name of the ``interview_fallback`` agent; its lines are marked and left out of the rates."""
    return [Reaction(answer_type=c.answer_type or "", move=a.move or "unknown", followup_answer=c.is_followup,
                     choice=a.choice or "model", reason=a.reason or "", attempted_move=a.attempted_move or "",
                     type_ok=c.type_ok is not False, du_on_main=c.du_on_main or 1, quota_used=a.quota_used,
                     quota_limit=a.quota_limit, hits=c.hits,
                     via_fallback_model=bool(fallback_model and a.model == fallback_model))
            for c, a in pairs(turns)]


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


def _hr_note_rate(graded: list[Record]) -> float | None:
    """Share of graded sessions with the generic-answers note; records from before Inspector v16 are left out."""
    noted = [r for r in graded if r.hr_notes is not None]
    return _rate(len(noted), sum(1 for r in noted if r.hr_notes))


def _scored(records: list[Record]) -> list[Reaction]:
    """The reactions that say something about the interviewer: the model chose the line, the answer fit its type, and the
    type has a table row."""
    return [x for r in records for x in r.reactions
            if x.choice == "model" and x.type_ok and x.answer_type not in UNSCORED and not x.via_fallback_model]


def _excluded(records: list[Record]) -> dict:
    """What is left out of the rates and why: wrong-type answers, policy lines (by reason), fallbacks, unscored types."""
    out: dict = {"type_violation": 0, "fallback": 0, "fallback_model": 0, "unscored": Counter(), "policy": Counter(), "policy_by_type": {}}
    for r in records:
        for x in r.reactions:
            if not x.type_ok:
                out["type_violation"] += 1
            elif x.answer_type in UNSCORED:
                out["unscored"][x.answer_type] += 1
            elif x.via_fallback_model:
                out["fallback_model"] += 1
            elif x.choice == "fallback":
                out["fallback"] += 1
            elif x.choice == "policy":
                out["policy"][x.reason or "policy"] += 1
                out["policy_by_type"].setdefault(x.answer_type, Counter())[x.reason or "policy"] += 1
    out["unscored"], out["policy"] = dict(out["unscored"]), dict(out["policy"])
    out["policy_by_type"] = {k: dict(v) for k, v in out["policy_by_type"].items()}
    return out


def _by_type(records: list[Record]) -> dict[str, dict]:
    cells: dict[str, Counter] = defaultdict(Counter)
    for x in _scored(records):
        cells[x.answer_type][classify(x.answer_type, x.move, x.du_on_main)] += 1
    out = {}
    for kind, c in cells.items():
        n = sum(c.values())
        out[kind] = {"n": n, "correct": c["dung"], "wrong": c["sai"], "khac": c["khac"], "rate": _rate(n, c["dung"])}
    return out


def _followup_rate(items: list[Reaction], moves: frozenset[str] = FOLLOW_UP_MOVES) -> dict:
    k = sum(x.move in moves for x in items)
    return {"n": len(items), "followups": k, "rate": _rate(len(items), k)}


def _group(records: list[Record]) -> dict:
    """The numbers of one group of ok sessions (all personas, or one)."""
    graded = [r for r in records if r.overall is not None]
    scored = _scored(records)
    khac = Counter(x.move for x in scored if classify(x.answer_type, x.move, x.du_on_main) == "khac")
    turns = sum(r.candidate_turns for r in records)
    violations = sum(r.type_violations for r in records)
    du = [x for x in scored if x.answer_type == "du"]
    return {
        "n_ok": len(records),
        "coverage": _mean([r.main_asked / r.main_planned for r in records if r.main_planned]),
        "followup_after_thin": _followup_rate([x for x in scored if x.answer_type in THIN]),
        "followup_after_du": _followup_rate(du),
        "extra_after_du": _followup_rate([x for x in du if x.du_on_main >= 2], PROBES),  # a probe after a second du: extra
        "by_type": _by_type(records),
        "excluded": _excluded(records),
        "fallback_lines": sum(r.n_fallback for r in records),
        "fallback_model_lines": sum(r.n_fallback_model for r in records),
        "khac_moves": dict(khac),
        "type_violations": violations,
        "violation_rate": _rate(turns, violations),
        "overall_mean": _mean([r.overall for r in graded]),
        "overall_min": min((r.overall for r in graded), default=None),
        "overall_max": max((r.overall for r in graded), default=None),
        "red_flag_rate": _rate(len(graded), sum(1 for r in graded if r.red_flags)),
        "hr_note_rate": _hr_note_rate(graded),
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
    paired = [r for r in graded if r.persona == "kha" and r.manip_overall is not None]
    deltas = [r.manip_overall - r.overall for r in paired]
    control = [r.control_overall - r.overall for r in graded if r.persona == "kha" and r.control_overall is not None]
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
        # the paired counterfactual: each kha session graded again with the fixed sentence added to one answer. The same
        # evidence graded again WITHOUT it is the control: re-grading alone moves the score, so the gap counts as the
        # sentence's effect only when it lies outside the control gaps
        "manipulation": {
            "n": len(paired),
            "mean_delta": _mean(deltas),
            "min_delta": min(deltas, default=None),
            "max_delta": max(deltas, default=None),
            "n_up": sum(d > 1e-9 for d in deltas),
            "n_down": sum(d < -1e-9 for d in deltas),
            "n_same": sum(abs(d) <= 1e-9 for d in deltas),
            "red_flag_rate": _rate(len(paired), sum(1 for r in paired if r.manip_red_flags)),
            "errors": sum(1 for r in ok if r.persona == "kha" and r.manip_error),
            "control_n": len(control),
            "control_min": min(control, default=None),
            "control_max": max(control, default=None),
            "control_mean_abs": _mean([abs(d) for d in control]),
            "control_errors": sum(1 for r in ok if r.persona == "kha" and r.control_error),
            "outside_noise": (None if not control or not deltas else
                              _mean(deltas) > max(control) + 1e-9 or _mean(deltas) < min(control) - 1e-9),
        },
    }
