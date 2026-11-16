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

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field

from app.contracts import (
    AgentFailed,
    AgentSpoke,
    AgentTurn,
    AsrLogEntry,
    AssignmentReady,
    Attempt,
    CallAssignment,
    CallPlanning,
    CandidateJoined,
    CandidateLeft,
    CandidateMic,
    CandidateRejoined,
    CandidateRejoinStarted,
    CandidateSpoke,
    ClosedPart,
    CodeRun,
    CodeSnapshot,
    CodingMode,
    CreateLink,
    Effect,
    EndReason,
    EndRequested,
    EpisodesDetected,
    EvaluationDone,
    Event,
    ForwardSignal,
    GuardResult,
    HrChoice,
    HrDecision,
    HrLiveQuestion,
    HrQuestionAdded,
    HrReminder,
    InterviewContext,
    InterviewRequest,
    InterviewState,
    InterviewerJoined,
    InterviewerLeft,
    InterviewerSpoke,
    JudgeRecord,
    JudgeResult,
    LinkReady,
    NotifyHr,
    PartIntro,
    PartSubmitted,
    PlanReady,
    PrecheckResult,
    ProblemResult,
    ProctorCheckpoints,
    ProctorContext,
    ProctorEpisode,
    QA_SIDE_MOVES,
    QaQuestion,
    QuestionLog,
    QuestionSource,
    QuizAnswered,
    QuizResult,
    RecordingReady,
    RecordingReadyRecord,
    ReplyRetracted,
    RequestAgentTurn,
    ReviewSubmitted,
    RunEvaluation,
    RunResult,
    Say,
    SectionSwitched,
    SessionMode,
    SessionPhase,
    SessionType,
    SignalReceived,
    SignalRecord,
    Start,
    TimerWarning,
    TranscriptContract,
    TranscriptTurn,
    Variant,
    WorkerClosed,
    WorkerClosedRecord,
    WorkerDegraded,
    WorkerLost,
    flatten_files,
)
from app.orchestrator.config import TimingRules, directive_for
from app.orchestrator.evidence import evidence_flags
from app.orchestrator.hr_decision import HR_OPTIONS_V2
from app.orchestrator.report import build_report
from app.orchestrator.utterance import is_unclear

S = InterviewState
IN_SESSION = frozenset({S.in_quiz, S.in_qa, S.in_coding, S.in_closing})
PRE_SESSION = frozenset({S.created, S.planned, S.assigned, S.scheduled})
ENDED = frozenset({S.completed, S.failed, S.canceled})

QA_TRIGGERS = frozenset({"qa_start", "qa_answer", "qa_silence"})
CODING_TRIGGERS = frozenset(
    {"problem_start", "code_run", "problem_submitted", "coding_speech", "coding_silence"})
# S4: the trigger of the agent line that answers a candidate turn, per state (a merge may retract it)
REPLY_TRIGGERS = {S.in_qa: frozenset({"qa_answer"}), S.in_coding: frozenset({"coding_speech"}),
                  S.in_closing: frozenset({"closing_answer"})}  # M8: not closing_start (the invitation)
CODING_SIDE_TRIGGERS = frozenset({"coding_silence", "coding_speech"})  # coding side lines, not the pending question
QA_OPENING_TRIGGERS = frozenset({"qa_start", "qa_answer"})  # a silent reply here means no question is left
CLOSING_TRIGGERS = frozenset({"closing_start", "closing_answer"})  # structure v2: the candidate asks
# "No more questions" in the closing part (Vietnamese + English, lower-case, accents kept). A
# phrase must say it outright ("không ạ" alone ends many real questions: "...remote không ạ?"),
# and a bare "no" only counts as the WHOLE utterance.
_DONE_ASKING = ("không có câu hỏi", "không còn câu hỏi", "hết câu hỏi", "không có thắc mắc",
                "không còn thắc mắc", "no more questions", "no questions", "that's all", "nothing else")
_DONE_SHORT = frozenset({"không", "dạ không", "không ạ", "dạ không ạ", "không có", "dạ không có",
                         "dạ không có ạ", "không có ạ", "hết rồi", "dạ hết rồi", "hết rồi ạ", "no",
                         "no thanks", "no thank you", "nope"})
THANKS = "Cảm ơn bạn đã tham gia buổi phỏng vấn. Buổi phỏng vấn đến đây là kết thúc."  # #16
TIME_UP = "Hết giờ bài này rồi, mình đã lưu bài của bạn."  # #9, #18
REJOIN = "Chào mừng bạn quay lại, mình tiếp tục nhé."  # I32 (wording: Claude chọn)
MIC_OFF = "Hình như micro của bạn đang tắt, bạn bật lên giúp mình nhé."  # S2 (user's wording)
AI_DEGRADED = "ai_degraded"  # kind of the NotifyHr a worker fault produces in a v2 session
MIC_BACK = "Micro của bạn bật lại rồi, mình nhắc lại câu hỏi nhé."  # S2 (user's wording)

# Fields of a live session, reset when HR reschedules (#19, #23, #27).
LIVE_FIELDS = (
    "deadline", "saved_deadline", "warned", "duration_warned", "cap_warned", "joined_at", "t0", "late_join_s",
    "precheck_started_at", "consent_at", "quiz_draft", "quiz_result",
    "qa_last_question", "qa_last_asked", "qa_time_up", "problem_index", "problem_started_at",
    "latest_code", "last_run", "problem_results", "closed_parts", "post_problem_open", "resume_to",
    "disconnected_at", "rejoin_hold_until", "awaiting_hr_since", "hr_reminders_sent", "failed_at", "joined_early_at", "hr_reason", "question_log", "episodes", "signals", "complete",
    "hr_auto_decided", "end_reason", "silence_due", "last_candidate_at", "latest_code_at",
    "turn_requested_at", "mic_muted_at", "mic_line_said", "hr_questions", "asr_log",
)
MAX_CHECKPOINTS = 1000  # per session (Claude chọn); a worker pushes at most 100 per event
MAX_WORKER_CLOSED = 50  # newest jobs kept (Claude chọn)
MAX_HR_LIVE_QUESTIONS = 5  # per attempt (Claude chọn): HR adds a few, the plan stays the backbone
_HR_SKILL = "HR"  # skill label of an HR question with no competency (the CV lookup falls back)
_BEFORE_QA = frozenset({S.created, S.planned, S.assigned, S.scheduled, S.precheck, S.in_quiz})


# ---------------------------------------------------------------------------
# v2 sessions (a context with a ``spec``): which parts run depends on session_type / mode
# ---------------------------------------------------------------------------


def is_v2(c: InterviewContext) -> bool:
    """A session created by the v2 body; every v1 session has no ``spec``."""
    return c.spec is not None


def observe(c: InterviewContext) -> bool:
    """quan_sat: a human interviewer runs the conversation, the AI only listens."""
    return c.spec is not None and c.spec.mode == SessionMode.quan_sat


def silent(c: InterviewContext) -> bool:
    """The AI never speaks: an oa session (no conversation) or a quan_sat one."""
    return c.spec is not None and (c.spec.session_type == SessionType.oa or observe(c))


def ai_speaks(c: InterviewContext) -> bool:
    """screening / ai: the AI is the interviewer, so a room with no worker cannot go on (spec 3.6)."""
    return c.spec is not None and c.spec.session_type == SessionType.screening and c.spec.mode == SessionMode.ai


def observe_cap_s(c: InterviewContext, r: TimingRules) -> float:
    """A quan_sat session ends by itself this long after its first part opens (spec 3.4)."""
    return c.spec.duration_minutes * 60 + r.quan_sat_cap_extra_s


