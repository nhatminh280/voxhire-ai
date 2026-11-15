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

from collections.abc import Callable
from dataclasses import dataclass, field

from app.contracts import (
    QA_SIDE_MOVES,
    AgentFailed,
    AgentSpoke,
    AgentTurn,
    AnswerDone,
    AssignmentReady,
    Attempt,
    CallAssignment,
    CallPlanning,
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    CandidateSpoke,
    CodeRun,
    CodeSnapshot,
    CodingMode,
    CreateLink,
    Effect,
    EndReason,
    EpisodesDetected,
    EvaluationDone,
    Event,
    FollowupReady,
    ForwardSignal,
    GuardResult,
    HrChoice,
    HrDecision,
    HrLiveQuestion,
    HrQuestionAdded,
    InterviewContext,
    InterviewRequest,
    InterviewState,
    LinkReady,
    MicSilent,
    NotifyHr,
    PartIntro,
    PartSubmitted,
    PlanReady,
    PrecheckResult,
    ProblemResult,
    ProctorContext,
    ProctorEpisode,
    QaQuestion,
    QuestionLog,
    QuestionSource,
    QuizAnswered,
    QuizResult,
    RequestAgentTurn,
    Resume,
    ReviewSubmitted,
    RunEvaluation,
    RunResult,
    Say,
    SessionPhase,
    SignalReceived,
    SignalRecord,
    SpeechFragment,
    SpeechStarted,
    Start,
    TicketRaised,
    TimerWarning,
    TranscriptContract,
    TranscriptTurn,
    Variant,
    WarnCandidate,
    flatten_files,
)
from app.orchestrator import answer, oa, phases
from app.orchestrator.config import TimingRules, directive_for
from app.orchestrator.evidence import evidence_flags
from app.orchestrator.report import build_report
from app.orchestrator.utterance import is_unclear

S = InterviewState
IN_SESSION = frozenset({S.in_quiz, S.in_qa, S.in_coding, S.in_closing, S.in_phase})
PRE_SESSION = frozenset({S.created, S.planned, S.assigned, S.scheduled})
ENDED = frozenset({S.completed, S.failed, S.canceled})

QA_TRIGGERS = frozenset({"qa_start", "qa_answer", "qa_silence"})
CODING_TRIGGERS = frozenset(
    {"problem_start", "code_run", "problem_submitted", "coding_speech", "coding_silence"})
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

# Fields of a live session, reset when HR reschedules (#19, #23, #27).
LIVE_FIELDS = (
    "deadline", "saved_deadline", "warned", "joined_at", "late_join_s",
    "precheck_started_at", "consent_at", "quiz_draft", "quiz_result",
    "qa_last_question", "qa_last_asked", "qa_time_up", "problem_index", "problem_started_at",
    "latest_code", "last_run", "problem_results", "post_problem_open", "resume_to",
    "disconnected_at", "awaiting_hr_since", "question_log", "episodes", "signals", "complete",
    "hr_auto_decided", "end_reason", "silence_due", "last_candidate_at", "latest_code_at",
    "turn_requested_at", "hr_questions",
)
_SEEN_EVENT_IDS = 200  # ids remembered for dedupe (SOW-08)
MAX_HR_LIVE_QUESTIONS = 5  # per attempt (Claude chọn): HR adds a few, the plan stays the backbone
_HR_SKILL = "HR"  # skill label of an HR question with no competency (the CV lookup falls back)
_BEFORE_QA = frozenset({S.created, S.planned, S.assigned, S.scheduled, S.precheck, S.in_quiz})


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
    """Apply one event. Deadlines reached by ``event.ts`` fire first."""
    if event.event_id is not None and event.event_id in ctx.seen_event_ids:
        return Step(ctx=ctx, effects=[], rejected=f"duplicate event {event.event_id}")  # SOW-08
    new = ctx.model_copy(deep=True)
    if event.event_id is not None:
        new.seen_event_ids = [*new.seen_event_ids, event.event_id][-_SEEN_EVENT_IDS:]
    start = (new.state, new.problem_index)
    effects = _advance(new, event.ts, rules)
    if event.type == "tick":
        if new.state == S.in_phase:  # AI-led answer capture (SOW-03, task 3.2)
            effects += answer.on_tick(new, event.ts, rules)
        effects += _silence_nudge(new, event.ts, effects, start)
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


