"""Helpers shared by more than one phase of the interview state machine.

Imports no other fragment of the package: a function lands here when two or more fragments
need it, which keeps the fragment imports acyclic."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from app.contracts import (
    AsrLogEntry,
    CandidateMic,
    CandidateRejoined,
    CandidateSpoke,
    ClosedPart,
    CodingMode,
    Effect,
    EndReason,
    Event,
    GuardResult,
    InterviewContext,
    InterviewState,
    InterviewerSpoke,
    NotifyHr,
    PartIntro,
    QA_SIDE_MOVES,
    QaQuestion,
    QuestionLog,
    QuestionSource,
    QuizResult,
    RequestAgentTurn,
    RunEvaluation,
    Say,
    SessionMode,
    SessionPhase,
    SessionType,
    SlowJob,
    TranscriptTurn,
    TurnPart,
)
from app.orchestrator.config import TimingRules
from app.orchestrator.utterance import is_unclear


S = InterviewState
IN_SESSION = frozenset({S.in_quiz, S.in_qa, S.in_coding, S.in_closing})
PRE_SESSION = frozenset({S.created, S.planned, S.assigned, S.scheduled})
ENDED = frozenset({S.completed, S.failed, S.canceled})

CODING_SIDE_TRIGGERS = frozenset({"coding_silence", "coding_speech"})  # coding side lines, not the pending question

THANKS = "Cảm ơn bạn đã tham gia buổi phỏng vấn. Buổi phỏng vấn đến đây là kết thúc."  # #16
THANKS_EN = "Thank you for taking part in the interview. This is the end of the interview."

_HR_SKILL = "HR"  # skill label of an HR question with no competency (the CV lookup falls back)


# ---------------------------------------------------------------------------
# v2 sessions (a context with a ``spec``): which parts run depends on session_type / mode
# ---------------------------------------------------------------------------


def is_v2(c: InterviewContext) -> bool:
    """A session created by the v2 body; every v1 session has no ``spec``."""
    return c.spec is not None


def observe(c: InterviewContext) -> bool:
    """quan_sat: a human interviewer runs the conversation, the AI only listens."""
    return c.spec is not None and c.spec.mode == SessionMode.quan_sat


def in_session_language(c: InterviewContext, vi: str, en: str) -> str:
    """A fixed line the FSM speaks, in the session language: everything the candidate hears is in the case
    language (R2). A v1 session (no spec) is Vietnamese."""
    return en if c.spec is not None and c.spec.language == "en" else vi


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


class PartlyRejected(Exception):
    """Raised by a handler that applied its event but refused a part of it (a ``review_submitted`` naming a mark the
    session does not have). The context keeps what the handler did and ``effects`` are kept; the reason (counts only,
    never a value) goes to the call's ``rejected`` list."""

    def __init__(self, reason: str, effects: list[Effect]) -> None:
        super().__init__(reason)
        self.effects = effects


Handler = Callable[[InterviewContext, Event, TimingRules], list[Effect]]


STALE_JOB = "stale job"  # why a result whose job is no longer pending is refused


def _take_job(c: InterviewContext, job_id: str) -> None:
    """v2: the result of job ``job_id`` applies only while that job is pending; it leaves the list here."""
    for i, job in enumerate(c.pending_jobs):
        if job.job_id == job_id:
            del c.pending_jobs[i]
            return
    raise Rejected(STALE_JOB)


def _forget_answered_job(c: InterviewContext, e: Event) -> None:
    """v2: a result of a pending job refused for another reason still answered it (as an inline reply would be
    dropped): the job leaves the list, so it is never taken for lost."""
    if e.type in ("agent_turn", "agent_failed") and e.job_id is not None:
        c.pending_jobs[:] = [j for j in c.pending_jobs if j.job_id != e.job_id]


def set_turn_job(c: InterviewContext, job: SlowJob | None) -> None:
    """v2: at most one ``agent_turn`` job is pending. ``job`` takes the place of the pending one (``None``: none
    is left); jobs of other kinds stay."""
    c.pending_jobs[:] = [j for j in c.pending_jobs if j.kind != "agent_turn"] + ([job] if job is not None else [])


STALE_EVIDENCE = "stale evidence"  # why a grading result over an older evidence version than its job's is refused

# Why a grading job was issued: the first report, or a regrade of one (a late judge result, HR's rescore). The grading
# queue gives the first report priority; the report webhook names the regrade's cause.
GRADING_TRIGGERS = ("first", "judge_late", "rescore")


def grading_job(c: InterviewContext) -> SlowJob | None:
    """v2: the pending grading (``evaluation``) job, if any; there is at most one."""
    return next((j for j in c.pending_jobs if j.kind == "evaluation"), None)


