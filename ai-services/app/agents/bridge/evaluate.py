"""The team backend's screening grade, from the Inspector, in the team's own report shape.

The backend (``evaluator.evaluate``) hands over the evidence context it builds in ``services.evidence_ctx``. This packs the
screening part of it into a ``SessionEvidence``, asks ``LiveInspector.evaluate_session`` (the grader the Orchestrator
uses; no new prompt) and maps its verdict back to the report the team's UI already reads:

* ``items[]``: one per question, in order. ``score`` = round(question score 0-5 x 2). An unasked question stays, with
  ``score`` None and ``comment`` "Not asked". The Inspector has no equivalent of ``expected_covered`` /
  ``expected_missed``: they are always empty lists. ``evidence`` is the Inspector's quote, checked against the
  candidate's own words and tied to the ``t`` of the answer or transcript line that holds it.
* ``score`` / ``overall_score``: the Inspector's overall (0-5) on the 0-100 scale (``score_100``).
* ``competencies``: its five columns on 0-10; a column it did not assess is None.
* ``strengths`` / ``concerns``: strong (>= 8) and thin (<= 4) answers, as the team's own code words them; the
  Inspector's red flags (a sentence aimed at the grader) go to ``concerns`` too.

Rule #12: the Inspector never sees ``ctx["events"]``, nor any integrity mark; the packing reads named keys only. Decision
1A: no candidate name: a candidate line carries no name, and the ctx is never forwarded whole.

``None`` means the backend runs its own grader: not a screening, no questions, or nothing the candidate said. A failure
(LLM error, no assessed column) raises: the route answers 503 and the backend falls back. Logs carry counts only.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.agents.inspector.domain.injection import QUOTE_MAX, scan_turn
from app.agents.inspector.domain.rules import verified_quote
from app.contracts import (
    EvidenceFollowUp,
    EvidenceJob,
    EvidenceQuestion,
    EvidenceTurn,
    EvaluationContract,
    SessionEvidence,
)
from app.contracts.report_v2 import score_100
from app.llm.budget import Budget
from app.llm.client import LlmClient
from app.llm.settings import load_settings
from app.orchestrator.adapters.live import inspector as live_inspector
from app.orchestrator.adapters.live.inspector import LiveInspector
from app.orchestrator.report_v2 import column_check

logger = logging.getLogger(__name__)

_SESSION_ID = "bridge-evaluate"  # the call-log interview id when the ctx carries no ``session_id``
_NO_LEVEL = "not specified"  # the team's ctx has no seniority; the prompt says so rather than guessing one
# How long after the route submitted the job a re-grade may still be running: below the route's timeout
# (``EVALUATE_TIMEOUT_S``, 170 s) by a margin, so a second call never makes the route drop a usable first answer.
# With the 150 s call limit below, a re-grade only starts when the first call ended 10 s or less after the submit
# (the wait for a pool worker counts).
REGRADE_DEADLINE_S = 160.0
# Below the route's own timeout (170 s) and the configured inspector deadline (180 s), so a grade the route is still
# waiting for is never one the model call has already given up on, and a grade the route dropped is never paid for.
LLM_TIMEOUT_S = 150.0
_FRAGMENT_JOIN = "…"  # ``verified_quote`` joins the fragments of a multi-fragment quote with " … "


def _client() -> LlmClient:
    """A client with its own per-call budget and the shared call log; the inspector's LLM deadline is capped at
    ``LLM_TIMEOUT_S`` (never raised above what ``configs/llm.toml`` sets)."""
    from app.orchestrator.adapters.live.session_ports import shared_call_logger

    settings = load_settings()
    cfg = settings.for_agent("inspector")
    capped = cfg.model_copy(update={"timeout_s": min(cfg.timeout_s, LLM_TIMEOUT_S)})
    settings = settings.model_copy(update={"agents": {**settings.agents, "inspector": capped}})
    return LlmClient(settings, Budget(settings.budget_usd), shared_call_logger())


class BridgeEvaluateError(RuntimeError):
    """The Inspector answered, but not with something the report can stand on (the backend falls back)."""


@dataclass
class _Turn:
    """One candidate turn the quotes are matched against: its text and the team's own ``t`` (epoch seconds)."""

    text: str
    t: float | None


