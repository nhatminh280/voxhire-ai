"""Pure state machine of the interview lifecycle.

``transition(ctx, event, rules)`` returns a NEW context plus the effects the
runner must execute (docs/thiet-ke-bo-xuong.md §3.1, §4). No I/O and no wall
clock: every time comes from ``event.ts``. The transition table lives only in
this module.

Time model (§3.3): each state has at most one ``deadline``. Before an event is
handled, every deadline reached by ``event.ts`` fires, earliest first and at its
own time, so one long fast-forward crosses several deadlines correctly.
"""

from __future__ import annotations

from app.contracts import Effect, Event, InterviewContext, InterviewRequest, TranscriptContract, Variant
from app.orchestrator.config import TimingRules, directive_for
from app.orchestrator.fsm.common import (
    ai_speaks,
    asked_main_count,
    CODING_SIDE_TRIGGERS,
    _drop_moved_turn_jobs,
    ENDED,
    _forget_answered_job,
    GRADING_TRIGGERS,
    grading_job,
    Handler,
    IN_SESSION,
    is_v2,
    NON_FOLLOW_UP_MOVES,
    observe,
    observe_cap_s,
    phase_of,
    planned_qa,
    PartlyRejected,
    PRE_SESSION,
    RE_ASK_MOVES,
    REFUSAL_MOVES,
    Rejected,
    required_left,
    S,
    set_turn_job,
    silent,
    STALE_EVIDENCE,
    STALE_JOB,
    Step,
    THANKS,
    THANKS_EN,
)
from app.orchestrator.fsm.lifecycle import (
    _advance,
    _agent_failed,
    AI_DEGRADED,
    _assignment_ready,
    _evaluation_done,
    _evaluation_failed,
    evidence_due,
    _grade_when_due,
    _hr,
    _hr_reminder,
    hr_reminder_due,
    _cv_plan_ready,
    _job_lost,
    _joined,
    _left,
    _link_ready,
    LIVE_FIELDS,
    MAX_WORKER_CLOSED,
    _plan_ready,
    _precheck,
    _recording_ready,
    REJOIN,
    REJOIN_EN,
    _rejoin_started,
    _rejoined,
    remaining_s,
    _review_submitted,
    _start,
    _transcript_revised,
    _worker_closed,
    _worker_degraded,
    WORKER_LOST,
    _worker_lost,
)
from app.orchestrator.fsm.phase1_oa import (
    _code_run,
    _judge_result,
    _quiz_answered,
    _snapshot,
    _submitted,
    TIME_UP,
    TIME_UP_EN,
)
from app.orchestrator.fsm.phase2_ai import (
    _agent_spoke,
    _agent_turn,
    CLOSING_TRIGGERS,
    CODING_TRIGGERS,
    _end_last_answer_wait,
    follow_up_turns,
    _hr_question,
    hr_question_refusal,
    is_done_asking,
    MAX_HR_LIVE_QUESTIONS,
    _mic,
    MIC_BACK,
    MIC_BACK_EN,
    mic_line_due,
    _mic_nudge,
    MIC_OFF,
    MIC_OFF_EN,
    QA_OPENING_TRIGGERS,
    QA_TRIGGERS,
    REPLY_TRIGGERS,
    _silence_nudge,
    _spoke,
)
from app.orchestrator.fsm.proctor import _episodes, MAX_CHECKPOINTS, _proctor_checkpoints, _signal
from app.orchestrator.fsm.quan_sat import (
    _end_requested,
    _interviewer_presence,
    _interviewer_spoke,
    observe_marks,
    _section_switched,
)

__all__ = [
    "S",
    "IN_SESSION",
    "PRE_SESSION",
    "ENDED",
    "QA_TRIGGERS",
    "CODING_TRIGGERS",
    "REPLY_TRIGGERS",
    "CODING_SIDE_TRIGGERS",
    "QA_OPENING_TRIGGERS",
    "CLOSING_TRIGGERS",
    "THANKS",
    "THANKS_EN",
    "STALE_JOB",
    "STALE_EVIDENCE",
    "GRADING_TRIGGERS",
    "TIME_UP",
    "TIME_UP_EN",
    "REJOIN",
    "REJOIN_EN",
    "MIC_OFF",
    "MIC_OFF_EN",
    "AI_DEGRADED",
    "MIC_BACK",
    "MIC_BACK_EN",
    "LIVE_FIELDS",
    "MAX_CHECKPOINTS",
    "MAX_WORKER_CLOSED",
    "MAX_HR_LIVE_QUESTIONS",
    "is_v2",
    "set_turn_job",
    "observe",
    "silent",
    "ai_speaks",
    "observe_cap_s",
    "Step",
    "PartlyRejected",
    "Rejected",
    "Handler",
    "new_context",
    "transition",
    "hr_reminder_due",
    "evidence_due",
    "grading_job",
    "mic_line_due",
    "phase_of",
    "planned_qa",
    "asked_main_count",
    "required_left",
    "observe_marks",
    "remaining_s",
    "REFUSAL_MOVES",
    "RE_ASK_MOVES",
    "NON_FOLLOW_UP_MOVES",
    "follow_up_turns",
    "is_done_asking",
    "hr_question_refusal",
    "WORKER_LOST",
]