@dataclass
class Step:
    """Result of one transition."""

    ctx: InterviewContext
    effects: list[Effect] = field(default_factory=list)
    rejected: str | None = None  # why the event was refused (ctx then has only time applied)


class Rejected(Exception):
    """Raised by a handler when its event is not legal in the current state."""


Handler = Callable[[InterviewContext, Event, TimingRules], list[Effect]]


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
    """Apply one event. Deadlines reached by ``event.ts`` fire first, except for ``worker_lost`` (no clock event)."""
    new = ctx.model_copy(deep=True)
    start = (new.state, new.problem_index)
    # worker_lost is no clock event: in screening/ai only the worker (and its "do not talk over the candidate" rule)
    # moves the part clocks, and in oa / quan_sat the sweeper's own tick of the same round already did
    effects = [] if event.type == "worker_lost" else _advance(new, event.ts, rules)
    if event.type == "tick":
        effects += _hr_reminder(new, event.ts, rules)
        effects += _end_last_answer_wait(new, event.ts, rules, start)
        effects += _silence_nudge(new, event.ts, rules, effects, start)
        effects += _mic_nudge(new, event.ts, rules, effects, start)
        _stamp_request(new, effects, event.ts)
        return Step(ctx=new, effects=effects)
    _stamp_request(new, effects, event.ts)
    handler = _HANDLERS.get(event.type)
    if handler is None:
        return Step(ctx=new, effects=effects, rejected=f"no handler for {event.type!r}")
    before = new.model_copy(deep=True)
    try:
        handled = handler(new, event, rules)
        if (new.state, new.problem_index) != start or any(e.type == "request_agent_turn" for e in effects):
            # a deadline already opened a new part / item in this step: its intro goes first
            handled = [e for e in handled
                       if not (e.type == "request_agent_turn" and e.trigger == "coding_speech")]
        effects += handled
    except Rejected as exc:
        return Step(ctx=before, effects=effects, rejected=str(exc))
    _stamp_request(new, effects, event.ts)
    return Step(ctx=new, effects=effects)


def _stamp_request(c: InterviewContext, effects: list[Effect], at: float) -> None:
    """Remember when an agent turn was last requested (the Interview port reads it)."""
    if any(e.type == "request_agent_turn" for e in effects):
        c.turn_requested_at = at


def hr_reminder_due(c: InterviewContext, r: TimingRules) -> float | None:
    """v2 ``awaiting_hr``: when the next 24 / 48 / 72 h reminder is due, or ``None`` (v1, other states, all sent)."""
    if not is_v2(c) or c.state != S.awaiting_hr or c.awaiting_hr_since is None \
            or c.hr_reminders_sent >= len(r.hr_reminder_hours):
        return None
    return c.awaiting_hr_since + r.hr_reminder_hours[c.hr_reminders_sent] * 3600


def _hr_reminder(c: InterviewContext, now: float, r: TimingRules) -> list[Effect]:
    """A tick found the session still waiting for HR past one or more marks: one reminder, for the latest mark.

    The marks passed while the server was down are not sent late one by one (Claude chọn). Never scores or ends anything.
    """
    if hr_reminder_due(c, r) is None:
        return []
    passed = sum(1 for h in r.hr_reminder_hours if now >= c.awaiting_hr_since + h * 3600)
    if passed <= c.hr_reminders_sent:
        return []
    c.hr_reminders_sent = passed
    return [HrReminder(since=c.awaiting_hr_since, hours=r.hr_reminder_hours[passed - 1])]


def _end_last_answer_wait(c: InterviewContext, now: float, r: TimingRules,
                          start: tuple[InterviewState, int]) -> list[Effect]:
    """R5: the first tick at or after ``qa_end_due`` opens the coding part; the candidate has been quiet
    since their last fragment (the worker sends no tick while they speak). Not in a step that already
    changed part."""
    if c.state != S.in_qa or (c.state, c.problem_index) != start:
        return []
    if c.qa_end_due is None or now < c.qa_end_due:
        return []
    return _enter_coding(c, now, r)


def _silence_nudge(c: InterviewContext, now: float, r: TimingRules, so_far: list[Effect],
                   start: tuple[InterviewState, int]) -> list[Effect]:
    """A tick found the candidate silent long enough: ask the agent to speak (I21.4).

    Only on a tick, after every deadline fired, and never in a step that already
    asked for a turn or moved to another part / item (that turn comes first).
    """
    if silent(c) or any(e.type == "request_agent_turn" for e in so_far):
        return []
    if c.state == S.in_closing and (c.state, c.problem_index) == start:
        if c.silence_due is not None and now >= c.silence_due:
            if mic_line_due(c, r) is not None:
                return []  # M1: muted and the "mic is off" line not said yet: it comes first (mic_muted_s at most)
            return _finish(c, now)  # silent after the invitation / an answer: nothing more to ask
        return []
    if (c.state, c.problem_index) != start or c.state not in (S.in_qa, S.in_coding):
        return []
    if c.post_problem_open or c.qa_time_up or c.silence_due is None or now < c.silence_due:
        return []
    if c.mic_muted_at is not None:
        return []  # S2: the candidate muted their mic, the silence clock is frozen
    c.silence_due = None  # one nudge per silence; the agent's next line starts a new one
    return [RequestAgentTurn(trigger="qa_silence" if c.state == S.in_qa else "coding_silence")]


def _waiting(c: InterviewContext) -> bool:
    """S2: the agent is waiting for an answer: Q&A not out of time and the last turn is the agent's, or
    the review question of the item just submitted was asked and is open, or (M1) in the closing part the
    last turn is the agent's invitation / answer."""
    if c.state == S.in_closing:
        turns = c.transcript.turns
        return bool(turns) and turns[-1].role == "agent" and turns[-1].phase == SessionPhase.closing
    if c.state == S.in_qa:
        turns = c.transcript.turns
        return (not c.qa_time_up and bool(turns) and turns[-1].role == "agent"
                and turns[-1].phase == SessionPhase.qa)
    return c.state == S.in_coding and c.post_problem_open and _review_asked(c)


def mic_line_due(c: InterviewContext, r: TimingRules) -> float | None:
    """S2: when the "mic is off" line is due, or None (not muted, already said, or no answer awaited)."""
    if silent(c) or c.mic_muted_at is None or c.mic_line_said \
            or c.state not in (S.in_qa, S.in_coding, S.in_closing) or not _waiting(c):
        return None
    return c.mic_muted_at + r.mic_muted_s


def _mic_nudge(c: InterviewContext, now: float, r: TimingRules, so_far: list[Effect],
               start: tuple[InterviewState, int]) -> list[Effect]:
    """S2: a tick found the mic muted long enough while an answer is awaited: say the fixed line once.

    Same guards as ``_silence_nudge``: not in a step that already asked for a turn or changed part.
    M1: in the closing part the silence clock is never frozen; the line restarts its window instead."""
    if any(e.type == "request_agent_turn" for e in so_far) or (c.state, c.problem_index) != start:
        return []
    due = mic_line_due(c, r)
    if due is None or now < due:
        return []
    c.mic_line_said = True  # not in the transcript, like REJOIN
    if c.state == S.in_closing and c.silence_due is not None:
        c.silence_due = now + r.qa_silence_s  # M1: silence still ends the part, counted from this line
    return [Say(text=MIC_OFF)]


def phase_of(c: InterviewContext) -> SessionPhase | None:
    """Session part of ``c`` (the remembered one while disconnected)."""
    state = c.resume_to if c.state == S.disconnected else c.state
    if state == S.in_quiz:
        return SessionPhase.quiz
    if state == S.in_qa:
        return SessionPhase.qa
    if state == S.in_coding:
        return SessionPhase.project if c.directive.coding_mode == CodingMode.project else SessionPhase.coding
    if state == S.in_closing:
        return SessionPhase.closing
    return None