def _issue_grading_job(c: InterviewContext, at: float, trigger: str) -> SlowJob:
    """v2: pack the evidence again (``evidence_version`` + 1) and record one grading job over it (spec 8.1). It takes
    the place of a pending one, whose result is then stale: the newest evidence is what gets graded."""
    c.evidence_version += 1
    c.job_seq += 1
    job = SlowJob(job_id=f"{c.interview_id}:j{c.job_seq}", kind="evaluation", trigger=trigger,
                  evidence_version=c.evidence_version, issued_at=at)
    c.pending_jobs[:] = [j for j in c.pending_jobs if j.kind != "evaluation"] + [job]
    return job


def _drop_moved_turn_jobs(c: InterviewContext, start: tuple[InterviewState, int]) -> None:
    """v2: a pending AI turn was asked for the part / item the session has left (time up, left, ended): its
    reply would answer a moment that is gone, so the job is dropped and its result refused as stale."""
    if c.pending_jobs and (c.state, c.problem_index) != start:
        set_turn_job(c, None)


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


def _minutes(seconds: float) -> str:
    """Seconds from config as minutes for messages, e.g. 300 → '5'."""
    return f"{seconds / 60:g}"


def _expect(c: InterviewContext, *states: InterviewState) -> None:
    if c.state not in states:
        allowed = ", ".join(s.value for s in sorted(states, key=list(InterviewState).index))
        raise Rejected(f"'{c.state.value}' does not accept this event (allowed in: {allowed})")


def _append_turn(c: InterviewContext, role: str, text: str, ts: float, name: str | None = None,
                 parts: list[TurnPart] | None = None, started_at: float | None = None) -> int:
    c.transcript.turns.append(TranscriptTurn(role=role, content=text, ts=ts, phase=phase_of(c), name=name,
                                             parts=list(parts or []), started_at=started_at))
    return len(c.transcript.turns) - 1


def _speech_start(c: InterviewContext, e: CandidateSpoke, before: int | None = None) -> float | None:
    """When the candidate began speaking the turn ``e`` carries: ``e.ts - e.speech_s`` (the worker sends a duration, so
    the two machines' clocks never meet), never earlier than the AI line just before it (a wild VAD time must not put
    the answer ahead of the question) and never later than ``e.ts``. ``before``: only the turns ahead of that index
    count as "before it" (a merge, whose turn is already in the transcript). None when the worker sent no duration."""
    if e.speech_s is None:
        return None
    turns = c.transcript.turns if before is None else c.transcript.turns[:before]
    asked = next((t.ts for t in reversed(turns) if t.role == "agent" and t.ts is not None), None)
    start = e.ts - e.speech_s
    return min(e.ts, start if asked is None else max(start, asked))


def _pauses_while_away(c: InterviewContext) -> bool:
    """Does the clock of the part the candidate left stop while they are away?

    The Q&A clock does, grace included (R5, Claude chọn); so does the quan_sat cap in any of its parts (spec 3.4).
    The oa clocks keep running (spec 3.2). While ``disconnected`` / ``awaiting_hr`` the part is ``resume_to``.
    """
    part = c.resume_to if c.state in (S.disconnected, S.awaiting_hr) else c.state
    return part == S.in_qa or observe(c)


# ---------------------------------------------------------------------------
# Re-ask: what a rejoin / the mic coming back says again (``_resume`` and the helpers that find the open line)
# ---------------------------------------------------------------------------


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
        # answer_reask is a side line for counting, but it holds the pending question: a rejoin re-asks it.
        # encourage_unknown (KL) is a plain side line: a rejoin skips it and re-asks the line before it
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


# ---------------------------------------------------------------------------
# Parts: enter / close / finish (shared by the OA, AI and quan_sat fragments)
# ---------------------------------------------------------------------------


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


def _log_asr(c: InterviewContext, e: CandidateSpoke | InterviewerSpoke) -> None:
    """File the raw STT segments of ``e`` under the candidate turn it just joined (the last one); a merge adds
    one more entry under the same turn, nothing older is rewritten (Claude chọn)."""
    if e.asr:
        c.asr_log.append(AsrLogEntry(turn_index=len(c.transcript.turns) - 1, ts=e.ts, segments=e.asr))


def _evaluation_effects(c: InterviewContext) -> list[Effect]:
    """What starts the evaluation. v1: the Inspector runs in the step. v2: none; ``evaluating`` waits for the last
    evidence (``evidence_due``), then a grading job is recorded (spec 8.1)."""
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
    if is_v2(c):
        c.ended_at = at
    if reason is not None:
        c.end_reason = reason
    line = in_session_language(c, THANKS, THANKS_EN)
    thanks: list[Effect] = [] if silent(c) else [Say(text=line)]  # thanks at the very end (#16)
    return thanks + _evaluation_effects(c)


def _cancel(c: InterviewContext, reason: EndReason, message: str) -> list[Effect]:
    c.state, c.end_reason, c.deadline = S.canceled, reason, None
    return [NotifyHr(kind="canceled", message=message)]