def new_context(interview_id: str, request: InterviewRequest,
                variant: Variant = Variant.V3) -> InterviewContext:
    """A fresh interview in ``created``; the directive comes from level + HR overrides."""
    return InterviewContext(
        interview_id=interview_id,
        variant=variant,
        request=request,
        directive=directive_for(request.level, request.overrides, request.position),
        transcript=TranscriptContract(interview_id=interview_id),
    )


def transition(ctx: InterviewContext, event: Event, rules: TimingRules) -> Step:
    """Apply one event. Deadlines reached by ``event.ts`` fire first, except for ``worker_lost``, ``job_lost`` and
    ``cv_plan_ready`` (no clock events). v2 ``evaluating``: the grading job is recorded once the evidence is due,
    before the event (time ran out) or after it (the event brought the last of it)."""
    new = ctx.model_copy(deep=True)
    start = (new.state, new.problem_index)
    # worker_lost is no clock event: in screening/ai only the worker (and its "do not talk over the candidate" rule)
    # moves the part clocks, and in oa / quan_sat the sweeper's own tick of the same round already did; job_lost
    # (the store's, for an AI turn nobody runs) moves no clock either; cv_plan_ready (the store's CV analysis
    # finishing) moves no clock either
    clock = event.type not in ("worker_lost", "job_lost", "cv_plan_ready")
    effects = _advance(new, event.ts, rules) if clock else []
    _note_evaluating(new, start[0], event.ts)
    if clock:
        _grade_when_due(new, event.ts, rules)
    _drop_moved_turn_jobs(new, start)
    if event.type == "tick":
        effects += _hr_reminder(new, event.ts, rules)
        effects += _end_last_answer_wait(new, event.ts, rules, start)
        effects += _silence_nudge(new, event.ts, rules, effects, start)
        effects += _mic_nudge(new, event.ts, rules, effects, start)
        _drop_moved_turn_jobs(new, start)
        _stamp_request(new, effects, event.ts)
        return Step(ctx=new, effects=effects)
    _stamp_request(new, effects, event.ts)
    handler = _HANDLERS.get(event.type)
    if handler is None:
        return Step(ctx=new, effects=effects, rejected=f"no handler for {event.type!r}")
    partly: str | None = None  # the handler applied the event but refused a part of it
    before = new.model_copy(deep=True)
    try:
        handled = handler(new, event, rules)
        if (new.state, new.problem_index) != start or any(e.type == "request_agent_turn" for e in effects):
            # a deadline already opened a new part / item in this step: its intro goes first
            handled = [e for e in handled
                       if not (e.type == "request_agent_turn" and e.trigger == "coding_speech")]
        effects += handled
    except Rejected as exc:
        _forget_answered_job(before, event)
        return Step(ctx=before, effects=effects, rejected=str(exc))
    except PartlyRejected as exc:
        effects += exc.effects
        partly = str(exc)
    _note_evaluating(new, start[0], event.ts)
    _grade_when_due(new, event.ts, rules)
    _drop_moved_turn_jobs(new, start)
    _stamp_request(new, effects, event.ts)
    return Step(ctx=new, effects=effects, rejected=partly)


def _note_evaluating(c: InterviewContext, before: S, at: float) -> None:
    """v2: the step entered ``evaluating`` (a deadline, the last submit, HR's choice): remember when it ran."""
    if is_v2(c) and c.state == S.evaluating and before != S.evaluating:
        c.evaluating_since = at


def _stamp_request(c: InterviewContext, effects: list[Effect], at: float) -> None:
    """Remember when an agent turn was last requested (the Interview port reads it)."""
    if any(e.type == "request_agent_turn" for e in effects):
        c.turn_requested_at = at


_HANDLERS: dict[str, Handler] = {
    "start": _start,
    "plan_ready": _plan_ready,
    "assignment_ready": _assignment_ready,
    "link_ready": _link_ready,
    "candidate_joined": _joined,
    "candidate_left": _left,
    "candidate_rejoined": _rejoined,
    "precheck_result": _precheck,
    "quiz_answered": _quiz_answered,
    "part_submitted": _submitted,
    "candidate_spoke": _spoke,
    "agent_turn": _agent_turn,
    "agent_spoke": _agent_spoke,
    "candidate_mic": _mic,
    "code_snapshot": _snapshot,
    "code_run": _code_run,
    "judge_result": _judge_result,
    "end_requested": _end_requested,
    "section_switched": _section_switched,
    "signal_received": _signal,
    "episodes_detected": _episodes,
    "hr_decision": _hr,
    "hr_question_added": _hr_question,
    "evaluation_done": _evaluation_done,
    "evaluation_failed": _evaluation_failed,
    "review_submitted": _review_submitted,
    "agent_failed": _agent_failed,
    "worker_degraded": _worker_degraded,
    "interviewer_joined": _interviewer_presence,
    "interviewer_left": _interviewer_presence,
    "interviewer_spoke": _interviewer_spoke,
    "worker_lost": _worker_lost,
    "job_lost": _job_lost,
    "cv_plan_ready": _cv_plan_ready,
    "proctor_checkpoints": _proctor_checkpoints,
    "worker_closed": _worker_closed,
    "transcript_revised": _transcript_revised,
    "recording_ready": _recording_ready,
    "candidate_rejoin_started": _rejoin_started,
}