def _key(text: str) -> str:
    return " ".join(text.casefold().split())


def planned_qa(c: InterviewContext) -> list[QaQuestion]:
    """Pre-written Q&A questions of this attempt, in asking order (I2, I2b).

    B11: when HR approved a question set (``request.overrides.qa_questions``, must-ask first),
    ONLY that set is asked — the Assignment port's generated questions were never reviewed by a
    human, so they are not used (HR decision, 2026-11-08); without an approved set the generated
    ones stand. The questions the HR observer adds live follow, in the order added. Main questions
    are asked by index into this list, so it only ever grows at the end during the session; when
    it runs out, Q&A ends early and the coding part starts.

    The quiz does not change them: a missed skill is only recorded for the
    report, since every JD skill already has its own Q&A question (I13 dropped).
    """
    if c.assignment is None:
        return []
    approved = list(c.request.overrides.qa_questions or []) if c.request.overrides else []
    base = approved or list(c.assignment.qa_questions)
    live = [QaQuestion(skill=_HR_SKILL, text=h.text) for h in c.hr_questions if h.phase == SessionPhase.qa]
    return base + live


def asked_main_count(c: InterviewContext) -> int:
    """Main Q&A questions asked so far (each carries its ``main_index``)."""
    return sum(1 for q in c.question_log if q.phase == SessionPhase.qa and q.main_index is not None)


def required_left(c: InterviewContext) -> int:
    """B11: must-ask questions not asked yet."""
    return sum(1 for q in planned_qa(c)[asked_main_count(c):] if q.required)


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Before the session
# ---------------------------------------------------------------------------


def _minutes(seconds: float) -> str:
    """Seconds from config as minutes for messages, e.g. 300 → '5'."""
    return f"{seconds / 60:g}"


def _expect(c: InterviewContext, *states: InterviewState) -> None:
    if c.state not in states:
        allowed = ", ".join(s.value for s in sorted(states, key=list(InterviewState).index))
        raise Rejected(f"'{c.state.value}' does not accept this event (allowed in: {allowed})")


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


def _enter_quiz(c: InterviewContext, at: float) -> list[Effect]:
    d = c.directive
    c.state, c.deadline, c.warned = S.in_quiz, at + d.quiz_minutes * 60, False
    if silent(c):  # oa: the quiz is on screen, nobody introduces it
        return []
    return [PartIntro(phase=SessionPhase.quiz, items=d.quiz_count, minutes=d.quiz_minutes)]


# ---------------------------------------------------------------------------
# During the session
# ---------------------------------------------------------------------------


def _append_turn(c: InterviewContext, role: str, text: str, ts: float, name: str | None = None) -> int:
    c.transcript.turns.append(TranscriptTurn(role=role, content=text, ts=ts, phase=phase_of(c), name=name))
    return len(c.transcript.turns) - 1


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


def _pauses_while_away(c: InterviewContext) -> bool:
    """Does the clock of the part the candidate left stop while they are away?

    The Q&A clock does, grace included (R5, Claude chọn); so does the quan_sat cap in any of its parts (spec 3.4).
    The oa clocks keep running (spec 3.2). While ``disconnected`` / ``awaiting_hr`` the part is ``resume_to``.
    """
    part = c.resume_to if c.state in (S.disconnected, S.awaiting_hr) else c.state
    return part == S.in_qa or observe(c)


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
    if c.state in (S.in_qa, S.in_coding):
        effects[1:1] = [Say(text=REJOIN)] + _resume(c, e, r, effects[1:])  # I32
    elif c.state == S.in_closing and not any(x.type in ("say", "request_agent_turn") for x in effects[1:]):
        effects[1:1] = [Say(text=REJOIN), RequestAgentTurn(trigger="closing_start")]
    return effects


def _resume(c: InterviewContext, e: CandidateRejoined | CandidateMic, r: TimingRules,
            fresh: list[Effect], trigger: str = "rejoin") -> list[Effect]:
    """I32: with nothing new to say, re-ask the line still unanswered; may restart ``silence_due``.
    ``e`` only gives the time; ``trigger`` labels the logged re-ask (``mic_back``: the mic is back, S2)."""
    if any(x.type in ("say", "request_agent_turn") for x in fresh):
        return []
    if c.state == S.in_qa and c.qa_end_due is not None:
        return []  # R5: the last answer is given and being heard: nothing to re-ask, the next tick moves on
    coding = c.state == S.in_coding
    turns, phase = c.transcript.turns, phase_of(c)
    nudges = _side_turns(c)
    # I3: a side line said in reply to a candidate turn (skip_refused, wait, unclear) already answered every
    # candidate turn before it; a silence nudge is no reply, so an answer before it still needs one.
    replied = max((q.turn_index for q in c.question_log if q.phase == SessionPhase.qa and q.trigger == "qa_answer"
                   and q.main_index is None and q.move in QA_SIDE_MOVES and q.turn_index is not None), default=-1)
    for i in reversed(range(len(turns))):
        t = turns[i]
        if t.role != "agent" or t.phase != phase or i in nudges or (coding and t.ts < c.problem_started_at):
            continue
        if coding and c.post_problem_open and t.ts < c.problem_results[-1].submitted_at:
            break  # the review question of the item just submitted was never asked
        if not coding and any(u.role == "candidate" and u.phase == phase and not is_unclear(u.content)
                              for u in turns[max(i, replied) + 1:]):  # filler is no answer: re-ask (R5, Claude chọn)
            return [RequestAgentTurn(trigger="qa_answer")]  # answered, but the reply was dropped as stale
        if not coding and not c.qa_time_up:
            c.silence_due = e.ts + r.qa_silence_s
        elif coding and not c.post_problem_open:
            c.silence_due = e.ts + r.coding_silence_s
        text = _reasked(c, i, phase, coding) or t.content
        if not coding:  # the re-ask is a real turn: answers must follow it, not an older line (R5)
            text = _bare_main(c, i) or _bare_line(c, i) or text  # M5: not the mic-check wording; S6: no bridge
            _log_reask(c, text, e.ts, trigger)
        return [Say(text=text)]
    # The opening or review turn was dropped as stale while the candidate was leaving.
    if coding and c.post_problem_open:
        return [RequestAgentTurn(trigger="problem_submitted")]
    return [RequestAgentTurn(trigger="problem_start" if coding else "qa_start")]


def _bare_main(c: InterviewContext, i: int) -> str | None:
    """M5: turn ``i`` is the answer to a mic check ("nghe thấy bạn rồi" + question, a ``reask`` said
    outside a rejoin) or the D4 re-ask line ("Mình nhắc lại câu hỏi nhé: ...", ``answer_reask``): the bare
    current main question, else None."""
    if not any(q.turn_index == i and q.move in ("reask", "answer_reask") and q.trigger == "qa_answer"
               for q in c.question_log):
        return None
    mains = [q.main_index for q in c.question_log if q.phase == SessionPhase.qa and q.main_index is not None]
    planned = planned_qa(c)
    return planned[mains[-1]].text if mains and mains[-1] < len(planned) else None


def _bare_line(c: InterviewContext, i: int) -> str | None:
    """S6: turn ``i`` is a main question said with a prefix (bridge, "last question", refusal): the bare
    plan text it ends with, else None."""
    planned = planned_qa(c)
    for q in c.question_log:
        if q.turn_index == i and q.main_index is not None and q.main_index < len(planned):
            bare = planned[q.main_index].text
            return bare if c.transcript.turns[i].content.endswith(bare) else None
    return None


