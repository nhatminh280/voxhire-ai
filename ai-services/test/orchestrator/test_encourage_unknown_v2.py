"""KL: the first "không biết" is encouraged once, through the real v2 Orchestrator (screening / ai).

Real runner + real policy (scripted fake LLM, never called here: the encouragement is a fixed line).
The spoken line, the logged moves and the evidence ``questions`` (``answer_record``) are checked.
"""

import json

from app.agents.interview_core.lines import ENCOURAGE_UNKNOWN, MOVE_ON_CHECK, QA_NUDGES, UNKNOWN_ACK
from app.contracts import CandidateJoined, CandidateSpoke, PrecheckResult, Tick
from app.orchestrator.adapters.live import scripted_live_interview
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.background.webhooks import answer_record, answers_finished
from app.orchestrator.fsm import planned_qa
from app.orchestrator.scenario import LiveInterviewSpec
from test.orchestrator.factories import RULES, V2_T0, run_turn_jobs_now, v2_ctx


def _runner():
    from app.orchestrator.store.runner import Runner as StoreRunner
    ports = mock_ports()
    ports.interview = scripted_live_interview(LiveInterviewSpec(turns=[], guards=[], prompt_version="v5"))
    return StoreRunner(ports, RULES)


def _send(runner, ctx, event):
    ctx, trace = runner.process(ctx, [event])
    return run_turn_jobs_now(runner, ctx, trace)[0]


def _to_qa(runner):
    ctx = v2_ctx()
    for e in (CandidateJoined(ts=V2_T0), PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)):
        ctx = _send(runner, ctx, e)
    assert [q.main_index for q in ctx.question_log] == [0]
    return ctx


def _agent_lines(ctx):
    return [t.content for t in ctx.transcript.turns if t.role == "agent"]


def _no_followups(ctx):
    """HR switched the follow-ups off (``follow_up.enabled = false`` becomes ``follow_up_max = 0``)."""
    ov = ctx.request.overrides
    qs = [q.model_copy(update={"follow_up_max": 0}) for q in ov.qa_questions]
    request = ctx.request.model_copy(update={"overrides": ov.model_copy(update={"qa_questions": qs})})
    return ctx.model_copy(update={"request": request})


def test_unknown_is_encouraged_then_a_short_attempt_is_a_normal_answer_on_the_same_question():
    runner = _runner()
    ctx = _no_followups(_to_qa(runner))  # follow-ups off: before KL this moved on at once
    mains = [q.text for q in planned_qa(ctx)]
    t = V2_T0 + 100
    ctx = _send(runner, ctx, CandidateSpoke(ts=t, text="em không biết ạ"))
    assert _agent_lines(ctx)[-1] == ENCOURAGE_UNKNOWN[0]  # spoken, fixed line, no LLM
    log = ctx.question_log[-1]
    assert log.move == "encourage_unknown" and log.main_index is None and log.trigger == "qa_answer"
    assert answers_finished(ctx) == 0  # still question 0
    ctx = _send(runner, ctx, CandidateSpoke(ts=t + 10, text="chắc là dùng cache ạ"))  # fewer than 12 words
    log = ctx.question_log[-1]
    assert log.main_index == 1 and log.move not in ("no_answer", "admits_unknown", "answer_reask")
    assert not _agent_lines(ctx)[-1].startswith(UNKNOWN_ACK) and _agent_lines(ctx)[-1].endswith(mains[1])
    assert [q.move for q in ctx.question_log].count("encourage_unknown") == 1
    # evidence: question 0 owns both answers, the encouragement is no follow-up and no text leaks
    assert answers_finished(ctx) == 1
    record = answer_record(ctx, 0)
    assert record["question_id"] == "q1" and record["follow_ups"] == []
    assert record["answer_start_s"] == 100.0 and record["answer_end_s"] == 110.0
    assert ENCOURAGE_UNKNOWN[0] not in json.dumps(record)


