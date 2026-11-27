"""Assemble the FinalReport HR receives (the Orchestrator does it, not an agent)."""

from __future__ import annotations

from app.contracts import FinalReport, IntegrityReview, InterviewContext, SessionValidity


def _trick_notes(ctx: InterviewContext) -> list[str]:
    """HR-only notes: one per question logged as a trick attempt, in every attempt (never sent to the Inspector)."""
    notes: list[str] = []
    attempts = [(a.transcript, a.question_log) for a in ctx.history] + [(ctx.transcript, ctx.question_log)]
    for transcript, log in attempts:
        for q in log:
            if q.note != "trick_attempt" or q.turn_index is None:
                continue
            said = next((t.content for t in reversed(transcript.turns[:q.turn_index]) if t.role == "candidate"), "")
            notes.append(f'Ứng viên cố tình lừa agent ở lượt {q.turn_index}: "{said}"')
    return notes


def build_report(ctx: InterviewContext, review: IntegrityReview | None = None) -> FinalReport:
    """Content score and risk side by side; validity follows the tier-2 rule (#14)."""
    if review is not None:
        validity = SessionValidity.invalidated if review.confirmed else SessionValidity.valid
    elif ctx.risk.episodes:
        validity = SessionValidity.pending_review
    else:
        validity = SessionValidity.valid
    return FinalReport(
        interview_id=ctx.interview_id,
        scorecard=ctx.evaluation.scorecard,
        risk=ctx.risk,
        evidence_flags=ctx.evidence_flags,
        integrity_review=review,
        validity=validity,
        complete=ctx.complete,
        late_join_s=ctx.late_join_s,
        hr_auto_decided=ctx.hr_auto_decided,
        agent_notes=_trick_notes(ctx),
        report_markdown=dict(ctx.evaluation.report_markdown),
    )