def _silence_nudge(c: InterviewContext, now: float, so_far: list[Effect],
                   start: tuple[InterviewState, int]) -> list[Effect]:
    """A tick found the candidate silent long enough: ask the agent to speak (I21.4).

    Only on a tick, after every deadline fired, and never in a step that already
    asked for a turn or moved to another part / item (that turn comes first).
    """
    if any(e.type == "request_agent_turn" for e in so_far):
        return []
    if c.state == S.in_closing and (c.state, c.problem_index) == start:
        if c.silence_due is not None and now >= c.silence_due:
            return _finish(c)  # silent after the invitation / an answer: nothing more to ask
        return []
    if (c.state, c.problem_index) != start or c.state not in (S.in_qa, S.in_coding):
        return []
    if c.post_problem_open or c.qa_time_up or c.silence_due is None or now < c.silence_due:
        return []
    c.silence_due = None  # one nudge per silence; the agent's next line starts a new one
    return [RequestAgentTurn(trigger="qa_silence" if c.state == S.in_qa else "coding_silence")]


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
    if state == S.in_phase:
        kind = (phases.current_phase(c) or {}).get("kind")
        return {"quiz": SessionPhase.quiz, "coding": SessionPhase.coding,
                "project": SessionPhase.project, "closing": SessionPhase.closing}.get(kind, SessionPhase.qa)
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
    # SOW-08: nothing here ends a session — HR is told and decides.
    if c.state == S.scheduled:
        c.deadline = None
        return [NotifyHr(kind="no_show",
                         message=f"Ứng viên chưa vào phòng sau {_minutes(r.late_window_s)} phút; "
                                 "link vẫn mở — HR chọn chờ / hẹn lại / huỷ")]
    if c.state == S.precheck:
        c.deadline = None
        return [NotifyHr(kind="precheck_slow",
                         message=f"Ứng viên chưa qua kiểm thiết bị sau {_minutes(r.precheck_limit_s)} phút; "
                                 "vẫn cho thử lại — HR chọn chờ / hẹn lại / huỷ")]
    if c.state == S.in_phase:  # an OA phase ran out: submit what was saved (D13)
        return oa.submit(c, at, auto=True)
    if c.state == S.in_quiz:
        return _finish_quiz(c, at, r, early=False)
    if c.state == S.in_qa:
        return _qa_time_up(c, at, r)
    if c.state == S.in_coding:
        if c.post_problem_open:  # nobody answered the review question in time
            return _next_problem_or_finish(c, at, r)
        return _submit_problem(c, at, r, early=False, auto=True)
    if c.state == S.in_closing:
        return _finish(c)
    if c.state == S.disconnected:
        c.deadline = None  # told once; the session keeps waiting (SOW-08)
        return [NotifyHr(kind="still_disconnected",
                         message=f"Ứng viên rời phòng đã {_minutes(r.notify_disconnect_s)} phút; buổi vẫn chờ — "
                                 "HR chọn chờ / chấm phần đã có / hẹn lại / huỷ")]
    if c.state == S.awaiting_hr:
        c.deadline = None  # no automatic decision (SOW-08)
        return []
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


def _joined(c: InterviewContext, e: CandidateJoined, r: TimingRules) -> list[Effect]:
    _expect(c, S.scheduled)
    t0 = c.request.scheduled_at
    if e.ts < t0 - r.early_join_s:
        raise Rejected(f"the link opens {_minutes(r.early_join_s)} minutes before the scheduled time (#28)")
    c.state, c.joined_at = S.precheck, e.ts
    c.late_join_s = e.ts - t0 if e.ts > t0 else None  # counted to the room join (#26)
    c.precheck_started_at, c.deadline = e.ts, e.ts + r.precheck_limit_s  # #23
    if c.late_join_s is None:
        return []
    return [NotifyHr(kind="late_join", message=f"Ứng viên vào trễ {c.late_join_s / 60:.0f} phút")]


def _precheck(c: InterviewContext, e: PrecheckResult, r: TimingRules) -> list[Effect]:
    _expect(c, S.precheck)
    if not e.passed or not e.consent:
        return []  # stay; the 15' limit keeps running (P9, #23). No consent, no recording, no session
    c.consent_at = e.ts
    if phases.snapshot_flow(c):  # AI-led / OA session from a snapshot (tasks 3.2, 3.4)
        if c.resume_phase:  # rescheduled by HR mid-session: back where it stopped (SOW-08)
            return _continue_phase(c, e.ts)
        return phases.enter_phase(c, 0, e.ts)
    return _enter_quiz(c, e.ts)