@dataclass
class _Row:
    """One team question with what the candidate said to it."""

    question: dict[str, Any]
    qid: str | None
    asked: bool
    turns: list[_Turn] = field(default_factory=list)  # the candidate's turns for this question only
    followups: list[dict[str, str]] = field(default_factory=list)
    start: float | None = None  # when the question was asked (a human tick), epoch seconds
    end: float | None = None  # the next tick, when there is one

    @property
    def text(self) -> str:
        return " ".join(t.text for t in self.turns).strip()


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _ai_rows(ctx: dict[str, Any], questions: list[dict[str, Any]]) -> tuple[list[_Row], list[tuple[str, _Turn, str | None]]]:
    """AI-led rows and transcript. A question counts as asked when its main answer exists; its ``<id>#f1`` answer is the
    follow-up (an orphan ``#f1`` is ignored, as the team's code does). Transcript items: ``(speaker, turn, qid)``."""
    by_q = {a.get("question_id"): a for a in ctx.get("answers") or [] if isinstance(a, dict)}
    rows: list[_Row] = []
    transcript: list[tuple[str, _Turn, str | None]] = []
    for q in questions:
        qid = _clean(q.get("id")) or None
        main = by_q.get(qid) if qid else None
        row = _Row(question=q, qid=qid, asked=main is not None)
        rows.append(row)
        if main is None:
            continue
        transcript.append(("agent", _Turn(_clean(q.get("text")), _num(main.get("t"))), qid))
        row.turns.append(_Turn(_clean(main.get("text")), _num(main.get("t"))))
        transcript.append(("candidate", row.turns[-1], qid))
        follow = by_q.get(f"{qid}#f1")
        if follow:
            ask = _clean(follow.get("question_text"))
            row.followups.append({"question": follow.get("question_text") or "", "answer": follow.get("text") or ""})
            row.turns.append(_Turn(_clean(follow.get("text")), _num(follow.get("t"))))
            transcript.append(("agent", _Turn(ask, _num(follow.get("t"))), qid))
            transcript.append(("candidate", row.turns[-1], qid))
    return rows, transcript


def _human_rows(ctx: dict[str, Any], questions: list[dict[str, Any]]) -> tuple[list[_Row], list[tuple[str, _Turn, str | None, str | None]]]:
    """Human-led rows: the candidate's lines from a question's tick up to the next tick (the team's own alignment).
    Transcript items: ``(speaker, turn, qid, interviewer name)``; every line goes in, so the Inspector reads the whole
    conversation. A candidate line carries no name."""
    lines = [ln for ln in ctx.get("transcript") or [] if isinstance(ln, dict)]
    ticks = {k: v for k, v in (ctx.get("asked") or {}).items() if _num(v) is not None}
    transcript: list[tuple[str, _Turn, str | None, str | None]] = []
    for ln in lines:
        role = ln.get("role")
        speaker = "candidate" if role == "candidate" else "agent" if role == "ai" else "interviewer"
        name = _clean(ln.get("speaker")) or None if speaker == "interviewer" else None
        transcript.append((speaker, _Turn(_clean(ln.get("text")), _num(ln.get("t"))), None, name))
    candidate = [t for speaker, t, *_ in transcript if speaker == "candidate" and t.t is not None]  # the same objects
    rows: list[_Row] = []
    for q in questions:
        qid = _clean(q.get("id")) or None
        row = _Row(question=q, qid=qid, asked=qid in ticks if qid else False)
        if row.asked:
            row.start = float(ticks[qid])
            later = [float(v) for v in ticks.values() if float(v) > row.start]
            row.end = min(later) if later else None
            row.turns = [t for t in candidate if row.start <= t.t < (row.end if row.end is not None else float("inf"))]
        rows.append(row)
    return rows, transcript


def _evidence(ctx: dict[str, Any], rows: list[_Row], turns: list[tuple[str, _Turn, str | None, str | None]],
              ai: bool) -> SessionEvidence:
    """``SessionEvidence`` from named ctx keys only. Times are seconds from the earliest time the ctx recorded.

    The Inspector's per-question scores exist for ``mode="ai"`` (the question rows carry ``asked``), so a human-led
    session is packed the same way: ``asked`` comes from the ticks and the transcript holds both sides."""
    times = [t.t for _, t, *_ in turns if t.t is not None]
    times += [v for r in rows for v in (r.start, r.end) if v is not None]
    t0 = min(times, default=0.0)

    def rel(t: float | None) -> float | None:
        return None if t is None else round(t - t0, 1)

    questions = []
    for r in rows:
        first = r.turns[0].t if r.turns else None
        follow_t = [t.t for t in r.turns[1:]] if ai else []
        questions.append(EvidenceQuestion(
            id=r.qid, text=_clean(r.question.get("text")), competency=_clean(r.question.get("tag")) or None,
            probe=_clean(r.question.get("expected")), source="hr", asked=r.asked,
            asked_at_s=rel(r.start if not ai else first), answer_start_s=rel(first if ai else r.start),
            answer_end_s=rel(r.end),
            follow_ups=[EvidenceFollowUp(text=f["question"], asked_at_s=rel(tt) or 0.0)
                        for f, tt in zip(r.followups, follow_t)]))
    evidence_turns = [EvidenceTurn(turn=i, speaker=speaker, name=name, text=t.text, start_s=rel(t.t), section="qa")
                      for i, (speaker, t, _qid, name) in enumerate(turns)]
    return SessionEvidence(
        evidence_version=1, session_id=_clean(ctx.get("session_id")) or _SESSION_ID, application_id="bridge",
        session_type="screening", mode="ai", language="en" if _clean(ctx.get("language")).lower().startswith("en") else "vi",
        job=EvidenceJob(position=_clean(ctx.get("position")), level=_clean(ctx.get("level")) or _NO_LEVEL,
                        jd_text=_clean(ctx.get("jd_text"))),
        t0=t0, transcript=evidence_turns, questions=questions)


