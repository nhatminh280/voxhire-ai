"""Pack a finished v2 session into ``SessionEvidence`` for the grader (spec 8.1).

Pure: reads the ``InterviewContext`` and nothing else (no I/O, no clock), so the same context and version always
give the same evidence. The candidate's name, email and phone are never copied (the evidence is built field by
field from the body's job part, never from ``spec.candidate``). The content half goes to the Inspector's LLM;
``integrity`` (the proctoring marks) stays out of it.

The question times come from ``webhooks.answer_record``, the same derivation the ``session.answer_recorded``
webhook uses, so HR's view and the grader's agree.
"""

from __future__ import annotations

from typing import Any

from app.contracts import (
    ClosedPart,
    EvidenceCheckpoint,
    EvidenceCoding,
    EvidenceFollowUp,
    EvidenceIntegrity,
    EvidenceJob,
    EvidenceJudge,
    EvidenceJudgeGroup,
    EvidenceQuestion,
    EvidenceQuiz,
    EvidenceQuizItem,
    EvidenceRun,
    EvidenceTurn,
    EndReason,
    InterviewContext,
    SessionEvidence,
    post_session_text,
)
from app.orchestrator.background.webhooks import answer_record, t0_of, turn_start
from app.orchestrator.fsm import ai_speaks, planned_qa
from app.orchestrator.store.v2_build import effective_weights


def build_evidence(ctx: InterviewContext, version: int) -> SessionEvidence:
    """The evidence of a v2 session at ``version`` (``evidence_version``, grows with every packing)."""
    spec = ctx.spec
    if spec is None:
        raise ValueError("evidence is for a v2 session (ctx.spec is set)")
    t0 = t0_of(ctx)
    return SessionEvidence(
        evidence_version=version,
        session_id=spec.session_id,
        application_id=spec.application_id,
        session_type=spec.session_type.value,
        mode=spec.mode.value if spec.mode is not None else None,
        language=spec.language,
        job=EvidenceJob(position=spec.job.position, level=spec.job.level, jd_text=spec.job.jd_text),
        hr_notes=spec.hr_notes,
        weights=effective_weights(spec),
        t0=t0,
        ended_at=_ended_at(ctx),
        complete=ctx.complete,
        end_reason=_end_reason(ctx),
        transcript=_transcript(ctx, t0),
        questions=_questions(ctx),
        quiz=_quiz(ctx),
        coding=_coding(ctx),
        integrity=_integrity(ctx),
    )


def inspector_content(e: SessionEvidence) -> dict[str, Any]:
    """The part the grader's LLM may read: everything but ``integrity`` (rule #12)."""
    return e.model_dump(mode="json", exclude={"integrity"})


def _end_reason(ctx: InterviewContext) -> str | None:
    if ctx.end_reason is not None:
        return ctx.end_reason.value
    # A normal finish sets no reason until the report is in; a partial one (HR chose to score what exists) has none.
    return EndReason.completed.value if ctx.complete else None


def _ended_at(ctx: InterviewContext) -> float | None:
    """When the session entered ``evaluating`` (``ctx.ended_at``). A session that got there before that time was kept:
    the newest time it recorded (a turn, a closed part, the quiz submit).

    Never a proctoring mark: the content half must not depend on them (rule #12)."""
    if ctx.ended_at is not None:
        return ctx.ended_at
    times = [p.closed_at for p in ctx.closed_parts]
    if ctx.transcript is not None:
        times += [t.ts for t in ctx.transcript.turns if t.ts is not None]
    if ctx.quiz_result is not None:
        times.append(ctx.quiz_result.submitted_at)
    return max(times, default=None)


def _secs(t0: float, ts: float | None) -> float | None:
    return None if ts is None else round(ts - t0, 1)