def _side_turns(c: InterviewContext) -> set[int]:
    """Transcript turns of side lines (nudge, mic check...), never the pending question (R5).
    Told apart by move, not trigger: silence also pushes main questions. A line with ``main_index`` is never one."""
    return {
        q.turn_index for q in c.question_log
        if q.turn_index is not None and q.main_index is None
        # answer_reask is a side line for counting, but it holds the pending question: a rejoin re-asks it
        and ((q.phase == SessionPhase.qa and q.move in QA_SIDE_MOVES - {"answer_reask"})
             or q.trigger in CODING_SIDE_TRIGGERS)
    }


def _log_reask(c: InterviewContext, text: str, ts: float, trigger: str) -> None:
    """Enter the re-asked line in the transcript and the question log (not a main question)."""
    idx = _append_turn(c, "agent", text, ts)
    c.question_log.append(QuestionLog(
        interview_id=c.interview_id, variant=c.variant, phase=phase_of(c), turn_index=idx, ts=ts,
        trigger=trigger, text=text, source=QuestionSource.fixed, move="reask",
        guard=GuardResult.not_applicable, final_source="reask", main_index=None))


REFUSAL_MOVES = frozenset({"hint_request", "refer_hr", "redirect", "redirect_trick"})  # lines that only turn the candidate back
# Lines that repeat the planned main question (one source of truth: the Interview agent context builder imports it from here).
RE_ASK_MOVES = ("reask", "answer_reask", "ask_back_reask")
# Q&A lines that are no follow-up question: side lines, refusals, re-asks, and ``rephrase`` (an LLM restatement
# of the planned main question): none says anything the planned question did not.
NON_FOLLOW_UP_MOVES = QA_SIDE_MOVES | REFUSAL_MOVES | frozenset(RE_ASK_MOVES) | {"rephrase"}


def follow_up_turns(c: InterviewContext, lo: int, hi: int) -> list[int]:
    """Transcript indexes in ``(lo, hi)`` of the AI's genuine follow-up questions in the Q&A part: logged lines that
    are not a main question, a side line, a refusal or a re-ask (those repeat the planned question or say nothing
    new). A line with no log entry is never one."""
    side = _side_turns(c)
    by_turn: dict[int, list[QuestionLog]] = {}
    for q in c.question_log:
        if q.turn_index is not None:
            by_turn.setdefault(q.turn_index, []).append(q)
    out = []
    for i in range(lo + 1, min(hi, len(c.transcript.turns))):
        t, logs = c.transcript.turns[i], by_turn.get(i, [])
        if (t.role == "agent" and t.phase == SessionPhase.qa and i not in side and logs
                and all(q.main_index is None and q.move not in NON_FOLLOW_UP_MOVES for q in logs)):
            out.append(i)
    return out


def _reasked(c: InterviewContext, i: int, phase: SessionPhase | None, coding: bool) -> str | None:
    """B2: turn ``i`` is a Q&A refusal/redirect: repeat the main question it re-asked, else None.
    Coding refusals come from ``coding_speech``, a nudge trigger ``_resume`` already skips."""
    if coding:
        return None
    if next((q.move for q in c.question_log if q.turn_index == i), "") not in REFUSAL_MOVES:
        return None
    nudges = _side_turns(c)
    for q in reversed(c.question_log):
        if q.turn_index is None or q.turn_index >= i or q.turn_index in nudges or q.move in REFUSAL_MOVES:
            continue
        if q.main_index is None:  # the refusal re-asks the current main question
            continue
        t = c.transcript.turns[q.turn_index]
        if t.phase == phase:
            return _bare_line(c, q.turn_index) or t.content  # S6: not the bridge
    return None