def _continue_phase(c: InterviewContext, at: float) -> list[Effect]:
    left, c.resume_phase, c.phase_remaining_s = c.phase_remaining_s, False, None
    c.state = S.in_phase
    if c.request.mode == "ai_led":
        return answer.on_rejoin(c, at)  # the current question is read again
    c.deadline = at + left if left is not None else None
    if c.deadline is not None and c.deadline <= at:  # its time had run out: submit what was saved
        return oa.submit(c, at, auto=True)
    return oa.on_rejoin(c)


def _enter_quiz(c: InterviewContext, at: float) -> list[Effect]:
    d = c.directive
    c.state, c.deadline, c.warned = S.in_quiz, at + d.quiz_minutes * 60, False
    return [PartIntro(phase=SessionPhase.quiz, items=d.quiz_count, minutes=d.quiz_minutes)]


# ---------------------------------------------------------------------------
# During the session
# ---------------------------------------------------------------------------


def _append_turn(c: InterviewContext, role: str, text: str, ts: float) -> int:
    c.transcript.turns.append(TranscriptTurn(role=role, content=text, ts=ts, phase=phase_of(c)))
    return len(c.transcript.turns) - 1


def _left(c: InterviewContext, e: CandidateLeft, r: TimingRules) -> list[Effect]:
    _expect(c, S.precheck, *IN_SESSION)
    if c.state == S.precheck:
        return []  # left during the device check: the 15' limit keeps running (#23)
    kept = answer.on_left(c, e.ts) if c.state == S.in_phase else []
    c.resume_to, c.saved_deadline = c.state, c.deadline
    c.state, c.disconnected_at = S.disconnected, e.ts
    c.silence_due = None
    c.deadline = e.ts + r.notify_disconnect_s  # a notice to HR, never an ending (SOW-08)
    return kept + [NotifyHr(kind="disconnected",
                            message="Ứng viên rời phòng; buổi vẫn chờ ứng viên vào lại")]


def _rejoined(c: InterviewContext, e: CandidateRejoined, r: TimingRules) -> list[Effect]:
    _expect(c, S.disconnected, S.precheck)
    if c.state == S.precheck:
        return []
    c.state, c.deadline = c.resume_to, c.saved_deadline
    if c.state == S.in_qa and c.deadline is not None and c.disconnected_at is not None:
        c.deadline += max(0.0, e.ts - c.disconnected_at)  # the Q&A clock pauses while away, grace included (R5, Claude chọn)
    c.resume_to = c.saved_deadline = c.disconnected_at = None
    effects: list[Effect] = [NotifyHr(kind="rejoined", message="Ứng viên đã vào lại")]
    # A part that ran out while away is handled now, at rejoin time, so the next
    # part or item starts its own clock with the candidate present (§3.3).
    if c.deadline is not None and c.deadline <= e.ts:
        effects += _on_deadline(c, e.ts, r)
    effects += _advance(c, e.ts, r)
    if c.state == S.in_phase:
        effects += answer.on_rejoin(c, e.ts) if c.cursor is not None else oa.on_rejoin(c)
    elif c.state in (S.in_qa, S.in_coding):
        effects[1:1] = [Say(text=REJOIN)] + _resume(c, e, r, effects[1:])  # I32
    elif c.state == S.in_closing and not any(x.type in ("say", "request_agent_turn") for x in effects[1:]):
        effects[1:1] = [Say(text=REJOIN), RequestAgentTurn(trigger="closing_start")]
    return effects