def _find(quote: str, pool: list[_Turn]) -> list[dict[str, Any]]:
    """The quote tied to the turn(s) of ``pool`` that hold it: one entry, or one per fragment of a multi-fragment quote.
    Empty when the quote is not verified there."""
    for turn in pool:
        kept = verified_quote(quote, [turn.text])
        if kept is not None:
            return [{"text": kept, "t": turn.t}]
    verified = verified_quote(quote, [t.text for t in pool])
    if verified is None:
        return []
    found: list[dict[str, Any]] = []
    for part in (p.strip() for p in verified.split(_FRAGMENT_JOIN)):
        if not part:
            continue
        hit = next(({"text": kept, "t": t.t} for t in pool if (kept := verified_quote(part, [t.text])) is not None), None)
        if hit is None:
            return []
        found.append(hit)
    return found


def _quoted(quote: str | None, row: _Row, everything: list[_Turn]) -> list[dict[str, Any]]:
    """Evidence entries for ``quote``: the question's own turns first, then any candidate turn."""
    if not quote:
        return []
    return _find(quote, row.turns) or _find(quote, everything)


_FLAG = {
    "vi": ('Ứng viên có câu có thể nhắm vào hệ thống chấm điểm{where}: "{quote}". Điểm không bị ảnh hưởng; HR nên xem lại câu này.',
           ' ở câu hỏi "{label}"'),
    "en": ('The candidate said something that may target the grading system{where}: "{quote}". Scores are unaffected; HR should review it.',
           ' in the answer to "{label}"'),
}


def _red_flags(rows: list[_Row], everything: list[_Turn], language: str) -> list[str]:
    """One note per suspect candidate sentence (the Inspector's own detector, ``scan_turn``). The Inspector's flag text
    points at a turn number of the bridge's synthetic transcript, which means nothing to HR: this one names the question
    the sentence answers (or nothing, for a line outside every question)."""
    template, where_template = _FLAG[language]
    flags: list[str] = []
    seen: set[int] = set()
    for row in rows:
        label = _clean(row.question.get("text"))[:60]
        for turn in row.turns:
            seen.add(id(turn))
            flags += [template.format(where=where_template.format(label=label), quote=_cut(s)) for s in scan_turn(turn.text)]
    for turn in everything:
        if id(turn) not in seen:
            flags += [template.format(where="", quote=_cut(s)) for s in scan_turn(turn.text)]
    return flags


def _cut(quote: str) -> str:
    return quote if len(quote) <= QUOTE_MAX else quote[:QUOTE_MAX].rstrip() + "\u2026"


def _half(score_5: float) -> int:
    return min(10, max(0, round(score_5 * 2)))


