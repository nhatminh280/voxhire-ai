"""The v2 report HR reads, built by code from the grader's verdict and the session's evidence (spec 8.2).

Pure: no I/O, no clock, no LLM. ``build_report_v2`` is called when a grading result is applied, with the evidence rebuilt
at the version that was graded (``build_evidence(ctx, ctx.evaluated_version)``; any change the grader should have seen
moves the version and the older result is refused as stale, so the rebuild is what was graded).

What comes from where:

* ``criteria`` are the five fixed columns (``ScoreColumn``), scores 0 to 5 as the grader gave them. A column the grader did
  not return is ``assessed: false`` with score 0. ``weight`` is the session's own weight (``evidence.weights``, 4.1)
  normalised to sum 1; an oa session has none, so the grader's weights stand. ``overall`` is computed here with the
  Inspector's fixed rule, from the criteria shown, and only from those with a shown weight above 0 when the session has
  weights (a column it does not weigh never decides the overall or the verdict); ``verdict`` is ``pass`` when it is at or above the session's
  ``pass_threshold`` (HR's bar, ``ctx.spec``), else ``fail``, so the three always agree.
* A citation is kept only if its quote is found in candidate turns of this evidence version (``turn`` points there); a
  quote that spans turns (the Inspector's multi-fragment form) gives one citation per fragment; otherwise it is dropped
  and the score stays.
* ``sections["questions"]`` of a ``screening`` session where the AI asks (``mode`` ai) gives each asked question the
  grader's ``score`` (0 to 5, ``None`` when it sent none), ``rationale`` and ``citations`` (checked like the criteria's);
  a row with an unknown or repeated id or for a question not asked is dropped. They do not enter ``overall`` or
  ``verdict``. Any other session ignores ``question_scores``.
* ``sections["coding"]`` of an ``oa`` session gives a problem with code the Inspector's ``ai_review`` (approach, quality,
  likely failure cause, snippets checked against that code) when the grader sent one. It never enters ``overall`` or
  ``verdict``: the judge's score stays the number of record.
* ``integrity`` is built from the proctoring marks and HR's calls (``build_integrity``), never from the grader, and it has
  no say in any score (``affects_score`` is false).
* ``markdown`` is the grader's own text when it sent one for a language, else a short fixed rendering of the criteria. The
  grader's own 5-level recommendation label (``**Recommendation:**`` / ``**Khuyến nghị:**`` in the Inspector's header
  line) is replaced by the verdict and the threshold, so the text never contradicts ``verdict``; a text whose header is
  not recognised gets the verdict line in front.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from app.agents.inspector.domain.rules import overall_from, verified_quote
from app.contracts import (
    CompetencyScore,
    EvaluationContract,
    InterviewContext,
    QuestionScore,
    ReportCheckpoint,
    ReportCitation,
    ReportCriterion,
    ReportGrader,
    ReportIntegrity,
    ReportMarkdown,
    ReportOverall,
    ReportV2,
    ScoreColumn,
    SessionEvidence,
)

logger = logging.getLogger("app.orchestrator.report_v2")

COLUMNS = tuple(c.value for c in ScoreColumn)  # the five criteria, in the order HR sees them


def build_integrity(ctx: InterviewContext) -> ReportIntegrity:
    """The integrity part of the report from the session's marks and HR's calls (a merged-away mark is left out).

    ``review`` is ``done`` when every shown mark has a decision (a session with none is done at once) and ``pending``
    otherwise, so a mark that arrives after the report puts it back to ``pending``."""
    marks = [cp for cp in ctx.proctor_checkpoints if cp.superseded_by is None]
    shown = [ReportCheckpoint(checkpoint_id=cp.checkpoint_id, kind=cp.kind, start_s=cp.start_s, end_s=cp.end_s,
                              note=cp.note, decision=ctx.checkpoint_decisions.get(cp.checkpoint_id))
             for cp in marks]
    counts: dict[str, int] = {}
    for mark in shown:
        counts[mark.kind] = counts.get(mark.kind, 0) + 1
    done = all(mark.decision is not None for mark in shown)
    return ReportIntegrity(review="done" if done else "pending", reviewed_by=ctx.reviewed_by,
                           reviewed_at=ctx.reviewed_at, counts=counts, checkpoints=shown)


def _weights(evidence: SessionEvidence, found: dict[str, CompetencyScore]) -> dict[str, float]:
    """Weight per column, summing to 1: the session's weights when it has any, else the grader's; equal when neither
    gives a positive one."""
    raw = {key: (evidence.weights.get(key, 0.0) if evidence.weights else (found[key].weight if key in found else 0.0))
           for key in COLUMNS}
    total = sum(raw.values())
    if total <= 0:
        return {key: 1 / len(COLUMNS) for key in COLUMNS}
    return {key: value / total for key, value in raw.items()}


_JOINED = "\u2026"  # ``verified_quote`` joins the fragments of a multi-fragment quote with " \u2026 "


def _turn_of(text: str, evidence: SessionEvidence) -> tuple[str, int, float | None] | None:
    """``(verified text, turn, start_s)`` of the first candidate turn that holds ``text``; ``None`` when none does."""
    for turn in evidence.transcript:
        if turn.speaker != "candidate":
            continue
        kept = verified_quote(text, [turn.text])
        if kept is not None:
            return kept, turn.turn, turn.start_s
    return None


def _citations(quote: str | None, evidence: SessionEvidence) -> list[ReportCitation]:
    """The quote tied to candidate turns, checked as the Inspector checks it (``verified_quote``).

    A quote one turn holds is one citation. A quote the Inspector verifies only across turns (fragments joined by
    "..." / " / ", rule 3) is split at its fragments and each fragment is tied to its own turn: one citation per
    fragment. A quote that does not match, or one whose fragments are not all found, is dropped and the score stays."""
    if not quote:
        return []
    single = _turn_of(quote, evidence)
    if single is not None:
        return [ReportCitation(quote=single[0], turn=single[1], start_s=single[2])]
    texts = [t.text for t in evidence.transcript if t.speaker == "candidate"]
    verified = verified_quote(quote, texts)
    if verified is None:
        return []
    found = [_turn_of(part.strip(), evidence) for part in verified.split(_JOINED) if part.strip()]
    if not found or any(f is None for f in found):
        return []
    return [ReportCitation(quote=kept, turn=turn, start_s=start_s) for kept, turn, start_s in found]  # type: ignore[misc]


def _counted_columns(evidence: SessionEvidence) -> set[str] | None:
    """The columns that may decide the overall and the verdict: those whose weight, normalised and rounded as the report
    shows it (``_criteria``), is above 0. ``None`` when the session has no weights (oa): every column counts, as the
    grader weighted them. A column the session does not weigh, or weighs so little that it shows as 0, must not be able
    to carry a pass or a fail (review I1, M5)."""
    if not evidence.weights:
        return None
    total = sum(evidence.weights.get(key, 0.0) for key in COLUMNS)
    return {key for key in COLUMNS if total > 0 and round(evidence.weights.get(key, 0.0) / total, 4) > 0}


def column_check(evaluation: EvaluationContract, evidence: SessionEvidence) -> tuple[int, int]:
    """``(unknown, assessed)``: how many of the grader's competency names are not score columns, and how many columns
    it assessed that count (assessed, and weighted above 0 when the session has weights, ``_counted_columns``). A result
    with an unknown name or no counted assessed column would turn into an ``overall`` of 0 and a silent
    ``strong_no_hire`` (``_criteria`` keys by exact name), or into a verdict decided by a column the session does not
    weigh, so the grading loop refuses it (``bad_result``, final review I2, review I1)."""
    counted = _counted_columns(evidence)
    names = [str(getattr(c.name, "value", c.name)) for c in evaluation.scorecard.competencies]
    unknown = sum(1 for name in names if name not in COLUMNS)
    assessed = sum(1 for c, name in zip(evaluation.scorecard.competencies, names)
                   if name in COLUMNS and c.assessed and (counted is None or name in counted))
    return unknown, assessed


def _criteria(evaluation: EvaluationContract, evidence: SessionEvidence) -> list[ReportCriterion]:
    found = {c.name: c for c in evaluation.scorecard.competencies}
    weights = _weights(evidence, found)
    out: list[ReportCriterion] = []
    for key in COLUMNS:
        comp = found.get(key)
        out.append(ReportCriterion(
            key=key, score=comp.score if comp is not None else 0.0, weight=round(weights[key], 4),
            assessed=comp.assessed if comp is not None else False, rationale=comp.rationale if comp is not None else "",
            citations=_citations(comp.evidence if comp is not None else None, evidence)))
    return out


def _question_scores(evaluation: EvaluationContract, evidence: SessionEvidence) -> dict[str, QuestionScore]:
    """The grader's per-question rows that can stand, by question id: the first row of an id, for a question that
    exists in the evidence and was asked (``asked is True``). An unknown id, a repeat or a row for a question not asked
    is dropped (only the count is logged)."""
    asked = {q.id for q in evidence.questions if q.id is not None and q.asked is True}
    kept: dict[str, QuestionScore] = {}
    for row in evaluation.question_scores:
        if row.question_id in asked and row.question_id not in kept:
            kept[row.question_id] = row
    dropped = len(evaluation.question_scores) - len(kept)
    if dropped:
        logger.info("question scores dropped: session=%s dropped=%d kept=%d", evidence.session_id, dropped, len(kept))
    return kept


def _question_fields(row: QuestionScore | None, evidence: SessionEvidence) -> dict[str, Any]:
    """``score`` / ``rationale`` / ``citations`` of an asked question; empty ones when the grader left it out."""
    if row is None:
        return {"score": None, "rationale": "", "citations": []}
    return {"score": row.score, "rationale": row.rationale,
            "citations": [c.model_dump(mode="json") for c in _citations(row.evidence, evidence)]}


def _code_reviews(evaluation: EvaluationContract, evidence: SessionEvidence) -> dict[str, dict[str, Any]]:
    """The Inspector's code review (#78) per problem id of an oa session: the first review of a problem that is in the
    evidence and has code. Descriptive only (``ai_review`` next to the judge result): no score reads it."""
    if evidence.session_type != "oa":
        return {}
    with_code = {item.problem_id for item in evidence.coding if (item.final_code or "").strip()}
    out: dict[str, dict[str, Any]] = {}
    for review in evaluation.code_reviews:
        if review.problem_id in with_code and review.problem_id not in out:
            out[review.problem_id] = review.model_dump(mode="json", exclude={"problem_id"})
    return out


def _sections(evaluation: EvaluationContract, evidence: SessionEvidence) -> dict[str, Any]:
    """The part that differs by ``report_type`` (8.2). Descriptive: it carries what the session recorded and the
    grader's remarks. In a screening where the AI asks (``mode`` ai) each asked question also has the grader's score,
    remark and checked citations (``score`` is ``None`` when the grader gave none); the 5 fixed criteria alone decide
    ``overall`` and ``verdict``."""
    card = evaluation.scorecard
    out: dict[str, Any] = {}
    if evidence.session_type in ("oa", "human") and evidence.coding:
        reviews = _code_reviews(evaluation, evidence)
        out["coding"] = [{
            "problem_id": item.problem_id, "version": item.version, "title": item.title, "language": item.language,
            "closed_reason": item.closed_reason,
            "judge": None if item.judge is None else {
                "status": item.judge.status, "score": item.judge.score, "judge_version": item.judge.judge_version,
                "groups": {name: {"passed": g.passed, "total": g.total} for name, g in item.judge.groups.items()}},
            **({"ai_review": reviews[item.problem_id]} if item.problem_id in reviews else {}),
        } for item in evidence.coding]
        if card.coding_eval is not None:
            out["code_review"] = card.coding_eval.model_dump(mode="json")
    if evidence.session_type == "oa" and evidence.quiz is not None:
        by_skill: dict[str, dict[str, int]] = {}
        for item in evidence.quiz.items:
            row = by_skill.setdefault(item.skill, {"correct": 0, "total": 0})
            row["total"] += 1
            row["correct"] += int(item.correct)
        out["quiz"] = {"correct": evidence.quiz.correct, "total": evidence.quiz.total, "by_skill": by_skill}
    if evidence.session_type in ("screening", "human") and evidence.questions:
        scored = evidence.session_type == "screening" and evidence.mode == "ai"
        rows = _question_scores(evaluation, evidence) if scored else {}
        out["questions"] = [{
            "id": q.id, "competency": q.competency, "source": q.source, "asked": q.asked,
            "asked_at_s": q.asked_at_s, "answer_start_s": q.answer_start_s, "answer_end_s": q.answer_end_s,
            "follow_ups": [{"text": f.text, "asked_at_s": f.asked_at_s} for f in q.follow_ups],
            **(_question_fields(rows.get(q.id or ""), evidence) if scored and q.asked is True else {}),
        } for q in evidence.questions]
    if evidence.session_type == "human" or evidence.mode == "quan_sat":
        out["summary"] = card.summary  # the grader's summary of the conversation the interviewer ran
    if evidence.session_type == "oa" and card.headline.strip():
        out["summary"] = card.headline  # oa: the grader's overview of the quiz and code results
    if evidence.session_type == "oa" and card.summary.strip():
        out["code_review_note"] = card.summary  # oa: the grader's code remarks (it leaves coding_eval empty)
    return out


_LABELS = {
    "vi": {"title": "Báo cáo đánh giá", "overall": "Điểm tổng", "verdict": "Kết quả", "criteria": "Tiêu chí",
           "none": "chưa đánh giá", "weight": "trọng số", "pass": "Đạt", "fail": "Chưa đạt",
           "threshold": "ngưỡng", "questions": "Câu hỏi"},
    "en": {"title": "Evaluation report", "overall": "Overall score", "verdict": "Result",
           "criteria": "Criteria", "none": "not assessed", "weight": "weight", "pass": "Pass", "fail": "Fail",
           "threshold": "threshold", "questions": "Questions"},
}


def _num(value: float) -> str:
    """Up to two decimals, at least one: 3.0, 3.5, 3.25, 2.97 (so a threshold or a score is never shown rounded away)."""
    text = f"{value:.2f}"
    return text[:-1] if text.endswith("0") else text


def _max(value: float) -> str:
    """A scale's top as written: 5, not 5.0."""
    return f"{value:g}"


