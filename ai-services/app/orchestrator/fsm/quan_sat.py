"""quan_sat (a human interviewer, the AI only listens): interviewer events, section switches, the end button and
the time-cap warnings."""

from __future__ import annotations

from app.contracts import (
    Effect,
    EndReason,
    EndRequested,
    InterviewContext,
    InterviewerJoined,
    InterviewerLeft,
    InterviewerSpoke,
    NotifyHr,
    SectionSwitched,
    SessionType,
    TimerWarning,
)
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm.common import (
    _append_turn,
    _cancel,
    _close_part,
    _expect,
    _finish,
    is_v2,
    _log_asr,
    observe,
    phase_of,
    Rejected,
    S,
    _to_awaiting_hr_v2,
)


def observe_marks(c: InterviewContext, r: TimingRules) -> list[tuple[str, float]]:
    """The quan_sat warnings still to come, as ``(kind, time)`` (spec 3.4, 3.6).

    ``duration_reached`` is ``duration_minutes`` after the first part opened (the cap less its 15'); ``cap_in_5m`` is
    ``cap_warn_before_s`` before the cap. Both ride on ``deadline``, which stops while the candidate is away, so they
    move with it. Each is sent once per session. Nothing at or after the cap: the end comes alone (F22).
    """
    if not observe(c) or c.state not in (S.in_qa, S.in_coding) or c.deadline is None:
        return []
    marks = [] if c.duration_warned else [("duration_reached", c.deadline - r.quan_sat_cap_extra_s)]
    if not c.cap_warned:
        marks.append(("cap_in_5m", c.deadline - r.cap_warn_before_s))
    return marks


def _observe_warn(c: InterviewContext, now: float, r: TimingRules) -> list[Effect]:
    """Send each quan_sat warning whose time has come (HR only, nobody speaks); none once the cap itself is due."""
    if c.deadline is None or now >= c.deadline:
        return []
    effects: list[Effect] = []
    for kind, at in observe_marks(c, r):
        if at > now:
            continue
        if kind == "duration_reached":
            c.duration_warned = True
        else:
            c.cap_warned = True
        effects.append(TimerWarning(kind=kind, phase=phase_of(c), remaining_s=c.deadline - now))
    return effects


def _end_requested(c: InterviewContext, e: EndRequested, r: TimingRules) -> list[Effect]:
    """v2 quan_sat (spec 3.4, 5.1): the interviewer / HR ends the session; nobody else ends it before the cap."""
    if not observe(c):
        raise Rejected("only a quan_sat session has an end button")
    _expect(c, S.precheck, S.in_qa, S.in_coding, S.disconnected)  # awaiting_hr: HR uses hr_decision
    if c.state == S.precheck:
        return _cancel(c, EndReason.end_requested, "Buổi bị kết thúc trước khi bắt đầu")
    if c.state == S.disconnected:  # the candidate is away: HR decides what is left (continue / score_partial / cancel)
        return _to_awaiting_hr_v2(c, e.ts, "candidate_left")
    return _finish(c, e.ts, EndReason.end_requested)  # closes the open problem as ``ended``; ``complete`` stays True


def _section_switched(c: InterviewContext, e: SectionSwitched, r: TimingRules) -> list[Effect]:
    """v2 human (spec 5.1): the interviewer moves between Q&A and coding; leaving a problem closes it (``section_end``).

    The cap (``deadline``) does not move. Opening another problem while in coding closes the old one first.
    """
    if not is_v2(c) or c.spec.session_type != SessionType.human:
        raise Rejected("section_switched is for human sessions")
    _expect(c, S.in_qa, S.in_coding)
    if e.section == "qa":
        if c.state == S.in_qa:
            raise Rejected("the session is already in qa")
        _close_part(c, "coding", c.problem_index, "section_end", e.ts)
        c.state, c.problem_started_at = S.in_qa, None
        return []
    if e.problem_index is None or e.problem_index >= len(c.spec.human.problems):
        raise Rejected(f"problem_index {e.problem_index} is not a problem of this session")
    if c.state == S.in_coding:
        if e.problem_index == c.problem_index:
            raise Rejected(f"problem {e.problem_index} is already open")
        _close_part(c, "coding", c.problem_index, "section_end", e.ts)
    c.state, c.problem_index, c.problem_started_at = S.in_coding, e.problem_index, e.ts
    return []


_INTERVIEWER_NOTICES = {
    "interviewer_joined": "Người phỏng vấn đã vào phòng",
    "interviewer_left": "Người phỏng vấn đã rời phòng",
}  # fixed wording: the interviewer's name is never in a notice


def _interviewer_presence(c: InterviewContext, e: InterviewerJoined | InterviewerLeft, r: TimingRules) -> list[Effect]:
    """v2 (spec 5.2): the interviewer came or went. Never changes the state; HR is told only in ``quan_sat``
    (in ``oa`` and ``screening``/``ai`` nobody is meant to be there: the worker's log is enough)."""
    if not is_v2(c):
        raise Rejected(f"{e.type} is for v2 sessions")
    if not observe(c):
        return []
    return [NotifyHr(kind=e.type, message=_INTERVIEWER_NOTICES[e.type])]


def _interviewer_spoke(c: InterviewContext, e: InterviewerSpoke, r: TimingRules) -> list[Effect]:
    """v2 quan_sat: a line of the interviewer goes to the transcript; the AI never answers it."""
    if not is_v2(c):
        raise Rejected("interviewer_spoke is for v2 sessions")
    if not observe(c):
        raise Rejected("interviewer_spoke is for quan_sat sessions")
    _expect(c, S.in_qa, S.in_coding)
    _append_turn(c, "interviewer", e.text, e.ts, name=e.name or None)
    _log_asr(c, e)
    return []