def _resume(c: InterviewContext, e: CandidateRejoined, r: TimingRules,
            fresh: list[Effect]) -> list[Effect]:
    """I32: with nothing new to say, re-ask the line still unanswered; may restart ``silence_due``."""
    if any(x.type in ("say", "request_agent_turn") for x in fresh):
        return []
    coding = c.state == S.in_coding
    turns, phase = c.transcript.turns, phase_of(c)
    nudges = _side_turns(c)
    for i in reversed(range(len(turns))):
        t = turns[i]
        if t.role != "agent" or t.phase != phase or i in nudges or (coding and t.ts < c.problem_started_at):
            continue
        if coding and c.post_problem_open and t.ts < c.problem_results[-1].submitted_at:
            break  # the review question of the item just submitted was never asked
        if not coding and any(u.role == "candidate" and u.phase == phase and not is_unclear(u.content)
                              for u in turns[i + 1:]):  # filler is no answer: re-ask (R5, Claude chọn)
            return [RequestAgentTurn(trigger="qa_answer")]  # answered, but the reply was dropped as stale
        if not coding and not c.qa_time_up:
            c.silence_due = e.ts + r.qa_silence_s
        elif coding and not c.post_problem_open:
            c.silence_due = e.ts + r.coding_silence_s
        text = _reasked(c, i, phase, coding) or t.content
        if not coding:  # the re-ask is a real turn: answers must follow it, not an older line (R5)
            text = _bare_main(c, i) or text  # M5: not the mic-check wording
            _log_reask(c, text, e.ts)
        return [Say(text=text)]
    # The opening or review turn was dropped as stale while the candidate was leaving.
    if coding and c.post_problem_open:
        return [RequestAgentTurn(trigger="problem_submitted")]
    return [RequestAgentTurn(trigger="problem_start" if coding else "qa_start")]


def _bare_main(c: InterviewContext, i: int) -> str | None:
    """M5: turn ``i`` is the answer to a mic check ("nghe thấy bạn rồi" + question, a ``reask`` said
    outside a rejoin): the bare current main question, else None."""
    if not any(q.turn_index == i and q.move == "reask" and q.trigger != "rejoin" for q in c.question_log):
        return None
    mains = [q.main_index for q in c.question_log if q.phase == SessionPhase.qa and q.main_index is not None]
    planned = planned_qa(c)
    return planned[mains[-1]].text if mains and mains[-1] < len(planned) else None


def _side_turns(c: InterviewContext) -> set[int]:
    """Transcript turns of side lines (nudge, mic check...), never the pending question (R5).
    Told apart by move, not trigger: silence also pushes main questions. A line with ``main_index`` is never one."""
    return {
        q.turn_index for q in c.question_log
        if q.turn_index is not None and q.main_index is None
        and ((q.phase == SessionPhase.qa and q.move in QA_SIDE_MOVES) or q.trigger in CODING_SIDE_TRIGGERS)
    }


def _log_reask(c: InterviewContext, text: str, ts: float) -> None:
    """Enter the re-asked line in the transcript and the question log (not a main question)."""
    idx = _append_turn(c, "agent", text, ts)
    c.question_log.append(QuestionLog(
        interview_id=c.interview_id, variant=c.variant, phase=phase_of(c), turn_index=idx, ts=ts,
        trigger="rejoin", text=text, source=QuestionSource.fixed, move="reask",
        guard=GuardResult.not_applicable, final_source="reask", main_index=None))


REFUSAL_MOVES = frozenset({"hint_request", "refer_hr", "redirect", "redirect_trick"})  # lines that only turn the candidate back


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
            return t.content
    return None


def _quiz_answered(c: InterviewContext, e: QuizAnswered, r: TimingRules) -> list[Effect]:
    if c.state == S.in_phase and c.cursor is None:  # an OA quiz phase
        c.quiz_draft[e.index] = e.choice
        return []
    _expect(c, S.in_quiz)
    if e.index >= len(c.assignment.quiz):
        raise Rejected(f"the quiz has {len(c.assignment.quiz)} questions")
    c.quiz_draft[e.index] = e.choice
    return []


def _submitted(c: InterviewContext, e: PartSubmitted, r: TimingRules) -> list[Effect]:
    if c.state == S.in_phase and c.cursor is None:  # the candidate submits an OA phase
        return oa.submit(c, e.ts, auto=False)
    _expect(c, S.in_quiz, S.in_coding)
    if c.state == S.in_quiz:
        return _finish_quiz(c, e.ts, r, early=True)
    if c.post_problem_open:
        raise Rejected("this item is already submitted")
    return _submit_problem(c, e.ts, r, early=True, auto=False)