def _verdict_line(lang: str, verdict: str, threshold: float) -> str:
    words = _LABELS[lang]
    return f"**{words['verdict']}:** {words[verdict]} ({words['threshold']} {_num(threshold)})"


# The Inspector's header line joins segments with "  ·  "; the recommendation and the overall are two of them.
_REC_SEGMENT = re.compile(r"(?:  ·  )?\*\*(?:Recommendation|Khuyến nghị):\*\*[^\n]*?(?=  ·  |$)", re.MULTILINE)
_OVERALL_SEGMENT = re.compile(r"(\*\*(?:Overall Score|Điểm tổng):\*\*)[^\n]*?(?=  ·  |$)", re.MULTILINE)


def _header_end(own: str) -> int:
    """Where the header block ends: at the first blank line or the first ``## `` section, whichever comes first."""
    ends = [i for i in (own.find("\n\n"), own.find("\n## ")) if i != -1]
    return min(ends) if ends else len(own)


def _with_verdict(lang: str, own: str, overall: ReportOverall, verdict: str, threshold: float) -> str:
    """The grader's text with, in its header block only, the overall replaced by ``overall`` and the verdict line put
    in the header line: in place of an old recommendation label (v1 / older reports), else right after the overall,
    else at the end of the line that joins segments with "  ·  " (v2: the Inspector prints no label, handoff 11).
    Only a header with no such line gets the verdict line in front, with a warning. The body is left as it is."""
    line = _verdict_line(lang, verdict, threshold)
    cut = _header_end(own)
    head, body = own[:cut], own[cut:]
    head = _OVERALL_SEGMENT.sub(lambda m: f"{m.group(1)} {_num(overall.score)} / {_max(overall.max)}", head, count=1)
    match = _REC_SEGMENT.search(head)
    if match is not None:
        joiner = "  ·  " if match.group(0).startswith("  ·  ") else ""
        return head[:match.start()] + joiner + line + head[match.end():] + body
    after = _OVERALL_SEGMENT.search(head)
    if after is None:
        after = re.search(r"^[^\n]*  ·  [^\n]*$", head, re.MULTILINE)  # the segments line, at its end
    if after is not None:
        return head[:after.end()] + "  ·  " + line + head[after.end():] + body
    logger.warning("report markdown has no header line, verdict line prepended: lang=%s", lang)
    return f"{line}\n\n{head}{body}"


