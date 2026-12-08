"""OA part: quiz, coding problems one by one, part submission, code snapshots / runs and judge results."""

from __future__ import annotations

import hashlib

from app.contracts import (
    CodeRun,
    CodeSnapshot,
    Effect,
    InterviewContext,
    JudgeRecord,
    JudgeResult,
    PartIntro,
    PartSubmitted,
    ProblemResult,
    QuizAnswered,
    RequestAgentTurn,
    RunResult,
    Say,
    SessionPhase,
    flatten_files,
)
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm.common import (
    _close_part,
    ENDED,
    _enter_observe,
    _enter_qa,
    _expect,
    _finish,
    grading_job,
    IN_SESSION,
    in_session_language,
    _issue_grading_job,
    is_v2,
    observe,
    phase_of,
    Rejected,
    S,
    _score_quiz,
    silent,
)


TIME_UP = "Hết giờ bài này rồi, mình đã lưu bài của bạn."  # #9, #18
TIME_UP_EN = "Time is up for this problem. I have saved your work."


def _enter_quiz(c: InterviewContext, at: float) -> list[Effect]:
    d = c.directive
    c.state, c.deadline, c.warned = S.in_quiz, at + d.quiz_minutes * 60, False
    if silent(c):  # oa: the quiz is on screen, nobody introduces it
        return []
    return [PartIntro(phase=SessionPhase.quiz, items=d.quiz_count, minutes=d.quiz_minutes)]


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


def _finish_quiz(c: InterviewContext, at: float, r: TimingRules, early: bool) -> list[Effect]:
    closed_at = _closed_at(c, at, early)
    c.quiz_result = _score_quiz(c, closed_at, early)
    _close_part(c, "quiz", None, "submitted" if early else "time_up", closed_at)
    if is_v2(c):  # only oa has a quiz: its coding follows, or the session ends
        return _enter_coding(c, at, r)
    return _enter_qa(c, at, r)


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
    effects: list[Effect] = [Say(text=in_session_language(c, TIME_UP, TIME_UP_EN))] if auto else []
    return effects + [RequestAgentTurn(trigger="problem_submitted")]


def _next_problem_or_finish(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    c.post_problem_open = False
    if c.problem_index + 1 < len(c.directive.problems):
        c.problem_index += 1
        return _start_problem(c, at, r)
    return _after_coding(c, at, r)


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


_JUDGE_STATES = IN_SESSION | {S.disconnected, S.awaiting_hr, S.failed, S.evaluating, S.completed}


def _judge_result(c: InterviewContext, e: JudgeResult, r: TimingRules) -> list[Effect]:
    """v2 (spec 5.1): keep the newest judge result of a problem that has closed. No effect, no webhook.

    The result must name the problem the session holds (id + version) and its ``code_sha256`` must match ``code``.
    A result that comes after the evidence was packed is graded again (spec 8.1): in ``completed`` by a regrade job
    (``judge_late``, its report goes out as ``report.updated``); in ``evaluating`` the pending job is replaced by one
    over the newer evidence, same trigger (no report is out yet). While ``evaluating`` still waits it is only stored.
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
    if c.state == S.completed:
        _issue_grading_job(c, e.ts, "judge_late")
    elif c.state == S.evaluating and (job := grading_job(c)) is not None:
        _issue_grading_job(c, e.ts, job.trigger)
    return []