def _to_awaiting_hr(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    c.state, c.awaiting_hr_since = S.awaiting_hr, at
    c.resume_to = c.saved_deadline = None
    c.deadline = at + r.hr_timeout_s  # #20
    return [NotifyHr(kind="needs_decision",
                     message=f"Quá {_minutes(r.rejoin_window_s)} phút chưa vào lại: "
                             "HR chọn chấm phần đã có / huỷ / hẹn lại (#6)")]


_NEEDS_DECISION_V2 = {
    "no_show": "Ứng viên không vào phòng sau giờ hẹn: HR chọn huỷ / hẹn lại",
    "precheck_failed": "Ứng viên chưa qua kiểm thiết bị trong thời hạn: HR chọn huỷ / hẹn lại",
    "candidate_left": "Ứng viên rời phòng và chưa vào lại: HR chọn chấm phần đã có / huỷ / hẹn lại",
    "worker_lost": "Mất kết nối với phòng phỏng vấn: HR chọn chấm phần đã có / huỷ / hẹn lại",
}


def _to_awaiting_hr_v2(c: InterviewContext, at: float, reason: str) -> list[Effect]:
    """v2: wait for HR with no deadline; nothing here scores or cancels by itself (spec 3.5).

    ``resume_to`` / ``saved_deadline`` stay as they are: đợt 2 (§11 mục 5) uses them for the remaining
    time, ``continue`` and the 24/48/72 h reminders.
    """
    c.state, c.awaiting_hr_since, c.hr_reason, c.deadline = S.awaiting_hr, at, reason, None
    c.hr_reminders_sent = 0
    return [NotifyHr(kind="needs_decision", message=_NEEDS_DECISION_V2[reason])]


def _quiz_timed_out_within_grace(c: InterviewContext, at: float, r: TimingRules) -> bool:
    """v2 (spec 5.1): the quiz has closed (submitted or timed out) and ``at`` is inside ``quiz_grace_s`` of that close."""
    if not is_v2(c) or c.quiz_result is None or c.state in ENDED:
        return False
    return any(p.part == "quiz" and at <= p.closed_at + r.quiz_grace_s for p in c.closed_parts)


def _quiz_answered(c: InterviewContext, e: QuizAnswered, r: TimingRules) -> list[Effect]:
    grace = c.state != S.in_quiz and _quiz_timed_out_within_grace(c, e.ts, r)
    if not grace:
        _expect(c, S.in_quiz)
    if e.index >= len(c.assignment.quiz):
        raise Rejected(f"the quiz has {len(c.assignment.quiz)} questions")
    c.quiz_draft[e.index] = e.choice
    if grace:  # the answer reached us just after the clock: the result counts it, the close time stays
        c.quiz_result = _score_quiz(c, c.quiz_result.submitted_at, c.quiz_result.early)
    return []


def _submitted(c: InterviewContext, e: PartSubmitted, r: TimingRules) -> list[Effect]:
    _expect(c, S.in_quiz, S.in_coding)
    if observe(c):
        raise Rejected("a quan_sat session has no part to submit: the interviewer runs it")
    if is_v2(c):  # v2 names what is submitted, so a late message cannot close the next item (spec 5.1)
        if e.part is None:
            raise Rejected("v2 needs part")
        if e.part != ("quiz" if c.state == S.in_quiz else "coding"):
            raise Rejected(f"part {e.part!r} does not match the open part")
        if e.part == "coding" and e.problem_index != c.problem_index:
            raise Rejected(f"problem {e.problem_index} is not open")
    if c.state == S.in_quiz:
        return _finish_quiz(c, e.ts, r, early=True)
    if c.post_problem_open:
        raise Rejected("this item is already submitted")
    return _submit_problem(c, e.ts, r, early=True, auto=False)


def _closed_at(c: InterviewContext, at: float, early: bool) -> float:
    """When a part closed: a time-up close is anchored at the part's own deadline, even when a rejoin / a later event
    only notices it now (spec 5.1: BE saves up to ``closed_at`` + 3 s); an early submit closes at ``at``. v1 keeps
    ``at`` (its ``submitted_at`` is the event time, as before)."""
    return at if early or c.deadline is None or not is_v2(c) else min(at, c.deadline)


def _close_part(c: InterviewContext, part: str, index: int | None, reason: str, at: float) -> None:
    """v2: record that the quiz / a problem closed (the ``session.part_closed`` webhook is built from the new records)."""
    if is_v2(c):
        c.closed_parts.append(ClosedPart(part=part, problem_index=index, reason=reason, closed_at=at))


def _score_quiz(c: InterviewContext, at: float, early: bool) -> QuizResult:
    """The quiz result of the draft answers as they stand at ``at``."""
    quiz = c.assignment.quiz
    wrong = [q.skill for i, q in enumerate(quiz) if c.quiz_draft.get(i) != q.answer]
    return QuizResult(
        correct=len(quiz) - len(wrong), total=len(quiz),
        wrong_skills=list(dict.fromkeys(wrong)), submitted_at=at, early=early,
    )


def _finish_quiz(c: InterviewContext, at: float, r: TimingRules, early: bool) -> list[Effect]:
    closed_at = _closed_at(c, at, early)
    c.quiz_result = _score_quiz(c, closed_at, early)
    _close_part(c, "quiz", None, "submitted" if early else "time_up", closed_at)
    if is_v2(c):  # only oa has a quiz: its coding follows, or the session ends
        return _enter_coding(c, at, r)
    return _enter_qa(c, at, r)


def _enter_qa(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    """Q&A starts when the quiz ends: unused quiz time is not carried over (#22)."""
    if observe(c):
        return _enter_observe(c, at, r, S.in_qa)
    c.state, c.deadline, c.warned = S.in_qa, at + c.directive.qa_minutes * 60, False
    c.qa_last_question = c.qa_last_asked = c.qa_time_up = False
    c.qa_end_due = c.qa_answer_started_at = None
    c.silence_due = None
    return [
        PartIntro(phase=SessionPhase.qa, items=len(planned_qa(c)), minutes=c.directive.qa_minutes),
        RequestAgentTurn(trigger="qa_start"),
    ]


def _enter_observe(c: InterviewContext, at: float, r: TimingRules, state: InterviewState) -> list[Effect]:
    """quan_sat part: the human runs it. Only the ceiling runs, nothing is said, no item has its own clock."""
    c.state, c.deadline = state, at + observe_cap_s(c, r)
    c.warned = True  # the candidate sees no countdown to the ceiling (spec 3.4)
    c.duration_warned = c.cap_warned = False
    c.qa_last_question = c.qa_last_asked = c.qa_time_up = False
    c.qa_end_due = c.qa_answer_started_at = None
    c.silence_due, c.post_problem_open = None, False
    if state == S.in_coding:
        c.problem_index, c.problem_started_at = 0, None
    return []


def _qa_time_up(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    left = required_left(c)
    if left:
        # B11: the clock never cuts a must-ask question. Keep Q&A open one grace window at a time;
        # once a single one is left it is announced as the last, and its answer ends Q&A.
        c.deadline = at + r.qa_answer_grace_s
        c.qa_last_question = left <= 1
        return []
    turns = c.transcript.turns
    answering = bool(turns) and turns[-1].role == "agent" and turns[-1].phase == SessionPhase.qa
    if answering and not c.qa_time_up:
        # The candidate is answering: let them finish, capped by a grace period (#9).
        c.qa_time_up, c.deadline = True, at + r.qa_answer_grace_s
        return []
    if c.qa_end_due is not None and not c.qa_time_up and c.qa_answer_started_at is not None:
        # R5: the last answer is still being heard; the grace counts from its first fragment.
        cap = c.qa_answer_started_at + r.qa_answer_grace_s
        if cap > at:
            c.qa_time_up, c.deadline = True, cap
            return []
    return _enter_coding(c, at, r)


def _mic(c: InterviewContext, e: CandidateMic, r: TimingRules) -> list[Effect]:
    """S2: the candidate's own mic changed. Never refused; outside the device check and the session it
    is dropped. Muted: remember when (the tick says the line after ``mic_muted_s``). Unmuted: after the
    line, say MIC_BACK and re-ask the open line as a rejoin does; else only restart the silence window."""
    if silent(c) or (c.state != S.precheck and c.state not in IN_SESSION):
        return []  # a silent session says nothing about the mic and keeps no mute clock
    if e.muted:
        if c.mic_muted_at is None:
            c.mic_muted_at, c.mic_line_said = e.ts, False
        return []
    if c.mic_muted_at is None:
        return []
    said = c.mic_line_said
    c.mic_muted_at, c.mic_line_said = None, False
    if said and c.state in (S.in_qa, S.in_coding) and _waiting(c):
        return [Say(text=MIC_BACK)] + _resume(c, e, r, [], trigger="mic_back")
    if c.silence_due is not None:  # Claude chọn: the window counts again from the unmute
        c.silence_due = e.ts + (r.coding_silence_s if c.state == S.in_coding else r.qa_silence_s)
    return []


def _agent_spoke(c: InterviewContext, e: AgentSpoke, r: TimingRules) -> list[Effect]:
    """R6: playout ended, so the silence window counts from now (only while a clock is running).
    M7: the closing part too, with the Q&A window (its invitation, answers and the mic-off line)."""
    if c.silence_due is not None:
        if c.state in (S.in_qa, S.in_closing):
            c.silence_due = e.ts + r.qa_silence_s
        elif c.state == S.in_coding:
            c.silence_due = e.ts + r.coding_silence_s
    return []


def _merge_into_last(c: InterviewContext, e: CandidateSpoke) -> int | None:
    """S4: fold ``e`` into the last candidate turn when only the (unplayed) reply to it follows.

    Mergeable: Q&A or coding with no review window open; the last candidate turn belongs to this part;
    every turn after it is an agent line whose log trigger is a reply trigger of the state. Those lines
    leave the transcript (they are at its end, no index moves) and the question log; a retracted main
    question clears ``qa_last_asked``. The text is appended and the turn restamped. Returns the number of
    agent lines retracted, or None when the turn cannot be merged (``c`` is then untouched)."""
    triggers = REPLY_TRIGGERS.get(c.state)
    turns = c.transcript.turns
    last = next((i for i in reversed(range(len(turns))) if turns[i].role == "candidate"), None)
    if triggers is None or c.post_problem_open or last is None or turns[last].phase != phase_of(c):
        return None
    for i in range(last + 1, len(turns)):
        logs = [q for q in c.question_log if q.turn_index == i]
        if turns[i].role != "agent" or not logs or any(q.trigger not in triggers for q in logs):
            return None
    retracted = [q for q in c.question_log if q.turn_index is not None and q.turn_index > last]
    c.question_log[:] = [q for q in c.question_log if q.turn_index is None or q.turn_index <= last]
    if any(q.main_index is not None for q in retracted):
        c.qa_last_asked = False
    n = len(turns) - last - 1
    del turns[last + 1:]
    turns[last].content += " " + e.text
    turns[last].ts = e.ts
    return n


def _log_asr(c: InterviewContext, e: CandidateSpoke | InterviewerSpoke) -> None:
    """File the raw STT segments of ``e`` under the candidate turn it just joined (the last one); a merge adds
    one more entry under the same turn, nothing older is rewritten (Claude chọn)."""
    if e.asr:
        c.asr_log.append(AsrLogEntry(turn_index=len(c.transcript.turns) - 1, ts=e.ts, segments=e.asr))


def _spoke(c: InterviewContext, e: CandidateSpoke, r: TimingRules) -> list[Effect]:
    _expect(c, S.in_qa, S.in_coding, S.in_closing)
    if silent(c):
        if not observe(c):
            raise Rejected("an oa session has no conversation")
        _append_turn(c, "candidate", e.text, e.ts)  # quan_sat: only the transcript, nobody answers
        _log_asr(c, e)
        c.last_candidate_at = e.ts
        return []
    if c.state == S.in_closing:
        retracted = _merge_into_last(c, e) if e.merge else None  # M8: one question in fragments, one answer
        if retracted is None:
            _append_turn(c, "candidate", e.text, e.ts)
        _log_asr(c, e)
        c.last_candidate_at, c.silence_due = e.ts, None
        head: list[Effect] = [ReplyRetracted(lines=retracted)] if retracted else []
        if is_done_asking(c.transcript.turns[-1].content):
            return head + _finish(c, e.ts)
        return head + [RequestAgentTurn(trigger="closing_answer")]
    answers_review = c.post_problem_open and _review_asked(c)  # checked before this turn is added
    retracted = _merge_into_last(c, e) if e.merge else None
    if retracted is None:
        _append_turn(c, "candidate", e.text, e.ts)
    _log_asr(c, e)
    effects = _react_to_speech(c, e, r, answers_review, c.transcript.turns[-1].content)
    return [ReplyRetracted(lines=retracted), *effects] if retracted else effects


def _react_to_speech(c: InterviewContext, e: CandidateSpoke, r: TimingRules, answers_review: bool,
                     text: str) -> list[Effect]:
    """What the FSM does with a candidate turn already in the transcript; ``text`` is the whole
    (possibly merged) turn."""
    c.last_candidate_at = e.ts
    if c.state == S.in_qa:
        c.silence_due = None  # the candidate answered; the silence clock restarts with the agent's next line
        if c.qa_time_up or c.qa_end_due is not None or (c.qa_last_asked and not is_unclear(text)):
            # answered the last question (filler is not an answer), or time ran out; a further fragment of
            # that answer, filler included, only pushes the end back (R5)
            return _hold_last_answer(c, e.ts, r)
        return [RequestAgentTurn(trigger="qa_answer")]
    c.silence_due = e.ts + r.coding_silence_s
    if answers_review:
        return _next_problem_or_finish(c, e.ts, r)  # answered the review question (I14.6)
    if c.post_problem_open:
        return []  # spoke before the review question was asked: nothing to answer yet (I17)
    return [RequestAgentTurn(trigger="coding_speech")]


def _hold_last_answer(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    """R5: the last answer is not over yet: the candidate may still be speaking in fragments. Coding opens on
    the first tick at or after ``qa_end_due``, pushed back by each fragment but never past the grace limit
    counted from the first one (the time-up deadline when Q&A already ran out). The agent says nothing."""
    if c.qa_answer_started_at is None:
        c.qa_answer_started_at = at
    cap = c.deadline if c.qa_time_up and c.deadline is not None else c.qa_answer_started_at + r.qa_answer_grace_s
    c.qa_end_due = min(max(c.qa_end_due or 0.0, at + r.qa_last_answer_quiet_s), cap)
    c.silence_due = None  # no nudge while the answer is heard
    return []


def _agent_turn(c: InterviewContext, e: AgentTurn, r: TimingRules) -> list[Effect]:
    if silent(c):
        raise Rejected("no agent turn in a silent session")
    _expect(c, S.in_qa, S.in_coding, S.in_closing)
    if c.state == S.in_closing:
        if e.trigger not in CLOSING_TRIGGERS:
            raise Rejected(f"trigger {e.trigger!r} does not belong to in_closing")
        if e.text is None:
            return _finish(c, e.ts)
        _append_turn(c, "agent", e.text, e.ts)
        if e.log is not None:
            _log_question(c, e, len(c.transcript.turns) - 1)
        if e.end_qa:  # the agent closed the part (the candidate has no more questions)
            return _finish(c, e.ts)
        c.silence_due = e.ts + r.qa_silence_s
        return []
    allowed = QA_TRIGGERS if c.state == S.in_qa else CODING_TRIGGERS
    if e.trigger not in allowed:
        raise Rejected(f"trigger {e.trigger!r} does not belong to {c.state.value}")
    if e.trigger == "problem_submitted" and not c.post_problem_open:
        raise Rejected("no review question is open: this reply is late")  # stale reply after a long tick
    if e.text is None:
        if e.log is not None:  # a turn the guard or the agent kept silent: still a labelled outcome
            _log_question(c, e, None)
        if c.state == S.in_qa:
            if e.end_qa and e.trigger == "qa_answer":
                return _hold_last_answer(c, c.last_candidate_at or e.ts, r)  # R5: the plan ran out mid-answer
            if e.end_qa or e.trigger in QA_OPENING_TRIGGERS:
                return _enter_coding(c, e.ts, r)  # no Q&A question left
            return []  # silent reply to a nudge: Q&A stays open
        if e.trigger == "problem_submitted":
            return _next_problem_or_finish(c, e.ts, r)  # no review question for this item
        return []
    idx = _append_turn(c, "agent", e.text, e.ts)
    if c.state == S.in_qa:
        c.silence_due = e.ts + r.qa_silence_s  # silence counts from the question just asked
        if c.qa_last_question and (e.log is None or e.log.main_index is not None):
            c.qa_last_asked = True  # this was the "câu cuối nhé" main question (#9)
    else:
        c.silence_due = e.ts + r.coding_silence_s
    if e.log is not None:
        _log_question(c, e, idx)
    if c.state == S.in_qa and e.end_qa:
        if e.trigger == "qa_answer":  # R5: a closing line after the last answer; the answer may go on
            return _hold_last_answer(c, c.last_candidate_at or e.ts, r)
        return _enter_coding(c, e.ts, r)
    return []


def _log_question(c: InterviewContext, e: AgentTurn, turn_index: int | None) -> None:
    c.question_log.append(QuestionLog(
        interview_id=c.interview_id, variant=c.variant, phase=phase_of(c), turn_index=turn_index,
        ts=e.ts, trigger=e.trigger, text=e.text or "", **e.log.model_dump(),
    ))


def _enter_coding(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    if observe(c):
        return _enter_observe(c, at, r, S.in_coding)
    if is_v2(c) and not c.directive.problems:  # an oa session without a coding part ends with the quiz
        return _after_coding(c, at, r)
    if c.request.overrides is not None and c.request.overrides.skip_coding:
        # structure v2: HR switched the test off — straight to the closing part (or the end)
        c.qa_time_up = c.qa_last_question = c.qa_last_asked = False
        c.qa_end_due = c.qa_answer_started_at = None  # R5: the Q&A hold ends here too
        return _after_coding(c, at, r)
    c.state, c.problem_index, c.post_problem_open = S.in_coding, 0, False
    c.qa_time_up = c.qa_last_question = c.qa_last_asked = False
    c.qa_end_due = c.qa_answer_started_at = None
    specs = c.directive.problems
    if silent(c):  # oa: the problems are on screen, nobody introduces them
        return _start_problem(c, at, r)
    intro = PartIntro(phase=phase_of(c), items=len(specs), minutes=sum(p.minutes for p in specs))
    return [intro] + _start_problem(c, at, r)


def _start_problem(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    """Each item has its own clock, started when the item starts (I11)."""
    i = c.problem_index
    c.problem_started_at, c.warned = at, False
    c.silence_due = None if silent(c) else at + r.coding_silence_s
    c.latest_code_at = None
    c.deadline = at + c.directive.problems[i].minutes * 60
    c.latest_code, c.last_run = c.assignment.problems[i].starter_code, None
    return [] if silent(c) else [RequestAgentTurn(trigger="problem_start")]


def _submit_problem(c: InterviewContext, at: float, r: TimingRules,
                    early: bool, auto: bool) -> list[Effect]:
    c.problem_results.append(ProblemResult(
        index=c.problem_index, started_at=c.problem_started_at, submitted_at=at,
        early=early, auto_submitted=auto, code=c.latest_code, last_run=c.last_run,
    ))
    _close_part(c, "coding", c.problem_index, "submitted" if early else "time_up", _closed_at(c, at, early))
    if silent(c):  # no review window, no TIME_UP: the next problem (or the end) follows at once
        return _next_problem_or_finish(c, at, r)
    # Ask about complexity / further optimisation before the next item starts (I14.6).
    c.post_problem_open, c.deadline = True, at + r.post_problem_cap_s
    c.silence_due = None
    effects: list[Effect] = [Say(text=TIME_UP)] if auto else []
    return effects + [RequestAgentTurn(trigger="problem_submitted")]


def _review_asked(c: InterviewContext) -> bool:
    """The agent has asked the review question of the item just submitted (I14.6)."""
    turns = c.transcript.turns
    return bool(turns) and turns[-1].role == "agent" and turns[-1].ts >= c.problem_results[-1].submitted_at


def _next_problem_or_finish(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    c.post_problem_open = False
    if c.problem_index + 1 < len(c.directive.problems):
        c.problem_index += 1
        return _start_problem(c, at, r)
    return _after_coding(c, at, r)


def is_done_asking(text: str) -> bool:
    """Closing part: the candidate says they have no (more) questions."""
    low = " ".join(text.lower().replace(",", " ").replace(".", " ").replace("!", " ").split())
    if "?" in low:
        return False  # still asking something
    return low in _DONE_SHORT or any(p in low for p in _DONE_ASKING)


def _evaluation_effects(c: InterviewContext) -> list[Effect]:
    """What starts the evaluation. v2 sessions start none (đợt 3, §11 mục 7, thay: Inspector chạy nền)."""
    return [] if is_v2(c) else [RunEvaluation()]


def _open_part(c: InterviewContext) -> tuple[str, int | None] | None:
    """v2: the quiz or coding problem still open as the session leaves its part; ``None`` when none is.

    The part is the state's, or ``resume_to`` while the candidate is away. The quiz is open until it has a result;
    a problem is open until the oa clock moves on (it keeps a ``ProblemResult``). A human problem never has one: the
    interviewer closes it by switching away or by ending the session.
    """
    part = c.resume_to if c.state in (S.disconnected, S.awaiting_hr) else c.state
    if part == S.in_quiz and c.quiz_result is None:
        return "quiz", None
    if part == S.in_coding and not c.post_problem_open \
            and not any(p.index == c.problem_index for p in c.problem_results):
        return "coding", c.problem_index
    return None


def _close_open_part(c: InterviewContext, at: float, reason: str = "ended") -> None:
    """v2 (spec 8.1(1)): a session that ends with a quiz / problem open closes it first (``session.part_closed``).

    ``at`` is when the session ended. While the candidate is away on a clock that keeps running (oa) the part
    really closed at its own deadline, so that is the time when it is earlier.
    """
    if not is_v2(c):
        return
    open_part = _open_part(c)
    if open_part is None:
        return
    away = c.state in (S.disconnected, S.awaiting_hr)
    closed_at = at
    if away and c.saved_deadline is not None and not _pauses_while_away(c):
        closed_at = min(at, c.saved_deadline)
    part, index = open_part
    if part == "quiz":
        c.quiz_result = _score_quiz(c, closed_at, early=False)  # the draft answers count, as at a time-up
    _close_part(c, part, index, reason, closed_at)


def _finish(c: InterviewContext, at: float, reason: EndReason | None = None) -> list[Effect]:
    _close_open_part(c, at)
    c.state, c.deadline, c.silence_due = S.evaluating, None, None
    if reason is not None:
        c.end_reason = reason
    thanks: list[Effect] = [] if silent(c) else [Say(text=THANKS)]  # thanks at the very end (#16)
    return thanks + _evaluation_effects(c)


def _after_coding(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    """After the test: the candidate's questions when HR set that part, else the end."""
    minutes = c.request.overrides.closing_minutes if c.request.overrides else None
    if not minutes:
        return _finish(c, at)
    c.state, c.deadline, c.warned = S.in_closing, at + minutes * 60, False
    c.post_problem_open, c.silence_due = False, None
    c.mic_line_said = False  # M8: still muted from an earlier part -> this part says its own line once
    return [PartIntro(phase=SessionPhase.closing, items=0, minutes=minutes),
            RequestAgentTurn(trigger="closing_start")]


def _snapshot(c: InterviewContext, e: CodeSnapshot, r: TimingRules) -> list[Effect]:
    _expect(c, S.in_coding)
    if c.post_problem_open:
        raise Rejected("this item is already submitted")
    code = e.code if e.code is not None else flatten_files(e.files)  # PROJECT files -> one text
    c.latest_code, c.latest_code_at = code, e.ts  # what gets submitted if time runs out (#18)
    return []


def _code_run(c: InterviewContext, e: CodeRun, r: TimingRules) -> list[Effect]:
    _expect(c, S.in_coding)
    if c.post_problem_open:
        raise Rejected("this item is already submitted")
    if is_v2(c) and e.problem_index != c.problem_index:
        raise Rejected(f"problem {e.problem_index} is not open")
    c.last_run = RunResult(passed=e.passed, total=e.total, ts=e.ts, failures=list(e.failures))
    return [] if silent(c) else [RequestAgentTurn(trigger="code_run")]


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


_JUDGE_STATES = IN_SESSION | {S.disconnected, S.awaiting_hr, S.failed, S.evaluating, S.completed}


def _judge_result(c: InterviewContext, e: JudgeResult, r: TimingRules) -> list[Effect]:
    """v2 (spec 5.1): keep the newest judge result of a problem that has closed. No effect, no webhook.

    The result must name the problem the session holds (id + version) and its ``code_sha256`` must match ``code``.
    In ``completed`` it is only stored: đợt 3 rebuilds the code part (``report.updated`` ``cause=judge_late``).
    """
    if not is_v2(c):
        raise Rejected("judge_result is a v2 event")
    _expect(c, *_JUDGE_STATES)
    if not any(p.part == "coding" and p.problem_index == e.problem_index for p in c.closed_parts):
        raise Rejected(f"problem {e.problem_index} is not closed")
    block = c.spec.oa.coding if c.spec.oa is not None else c.spec.human
    problems = block.problems if block is not None else []
    if e.problem_index >= len(problems) or (problems[e.problem_index].id, problems[e.problem_index].version) \
            != (e.problem_id, e.version):
        raise Rejected("problem id / version does not match the session's problem")
    if hashlib.sha256(e.code.encode("utf-8")).hexdigest() != e.code_sha256:  # pydantic already refused a lone surrogate
        raise Rejected("code_sha256 does not match the code")
    data = e.model_dump(exclude={"type", "ts", "event_id"})
    c.judge_results[str(e.problem_index)] = JudgeRecord(**data, received_at=e.ts)
    return []


def _signal(c: InterviewContext, e: SignalReceived, r: TimingRules) -> list[Effect]:
    _expect(c, *IN_SESSION)
    c.signals.append(SignalRecord(signal=e.signal, phase=phase_of(c)))  # kept for a stateless Proctor
    coding = c.state == S.in_coding
    context = ProctorContext(  # P5: the Proctor knows the part and the policy
        phase=phase_of(c),
        ai_assistant_enabled=coding and c.directive.ai_assistant_enabled,
        coding_mode=c.directive.coding_mode if coding else None,
    )
    return [ForwardSignal(signal=e.signal, context=context)]


def _episodes(c: InterviewContext, e: EpisodesDetected, r: TimingRules) -> list[Effect]:
    _expect(c, *IN_SESSION)
    effects: list[Effect] = []
    for ep in e.episodes:
        c.episodes.append(ep)
        # One HR notification per episode; the candidate sees nothing and the state never changes
        # (silent proctoring, P3, P4).
        effects.append(NotifyHr(kind="episode", message=f"Đợt nghi gian lận: {ep.kind}"))
    return effects


# ---------------------------------------------------------------------------
# HR, failures, endings
# ---------------------------------------------------------------------------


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
        if c.state == S.completed:
            raise Rejected("rescore of a report comes with the Inspector (wave 3)")
        c.state, c.deadline, c.silence_due = S.evaluating, None, None  # keeps ``complete``: score what exists
        return _evaluation_effects(c)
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


def hr_question_refusal(c: InterviewContext, phase: SessionPhase) -> str | None:
    """Why the HR observer may not queue a question for ``phase`` now; ``None`` when it may.

    Only the spoken Q&A part takes them (the quiz is on screen, coding problems are fixed). It
    must still be running or still to come, and not on its announced last question.
    """
    if phase != SessionPhase.qa:
        return f"the {phase.value} part does not take HR questions: only the Q&A part does"
    state = c.resume_to if c.state == S.disconnected else c.state
    if state in _BEFORE_QA:
        return None
    if state != S.in_qa:
        return "the Q&A part is already over"
    # R5: ``qa_end_due`` set = the last answer is being heard and coding opens on a coming tick
    if c.warned or c.qa_last_question or c.qa_last_asked or c.qa_time_up or c.qa_end_due is not None:
        return "the Q&A part is in its last minutes: a new question would not be reached"
    return None


def _hr_question(c: InterviewContext, e: HrQuestionAdded, r: TimingRules) -> list[Effect]:
    reason = hr_question_refusal(c, e.phase)
    if reason is not None:
        raise Rejected(reason)
    if any(h.id == e.id for h in c.hr_questions):
        raise Rejected(f"question {e.id!r} is already queued")
    if is_v2(c) and any(q.question_id == e.id for q in planned_qa(c)):  # v1 ids are free text: not checked
        raise Rejected("question id is already used by the session")
    if len(c.hr_questions) >= MAX_HR_LIVE_QUESTIONS:
        raise Rejected(f"at most {MAX_HR_LIVE_QUESTIONS} HR questions per session")
    text = " ".join(e.text.split())
    if any(_key(q.text) == _key(text) for q in planned_qa(c)):
        raise Rejected("this question is already in the question set")
    c.hr_questions.append(HrLiveQuestion(id=e.id, text=text, phase=e.phase, added_at=e.ts))
    return []


def _evaluate_partial(c: InterviewContext, at: float, auto: bool) -> list[Effect]:
    """Score what exists: chosen by HR, or by the system after 24 h (#6, #20)."""
    _close_open_part(c, at)
    c.complete, c.hr_auto_decided = False, auto
    c.state, c.deadline, c.silence_due = S.evaluating, None, None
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


def _cancel(c: InterviewContext, reason: EndReason, message: str) -> list[Effect]:
    c.state, c.end_reason, c.deadline = S.canceled, reason, None
    return [NotifyHr(kind="canceled", message=message)]


def _agent_failed(c: InterviewContext, e: AgentFailed, r: TimingRules) -> list[Effect]:
    if c.state in ENDED:
        raise Rejected("the session has already ended")
    if c.state == S.awaiting_review:
        raise Rejected("scoring is done; only the human review is left")  # no agent runs here
    if silent(c) and c.state != S.evaluating:  # the session goes on; HR is told (spec 3.1)
        return [NotifyHr(kind=AI_DEGRADED, message=f"Agent {e.agent} báo lỗi; buổi chạy tiếp")]
    c.state, c.end_reason, c.deadline, c.failed_at = S.failed, EndReason.agent_failed, None, e.ts
    return [NotifyHr(kind="agent_failed", message=f"{e.agent} lỗi: {e.error}")]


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


def _worker_degraded(c: InterviewContext, e: WorkerDegraded, r: TimingRules) -> list[Effect]:
    """v2: a fault of the worker's own pipeline never changes the state; HR is told once per report."""
    return [NotifyHr(kind=AI_DEGRADED, message=f"Worker báo lỗi {e.component} ({e.error_code}); buổi chạy tiếp")]


def _proctor_checkpoints(c: InterviewContext, e: ProctorCheckpoints, r: TimingRules) -> list[Effect]:
    """v2 (spec 5.2, 6.3): silent marks from the worker, upserted by ``checkpoint_id`` (first-seen order kept).

    Accepted in every state (a mark for the first minutes must not be lost, and one may come after the end). Never
    changes the state and never makes the AI speak: the AI never stops a session for cheating, only HR sees marks.
    One foreign id (not ``f"{session_id}:..."``, or another ``session_id``) rejects the whole event.
    """
    if not is_v2(c):
        raise Rejected("proctor_checkpoints is for v2 sessions")
    sid = c.spec.session_id
    for cp in e.checkpoints:
        if not cp.checkpoint_id.startswith(f"{sid}:") or (cp.session_id is not None and cp.session_id != sid):
            raise Rejected("checkpoint of another session")
    latest = {cp.checkpoint_id: cp for cp in e.checkpoints}  # the last copy of an id in one event wins
    index = {cp.checkpoint_id: i for i, cp in enumerate(c.proctor_checkpoints)}
    if len(c.proctor_checkpoints) + sum(1 for i in latest if i not in index) > MAX_CHECKPOINTS:
        raise Rejected("too many checkpoints")
    for cid, cp in latest.items():
        if cid in index:
            c.proctor_checkpoints[index[cid]] = cp
        else:
            c.proctor_checkpoints.append(cp)
    # wave 3: in ``completed`` a new mark sets ``integrity.review = pending`` + ``report.updated cause=checkpoint_late``
    return []


def _worker_closed(c: InterviewContext, e: WorkerClosed, r: TimingRules) -> list[Effect]:
    """v2 (spec 5.2): the job pushed its marks for the last time. Kept once per job, newest 50; no effect
    (wave 3 waits for it, or 10 s, before packing the evidence: ``evidence_due``)."""
    if not is_v2(c):
        raise Rejected("worker_closed is for v2 sessions")
    if all(w.job_id != e.job_id for w in c.worker_closed):
        c.worker_closed.append(WorkerClosedRecord(job_id=e.job_id, at=e.ts))
        del c.worker_closed[:-MAX_WORKER_CLOSED]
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


def _evaluation_done(c: InterviewContext, e: EvaluationDone, r: TimingRules) -> list[Effect]:
    _expect(c, S.evaluating)
    c.evaluation, c.risk = e.evaluation, e.risk
    c.evidence_flags = evidence_flags(c.transcript, e.evaluation.scorecard, e.risk.episodes)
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
    _expect(c, S.awaiting_review)
    flagged = sorted(_episode_key(ep) for ep in c.risk.episodes)
    decided = sorted(_episode_key(ep) for ep in e.review.confirmed + e.review.dismissed)
    if decided != flagged:
        raise Rejected("the review must confirm or dismiss every flagged episode exactly once")
    c.report = build_report(c, e.review)
    c.state, c.end_reason = S.completed, EndReason.completed
    return [NotifyHr(kind="report_ready", message=f"Kết luận sau khi xem lại: {c.report.validity.value}")]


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
    "review_submitted": _review_submitted,
    "agent_failed": _agent_failed,
    "worker_degraded": _worker_degraded,
    "interviewer_joined": _interviewer_presence,
    "interviewer_left": _interviewer_presence,
    "interviewer_spoke": _interviewer_spoke,
    "worker_lost": _worker_lost,
    "proctor_checkpoints": _proctor_checkpoints,
    "worker_closed": _worker_closed,
    "recording_ready": _recording_ready,
    "candidate_rejoin_started": _rejoin_started,
}