def _render(lang: str, criteria: list[ReportCriterion], overall: ReportOverall, verdict: str,
            threshold: float, questions: list[dict[str, Any]]) -> str:
    """A short fixed rendering of the criteria (and of the scored questions); the grader's own text is used instead
    when it sent one."""
    words = _LABELS[lang]
    lines = [f"# {words['title']}", "",
             f"**{words['overall']}:** {_num(overall.score)}/{_max(overall.max)}",
             _verdict_line(lang, verdict, threshold), "", f"## {words['criteria']}", ""]
    for c in criteria:
        score = f"{_num(c.score)}/{_max(c.max)}" if c.assessed else words["none"]
        lines.append(f"- **{c.key}** ({words['weight']} {c.weight:.2f}): {score}")
        if c.rationale:
            lines.append(f"  - {c.rationale}")
        lines.extend(f"  - \"{cite.quote}\"" for cite in c.citations)
    if questions:
        lines += ["", f"## {words['questions']}", ""]
        for q in questions:
            score = words["none"] if q["score"] is None else f"{_num(q['score'])}/5"
            lines.append(f"- **{q['id']}**: {score}")
            if q["rationale"]:
                lines.append(f"  - {q['rationale']}")
            lines.extend(f"  - \"{cite['quote']}\"" for cite in q["citations"])
    return "\n".join(lines)


