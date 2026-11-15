"""HR reschedules a snapshot session that already started (SOW-08, task 3.13).

At the new time it continues where it stopped: the answers so far are kept,
the current question is read again, an OA phase keeps the time it had left.
"""

from app.contracts import (
    AgentFailed,
    AnswerDone,
    CandidateJoined,
    CandidateLeft,
    HrChoice,
    HrDecision,
    InterviewState,
    PrecheckResult,
)
from app.orchestrator.fsm import transition
from test.orchestrator import test_fsm_answer_capture as ai
from test.orchestrator import test_fsm_oa as oa
from test.orchestrator.factories import RULES

S = InterviewState
LATER = 10 * 86_400.0  # a new time, days later


def _resched(ctx, at, when):
    return transition(ctx, HrDecision(ts=at, choice=HrChoice.reschedule, actor="hr-1",
                                      new_scheduled_at=when), RULES)


def _ai_paused_on_q2():
    ctx, _ = ai.started()
    ctx, _ = ai.speak(ctx, "Câu một", ai.START + 10)
    ctx, _ = ai._step(ctx, AnswerDone(ts=ai.START + 20))  # Q1 saved, Q2 read
    return ai._step(ctx, AgentFailed(ts=ai.START + 30, agent="tts", error="down"))[0]


def test_an_ai_led_session_continues_at_the_same_question_at_the_new_time():
    ctx = _ai_paused_on_q2()
    st = _resched(ctx, ai.START + 60, ai.START + LATER)
    assert st.rejected is None, st.rejected
    ctx = st.ctx
    assert ctx.state == S.scheduled and ctx.resume_phase
    assert ctx.deadline == ai.START + LATER + RULES.late_window_s  # a no-show notice only
    assert [e.type for e in st.effects] == ["notify_hr"]
    ctx, _ = ai._step(ctx, CandidateJoined(ts=ai.START + LATER))
    ctx, fx = ai._step(ctx, PrecheckResult(ts=ai.START + LATER + 30, passed=True, consent=True))
    assert ctx.state == S.in_phase and not ctx.resume_phase
    assert ai.say_ids(fx) == ["rejoin"]
    assert [e["text"] for e in fx if e["type"] == "play_question"] == ["Q2?"]


def test_a_dropped_ai_led_session_can_be_moved_and_moved_again():
    ctx, _ = ai.started()
    ctx, _ = ai._step(ctx, CandidateLeft(ts=ai.START + 40))
    ctx = _resched(ctx, ai.START + 100, ai.START + LATER).ctx
    st = _resched(ctx, ai.START + 200, ai.START + 2 * LATER)  # before the candidate came back
    assert st.rejected is None, st.rejected
    assert st.ctx.request.scheduled_at == ai.START + 2 * LATER and st.ctx.resume_phase


def test_an_oa_phase_keeps_the_time_it_had_left():
    ctx, _ = oa.started()  # quiz: 10' from START
    ctx, _ = oa._step(ctx, AgentFailed(ts=oa.START + 240, agent="proctor", error="x"))  # 6' left
    ctx = _resched(ctx, oa.START + 900, oa.START + LATER).ctx
    ctx, _ = oa._step(ctx, CandidateJoined(ts=oa.START + LATER))
    t = oa.START + LATER + 50
    ctx, fx = oa._step(ctx, PrecheckResult(ts=t, passed=True, consent=True))
    assert ctx.state == S.in_phase and ctx.phase_index == 0
    assert fx == [{"type": "phase_started", "phase_id": "quiz", "kind": "quiz",
                   "deadline": t + 360, "problem_refs": []}]


def test_an_oa_phase_whose_time_ran_out_while_away_is_submitted_at_the_new_start():
    ctx, _ = oa.started()
    ctx, _ = oa._step(ctx, CandidateLeft(ts=oa.START + 100))  # the timer keeps running (D13)
    ctx = _resched(ctx, oa.START + 700, oa.START + LATER).ctx  # 10' had passed: nothing left
    ctx, _ = oa._step(ctx, CandidateJoined(ts=oa.START + LATER))
    ctx, fx = oa._step(ctx, PrecheckResult(ts=oa.START + LATER + 5, passed=True, consent=True))
    assert ctx.phase_results[0].auto_submitted and ctx.phase_index == 1
    assert fx[0]["phase_id"] == "code"


def test_a_running_session_is_not_moved():
    ctx, _ = ai.started()  # in_phase, the candidate is answering
    st = _resched(ctx, ai.START + 30, ai.START + LATER)
    assert st.rejected and "paused or disconnected" in st.rejected
    assert st.ctx.state == S.in_phase
