"""Session lifecycle: set-up (v1), joining and device check, leaving / rejoining, waiting for HR and
HR decisions, worker faults, ending and scoring; also the clock (``_advance`` / ``_on_deadline``)."""

from __future__ import annotations

from app.contracts import (
    AgentFailed,
    AssignmentReady,
    Attempt,
    CallAssignment,
    CallPlanning,
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    CandidateRejoinStarted,
    CreateLink,
    CvPlanReady,
    Effect,
    EndReason,
    EvaluationDone,
    EvaluationFailed,
    HrChoice,
    HrDecision,
    HrReminder,
    InterviewContext,
    JobLost,
    LinkReady,
    NotifyHr,
    PlanReady,
    PrecheckResult,
    ProctorEpisode,
    RecordingReady,
    RecordingReadyRecord,
    ReportChanged,
    RequestAgentTurn,
    ReviewSubmitted,
    Say,
    SessionType,
    SlowJob,
    Start,
    TimerWarning,
    REPORT_TEXTS_MAX,
    TranscriptContract,
    TranscriptRevised,
    WorkerClosed,
    WorkerClosedRecord,
    WorkerDegraded,
    WorkerLost,
)
from app.orchestrator.actions import END_STATES
from app.orchestrator.config import TimingRules
from app.orchestrator.evidence import evidence_flags
from app.orchestrator.fsm.common import (
    ai_speaks,
    _cancel,
    _close_open_part,
    ENDED,
    _enter_qa,
    _evaluation_effects,
    _expect,
    _finish,
    grading_job,
    IN_SESSION,
    in_session_language,
    _issue_grading_job,
    is_v2,
    _minutes,
    observe,
    _pauses_while_away,
    phase_of,
    PartlyRejected,
    PRE_SESSION,
    Rejected,
    required_left,
    _resume,
    S,
    set_turn_job,
    silent,
    STALE_EVIDENCE,
    STALE_JOB,
    _take_job,
    _to_awaiting_hr_v2,
)
from app.orchestrator.fsm.quan_sat import _observe_warn
from app.orchestrator.fsm.phase1_oa import (
    _enter_coding,
    _enter_quiz,
    _finish_quiz,
    _next_problem_or_finish,
    _submit_problem,
)
from app.orchestrator.fsm.phase2_ai import _qa_time_up
from app.orchestrator.hr_decision import HR_OPTIONS_V2
from app.orchestrator.report import build_report
from app.orchestrator.report_v2 import build_integrity, build_report_v2


REJOIN = "Chào mừng bạn quay lại, mình tiếp tục nhé."  # I32 (wording: Claude chọn)
REJOIN_EN = "Welcome back. Let's continue."

AI_DEGRADED = "ai_degraded"  # kind of the NotifyHr a worker fault produces in a v2 session

# Fields of a live session, reset when HR reschedules (#19, #23, #27).
LIVE_FIELDS = (
    "deadline", "saved_deadline", "warned", "duration_warned", "cap_warned", "joined_at", "t0", "late_join_s",
    "precheck_started_at", "consent_at", "quiz_draft", "quiz_result",
    "qa_last_question", "qa_last_asked", "qa_time_up", "problem_index", "problem_started_at",
    "latest_code", "last_run", "problem_results", "closed_parts", "post_problem_open", "resume_to",
    "disconnected_at", "rejoin_hold_until", "awaiting_hr_since", "hr_reminders_sent", "failed_at", "joined_early_at", "hr_reason", "question_log", "episodes", "signals", "complete",
    "hr_auto_decided", "end_reason", "silence_due", "last_candidate_at", "latest_code_at",
    "turn_requested_at", "mic_muted_at", "mic_line_said", "hr_questions", "asr_log", "data_use_consent",
    "report_texts",  # the revisions belong to the attempt's transcript, which is archived with it
)

MAX_WORKER_CLOSED = 50  # newest jobs kept (Claude chọn)


def hr_reminder_due(c: InterviewContext, r: TimingRules) -> float | None:
    """v2 ``awaiting_hr``: when the next 24 / 48 / 72 h reminder is due, or ``None`` (v1, other states).

    Once every reminder is sent the auto-cancel time is returned, so the sweeper still ticks then.
    """
    if not is_v2(c) or c.state != S.awaiting_hr or c.awaiting_hr_since is None:
        return None
    if c.hr_reminders_sent >= len(r.hr_reminder_hours):
        return c.awaiting_hr_since + r.hr_auto_cancel_hours * 3600
    return c.awaiting_hr_since + r.hr_reminder_hours[c.hr_reminders_sent] * 3600