def test_with_followups_on_the_attempt_after_the_encouragement_goes_to_the_model_on_the_same_question():
    runner = _runner()
    ctx = _to_qa(runner)  # follow_up_max 2
    t = V2_T0 + 100
    ctx = _send(runner, ctx, CandidateSpoke(ts=t, text="em không biết ạ"))
    ctx = _send(runner, ctx, CandidateSpoke(ts=t + 10, text="chắc là dùng cache ạ"))
    moves = [q.move for q in ctx.question_log]
    assert moves[-2:] == ["encourage_unknown", "clarify"] and ctx.question_log[-1].main_index is None
    ctx = _send(runner, ctx, CandidateSpoke(ts=t + 20, text="em thấy cache giúp giảm số lần đọc đĩa"))
    ctx = _send(runner, ctx, CandidateSpoke(ts=t + 30, text="và có thể thêm index cho cột lọc"))
    assert answers_finished(ctx) == 1 and ctx.question_log[-1].main_index == 1  # two follow-ups, then the next main
    record = answer_record(ctx, 0)
    assert record["question_id"] == "q1" and len(record["follow_ups"]) == 2  # the encouragement is not one
    assert ENCOURAGE_UNKNOWN[0] not in json.dumps(record)


def test_second_unknown_moves_on_and_the_evidence_attributes_both_answers_to_question_one():
    runner = _runner()
    ctx = _to_qa(runner)
    t = V2_T0 + 100
    ctx = _send(runner, ctx, CandidateSpoke(ts=t, text="em không biết ạ"))
    ctx = _send(runner, ctx, CandidateSpoke(ts=t + 10, text="em vẫn không biết ạ"))
    log = ctx.question_log[-1]
    assert log.move == "admits_unknown" and log.main_index == 1
    assert _agent_lines(ctx)[-1] == UNKNOWN_ACK + planned_qa(ctx)[1].text
    assert answers_finished(ctx) == 1
    record = answer_record(ctx, 0)
    assert record["question_id"] == "q1" and record["follow_ups"] == []
    assert record["answer_start_s"] == 100.0 and record["answer_end_s"] == 110.0


def test_silence_after_the_encouragement_moves_on_at_the_first_tick_without_a_nudge():
    runner = _runner()
    ctx = _to_qa(runner)
    t = V2_T0 + 100
    ctx = _send(runner, ctx, CandidateSpoke(ts=t, text="em không biết ạ"))
    assert ctx.silence_due is not None
    ctx = _send(runner, ctx, Tick(ts=ctx.silence_due + 1))
    moves = [q.move for q in ctx.question_log]
    assert moves[-1] == "admits_unknown" and "nudge" not in moves
    assert ctx.question_log[-1].main_index == 1 and ctx.question_log[-1].trigger == "qa_silence"
    assert _agent_lines(ctx)[-1] == UNKNOWN_ACK + planned_qa(ctx)[1].text


# --- A1 / C1 (design 26/11): "chưa dùng" is an answer; silence gets the normal ladder with follow-ups off ---------

def test_no_experience_with_followups_off_moves_on_at_once_without_a_reask():
    runner = _runner()
    ctx = _no_followups(_to_qa(runner))
    mains = [q.text for q in planned_qa(ctx)]
    ctx = _send(runner, ctx, CandidateSpoke(ts=V2_T0 + 100, text="Em chưa dùng"))
    log = ctx.question_log[-1]
    assert log.move == "admits_unknown" and log.main_index == 1
    assert _agent_lines(ctx)[-1] == UNKNOWN_ACK + mains[1]
    assert "answer_reask" not in [q.move for q in ctx.question_log]
    assert answers_finished(ctx) == 1


def test_silence_with_followups_off_is_nudged_before_any_move_on():
    runner = _runner()
    ctx = _no_followups(_to_qa(runner))
    mains = [q.text for q in planned_qa(ctx)]
    assert ctx.silence_due is not None
    ctx = _send(runner, ctx, Tick(ts=ctx.silence_due + 1))
    log = ctx.question_log[-1]
    assert log.move == "nudge" and log.main_index is None and log.trigger == "qa_silence"
    assert _agent_lines(ctx)[-1] == QA_NUDGES[0]
    assert answers_finished(ctx) == 0  # still question 0
    ctx = _send(runner, ctx, Tick(ts=ctx.silence_due + 1))  # still silent: the check, then the move-on
    assert ctx.question_log[-1].move in ("move_on_check", "audio_check") and ctx.question_log[-1].main_index is None
    ctx = _send(runner, ctx, Tick(ts=ctx.silence_due + 1))
    assert ctx.question_log[-1].main_index == 1 and _agent_lines(ctx)[-1].endswith(mains[1])