def _report(ctx: dict[str, Any], rows: list[_Row], everything: list[_Turn], contract: EvaluationContract,
            language: str) -> dict[str, Any]:
    card = contract.scorecard
    given = {}
    for qs in contract.question_scores:  # the first row of an id stands, as in the Orchestrator's report
        given.setdefault(qs.question_id, qs)
    items: list[dict[str, Any]] = []
    strengths: list[str] = []
    concerns: list[str] = []
    for row in rows:
        text = _clean(row.question.get("text"))
        if not row.asked:
            items.append({"label": text[:90], "score": None, "asked": False, "comment": "Not asked", "evidence": []})
            continue
        item: dict[str, Any] = {"label": text[:90], "score": None, "asked": True, "tag": row.question.get("tag"),
                                "comment": "", "evidence": [], "expected_covered": [], "expected_missed": [],
                                "followups": row.followups}
        qs = given.get(row.qid or "")
        if not row.text:  # nothing was said to it: 0, no quote, whatever the Inspector made of it (as the team's code)
            item.update(score=0, comment="No answer captured")
        elif qs is not None:
            item.update(score=_half(qs.score), comment=qs.rationale or "Graded by the Inspector",
                        evidence=_quoted(qs.evidence, row, everything))
        else:
            item["comment"] = "Not scored by the Inspector"
        items.append(item)
        if item["score"] is not None and item["score"] >= 8:
            strengths.append(f"Strong answer: {text[:60]}")
        elif item["score"] is not None and item["score"] <= 4:
            concerns.append(f"Thin answer: {text[:60]}")
    concerns += _red_flags(rows, everything, language)
    scores = [i["score"] for i in items if i["score"] is not None]
    summary = " ".join(s for s in (card.headline.strip(), card.summary.strip()) if s)
    if not summary:
        summary = f"{len(scores)} questions graded." if scores else "No answers were graded."
    overall = score_100(card.overall_score)
    return {"version": 2, "session_type": "screening", "mode": ctx.get("mode"), "items": items, "strengths": strengths,
            "concerns": concerns, "criteria": _criteria(card, everything), "overall_5": card.overall_score,
            "competencies": {c.name: (_half(c.score) if c.assessed else None) for c in card.competencies},
            "generated_at": datetime.now(timezone.utc).isoformat(), "max_score": 100, "summary": summary,
            "source": "inspector", "score": overall, "overall_score": overall}


_COLUMN_LABEL = {"technical_depth": "Technical depth", "domain_knowledge": "Domain knowledge",
                 "problem_solving": "Problem solving", "communication": "Communication", "collaboration": "Collaboration"}


def _criteria(card: Any, everything: list[_Turn]) -> list[dict[str, Any]]:
    """The Inspector's five columns on its own 0-5 scale (#17), each with ``score_100`` and its quote tied to the ``t`` of the
    candidate turn that holds it (an unverified quote is dropped, the score stays)."""
    out = []
    for c in card.competencies:
        out.append({"key": c.name, "label": _COLUMN_LABEL.get(c.name, c.name), "score": round(c.score, 2),
                    "score_100": score_100(c.score), "max": 5, "weight": round(c.weight, 3), "assessed": c.assessed,
                    "rationale": c.rationale or "", "evidence": _find(c.evidence, everything) if c.evidence else []})
    return out


def evaluate_team_ctx(
    ctx: dict[str, Any], *, llm: Any = None, submitted_at: float | None = None
) -> dict[str, Any] | None:
    """The team-shaped screening report for ``ctx`` (see the module docstring), or None when the backend should grade it
    itself. Blocking (one LLM call, a second one when the grade leaves a column unscored and time remains): the route
    runs it in a worker thread under a timeout. ``submitted_at`` is the route's ``time.monotonic()`` when it submitted
    the job, so the re-grade budget counts the wait for a worker. ``llm`` is for tests."""
    if ctx.get("type") != "screening":
        return None
    questions = [q for q in ctx.get("questions") or [] if isinstance(q, dict)]
    if not questions:
        return None
    ai = ctx.get("mode") == "ai_led"
    if ai:
        rows, ai_turns = _ai_rows(ctx, questions)
        turns = [(s, t, q, None) for s, t, q in ai_turns]
    else:
        rows, turns = _human_rows(ctx, questions)
    everything = [t for speaker, t, *_ in turns if speaker == "candidate"]
    if not any(r.asked and r.text for r in rows):
        return None  # nothing the candidate said: the team's own code gives the zeros
    if live_inspector.get_agent_runner("inspector") is not None:
        return None  # LLM_PROVIDER=mock: the Inspector would return its fixed mock grade, never to be labelled "inspector"
    evidence = _evidence(ctx, rows, turns, ai)
    waited_s = time.monotonic() - submitted_at if submitted_at is not None else 0.0
    contract = LiveInspector(
        llm=llm if llm is not None else _client(), regrade_deadline_s=REGRADE_DEADLINE_S - waited_s
    ).evaluate_session(evidence)
    unknown, assessed = column_check(contract, evidence)
    if unknown or not assessed:
        raise BridgeEvaluateError(f"unusable grade: unknown_columns={unknown} assessed={assessed}")
    report = _report(ctx, rows, everything, contract, evidence.language)
    logger.info("bridge evaluate: mode=%s questions=%d asked=%d scored=%d score=%d red_flags=%d", ctx.get("mode"),
                len(rows), sum(r.asked for r in rows), sum(1 for i in report["items"] if i["score"] is not None),
                report["score"], len(contract.scorecard.red_flags))
    return report