def _finish_quiz(c: InterviewContext, at: float, r: TimingRules, early: bool) -> list[Effect]:
    quiz = c.assignment.quiz
    wrong = [q.skill for i, q in enumerate(quiz) if c.quiz_draft.get(i) != q.answer]
    c.quiz_result = QuizResult(
        correct=len(quiz) - len(wrong), total=len(quiz),
        wrong_skills=list(dict.fromkeys(wrong)), submitted_at=at, early=early,
    )
    return _enter_qa(c, at, r)


def _enter_qa(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    """Q&A starts when the quiz ends: unused quiz time is not carried over (#22)."""
    c.state, c.deadline, c.warned = S.in_qa, at + c.directive.qa_minutes * 60, False
    c.qa_last_question = c.qa_last_asked = c.qa_time_up = False
    c.silence_due = None
    return [
        PartIntro(phase=SessionPhase.qa, items=len(planned_qa(c)), minutes=c.directive.qa_minutes),
        RequestAgentTurn(trigger="qa_start"),
    ]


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
    return _enter_coding(c, at, r)


def _agent_spoke(c: InterviewContext, e: AgentSpoke, r: TimingRules) -> list[Effect]:
    """R6: playout ended, so the silence window counts from now (only while a clock is running)."""
    if c.state == S.in_phase:
        return answer.on_playout(c, e.ts, r)
    if c.silence_due is not None:
        if c.state == S.in_qa:
            c.silence_due = e.ts + r.qa_silence_s
        elif c.state == S.in_coding:
            c.silence_due = e.ts + r.coding_silence_s
    return []


def _spoke(c: InterviewContext, e: CandidateSpoke, r: TimingRules) -> list[Effect]:
    if c.state == S.in_phase:  # alias of speech_fragment for one release (task 3.2)
        _append_turn(c, "candidate", e.text, e.ts)
        return answer.on_speech(c, e.text, e.ts, e.ts, r)
    _expect(c, S.in_qa, S.in_coding, S.in_closing)
    if c.state == S.in_closing:
        _append_turn(c, "candidate", e.text, e.ts)
        c.last_candidate_at, c.silence_due = e.ts, None
        if is_done_asking(e.text):
            return _finish(c)
        return [RequestAgentTurn(trigger="closing_answer")]
    answers_review = c.post_problem_open and _review_asked(c)  # checked before this turn is added
    _append_turn(c, "candidate", e.text, e.ts)
    c.last_candidate_at = e.ts
    if c.state == S.in_qa:
        c.silence_due = None  # the candidate answered; the silence clock restarts with the agent's next line
        if c.qa_time_up or (c.qa_last_asked and not is_unclear(e.text)):
            return _enter_coding(c, e.ts, r)  # answered the last question (filler is not an answer), or time ran out
        return [RequestAgentTurn(trigger="qa_answer")]
    c.silence_due = e.ts + r.coding_silence_s
    if answers_review:
        return _next_problem_or_finish(c, e.ts, r)  # answered the review question (I14.6)
    if c.post_problem_open:
        return []  # spoke before the review question was asked: nothing to answer yet (I17)
    return [RequestAgentTurn(trigger="coding_speech")]


def _agent_turn(c: InterviewContext, e: AgentTurn, r: TimingRules) -> list[Effect]:
    _expect(c, S.in_qa, S.in_coding, S.in_closing)
    if c.state == S.in_closing:
        if e.trigger not in CLOSING_TRIGGERS:
            raise Rejected(f"trigger {e.trigger!r} does not belong to in_closing")
        if e.text is None:
            return _finish(c)
        _append_turn(c, "agent", e.text, e.ts)
        if e.log is not None:
            _log_question(c, e, len(c.transcript.turns) - 1)
        if e.end_qa:  # the agent closed the part (the candidate has no more questions)
            return _finish(c)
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
        return _enter_coding(c, e.ts, r)
    return []


def _log_question(c: InterviewContext, e: AgentTurn, turn_index: int | None) -> None:
    c.question_log.append(QuestionLog(
        interview_id=c.interview_id, variant=c.variant, phase=phase_of(c), turn_index=turn_index,
        ts=e.ts, trigger=e.trigger, text=e.text or "", **e.log.model_dump(),
    ))


def _enter_coding(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    if c.request.overrides is not None and c.request.overrides.skip_coding:
        # structure v2: HR switched the test off — straight to the closing part (or the end)
        c.qa_time_up = c.qa_last_question = c.qa_last_asked = False
        return _after_coding(c, at, r)
    c.state, c.problem_index, c.post_problem_open = S.in_coding, 0, False
    c.qa_time_up = c.qa_last_question = c.qa_last_asked = False
    specs = c.directive.problems
    intro = PartIntro(phase=phase_of(c), items=len(specs), minutes=sum(p.minutes for p in specs))
    return [intro] + _start_problem(c, at, r)


def _start_problem(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    """Each item has its own clock, started when the item starts (I11)."""
    i = c.problem_index
    c.problem_started_at, c.warned = at, False
    c.silence_due = at + r.coding_silence_s
    c.latest_code_at = None
    c.deadline = at + c.directive.problems[i].minutes * 60
    c.latest_code, c.last_run = c.assignment.problems[i].starter_code, None
    return [RequestAgentTurn(trigger="problem_start")]


def _submit_problem(c: InterviewContext, at: float, r: TimingRules,
                    early: bool, auto: bool) -> list[Effect]:
    c.problem_results.append(ProblemResult(
        index=c.problem_index, started_at=c.problem_started_at, submitted_at=at,
        early=early, auto_submitted=auto, code=c.latest_code, last_run=c.last_run,
    ))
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


def _finish(c: InterviewContext) -> list[Effect]:
    c.state, c.deadline, c.silence_due = S.evaluating, None, None
    return [Say(text=THANKS), RunEvaluation()]  # thanks at the very end (#16)


def _after_coding(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    """After the test: the candidate's questions when HR set that part, else the end."""
    minutes = c.request.overrides.closing_minutes if c.request.overrides else None
    if not minutes:
        return _finish(c)
    c.state, c.deadline, c.warned = S.in_closing, at + minutes * 60, False
    c.post_problem_open, c.silence_due = False, None
    return [PartIntro(phase=SessionPhase.closing, items=0, minutes=minutes),
            RequestAgentTurn(trigger="closing_start")]


def _snapshot(c: InterviewContext, e: CodeSnapshot, r: TimingRules) -> list[Effect]:
    if c.state == S.in_phase and c.cursor is None:  # OA: what gets auto-submitted (D13)
        c.latest_code = e.code if e.code is not None else flatten_files(e.files)
        c.latest_code_at = e.ts
        return []
    _expect(c, S.in_coding)
    if c.post_problem_open:
        raise Rejected("this item is already submitted")
    code = e.code if e.code is not None else flatten_files(e.files)  # PROJECT files -> one text
    c.latest_code, c.latest_code_at = code, e.ts  # what gets submitted if time runs out (#18)
    return []


def _code_run(c: InterviewContext, e: CodeRun, r: TimingRules) -> list[Effect]:
    if c.state == S.in_phase and c.cursor is None:  # OA: kept with the phase, nobody comments
        c.last_run = RunResult(passed=e.passed, total=e.total, ts=e.ts, failures=list(e.failures))
        return []
    _expect(c, S.in_coding)
    if c.post_problem_open:
        raise Rejected("this item is already submitted")
    c.last_run = RunResult(passed=e.passed, total=e.total, ts=e.ts, failures=list(e.failures))
    return [RequestAgentTurn(trigger="code_run")]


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
        # One HR notification + one on-screen warning per episode; never a state change (P3, P4).
        effects += [NotifyHr(kind="episode", message=f"Đợt nghi gian lận: {ep.kind}"),
                    WarnCandidate(episode_kind=ep.kind)]
    return effects


# ---------------------------------------------------------------------------
# HR, failures, endings
# ---------------------------------------------------------------------------


def _hr(c: InterviewContext, e: HrDecision, r: TimingRules) -> list[Effect]:
    # Only a human ends a session (SOW-08): HR may cancel / score while it waits.
    if e.choice == HrChoice.cancel:
        _expect(c, *PRE_SESSION, S.precheck, S.awaiting_hr, S.paused, S.disconnected)
        return _cancel(c, EndReason.hr_canceled, "HR đã huỷ buổi")
    if e.choice == HrChoice.score_partial:
        _expect(c, S.awaiting_hr, S.paused, S.disconnected)
        return _evaluate_partial(c, auto=False)
    if e.new_scheduled_at is None or e.new_scheduled_at <= e.ts:
        raise Rejected("reschedule needs new_scheduled_at in the future")
    if phases.snapshot_flow(c) and (c.resume_phase or c.consent_at is not None):
        return _reschedule_in_place(c, e, r)
    saw_nothing = c.consent_at is None  # never passed the device check: no material seen
    if saw_nothing and (c.state in (S.scheduled, S.precheck) or (
            c.state == S.canceled and c.end_reason in (EndReason.no_show, EndReason.precheck_failed,
                                                       EndReason.hr_canceled))):
        _reset_live(c)  # the candidate saw no material: reuse plan + assignment (#19, #23)
        c.request.scheduled_at = e.new_scheduled_at
        c.state, c.deadline = S.scheduled, e.new_scheduled_at + r.late_window_s
        return [NotifyHr(kind="rescheduled", message=f"Đã hẹn lại, dùng link cũ: {c.link}")]
    _expect(c, S.awaiting_hr, S.paused, S.disconnected)
    _archive_attempt(c, e.ts)  # keep the CV/JD analysis, build new material (#27)
    c.request.scheduled_at = e.new_scheduled_at
    c.assignment, c.link, c.state = None, None, S.planned
    return [NotifyHr(kind="rescheduled", message="Đã hẹn lại: ra đề mới"), CallAssignment()]


def _reschedule_in_place(c: InterviewContext, e: HrDecision, r: TimingRules) -> list[Effect]:
    """SOW-08, a snapshot session that already started: at the new time it continues where it
    stopped — answers so far kept, the current question read again, an OA phase with the time it
    had left (frozen while paused; it kept running while the candidate was away, D13)."""
    if c.state in (S.scheduled, S.precheck) and c.resume_phase:
        pass  # moved again before the candidate came back: only the time changes
    elif c.state == S.paused and c.paused_resume_to == S.in_phase:
        if c.paused_deadline is not None:
            c.phase_remaining_s = max(0.0, c.paused_deadline - (c.paused_since or e.ts))
        c.paused_resume_to = c.paused_since = c.paused_reason = c.paused_deadline = None
    elif c.state == S.disconnected and c.resume_to == S.in_phase:
        if c.saved_deadline is not None:
            c.phase_remaining_s = max(0.0, c.saved_deadline - e.ts)
        c.resume_to = c.saved_deadline = c.disconnected_at = None
    else:
        raise Rejected(f"{c.state.value!r} cannot be rescheduled: only a session stopped inside "
                       "a phase (paused or disconnected) continues at a new time")
    if c.cursor is not None:
        c.cursor.due = None
    c.resume_phase = True
    c.request.scheduled_at = e.new_scheduled_at
    c.state, c.silence_due = S.scheduled, None
    c.deadline = e.new_scheduled_at + r.late_window_s  # a no-show notice, never an ending
    return [NotifyHr(kind="rescheduled",
                     message=f"Đã hẹn lại; buổi tiếp tục từ chỗ đang dở, dùng link cũ: {c.link}")]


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
    if c.warned or c.qa_last_question or c.qa_last_asked or c.qa_time_up:
        return "the Q&A part is in its last minutes: a new question would not be reached"
    return None


def _hr_question(c: InterviewContext, e: HrQuestionAdded, r: TimingRules) -> list[Effect]:
    reason = hr_question_refusal(c, e.phase)
    if reason is not None:
        raise Rejected(reason)
    if any(h.id == e.id for h in c.hr_questions):
        raise Rejected(f"question {e.id!r} is already queued")
    if len(c.hr_questions) >= MAX_HR_LIVE_QUESTIONS:
        raise Rejected(f"at most {MAX_HR_LIVE_QUESTIONS} HR questions per session")
    text = " ".join(e.text.split())
    if any(_key(q.text) == _key(text) for q in planned_qa(c)):
        raise Rejected("this question is already in the question set")
    c.hr_questions.append(HrLiveQuestion(id=e.id, text=text, phase=e.phase, added_at=e.ts))
    return []


def _evaluate_partial(c: InterviewContext, auto: bool) -> list[Effect]:
    """Score what exists: chosen by HR, or by the system after 24 h (#6, #20)."""
    c.complete, c.hr_auto_decided = False, auto
    c.state, c.deadline, c.silence_due = S.evaluating, None, None
    effects: list[Effect] = [RunEvaluation()]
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
    return _pause(c, e.ts, f"{e.agent} lỗi: {e.error}")  # retried already; HR / recovery resumes (SOW-08)


def _pause(c: InterviewContext, at: float, reason: str) -> list[Effect]:
    """Keep the exact place; freeze any running timer (SOW-08, D13)."""
    if c.state == S.paused:
        return []
    c.paused_resume_to, c.paused_since, c.paused_reason = c.state, at, reason
    c.paused_deadline, c.deadline, c.silence_due = c.deadline, None, None
    if c.cursor is not None:
        c.cursor.due = None
    c.state = S.paused
    return [NotifyHr(kind="paused", message=f"Buổi tạm dừng: {reason}")]


# What was in flight when a pre-session / evaluation step paused: redo it on resume.
_REDO_ON_RESUME = {
    S.created: CallPlanning, S.planned: CallAssignment, S.assigned: CreateLink,
    S.evaluating: RunEvaluation,
}


def _resume_paused(c: InterviewContext, e: Resume, r: TimingRules) -> list[Effect]:
    _expect(c, S.paused)
    away = max(0.0, e.ts - (c.paused_since or e.ts))
    c.state = c.paused_resume_to
    c.deadline = c.paused_deadline + away if c.paused_deadline is not None else None
    c.paused_resume_to = c.paused_since = c.paused_reason = c.paused_deadline = None
    effects: list[Effect] = [NotifyHr(kind="resumed", message="Buổi tiếp tục")]
    if c.state in _REDO_ON_RESUME:
        effects.append(_REDO_ON_RESUME[c.state]())
    elif c.state == S.in_phase:
        effects += answer.on_resume(c, e.ts) if c.cursor is not None else oa.on_rejoin(c)
    elif c.state in (S.in_qa, S.in_coding):
        effects += _resume(c, e, r, [])  # re-ask the pending line (I32)
    return effects


def _ticket(c: InterviewContext, e: TicketRaised, r: TimingRules) -> list[Effect]:
    """A blocking ticket in the session pauses it until resumed (SOW-05)."""
    notice = NotifyHr(kind="ticket", message=f"Ứng viên báo lỗi ({e.category})")
    if e.blocking and c.state in (S.precheck, *IN_SESSION):
        return [notice, *_pause(c, e.ts, f"ticket {e.ticket_id}: {e.category}")]
    return [notice]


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


def _speech_started(c: InterviewContext, e: SpeechStarted, r: TimingRules) -> list[Effect]:
    _expect(c, S.in_phase)
    return answer.on_speech_started(c, e.ts)


def _speech_fragment(c: InterviewContext, e: SpeechFragment, r: TimingRules) -> list[Effect]:
    _expect(c, S.in_phase)
    _append_turn(c, "candidate", e.text, e.ts_end)
    return answer.on_speech(c, e.text, e.ts_start, e.ts_end, r)


def _answer_done(c: InterviewContext, e: AnswerDone, r: TimingRules) -> list[Effect]:
    _expect(c, S.in_phase)
    return answer.on_answer_done(c, e.ts)


def _mic_silent(c: InterviewContext, e: MicSilent, r: TimingRules) -> list[Effect]:
    _expect(c, S.in_phase)
    return answer.on_mic_silent(c, e.ts)


def _followup_ready(c: InterviewContext, e: FollowupReady, r: TimingRules) -> list[Effect]:
    """SOW-13 P5: the follow-up LLM answered. A late or stale answer (the candidate dropped,
    the session paused, another question is open) is refused; a rejoin / resume then goes on
    with the next question."""
    _expect(c, S.in_phase)
    cur = c.cursor
    if cur is None or not cur.followup_pending or cur.followup_of != e.question_id:
        raise Rejected(f"no follow-up is awaited for {e.question_id!r}")
    return answer.on_followup_ready(c, e.text, e.ts)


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
    "code_snapshot": _snapshot,
    "code_run": _code_run,
    "signal_received": _signal,
    "episodes_detected": _episodes,
    "hr_decision": _hr,
    "hr_question_added": _hr_question,
    "evaluation_done": _evaluation_done,
    "review_submitted": _review_submitted,
    "agent_failed": _agent_failed,
    "speech_started": _speech_started,
    "speech_fragment": _speech_fragment,
    "answer_done": _answer_done,
    "mic_silent": _mic_silent,
    "resume": _resume_paused,
    "ticket_raised": _ticket,
    "followup_ready": _followup_ready,
}