def _transcript(ctx: InterviewContext, t0: float) -> list[EvidenceTurn]:
    if ctx.transcript is None:
        return []
    first_heard: dict[int, float] = {}  # a candidate turn starts at its speech start or its first ASR fragment, as answer_record does
    for entry in ctx.asr_log:
        first_heard[entry.turn_index] = min(entry.ts, first_heard.get(entry.turn_index, entry.ts))
    out: list[EvidenceTurn] = []
    for i, turn in enumerate(ctx.transcript.turns):
        start = turn_start(turn, [first_heard[i]] if i in first_heard else [])
        out.append(EvidenceTurn(
            turn=i, speaker=turn.role, name=turn.name if turn.role == "interviewer" else None,
            text=post_session_text(turn, ctx.report_texts),
            start_s=_secs(t0, start), end_s=_secs(t0, turn.ts),
            section=turn.phase.value if turn.phase is not None else None,
        ))
    return out


def _questions(ctx: InterviewContext) -> list[EvidenceQuestion]:
    """HR's questions in asking order. Only a session where the AI asks knows which were asked."""
    knows = ai_speaks(ctx)
    out: list[EvidenceQuestion] = []
    for k, planned in enumerate(planned_qa(ctx)):
        rec = answer_record(ctx, k)
        out.append(EvidenceQuestion(
            id=rec["question_id"], text=planned.text, competency=planned.competency or None, probe=planned.probe,
            source=rec["source"],
            asked=(rec["asked_at_s"] is not None) if knows else None,
            asked_at_s=rec["asked_at_s"], answer_start_s=rec["answer_start_s"], answer_end_s=rec["answer_end_s"],
            follow_ups=[EvidenceFollowUp(**f) for f in rec["follow_ups"]],
        ))
    return out


def _quiz(ctx: InterviewContext) -> EvidenceQuiz | None:
    quiz = ctx.spec.oa.quiz if ctx.spec.oa is not None else None
    if quiz is None or ctx.quiz_result is None:
        return None
    items = []
    for i, item in enumerate(quiz.items):
        choice = ctx.quiz_draft.get(i)
        items.append(EvidenceQuizItem(id=item.id, version=item.version, skill=item.skill, choice=choice,
                                      correct=choice == item.answer))
    return EvidenceQuiz(correct=ctx.quiz_result.correct, total=ctx.quiz_result.total, items=items)


def _coding(ctx: InterviewContext) -> list[EvidenceCoding]:
    """One entry per coding problem that closed, in problem order."""
    spec = ctx.spec
    block = spec.oa.coding if spec.oa is not None else spec.human
    problems = block.problems if block is not None else []
    closed: dict[int, ClosedPart] = {}
    for part in ctx.closed_parts:  # the newest record of a problem wins
        if part.part == "coding" and part.problem_index is not None:
            closed[part.problem_index] = part
    out: list[EvidenceCoding] = []
    for i in sorted(closed):
        if i >= len(problems):
            continue
        problem = problems[i]
        record = ctx.judge_results.get(str(i))
        result = next((r for r in ctx.problem_results if r.index == i), None)
        judge = None
        if record is not None:
            judge = EvidenceJudge(
                status=record.status, score=record.score, judge_version=record.judge_version,
                groups={name: EvidenceJudgeGroup(passed=g.passed, total=g.total) for name, g in record.groups.items()})
        languages = getattr(problem, "languages", None)
        language = record.language if record is not None else (languages[0] if languages and len(languages) == 1 else None)
        code = record.code if record is not None else (result.code if result is not None and result.code else None)
        last_run = result.last_run if result is not None else None
        out.append(EvidenceCoding(
            problem_id=problem.id, version=problem.version, title=problem.title, language=language, final_code=code,
            closed_reason=closed[i].reason,
            last_run=EvidenceRun(passed=last_run.passed, total=last_run.total) if last_run is not None else None,
            judge=judge,
        ))
    return out


def _integrity(ctx: InterviewContext) -> EvidenceIntegrity:
    marks = [EvidenceCheckpoint(checkpoint_id=c.checkpoint_id, kind=c.kind, start_s=c.start_s, end_s=c.end_s,
                                n_signals=c.n_signals, note=c.note)
             for c in ctx.proctor_checkpoints if c.superseded_by is None]
    counts: dict[str, int] = {}
    for mark in marks:
        counts[mark.kind] = counts.get(mark.kind, 0) + 1
    return EvidenceIntegrity(checkpoints=marks, counts=counts)
