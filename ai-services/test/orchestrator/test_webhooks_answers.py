"""session.answer_recorded (spec 5.3): ids and times of a finished main question, never candidate or question text."""

import json

from app.contracts import (
    AsrLogEntry,
    AsrSegment,
    CandidateJoined,
    CandidateLeft,
    GuardResult,
    HrLiveQuestion,
    PrecheckResult,
    ProctorCheckpoint,
    QuestionLog,
    QuestionSource,
    SessionPhase,
    Tick,
    TranscriptTurn,
    Variant,
)
from app.orchestrator.background.webhooks import answer_record, answers_finished, build_webhooks
from test.orchestrator.factories import RULES, apply, S, V2_T0, make_spec, run_event, v2_apply, v2_ctx

SID = "s-screening"
JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)
CAND_TEXT = "Toi tung toi uu index cho bang don hang, mat khau la hunter2"
KEYS = {"question_id", "source", "asked_at_s", "answer_start_s", "answer_end_s", "follow_ups"}


def _qa_ctx(**over):
    """A screening/ai context in ``in_qa`` with an empty transcript (real transitions up to there)."""
    return v2_apply(v2_ctx(), JOIN, PRECHECK).model_copy(deep=True, update=over)


def _agent(ctx, text, at, *, main=None, move="", trigger="qa_answer"):
    """Append an AI turn (and its question-log entry) ``at`` seconds after ``V2_T0``; returns its turn index."""
    ctx.transcript.turns.append(TranscriptTurn(role="agent", content=text, ts=V2_T0 + at, phase=SessionPhase.qa))
    idx = len(ctx.transcript.turns) - 1
    ctx.question_log.append(QuestionLog(
        interview_id=ctx.interview_id, variant=Variant.V3, phase=SessionPhase.qa, turn_index=idx, ts=V2_T0 + at,
        trigger=trigger, text=text, source=QuestionSource.prewritten if main is not None else QuestionSource.generated,
        move=move, guard=GuardResult.not_applicable, main_index=main))
    return idx


def _cand(ctx, text, at, *, role="candidate", name=None):
    ctx.transcript.turns.append(TranscriptTurn(role=role, content=text, ts=V2_T0 + at, phase=SessionPhase.qa,
                                               name=name))
    return len(ctx.transcript.turns) - 1


def _answers(before, after, *, start_seq=0):
    hooks = build_webhooks(before, after, [], start_seq=start_seq, ts=V2_T0 + 999)
    return [h for h in hooks if h["type"] == "session.answer_recorded"], hooks


def test_answer_recorded_when_the_next_main_question_is_asked():
    before = _qa_ctx()
    _agent(before, "Cau hoi 1 la gi?", 10, main=0)
    _cand(before, CAND_TEXT, 15)
    _cand(before, "them nua", 22)
    assert answers_finished(before) == 0
    after = before.model_copy(deep=True)
    _agent(after, "Cau hoi 2 la gi?", 30, main=1)
    assert answers_finished(after) == 1
    hooks, everything = _answers(before, after, start_seq=4)
    assert len(hooks) == 1
    assert [h["seq"] for h in everything] == list(range(5, 5 + len(everything)))  # a progress hook may precede it
    assert hooks[0]["event_id"] == f"{SID}:{hooks[0]['seq']}" and hooks[0]["session_id"] == SID
    assert hooks[0]["data"] == {"question_id": "q1", "source": "hr", "asked_at_s": 10.0, "answer_start_s": 15.0,
                                "answer_end_s": 22.0, "follow_ups": []}


def test_last_answer_recorded_when_qa_ends():
    before = _qa_ctx()
    _agent(before, "Cau hoi 1?", 10, main=0)
    _cand(before, "tra loi 1", 15)
    _agent(before, "Cau hoi 2?", 30, main=1)
    _cand(before, "tra loi 2", 40)
    assert answers_finished(before) == 1
    for nxt in (S.in_closing, S.evaluating, S.in_coding):
        after = before.model_copy(deep=True, update={"state": nxt})
        assert answers_finished(after) == 2
        hooks, _ = _answers(before, after)
        assert [h["data"]["question_id"] for h in hooks] == ["q2"]
        assert hooks[0]["data"]["answer_start_s"] == 40.0 and hooks[0]["data"]["answer_end_s"] == 40.0


def test_no_answer_recorded_while_disconnected_mid_qa():
    before = _qa_ctx()
    _agent(before, "Cau hoi 1?", 10, main=0)
    _cand(before, "tra loi 1", 15)
    _agent(before, "Cau hoi 2?", 30, main=1)
    left = run_event(before, CandidateLeft(ts=V2_T0 + 100))[0]
    assert left.state == S.disconnected and left.resume_to == S.in_qa and answers_finished(left) == 1
    awaiting = run_event(left, Tick(ts=V2_T0 + 100 + RULES.rejoin_window_s))[0]
    assert awaiting.state == S.awaiting_hr and awaiting.resume_to == S.in_qa and answers_finished(awaiting) == 1
    for after in (left, awaiting):
        hooks, _ = _answers(before, after)
        assert hooks == []
    # a disconnect from a later part does not hold the answer back: the Q&A part is over
    coding = before.model_copy(deep=True, update={"state": S.disconnected, "resume_to": S.in_coding})
    assert answers_finished(coding) == 2


