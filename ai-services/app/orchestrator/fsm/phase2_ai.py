"""AI interview part (Q&A, closing): candidate / agent turns, silence and mic nudges, HR live questions.

``_enter_qa`` / ``_enter_observe`` (entering the Q&A part) live in ``common.py``, not here: the OA fragment's ``_finish_quiz`` and
the lifecycle's ``_enter_first_part`` need them too, and this fragment imports ``phase1_oa`` (for ``_enter_coding``),
so keeping them here would make the fragment imports cyclic."""

from __future__ import annotations

from app.contracts import (
    AgentSpoke,
    AgentTurn,
    CandidateMic,
    CandidateSpoke,
    Effect,
    HrLiveQuestion,
    HrQuestionAdded,
    InterviewContext,
    InterviewState,
    QuestionLog,
    ReplyRetracted,
    RequestAgentTurn,
    Say,
    SessionPhase,
    TurnPart,
)
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm.common import (
    _append_turn,
    _speech_start,
    _expect,
    _finish,
    IN_SESSION,
    in_session_language,
    is_v2,
    _log_asr,
    NON_FOLLOW_UP_MOVES,
    observe,
    phase_of,
    planned_qa,
    Rejected,
    required_left,
    _resume,
    S,
    _side_turns,
    silent,
    _take_job,
)
from app.orchestrator.fsm.phase1_oa import _enter_coding, _next_problem_or_finish
from app.orchestrator.utterance import is_unclear


QA_TRIGGERS = frozenset({"qa_start", "qa_answer", "qa_silence"})
CODING_TRIGGERS = frozenset(
    {"problem_start", "code_run", "problem_submitted", "coding_speech", "coding_silence"})
# S4: the trigger of the agent line that answers a candidate turn, per state (a merge may retract it)
REPLY_TRIGGERS = {S.in_qa: frozenset({"qa_answer"}), S.in_coding: frozenset({"coding_speech"}),
                  S.in_closing: frozenset({"closing_answer"})}  # M8: not closing_start (the invitation)

QA_OPENING_TRIGGERS = frozenset({"qa_start", "qa_answer"})  # a silent reply here means no question is left
CLOSING_TRIGGERS = frozenset({"closing_start", "closing_answer"})  # structure v2: the candidate asks
# "No more questions" in the closing part (Vietnamese + English, lower-case, accents kept). A
# phrase must say it outright ("không ạ" alone ends many real questions: "...remote không ạ?"),
# and a bare "no" only counts as the WHOLE utterance.
_DONE_ASKING = ("không có câu hỏi", "không còn câu hỏi", "hết câu hỏi", "không có thắc mắc",
                "không còn thắc mắc", "no more questions", "no questions", "that's all", "nothing else",
                "don't have any questions", "don't have any more questions", "do not have any questions",
                "do not have any more questions")
# English replies that only mean "done" as the WHOLE utterance ("I'm good at Python, ..." is not one), with an
# optional "no"/"nope" before and "thanks"/"thank you" after: "No, I'm good, thanks." / "That's it, thank you."
_DONE_SHORT_EN = frozenset(
    f"{pre}{core}{post}"
    for pre in ("", "no ", "nope ")
    for core in ("i'm good", "i'm all set", "that's it")
    for post in ("", " thanks", " thank you", " thank you so much", " thanks a lot")
)
_DONE_SHORT = frozenset({"không", "dạ không", "không ạ", "dạ không ạ", "không có", "dạ không có",
                         "dạ không có ạ", "không có ạ", "hết rồi", "dạ hết rồi", "hết rồi ạ", "no",
                         "no thanks", "no thank you", "nope"}) | _DONE_SHORT_EN

MIC_OFF = "Hình như micro của bạn đang tắt, bạn bật lên giúp mình nhé."  # S2 (user's wording)
MIC_OFF_EN = "It looks like your microphone is off. Could you turn it on for me?"

MIC_BACK = "Micro của bạn bật lại rồi, mình nhắc lại câu hỏi nhé."  # S2 (user's wording)
MIC_BACK_EN = "Your microphone is back on. Let me repeat the question."

MAX_HR_LIVE_QUESTIONS = 5  # per attempt (Claude chọn): HR adds a few, the plan stays the backbone

_BEFORE_QA = frozenset({S.created, S.planned, S.assigned, S.scheduled, S.precheck, S.in_quiz})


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
    return [Say(text=in_session_language(c, MIC_OFF, MIC_OFF_EN))]


def _key(text: str) -> str:
    return " ".join(text.casefold().split())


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
        back = Say(text=in_session_language(c, MIC_BACK, MIC_BACK_EN))
        return [back] + _resume(c, e, r, [], trigger="mic_back")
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
    if turns[last].parts or e.parts:  # pieces stay in order; a side without pieces is one piece nobody can revise
        turns[last].parts = (turns[last].parts or [TurnPart(ref=None, text=turns[last].content)]) \
            + (e.parts or [TurnPart(ref=None, text=e.text)])
    turns[last].content += " " + e.text
    # the turn began with its FIRST part: the earliest start stays. A turn the worker gave no start began no later than
    # its own time (before this restamp), which bounds the continuation's start
    new = _speech_start(c, e, before=last)
    if new is not None and turns[last].started_at is None and turns[last].ts is not None:
        new = min(new, turns[last].ts)
    known = [x for x in (turns[last].started_at, new) if x is not None]
    turns[last].started_at = min(known) if known else None
    turns[last].ts = e.ts
    return n


def _spoke(c: InterviewContext, e: CandidateSpoke, r: TimingRules) -> list[Effect]:
    _expect(c, S.in_qa, S.in_coding, S.in_closing)
    if silent(c):
        if not observe(c):
            raise Rejected("an oa session has no conversation")
        # quan_sat: only the transcript, nobody answers
        _append_turn(c, "candidate", e.text, e.ts, parts=e.parts, started_at=_speech_start(c, e))
        _log_asr(c, e)
        c.last_candidate_at = e.ts
        return []
    if c.state == S.in_closing:
        retracted = _merge_into_last(c, e) if e.merge else None  # M8: one question in fragments, one answer
        if retracted is None:
            _append_turn(c, "candidate", e.text, e.ts, parts=e.parts, started_at=_speech_start(c, e))
        _log_asr(c, e)
        c.last_candidate_at, c.silence_due = e.ts, None
        head: list[Effect] = [ReplyRetracted(lines=retracted)] if retracted else []
        if is_done_asking(c.transcript.turns[-1].content):
            return head + _finish(c, e.ts)
        return head + [RequestAgentTurn(trigger="closing_answer")]
    answers_review = c.post_problem_open and _review_asked(c)  # checked before this turn is added
    retracted = _merge_into_last(c, e) if e.merge else None
    if retracted is None:
        _append_turn(c, "candidate", e.text, e.ts, parts=e.parts, started_at=_speech_start(c, e))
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
    if e.job_id is not None:
        _take_job(c, e.job_id)  # v2: a reply to a job no longer pending is stale; then the rules below as inline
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


def _review_asked(c: InterviewContext) -> bool:
    """The agent has asked the review question of the item just submitted (I14.6)."""
    turns = c.transcript.turns
    return bool(turns) and turns[-1].role == "agent" and turns[-1].ts >= c.problem_results[-1].submitted_at


def is_done_asking(text: str) -> bool:
    """Closing part: the candidate says they have no (more) questions."""
    low = " ".join(text.lower().replace("\u2019", "'").replace(",", " ").replace(".", " ").replace("!", " ").split())
    if "?" in low:
        return False  # still asking something
    return low in _DONE_SHORT or any(p in low for p in _DONE_ASKING)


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