def build_report_v2(evaluation: EvaluationContract, evidence: SessionEvidence, ctx: InterviewContext) -> ReportV2:
    """The report of ``evaluation`` over ``evidence`` (the version it graded), with ``ctx`` giving the proctoring marks,
    HR's calls and the candidate's data-use consent as they are now."""
    criteria = _criteria(evaluation, evidence)
    counted = _counted_columns(evidence)  # a column with weight 0 shows in the report but never decides it
    score = overall_from([CompetencyScore(name=c.key, score=c.score, weight=c.weight, assessed=c.assessed)
                          for c in criteria if counted is None or c.key in counted])
    overall = ReportOverall(score=score)
    threshold = ctx.spec.pass_threshold if ctx.spec is not None else 3.0
    verdict = "pass" if overall.score >= threshold else "fail"
    sections = _sections(evaluation, evidence)
    scored = [q for q in sections.get("questions", []) if "score" in q]  # asked, in an ai screening
    own = evaluation.report_markdown
    markdown = ReportMarkdown(**{
        lang: (_with_verdict(lang, own[lang], overall, verdict, threshold) if own.get(lang)
               else _render(lang, criteria, overall, verdict, threshold, scored))
        for lang in ("vi", "en")})
    return ReportV2(
        session_id=evidence.session_id, report_type=evidence.session_type, evidence_version=evidence.evidence_version,
        transcript_source=evidence.transcript_source, complete=evidence.complete, criteria=criteria, overall=overall,
        verdict=verdict, pass_threshold=threshold, sections=sections,
        integrity=build_integrity(ctx), markdown=markdown, data_use_consent=ctx.data_use_consent,
        grader=ReportGrader(model=evaluation.model, prompt_version=evaluation.prompt_version,
                            source=evaluation.source))