def evidence_due(c: InterviewContext, r: TimingRules) -> float | None:
    """v2 ``evaluating`` before its grading job: when the evidence is in, or has been waited for long enough (spec 8.1);
    ``None`` otherwise (v1, another state, the job is issued).

    The latest of: the worker's ``worker_closed`` after the end (``ended_at``), at most ``evidence_wait_s`` after it;
    and for each closed coding problem its ``judge_result`` received after its newest close, at most ``judge_wait_s``
    after that close. A problem with no result by then is graded without one. A session that entered ``evaluating``
    before ``ended_at`` was kept has no worker term. Each wait starts no earlier than the step that entered
    ``evaluating`` ran (``evaluating_since``): a tick that finds every deadline long gone (the server was down) closes
    the parts and sends ``part_closed`` first, and the backend still gets its time to judge.
    """
    if not is_v2(c) or c.state != S.evaluating or grading_job(c) is not None:
        return None
    since = c.evaluating_since if c.evaluating_since is not None else float("-inf")
    due: list[float] = []
    if c.ended_at is not None:
        due.append(min([w.at for w in c.worker_closed if w.at >= c.ended_at]
                       + [max(c.ended_at, since) + r.evidence_wait_s]))
    closed: dict[int, float] = {}
    for part in c.closed_parts:  # the newest close of a problem (human: one per section_end)
        if part.part == "coding" and part.problem_index is not None:
            closed[part.problem_index] = part.closed_at
    for index, closed_at in closed.items():
        judge = c.judge_results.get(str(index))
        limit = max(closed_at, since) + r.judge_wait_s
        due.append(min(judge.received_at, limit) if judge is not None and judge.received_at >= closed_at else limit)
    return max(due, default=0.0)


def _grade_when_due(c: InterviewContext, now: float, r: TimingRules) -> None:
    """v2: the evidence is in or waited for (``evidence_due``): record the first grading job."""
    due = evidence_due(c, r)
    if due is not None and now >= due:
        _issue_grading_job(c, now, "first")


def _hr_reminder(c: InterviewContext, now: float, r: TimingRules) -> list[Effect]:
    """A tick found the session still waiting for HR: past ``hr_auto_cancel_hours`` it cancels itself
    (``hr_timeout``); otherwise one reminder, for the latest mark passed.

    The marks passed while the server was down are not sent late one by one (Claude chọn). Never scores anything.
    """
    if hr_reminder_due(c, r) is None:
        return []
    if now >= c.awaiting_hr_since + r.hr_auto_cancel_hours * 3600:
        return _cancel(c, EndReason.hr_timeout, "Tự huỷ: HR không quyết định sau 14 ngày")
    passed = sum(1 for h in r.hr_reminder_hours if now >= c.awaiting_hr_since + h * 3600)
    if passed <= c.hr_reminders_sent:
        return []
    c.hr_reminders_sent = passed
    return [HrReminder(since=c.awaiting_hr_since, hours=r.hr_reminder_hours[passed - 1])]


def _advance(c: InterviewContext, now: float, r: TimingRules) -> list[Effect]:
    """Fire every deadline reached by ``now``, earliest first."""
    effects: list[Effect] = []
    for _ in range(1000):  # a real session settles in fewer than 20 rounds
        effects += _maybe_warn(c, now, r)
        effects += _observe_warn(c, now, r)
        if c.deadline is None or now < c.deadline:
            return effects
        effects += _on_deadline(c, c.deadline, r)
    raise RuntimeError("deadlines did not settle")


def _maybe_warn(c: InterviewContext, now: float, r: TimingRules) -> list[Effect]:
    """2' before a quiz / Q&A / item deadline: one on-screen warning (#9)."""
    if c.state not in IN_SESSION or c.state == S.in_closing or c.warned or c.deadline is None:
        return []
    if c.post_problem_open or c.qa_time_up:
        return []
    if not c.deadline - r.warn_before_s <= now < c.deadline:
        return []
    c.warned = True
    if c.state == S.in_qa:
        # the agent says "câu cuối nhé" on its next turn; B11: not while two or more must-ask
        # questions are unasked (they come first, so the next one is the last only when one is left)
        c.qa_last_question = required_left(c) <= 1
    return [TimerWarning(phase=phase_of(c), remaining_s=c.deadline - now)]