def test_follow_ups_and_times_relative_to_t0():
    before = _qa_ctx(t0=V2_T0 - 30)  # the room's proctor_t0 is 30 s before the join: times count from it
    _agent(before, "Cau hoi 1?", 10, main=0)
    _cand(before, "phan mot", 15)
    _agent(before, "Ban noi ro hon duoc khong?", 21.04, move="probe")
    _agent(before, "Ban con o do khong?", 24, move="nudge", trigger="qa_silence")  # a side line: not a follow-up
    _cand(before, "phan hai", 28.26)
    _cand(before, "Xin chao", 29, role="interviewer", name="Anh A")  # not a candidate answer
    after = before.model_copy(deep=True)
    _agent(after, "Cau hoi 2?", 40, main=1)
    record = answer_record(after, 0)
    assert record == {"question_id": "q1", "source": "hr", "asked_at_s": 40.0, "answer_start_s": 45.0,
                      "answer_end_s": 58.3, "follow_ups": [{"text": "Ban noi ro hon duoc khong?",
                                                            "asked_at_s": 51.0}]}
    hooks, _ = _answers(before, after)
    assert [h["data"] for h in hooks] == [record]


def test_first_asr_fragment_time_is_the_answer_start_when_present():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    i = _cand(ctx, "doan mot doan hai", 30)  # two fragments merged into one turn, restamped to the last (S4)
    ctx.asr_log.append(AsrLogEntry(turn_index=i, ts=V2_T0 + 16.34, segments=[AsrSegment(raw="doan mot")]))
    ctx.asr_log.append(AsrLogEntry(turn_index=i, ts=V2_T0 + 30, segments=[AsrSegment(raw="doan hai")]))
    _agent(ctx, "Cau hoi 2?", 40, main=1)
    record = answer_record(ctx, 0)
    assert record["answer_start_s"] == 16.3 and record["answer_end_s"] == 30.0


def test_hr_live_question_has_its_own_id_and_source():
    ctx = _qa_ctx()
    ctx.hr_questions.append(HrLiveQuestion(id="live-7", text="Cau hoi them cua HR?", phase=SessionPhase.qa,
                                           added_at=V2_T0 + 5))
    ctx.hr_questions.append(HrLiveQuestion(id="live-8", text="Cau hoi cho phan dong", phase=SessionPhase.closing,
                                           added_at=V2_T0 + 6))  # not a Q&A question: never in the plan
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    _agent(ctx, "Cau hoi 2?", 20, main=1)
    _agent(ctx, "Cau hoi them cua HR?", 30, main=2)
    _cand(ctx, "tra loi cau them", 35)
    assert answer_record(ctx, 1)["question_id"] == "q2" and answer_record(ctx, 1)["source"] == "hr"
    live = answer_record(ctx, 2)
    assert live["question_id"] == "live-7" and live["source"] == "hr_live"
    assert live["asked_at_s"] == 30.0 and live["answer_start_s"] == 35.0
    done = ctx.model_copy(update={"state": S.in_closing})
    assert [h["data"]["question_id"] for h in _answers(ctx, done)[0]] == ["live-7"]


def test_answer_with_no_candidate_turn_has_null_times():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    _agent(ctx, "Cau hoi 2?", 30, main=1)
    record = answer_record(ctx, 0)
    assert record["answer_start_s"] is None and record["answer_end_s"] is None and record["asked_at_s"] == 10.0


def test_quan_sat_oa_and_v1_have_no_answer_recorded():
    human = v2_apply(v2_ctx(make_spec("human")), JOIN, PRECHECK).model_copy(deep=True)
    assert human.state == S.in_qa
    _agent(human, "Cau hoi 1?", 10, main=0)
    _agent(human, "Cau hoi 2?", 30, main=1)
    ended = human.model_copy(update={"state": S.evaluating})
    assert answers_finished(human) == 0 and answers_finished(ended) == 0 and _answers(human, ended)[0] == []
    oa = v2_apply(v2_ctx(make_spec("oa")), JOIN, PRECHECK)
    assert answers_finished(oa) == 0 and _answers(oa, oa.model_copy(update={"state": S.evaluating}))[0] == []
    v1 = run_event(v2_ctx(), JOIN)[0].model_copy(update={"spec": None})
    assert answers_finished(v1) == 0 and build_webhooks(v1, v1, [], start_seq=0, ts=V2_T0) == []


def test_answer_record_has_no_candidate_text():
    before = _qa_ctx()
    _agent(before, "Cau hoi 1 la gi?", 10, main=0)
    _cand(before, CAND_TEXT, 15)
    after = before.model_copy(deep=True)
    _agent(after, "Cau hoi 2 la gi?", 30, main=1)
    hooks, _ = _answers(before, after)
    assert set(hooks[0]["data"]) == KEYS  # exact key set: no text field can sneak in
    raw = json.dumps(hooks)
    for secret in (CAND_TEXT, "hunter2", "toi uu index", "Cau hoi 1 la gi?", "Cau hoi 1: ban da xu ly"):
        assert secret not in raw


def test_order_within_a_step_is_part_closed_then_answer_recorded_then_checkpoint():
    from app.contracts import ClosedPart
    before = _qa_ctx()
    _agent(before, "Cau hoi 1?", 10, main=0)
    _cand(before, "tra loi 1", 15)
    after = before.model_copy(deep=True)
    _agent(after, "Cau hoi 2?", 30, main=1)
    after.closed_parts.append(ClosedPart(part="quiz", problem_index=None, reason="time_up", closed_at=V2_T0 + 31))
    after.proctor_checkpoints.append(ProctorCheckpoint(
        checkpoint_id=f"{SID}:gaze_away:{V2_T0 + 20:.3f}", session_id=SID, kind="gaze_away", start_ts=V2_T0 + 20,
        end_ts=V2_T0 + 23, start_s=20.0, end_s=23.0, n_signals=3, note="x"))
    _, hooks = _answers(before, after)
    types = [h["type"] for h in hooks if h["type"] != "session.progress"]  # progress comes first (F14)
    assert types == ["session.part_closed", "session.answer_recorded", "session.checkpoint"]
    assert [h["seq"] for h in hooks] == list(range(1, len(hooks) + 1))


def test_rejoin_reask_and_refusal_lines_are_not_follow_ups():
    from app.contracts import CandidateRejoined
    before = _qa_ctx()
    _agent(before, "Cau hoi 1 la gi?", 10, main=0)
    left = run_event(before, CandidateLeft(ts=V2_T0 + 20))[0]
    back = run_event(left, CandidateRejoined(ts=V2_T0 + 40))[0]  # the real FSM re-asks the pending question (I32)
    reasks = [q for q in back.question_log if q.move == "reask"]
    assert reasks and reasks[-1].text.endswith("Cau hoi 1 la gi?")  # the re-ask carries the planned question text
    _agent(back, "Minh nhac lai cau hoi nhe: Cau hoi 1 la gi?", 45, move="answer_reask")
    _agent(back, "Cau hoi nay HR se tra loi sau, minh tiep tuc nhe", 50, move="refer_hr")
    _agent(back, "Minh nhac lai cau hoi nhe: Cau hoi 1 la gi?", 52, move="ask_back_reask")
    _agent(back, "Noi cach khac: Cau hoi 1 la gi vay ban?", 53, move="rephrase")
    _agent(back, "Ban co the noi ro hon ve index khong?", 55, move="probe")  # the only genuine follow-up
    _cand(back, "tra loi", 60)
    _agent(back, "Cau hoi 2?", 70, main=1)
    record = answer_record(back, 0)
    assert record["follow_ups"] == [{"text": "Ban co the noi ro hon ve index khong?", "asked_at_s": 55.0}]
    assert "Cau hoi 1 la gi" not in json.dumps(record)


def test_merge_retracting_the_next_main_question_resends_the_answer_with_later_end():
    from app.contracts import CandidateSpoke
    before = _qa_ctx()
    _agent(before, "Cau hoi 1?", 10, main=0)
    _cand(before, "tra loi 1", 15)
    asked = before.model_copy(deep=True)
    _agent(asked, "Cau hoi 2?", 20, main=1)
    first = _answers(before, asked)[0]
    assert [h["data"]["question_id"] for h in first] == ["q1"] and first[0]["data"]["answer_end_s"] == 15.0
    spoke = CandidateSpoke(ts=V2_T0 + 22, text="va con nua", merge=True)
    merged = apply(asked, spoke)  # the transition alone: the reply to the merged turn is a later call
    assert merged.transcript.turns[-1].content.endswith("va con nua") and _asked_main_of(merged) == 0
    assert answers_finished(merged) == 0 and _answers(asked, merged)[0] == []  # the count dropped: nothing sent
    again = merged.model_copy(deep=True)
    _agent(again, "Cau hoi 2?", 30, main=1)
    second = _answers(merged, again, start_seq=10)[0]
    assert [h["data"]["question_id"] for h in second] == ["q1"]  # same id: BE upserts, highest seq wins
    assert second[0]["data"]["answer_end_s"] == 22.0 > first[0]["data"]["answer_end_s"]
    assert second[0]["seq"] > first[0]["seq"]  # higher seq wins (first was sent at start_seq 0, this one at 10)
    # when the runner re-asks inside the same call the count never drops: no second record
    same_call, trace = run_event(asked, spoke)
    assert answers_finished(same_call) == 1
    assert [h for h in build_webhooks(asked, same_call, trace, start_seq=0, ts=V2_T0 + 22)
            if h["type"] == "session.answer_recorded"] == []


def _asked_main_of(ctx):
    return len([q for q in ctx.question_log if q.main_index is not None]) - 1