def _on_deadline(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    """The current state's deadline passed at ``at``."""
    if c.state == S.scheduled and is_v2(c):
        if c.joined_early_at is not None:  # the candidate is waiting: the link opens now (spec 3.2)
            c.state, c.precheck_started_at, c.joined_at = S.precheck, at, c.joined_early_at
            c.deadline = at + r.precheck_limit_s
            return []
        return _to_awaiting_hr_v2(c, at, "no_show")
    if c.state == S.scheduled:
        return _cancel(c, EndReason.no_show,
                       f"Ứng viên không vào phòng trong {_minutes(r.late_window_s)} phút sau giờ hẹn (#19)")
    if c.state == S.precheck and is_v2(c):
        return _to_awaiting_hr_v2(c, at, "precheck_failed")
    if c.state == S.precheck:
        return _cancel(c, EndReason.precheck_failed,
                       f"Ứng viên không qua kiểm thiết bị sau {_minutes(r.precheck_limit_s)} phút (#23)")
    if observe(c) and c.state in (S.in_qa, S.in_coding):
        return _finish(c, at, EndReason.time_cap)  # v2: the quan_sat ceiling (the interviewer never pressed end)
    if c.state == S.in_quiz:
        return _finish_quiz(c, at, r, early=False)
    if c.state == S.in_qa:
        return _qa_time_up(c, at, r)
    if c.state == S.in_coding:
        if c.post_problem_open:  # nobody answered the review question in time
            return _next_problem_or_finish(c, at, r)
        return _submit_problem(c, at, r, early=False, auto=True)
    if c.state == S.in_closing:
        return _finish(c, at)
    if c.state == S.disconnected and is_v2(c):
        return _to_awaiting_hr_v2(c, at, "candidate_left")
    if c.state == S.disconnected:
        return _to_awaiting_hr(c, at, r)
    if c.state == S.awaiting_hr:
        return _evaluate_partial(c, at, auto=True)
    raise RuntimeError(f"no deadline rule for state {c.state.value!r}")


def _start(c: InterviewContext, e: Start, r: TimingRules) -> list[Effect]:
    _expect(c, S.created)
    return [CallPlanning()]


def _plan_ready(c: InterviewContext, e: PlanReady, r: TimingRules) -> list[Effect]:
    _expect(c, S.created)
    c.plan, c.state = e.plan, S.planned
    return [CallAssignment()]


def _assignment_ready(c: InterviewContext, e: AssignmentReady, r: TimingRules) -> list[Effect]:
    _expect(c, S.planned)
    d, a = c.directive, e.assignment
    if not a.qa_questions:  # v1 keeps the old minimum; v2 sessions never come through here
        raise Rejected("the assignment has no Q&A question")
    if len(a.quiz) != d.quiz_count:
        raise Rejected(f"quiz has {len(a.quiz)} questions, the directive asks {d.quiz_count}")
    if [p.difficulty for p in a.problems] != [p.difficulty for p in d.problems]:
        raise Rejected("problems do not match the directive (count or difficulty)")
    c.assignment, c.state = a, S.assigned
    return [CreateLink()]


def _link_ready(c: InterviewContext, e: LinkReady, r: TimingRules) -> list[Effect]:
    _expect(c, S.assigned)
    c.link, c.state = e.link, S.scheduled
    c.deadline = c.request.scheduled_at + r.late_window_s  # no-show (#19)
    return [NotifyHr(kind="scheduled", message=f"Đã xếp lịch, link: {e.link}")]


def _keep_first_t0(c: InterviewContext, e: CandidateJoined) -> None:
    """The room's time origin is the first one the worker reported (a restarted worker joins again with its own)."""
    if c.t0 is None and e.t0 is not None:
        c.t0 = e.t0


def _joined(c: InterviewContext, e: CandidateJoined, r: TimingRules) -> list[Effect]:
    _expect(c, S.scheduled)
    _keep_first_t0(c, e)
    t0 = c.request.scheduled_at
    if e.ts < t0 - r.early_join_s:
        if is_v2(c):
            return _joined_early(c, e, r)
        raise Rejected(f"the link opens {_minutes(r.early_join_s)} minutes before the scheduled time (#28)")
    c.state, c.joined_at = S.precheck, e.ts
    c.late_join_s = e.ts - t0 if e.ts > t0 else None  # counted to the room join (#26)
    c.precheck_started_at, c.deadline = e.ts, e.ts + r.precheck_limit_s  # #23
    if c.late_join_s is None:
        return []
    return [NotifyHr(kind="late_join", message=f"Ứng viên vào trễ {c.late_join_s / 60:.0f} phút")]


def _joined_early(c: InterviewContext, e: CandidateJoined, r: TimingRules) -> list[Effect]:
    """v2: the candidate is in before the link opens; wait in ``scheduled`` until scheduled_at - 10' (spec 3.2)."""
    if c.joined_early_at is not None:
        return []  # a worker restart while waiting: keep the first time and deadline, say nothing twice
    c.joined_early_at = e.ts
    c.deadline = c.request.scheduled_at - r.early_join_s
    return [NotifyHr(kind="joined_early",
                     message=f"Ứng viên đã vào phòng chờ; kiểm thiết bị bắt đầu trước giờ hẹn {_minutes(r.early_join_s)} phút")]


def _precheck(c: InterviewContext, e: PrecheckResult, r: TimingRules) -> list[Effect]:
    _expect(c, S.precheck)
    c.data_use_consent = e.data_use_consent  # the latest precheck_result wins, passed or not; apart from ``consent``
    if not e.passed or not e.consent:
        return []  # stay; the 15' limit keeps running (P9, #23). No consent, no recording, no session
    c.consent_at = e.ts
    return _enter_first_part(c, e.ts, r)


def _enter_first_part(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    """The part that opens once the device check passes: v1 always the quiz; v2 depends on the type."""
    if not is_v2(c):
        return _enter_quiz(c, at)
    if c.spec.session_type == SessionType.oa:
        return _enter_quiz(c, at) if c.assignment.quiz else _enter_coding(c, at, r)
    if c.spec.human is not None and c.spec.human.start_section == "coding":
        return _enter_coding(c, at, r)
    return _enter_qa(c, at, r)


def _left(c: InterviewContext, e: CandidateLeft, r: TimingRules) -> list[Effect]:
    _expect(c, S.precheck, *IN_SESSION)
    c.mic_muted_at, c.mic_line_said = None, False  # S2: the worker reports the mic again after the rejoin
    if c.state == S.precheck:
        return []  # left during the device check: the 15' limit keeps running (#23)
    c.resume_to, c.saved_deadline = c.state, c.deadline
    c.state, c.disconnected_at = S.disconnected, e.ts
    c.silence_due = None
    c.deadline = e.ts + r.rejoin_window_s  # #5
    return [NotifyHr(kind="disconnected",
                     message=f"Ứng viên rời phòng; chờ vào lại tối đa {_minutes(r.rejoin_window_s)} phút (#5)")]


def remaining_s(c: InterviewContext) -> float | None:
    """Time left of the part HR may ``continue``, as the session reached ``awaiting_hr``; ``None`` if none was open.

    Same stop rule as ``_rejoined``: a clock that pauses while away ran until the candidate left
    (``disconnected_at``); one that does not (oa, closing, a ``worker_lost`` that never disconnected) ran until
    ``awaiting_hr_since``. May be 0 or negative: the part ran out while HR was deciding.
    """
    if c.saved_deadline is None:
        return None
    if _pauses_while_away(c) and c.disconnected_at is not None:
        return c.saved_deadline - c.disconnected_at
    return c.saved_deadline - c.awaiting_hr_since


def _continue(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    """HR chose ``continue`` at ``awaiting_hr``: back to ``disconnected`` with a fresh rejoin window (spec 3.5).

    The part's remaining time rides in ``saved_deadline`` and ``_rejoined`` restores it, so the rejoin treats this
    like any other return. ``resume_to`` stays; nobody speaks (BE dispatches the worker).
    """
    left = remaining_s(c)
    c.state, c.disconnected_at, c.deadline = S.disconnected, at, at + r.rejoin_window_s
    if left is not None and left <= 0 and not _pauses_while_away(c):
        pass  # a running clock (oa) that ran out while HR decided keeps its real deadline: the rejoin closes it there
    else:
        c.saved_deadline = None if left is None else at + left
    c.rejoin_hold_until = None  # a new window starts clean
    c.hr_reason = c.awaiting_hr_since = None
    c.hr_reminders_sent = 0  # a later awaiting_hr episode starts its reminders from zero
    return []


def _rejoin_started(c: InterviewContext, e: CandidateRejoinStarted, r: TimingRules) -> list[Effect]:
    """v2 (spec 3.5): the BE handed the candidate a join token. The time from the token to the worker's
    ``candidate_rejoined`` is the BE's dispatch delay, not the candidate's, so the rejoin window stands still
    for ``rejoin_hold_s`` and then runs on with what was left. One hold per window: a later start in the same
    window changes nothing, so the BE cannot keep a window alive for ever (``_rejoined`` / ``_continue`` start a new one).
    In ``awaiting_hr`` only HR is told; every other state ignores it (the candidate is not away).
    """
    if not is_v2(c):
        raise Rejected("candidate_rejoin_started is for v2 sessions")
    if c.state == S.awaiting_hr:
        return [NotifyHr(kind="candidate_back", message="Ứng viên mở lại link; buổi vẫn chờ HR quyết")]
    if c.state != S.disconnected or c.rejoin_hold_until is not None:
        return []
    left = max(0.0, c.deadline - e.ts)
    c.rejoin_hold_until = e.ts + r.rejoin_hold_s
    c.deadline = c.rejoin_hold_until + left
    return []


def _rejoined(c: InterviewContext, e: CandidateRejoined, r: TimingRules) -> list[Effect]:
    _expect(c, S.disconnected, S.precheck)
    if c.state == S.precheck:
        return []
    c.state, c.deadline = c.resume_to, c.saved_deadline
    if _pauses_while_away(c) and c.deadline is not None and c.disconnected_at is not None:
        c.deadline += max(0.0, e.ts - c.disconnected_at)
    c.resume_to = c.saved_deadline = c.disconnected_at = c.rejoin_hold_until = None
    effects: list[Effect] = [NotifyHr(kind="rejoined", message="Ứng viên đã vào lại")]
    # A part that ran out while away is handled now, at rejoin time, so the next
    # part or item starts its own clock with the candidate present (§3.3).
    if c.deadline is not None and c.deadline <= e.ts:
        effects += _on_deadline(c, e.ts, r)
    effects += _advance(c, e.ts, r)
    if silent(c):
        return effects  # the AI never speaks: no REJOIN line, no re-ask, no agent turn
    rejoin = Say(text=in_session_language(c, REJOIN, REJOIN_EN))
    if c.state in (S.in_qa, S.in_coding):
        effects[1:1] = [rejoin] + _resume(c, e, r, effects[1:])  # I32
    elif c.state == S.in_closing and not any(x.type in ("say", "request_agent_turn") for x in effects[1:]):
        effects[1:1] = [rejoin, RequestAgentTurn(trigger="closing_start")]
    return effects


def _to_awaiting_hr(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    c.state, c.awaiting_hr_since = S.awaiting_hr, at
    c.resume_to = c.saved_deadline = None
    c.deadline = at + r.hr_timeout_s  # #20
    return [NotifyHr(kind="needs_decision",
                     message=f"Quá {_minutes(r.rejoin_window_s)} phút chưa vào lại: "
                             "HR chọn chấm phần đã có / huỷ / hẹn lại (#6)")]


def _hr(c: InterviewContext, e: HrDecision, r: TimingRules) -> list[Effect]:
    if is_v2(c):
        return _hr_v2(c, e, r)
    if e.choice in (HrChoice.continue_, HrChoice.rescore):
        raise Rejected("v2 only")
    if e.choice == HrChoice.cancel:
        _expect(c, *PRE_SESSION, S.awaiting_hr)  # never during the session (#24)
        return _cancel(c, EndReason.hr_canceled, "HR đã huỷ buổi")
    if e.choice == HrChoice.score_partial:
        _expect(c, S.awaiting_hr)
        return _evaluate_partial(c, e.ts, auto=False)
    if e.new_scheduled_at is None or e.new_scheduled_at <= e.ts:
        raise Rejected("reschedule needs new_scheduled_at in the future")
    if c.state == S.canceled and c.end_reason in (EndReason.no_show, EndReason.precheck_failed):
        _reschedule_same_material(c, e.new_scheduled_at, r)  # the candidate saw no material (#19, #23)
        return [NotifyHr(kind="rescheduled", message=f"Đã hẹn lại, dùng link cũ: {c.link}")]
    _expect(c, S.awaiting_hr)
    _archive_attempt(c, e.ts)  # keep the CV/JD analysis, build new material (#27)
    c.request.scheduled_at = e.new_scheduled_at
    c.assignment, c.link, c.state = None, None, S.planned
    return [NotifyHr(kind="rescheduled", message="Đã hẹn lại: ra đề mới"), CallAssignment()]


# What a rescheduled time must be: seconds since the epoch, the same range as ``SessionCreate.scheduled_at``.
_EPOCH_S = (1e9, 1e10)


def _hr_v2(c: InterviewContext, e: HrDecision, r: TimingRules) -> list[Effect]:
    """v2 (spec 5.1): the choices by state and reason; ``hr_decision.HR_OPTIONS_V2`` is the table the view shows."""
    choice = e.choice
    if choice == HrChoice.cancel:
        _expect(c, S.scheduled, S.awaiting_hr, S.failed)  # never during the session (#24)
        return _cancel(c, EndReason.hr_canceled, "HR đã huỷ buổi")
    if choice == HrChoice.rescore:
        _expect(c, S.failed, S.completed)
        if c.state == S.failed:  # back to evaluating; ``complete`` stays: score what exists
            if c.end_reason == EndReason.evaluation_failed:  # the evidence keeps the session's own end reason
                c.end_reason, c.end_reason_before_failure = c.end_reason_before_failure, None
            if c.ended_at is None:  # failed inside the session (screening/ai agent fault): it ended then
                c.ended_at = c.failed_at if c.failed_at is not None else e.ts
            c.state, c.deadline, c.silence_due = S.evaluating, None, None
        # The evidence had its wait already: grade now. In completed the session and its report stay until the
        # new one is in (spec 5.1); a pending regrade is replaced by this newer one.
        _issue_grading_job(c, e.ts, "rescore")
        return []
    if choice == HrChoice.reschedule and c.state == S.scheduled:
        return _reschedule_v2(c, e, r)
    _expect(c, S.awaiting_hr)
    if choice.value not in HR_OPTIONS_V2.get(c.hr_reason, ("cancel",)):
        raise Rejected(f"{choice.value} is not an option after {c.hr_reason}")  # the candidate saw nothing, or left
    if choice == HrChoice.score_partial:
        return _evaluate_partial(c, e.ts, auto=False)
    if choice == HrChoice.reschedule:
        return _reschedule_v2(c, e, r)
    if c.resume_to is None:
        raise Rejected("no part to continue")
    return _continue(c, e.ts, r)


def _reschedule_v2(c: InterviewContext, e: HrDecision, r: TimingRules) -> list[Effect]:
    new = e.new_scheduled_at
    if new is None or new <= e.ts or not _EPOCH_S[0] <= new <= _EPOCH_S[1]:
        raise Rejected("reschedule needs new_scheduled_at in the future, in seconds")
    _reschedule_same_material(c, new, r)
    return [NotifyHr(kind="rescheduled", message="Đã hẹn lại, giữ đề cũ")]


def _reschedule_same_material(c: InterviewContext, new: float, r: TimingRules) -> None:
    """The candidate saw no material: reset the live fields, keep plan / assignment / spec, wait for ``new``."""
    _reset_live(c)
    c.request.scheduled_at = new
    c.state, c.deadline = S.scheduled, new + r.late_window_s


def _evaluate_partial(c: InterviewContext, at: float, auto: bool) -> list[Effect]:
    """Score what exists: chosen by HR, or by the system after 24 h (#6, #20)."""
    _close_open_part(c, at)
    c.complete, c.hr_auto_decided = False, auto
    c.state, c.deadline, c.silence_due = S.evaluating, None, None
    if is_v2(c):
        c.ended_at = at
    effects: list[Effect] = _evaluation_effects(c)
    if auto:
        effects.insert(0, NotifyHr(
            kind="auto_decided",
            message="HR không phản hồi sau 24 giờ: hệ tự chọn chấm phần đã có (#20)",
        ))
    return effects


def _archive_attempt(c: InterviewContext, at: float) -> None:
    c.history.append(Attempt(
        ended_at=at, transcript=c.transcript, quiz_result=c.quiz_result,
        problem_results=c.problem_results, episodes=c.episodes, question_log=c.question_log,
        asr_log=c.asr_log,
    ))
    _reset_live(c)


def _reset_live(c: InterviewContext) -> None:
    fresh = InterviewContext(interview_id=c.interview_id, request=c.request, directive=c.directive)
    for name in LIVE_FIELDS:
        setattr(c, name, getattr(fresh, name))
    c.transcript = TranscriptContract(interview_id=c.interview_id)


def _agent_failed(c: InterviewContext, e: AgentFailed, r: TimingRules) -> list[Effect]:
    if e.job_id is not None:
        _take_job(c, e.job_id)  # v2: a failure of a job no longer pending is stale; then the rule below
    if c.state in ENDED:
        raise Rejected("the session has already ended")
    if c.state == S.awaiting_review:
        raise Rejected("scoring is done; only the human review is left")  # no agent runs here
    if silent(c) and c.state != S.evaluating:  # the session goes on; HR is told (spec 3.1)
        return [NotifyHr(kind=AI_DEGRADED, message=f"Agent {e.agent} báo lỗi; buổi chạy tiếp")]
    c.state, c.end_reason, c.deadline, c.failed_at = S.failed, EndReason.agent_failed, None, e.ts
    return [NotifyHr(kind="agent_failed", message=f"{e.agent} lỗi: {e.error}")]


def _job_lost(c: InterviewContext, e: JobLost, r: TimingRules) -> list[Effect]:
    """v2: the store found an AI-turn job pending with nobody running it. The first loss issues the same turn again as
    a new job (``attempt`` 2, a new ``job_id``; the store starts it); a second loss is a failure of the agent, as v1
    treats one. A job that is no longer pending (answered, replaced, dropped) is refused as stale."""
    job = next((j for j in c.pending_jobs if j.job_id == e.job_id and j.kind == "agent_turn"), None)
    if job is None:
        raise Rejected(STALE_JOB)
    if job.attempt >= 2:
        return _agent_failed(c, AgentFailed(ts=e.ts, agent="interview", error="job_lost", job_id=job.job_id), r)
    c.job_seq += 1
    set_turn_job(c, job.model_copy(update={"job_id": f"{c.interview_id}:j{c.job_seq}", "attempt": job.attempt + 1,
                                           "issued_at": e.ts}))
    return []


def _cv_plan_ready(c: InterviewContext, e: CvPlanReady, r: TimingRules) -> list[Effect]:
    """v2 (spec 4.3): the store's background CV analysis is done. Keep its plan when the session is v2, not ended and
    has none yet and the analysis was made for this session's body (``e.body_hash == c.create_hash``); every other case
    is ignored, never refused (the analysis may finish after the session ended, after a plan came another way, or for
    an older body of the same id). No state change, no effect."""
    if is_v2(c) and c.state.value not in END_STATES and c.plan is None and e.body_hash == c.create_hash:
        c.plan = e.plan
    return []


def _worker_degraded(c: InterviewContext, e: WorkerDegraded, r: TimingRules) -> list[Effect]:
    """v2: a fault of the worker's own pipeline never changes the state; HR is told once per report."""
    return [NotifyHr(kind=AI_DEGRADED, message=f"Worker báo lỗi {e.component} ({e.error_code}); buổi chạy tiếp")]


def _worker_closed(c: InterviewContext, e: WorkerClosed, r: TimingRules) -> list[Effect]:
    """v2 (spec 5.2): the job pushed its marks for the last time. Kept once per job, newest 50; no effect
    (wave 3 waits for it, or 10 s, before packing the evidence: ``evidence_due``)."""
    if not is_v2(c):
        raise Rejected("worker_closed is for v2 sessions")
    if all(w.job_id != e.job_id for w in c.worker_closed):
        c.worker_closed.append(WorkerClosedRecord(job_id=e.job_id, at=e.ts))
        del c.worker_closed[:-MAX_WORKER_CLOSED]
    return []


def _transcript_revised(c: InterviewContext, e: TranscriptRevised, r: TimingRules) -> list[Effect]:
    """v2: the re-transcribed text of one candidate piece, kept by ``ref`` for the post-session text (evidence, report,
    ``session.transcript_ready``); the live text in the transcript is never touched. Refused once the first grading job
    was issued (``evidence_version`` counts from that moment), so the grade and the quotes of the report read the same
    text; refused when ``REPORT_TEXTS_MAX`` pieces are already kept, and when the ``ref`` is already kept (first wins:
    refs are unique per session, so a repeat can never move text). No effect: silent in every state."""
    if not is_v2(c):
        raise Rejected("transcript_revised is for v2 sessions")
    if c.evidence_version >= 1 or grading_job(c) is not None:
        raise Rejected("transcript_revised is late: grading already started")
    if e.ref in c.report_texts:
        raise Rejected("transcript_revised is a duplicate: this ref is already revised")
    if len(c.report_texts) >= REPORT_TEXTS_MAX:
        raise Rejected("transcript_revised is full: too many revised pieces")
    c.report_texts[e.ref] = e.text
    return []


def _recording_ready(c: InterviewContext, e: RecordingReady, r: TimingRules) -> list[Effect]:
    """v2 (spec 5.1): the egress finished. Only while ``evaluating`` / ``completed``; the newest one is kept.
    The URLs are secrets: nothing here logs them, and the rejection text carries no value.
    wave 3: fetch each track, transcribe it with Groq, delete the files, then ``report.updated``."""
    if not is_v2(c):
        raise Rejected("recording_ready is for v2 sessions")
    _expect(c, S.evaluating, S.completed)
    c.recording = RecordingReadyRecord(composite=e.composite, tracks=e.tracks, received_at=e.ts)
    return []


WORKER_LOST = "worker_lost"  # kind of the NotifyHr (and the hr_reason) for a room with no worker


def _worker_lost(c: InterviewContext, e: WorkerLost, r: TimingRules) -> list[Effect]:
    """v2 (spec 3.6): the store saw no worker event for ``e.silent_s`` s in a room session.

    Only a notice, except in screening/ai after ``worker_lost_hr_s``: there nobody can interview, so HR decides
    (a system fault, not the candidate's). The way back (``resume_to``, ``saved_deadline``) is kept as in ``_left``
    for ``continue``. Not in ``precheck`` (M2): nobody has started the interview, the notice is all, and the 15'
    limit ends it as ``precheck_failed``.
    """
    if not is_v2(c):
        raise Rejected("worker_lost is for v2 sessions")
    _expect(c, S.precheck, *IN_SESSION)
    if ai_speaks(c) and c.state != S.precheck and e.silent_s >= r.worker_lost_hr_s:
        c.resume_to, c.saved_deadline = c.state, c.deadline
        c.silence_due = None
        return _to_awaiting_hr_v2(c, e.ts, WORKER_LOST)
    return [NotifyHr(kind=WORKER_LOST, message="Không thấy worker trong phòng; BE cần dispatch lại worker")]


def _take_grading_job(c: InterviewContext, e: EvaluationDone | EvaluationFailed) -> SlowJob:
    """v2: ``e`` answers the pending grading job ``e.job_id``, which leaves the list and is returned. Refused while the session is
    neither ``evaluating`` nor ``completed``, as ``stale job`` when no such job is pending (replaced by a newer one,
    or answered), and as ``stale evidence`` when ``e`` graded an older evidence version than the job's."""
    if e.job_id is None or e.evidence_version is None:
        raise Rejected("a v2 grading result carries its job_id and evidence_version")
    _expect(c, S.evaluating, S.completed)
    job = next((j for j in c.pending_jobs if j.job_id == e.job_id and j.kind == "evaluation"), None)
    if job is None:
        raise Rejected(STALE_JOB)
    if e.evidence_version < job.evidence_version:
        raise Rejected(STALE_EVIDENCE)
    if e.evidence_version > job.evidence_version:
        raise Rejected("evidence version is newer than the job's")
    c.pending_jobs.remove(job)
    return job


def _evaluation_done_v2(c: InterviewContext, e: EvaluationDone, r: TimingRules) -> list[Effect]:
    """v2 (spec 8.1, 8.2): the grading is in. ``evaluating`` -> ``completed``; a regrade in ``completed`` replaces the
    evaluation and the state stays. ``end_reason`` keeps why the session ended. The report is built here from the
    evidence at the version graded; ``report.ready`` when there was no report before (also a rescore from ``failed``),
    else ``report.updated`` with the cause of the job (``judge_late`` / ``rescore``)."""
    from app.orchestrator.evidence_pack import build_evidence  # lazy: it imports the fsm package

    job = _take_grading_job(c, e)
    c.evaluation, c.evaluated_version = e.evaluation, e.evidence_version
    first = c.report_v2 is None
    c.report_v2 = build_report_v2(e.evaluation, build_evidence(c, e.evidence_version), c)
    c.state = S.completed
    return [ReportChanged(cause="ready" if first else "judge_late" if job.trigger == "judge_late" else "rescore")]


def _evaluation_failed(c: InterviewContext, e: EvaluationFailed, r: TimingRules) -> list[Effect]:
    """v2 (spec 5.1, 8.1): the grading failed every attempt. ``evaluating`` -> ``failed`` (HR: ``rescore`` /
    ``cancel``); a failed regrade in ``completed`` keeps the old report and tells HR (``rescore_failed``)."""
    if not is_v2(c):
        raise Rejected("evaluation_failed is for v2 sessions")
    _take_grading_job(c, e)
    if c.state == S.completed:
        return [NotifyHr(kind="rescore_failed", message="Chấm lại không thành công; giữ báo cáo trước")]
    c.end_reason_before_failure = c.end_reason
    c.state, c.end_reason, c.deadline, c.failed_at = S.failed, EndReason.evaluation_failed, None, e.ts
    return [NotifyHr(kind="evaluation_failed", message="Chấm điểm lỗi: HR chọn chấm lại / huỷ")]


def _evaluation_done(c: InterviewContext, e: EvaluationDone, r: TimingRules) -> list[Effect]:
    if is_v2(c):
        return _evaluation_done_v2(c, e, r)
    _expect(c, S.evaluating)
    if e.risk is None:
        raise Rejected("a v1 evaluation carries the Proctor's risk")
    c.evaluation, c.risk = e.evaluation, e.risk
    c.evidence_flags = evidence_flags(c.transcript, e.evaluation.scorecard, e.risk.episodes, c.report_texts)
    c.report = build_report(c)
    if e.risk.episodes:
        c.state = S.awaiting_review  # a human reviews the flagged episodes on video (#14, #21)
        return [NotifyHr(kind="needs_review",
                         message=f"Có {len(e.risk.episodes)} đợt nghi gian lận cần xem lại trên video")]
    c.state, c.end_reason = S.completed, EndReason.completed
    return [NotifyHr(kind="report_ready", message="Báo cáo cuối đã sẵn sàng")]


def _episode_key(ep: ProctorEpisode) -> tuple[str, float, float]:
    return ep.kind, ep.start_ts, ep.end_ts


def _review_submitted(c: InterviewContext, e: ReviewSubmitted, r: TimingRules) -> list[Effect]:
    if is_v2(c):
        return _review_checkpoints(c, e)
    if e.review is None:
        raise Rejected("a v1 review_submitted carries the review of the flagged episodes")
    _expect(c, S.awaiting_review)
    flagged = sorted(_episode_key(ep) for ep in c.risk.episodes)
    decided = sorted(_episode_key(ep) for ep in e.review.confirmed + e.review.dismissed)
    if decided != flagged:
        raise Rejected("the review must confirm or dismiss every flagged episode exactly once")
    c.report = build_report(c, e.review)
    c.state, c.end_reason = S.completed, EndReason.completed
    return [NotifyHr(kind="report_ready", message=f"Kết luận sau khi xem lại: {c.report.validity.value}")]


def _review_checkpoints(c: InterviewContext, e: ReviewSubmitted) -> list[Effect]:
    """v2 (spec 5.1, 8.2): HR's calls on proctoring marks, by ``checkpoint_id``, once the report is out (``completed``;
    in ``evaluating`` there is none yet and the event is refused). A call only sets ``decision`` on the mark: no score and
    no verdict changes. A mark the session does not show (unknown, or merged away) is skipped and counted in
    ``rejected``; the rest still applies, and when nothing applies the whole event is refused. A call that repeats the
    one already there changes nothing and tells nobody."""
    if e.review is not None or not e.decisions:
        raise Rejected("a v2 review_submitted carries decisions by checkpoint_id")
    _expect(c, S.completed)
    if c.report_v2 is None:
        raise Rejected("there is no report to review yet")
    shown = {cp.checkpoint_id for cp in c.proctor_checkpoints if cp.superseded_by is None}
    calls = {d.checkpoint_id: d.decision for d in e.decisions if d.checkpoint_id in shown}  # the last call of an id wins
    unknown = len({d.checkpoint_id for d in e.decisions} - shown)
    if not calls:
        raise Rejected(f"review_submitted: {unknown} checkpoint_id not in the report")
    effects: list[Effect] = []
    if any(c.checkpoint_decisions.get(cid) != decision for cid, decision in calls.items()):
        c.checkpoint_decisions.update(calls)
        c.reviewed_by, c.reviewed_at = e.actor, e.ts
        c.report_v2 = c.report_v2.model_copy(update={"integrity": build_integrity(c)})
        effects.append(ReportChanged(cause="review"))
    if unknown:
        raise PartlyRejected(f"review_submitted: {unknown} checkpoint_id not in the report", effects)
    return effects
