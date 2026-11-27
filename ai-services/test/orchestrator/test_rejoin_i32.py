"""I32: on rejoin the agent greets, then re-asks the question left hanging."""

from langgraph.checkpoint.memory import MemorySaver

from app.contracts import (
    AgentReply,
    CandidateLeft,
    CandidateSpoke,
    CandidateRejoined,
    CandidateJoined,
    GuardResult,
    InterviewState as S,
    PartSubmitted,
    PrecheckResult,
    QuestionDraft,
    QuestionSource,
    SeniorityLevel,
    Tick,
    Variant,
)
from app.agents.interview_core.lines import HINT_REFUSAL_NEXT, SILENT_BRIDGES, UNKNOWN_ACK
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.adapters.mock.interview import MockInterview
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm import REJOIN, TIME_UP, planned_qa
from app.orchestrator.store.graph import Session
from app.contracts import AgentTurn
from app.orchestrator.fsm import transition
from test.orchestrator.factories import RULES, T0, apply, at_state, make_request

NUDGE = "Bạn còn đó không?"
REFUSAL = "Phần này mình không gợi ý được, mình hỏi lại nhé: "


class NudgingInterview(MockInterview):
    """The mock agent, plus a logged nudge line on Q&A silence (the mock is quiet)."""

    def next_turn(self, ctx, trigger):
        if trigger == "qa_silence":
            return AgentReply(text=NUDGE, log=QuestionDraft(
                source=QuestionSource.fixed, guard=GuardResult.not_applicable,
                final_source="fixed", move="nudge"))
        return super().next_turn(ctx, trigger)


class RefusingInterview(MockInterview):
    """The mock agent, plus a hint refusal that re-asks the main question."""

    def next_turn(self, ctx, trigger):
        if trigger == "qa_answer":
            main = next(q.text for q in ctx.question_log if q.main_index is not None)
            return AgentReply(text=REFUSAL + main, log=QuestionDraft(
                source=QuestionSource.fixed, guard=GuardResult.not_applicable,
                final_source="fixed", move="hint_request"))
        return super().next_turn(ctx, trigger)


def says(trace):
    return [e["text"] for step in trace for e in step["effects"] if e["type"] == "say"]


def _agent_turns(trace, trigger):
    return [s["event"] for s in trace
            if s["event"]["type"] == "agent_turn" and s["event"]["trigger"] == trigger]


def _session(interview=None):
    ports = mock_ports()
    if interview is not None:
        ports.interview = interview
    s = Session.create("i32", make_request(SeniorityLevel.junior), Variant.V3, ports,
                       TimingRules(), MemorySaver())
    s.send(CandidateJoined(ts=T0))
    s.send(PrecheckResult(ts=T0 + 1, passed=True, consent=True))
    return s


def _to_qa(interview=None):
    s = _session(interview)
    trace = s.send(PartSubmitted(ts=T0 + 2))
    return s, _agent_turns(trace, "qa_start")[0]["text"]


def _to_coding():
    s, q0 = _to_qa()
    s.send(Tick(ts=s.ctx.deadline + 121))  # Q&A deadline + grace: coding opens at +120
    assert s.ctx.state == S.in_coding
    return s, q0


def test_rejoin_in_qa_repeats_last_question_and_restarts_silence():
    s, q0 = _to_qa()
    s.send(CandidateLeft(ts=T0 + 10))
    trace = s.send(CandidateRejoined(ts=T0 + 60))
    assert says(trace) == [REJOIN, q0]
    assert s.ctx.silence_due == T0 + 60 + TimingRules().qa_silence_s


def test_rejoin_with_new_speech_does_not_repeat():
    s, _ = _to_coding()
    d = s.ctx.deadline
    s.send(CandidateLeft(ts=d - 60))
    trace = s.send(CandidateRejoined(ts=d + 60))
    assert says(trace) == [REJOIN, TIME_UP]
    assert _agent_turns(trace, "problem_submitted")


def test_rejoin_in_coding_after_review_question_keeps_silence_off():
    s, _ = _to_coding()
    sub = s.ctx.deadline - 600
    trace = s.send(PartSubmitted(ts=sub))
    review = _agent_turns(trace, "problem_submitted")[0]["text"]
    s.send(CandidateLeft(ts=sub + 10))
    trace = s.send(CandidateRejoined(ts=sub + 50))
    assert says(trace) == [REJOIN, review]
    assert s.ctx.silence_due is None


def test_rejoin_after_qa_opened_while_leaving_asks_first_question():
    s = _session()
    qd = s.ctx.deadline
    s.send(CandidateLeft(ts=qd + 1))  # the quiz ends and Q&A opens in this same step
    trace = s.send(CandidateRejoined(ts=qd + 30))
    assert s.ctx.state == S.in_qa
    assert says(trace) == [REJOIN]
    assert _agent_turns(trace, "qa_start")[0]["text"]


def test_rejoin_after_coding_opened_while_leaving_reads_problem():
    s, _ = _to_qa()
    at = s.ctx.deadline + 121 + 1
    s.send(CandidateLeft(ts=at))  # grace ends, coding opens, the candidate is gone
    trace = s.send(CandidateRejoined(ts=at + 30))
    assert s.ctx.state == S.in_coding
    assert says(trace) == [REJOIN]
    assert _agent_turns(trace, "problem_start")[0]["text"]


def test_rejoin_skips_nudge_as_last_line():
    s, q0 = _to_qa(NudgingInterview())
    s.send(Tick(ts=T0 + 2 + TimingRules().qa_silence_s + 1))
    assert s.ctx.transcript.turns[-1].content == NUDGE
    s.send(CandidateLeft(ts=T0 + 30))
    trace = s.send(CandidateRejoined(ts=T0 + 60))
    assert says(trace) == [REJOIN, q0]


def test_rejoin_during_qa_grace_keeps_silence_due():
    s, q0 = _to_qa()
    qd = s.ctx.deadline
    s.send(Tick(ts=qd + 1))  # the candidate is mid-answer: grace period
    assert s.ctx.qa_time_up
    s.send(CandidateLeft(ts=qd + 10))
    trace = s.send(CandidateRejoined(ts=qd + 50))
    assert s.ctx.state == S.in_qa and s.ctx.qa_time_up
    assert says(trace) == [REJOIN, q0]
    assert s.ctx.silence_due is None


def test_rejoin_too_late_has_no_rejoin_line():
    s, _ = _to_qa()
    s.send(CandidateLeft(ts=T0 + 10))
    trace = s.send(CandidateRejoined(ts=T0 + 400))
    assert s.ctx.state == S.awaiting_hr
    assert REJOIN not in says(trace)


def test_silence_nudge_fires_after_rejoin():
    s, _ = _to_qa(NudgingInterview())
    s.send(CandidateLeft(ts=T0 + 10))
    s.send(CandidateRejoined(ts=T0 + 60))
    trace = s.send(Tick(ts=T0 + 60 + TimingRules().qa_silence_s + 1))
    assert _agent_turns(trace, "qa_silence")


# The next two cases need a reply that is dropped as stale. Through ``Session`` the
# reply is executed inside the step that asked for it, so they run on the pure FSM:
# the event that asks for a turn is applied, the turn itself never arrives.


def _requested(step):
    return [e.trigger for e in step.effects if e.type == "request_agent_turn"]


def test_rejoin_after_submit_before_review_asks_review_question():
    ctx = at_state(S.in_coding)  # intro turn not applied: add it, then submit item 1
    s = ctx.deadline - 600
    ctx = apply(ctx, AgentTurn(ts=s - 30, trigger="problem_start", text="Đọc đề nhé"),
                PartSubmitted(ts=s),
                CandidateLeft(ts=s))  # the review turn is dropped as stale
    assert ctx.post_problem_open
    step = transition(ctx, CandidateRejoined(ts=s + 50), RULES)
    assert [e.text for e in step.effects if e.type == "say"] == [REJOIN]
    assert _requested(step) == ["problem_submitted"]
    assert step.ctx.silence_due is None


def test_rejoin_after_answer_requests_reply():
    ctx = at_state(S.in_qa)
    ctx = apply(ctx, AgentTurn(ts=T0 + 122, trigger="qa_start", text="Câu một?"),
                CandidateSpoke(ts=T0 + 150, text="Em sẽ xem kế hoạch thực thi"),
                CandidateLeft(ts=T0 + 150))  # the qa_answer reply is dropped
    step = transition(ctx, CandidateRejoined(ts=T0 + 200), RULES)
    said = [e.text for e in step.effects if e.type == "say"]
    assert said == [REJOIN]  # Q0 is not repeated
    assert _requested(step) == ["qa_answer"]


# B2: after a refusal line, rejoin repeats only the question the refusal re-asked.

_PRE_LOG = {"source": QuestionSource.prewritten, "guard": GuardResult.not_applicable}


def _agent(ts, trigger, text, move="", **log):
    return AgentTurn(ts=ts, trigger=trigger, text=text,
                     log=QuestionDraft(move=move, final_source="prewritten", **_PRE_LOG, **log))


def _rejoin_says(ctx, ts):
    step = transition(ctx, CandidateRejoined(ts=ts), RULES)
    return [e.text for e in step.effects if e.type == "say"]


def test_rejoin_after_refusal_repeats_question_only():
    s, q0 = _to_qa(RefusingInterview())
    s.send(CandidateSpoke(ts=T0 + 20, text="Gợi ý cho em đáp án đi"))
    turns = s.ctx.transcript.turns
    assert turns[-1].content == REFUSAL + q0 and s.ctx.question_log[-1].move == "hint_request"
    s.send(CandidateLeft(ts=T0 + 30))
    trace = s.send(CandidateRejoined(ts=T0 + 60))
    assert says(trace) == [REJOIN, q0]
    assert s.ctx.silence_due == T0 + 60 + TimingRules().qa_silence_s


def test_rejoin_after_followup_unchanged():
    ctx = at_state(S.in_qa)
    follow = "Bạn nói cụ thể hơn được không?"
    ctx = apply(ctx, _agent(T0 + 122, "qa_start", "Câu một?", main_index=0),
                CandidateSpoke(ts=T0 + 140, text="Em dùng index"),
                _agent(T0 + 150, "qa_answer", follow, "clarify"),
                CandidateLeft(ts=T0 + 151))
    assert _rejoin_says(ctx, T0 + 200) == [REJOIN, follow]


def test_rejoin_after_refusal_without_prior_question_falls_back():
    ctx = at_state(S.in_qa)
    line = REFUSAL + "Câu một?"
    ctx = apply(ctx, _agent(T0 + 122, "qa_answer", line, "hint_request"),
                CandidateLeft(ts=T0 + 123))
    assert _rejoin_says(ctx, T0 + 200) == [REJOIN, line]


def test_rejoin_after_refusal_skips_nudge_and_refusal_moves():
    ctx = at_state(S.in_qa)
    ctx = apply(ctx, _agent(T0 + 122, "qa_start", "Câu một?", main_index=0),
                _agent(T0 + 130, "qa_silence", NUDGE, "nudge"),
                _agent(T0 + 140, "qa_answer", REFUSAL + "Câu một?", "hint_request"),
                _agent(T0 + 150, "qa_answer", "Mình chỉ hỏi về phỏng vấn thôi. Câu một?", "redirect_trick"),
                CandidateLeft(ts=T0 + 151))
    assert _rejoin_says(ctx, T0 + 200) == [REJOIN, "Câu một?"]


def test_rejoin_after_followup_then_refusal_repeats_main_question():
    ctx = at_state(S.in_qa)
    ctx = apply(ctx, _agent(T0 + 122, "qa_start", "Câu một?", main_index=0),
                CandidateSpoke(ts=T0 + 140, text="Em dùng index"),
                _agent(T0 + 150, "qa_answer", "Bạn nói cụ thể hơn được không?", "dig"),
                CandidateSpoke(ts=T0 + 160, text="Gợi ý cho em đáp án đi"),
                _agent(T0 + 170, "qa_answer", REFUSAL + "Câu một?", "hint_request"),
                CandidateLeft(ts=T0 + 171))
    assert _rejoin_says(ctx, T0 + 200) == [REJOIN, "Câu một?"]


# R5 (C1): side lines are told apart by move, never by trigger; the Q&A clock pauses while away.


def test_rejoin_skips_side_lines_by_move_not_trigger():
    ctx = apply(at_state(S.in_qa), _agent(T0 + 122, "qa_start", "Câu một?", main_index=0),
                _agent(T0 + 130, "qa_silence", NUDGE, "nudge"),
                _agent(T0 + 140, "qa_silence", "Câu hai?", main_index=1),  # main pushed by silence
                CandidateLeft(ts=T0 + 141))
    assert _rejoin_says(ctx, T0 + 200) == [REJOIN, "Câu hai?"]


def test_safe_fallback_main_logged_as_nudge_is_reasked():
    ctx = apply(at_state(S.in_qa), _agent(T0 + 122, "qa_start", "Câu một?", main_index=0),
                _agent(T0 + 140, "qa_silence", "Câu hai?", "nudge", main_index=1),  # _safe main, move "nudge"
                CandidateLeft(ts=T0 + 141))
    assert _rejoin_says(ctx, T0 + 200) == [REJOIN, "Câu hai?"]


def test_rejoin_skips_qa_side_lines_logged_under_answer_trigger():
    ctx = apply(at_state(S.in_qa), _agent(T0 + 122, "qa_start", "Câu một?", main_index=0),
                CandidateSpoke(ts=T0 + 125, text="ừm"),
                _agent(T0 + 130, "qa_answer", "Mình nghe chưa rõ, bạn nói lại nhé?", "unclear"),
                _agent(T0 + 170, "qa_silence", "Mình qua câu tiếp nhé?", "move_on_check"),
                CandidateLeft(ts=T0 + 171))
    # filler is no answer and both side lines are skipped: the open main question is re-asked
    assert _rejoin_says(ctx, T0 + 200) == [REJOIN, "Câu một?"]


def test_rejoin_after_real_answer_then_side_line_requests_reply():
    ctx = apply(at_state(S.in_qa), _agent(T0 + 122, "qa_start", "Câu một?", main_index=0),
                CandidateSpoke(ts=T0 + 140, text="Em dùng index để tăng tốc truy vấn"),
                _agent(T0 + 150, "qa_silence", NUDGE, "nudge"),
                CandidateLeft(ts=T0 + 151))  # the reply to the real answer was dropped
    step = transition(ctx, CandidateRejoined(ts=T0 + 200), RULES)
    assert [e.text for e in step.effects if e.type == "say"] == [REJOIN]
    assert _requested(step) == ["qa_answer"]


def test_rejoin_reask_enters_transcript_and_question_log():
    ctx = apply(at_state(S.in_qa), _agent(T0 + 122, "qa_start", "Câu một?", main_index=0),
                CandidateLeft(ts=T0 + 141))
    step = transition(ctx, CandidateRejoined(ts=T0 + 200), RULES)
    turns, q = step.ctx.transcript.turns, step.ctx.question_log[-1]
    assert (turns[-1].role, turns[-1].content, turns[-1].ts) == ("agent", "Câu một?", T0 + 200)
    assert (q.trigger, q.move, q.main_index, q.turn_index, q.final_source) == (
        "rejoin", "reask", None, len(turns) - 1, "reask")
    assert q.source == QuestionSource.fixed and q.guard == GuardResult.not_applicable


def test_rejoin_in_coding_reads_problem_without_touching_log():
    s, _ = _to_coding()
    n_turns, n_log, d = len(s.ctx.transcript.turns), len(s.ctx.question_log), s.ctx.deadline
    s.send(CandidateLeft(ts=d - 100))
    trace = s.send(CandidateRejoined(ts=d - 50))
    assert len(says(trace)) == 2 and says(trace)[0] == REJOIN
    assert (len(s.ctx.transcript.turns), len(s.ctx.question_log)) == (n_turns, n_log)


def test_qa_clock_pauses_while_disconnected():
    ctx = at_state(S.in_qa)
    deadline = ctx.deadline
    left = deadline - 350  # the 2' warning would have fired 4 minutes into the absence
    back = apply(ctx, CandidateLeft(ts=left), CandidateRejoined(ts=left + 250))
    assert back.deadline == deadline + 250 and back.qa_last_question is False


def test_pause_adds_each_absence():
    ctx = at_state(S.in_qa)
    deadline = ctx.deadline
    ctx = apply(ctx, CandidateLeft(ts=deadline - 400), CandidateRejoined(ts=deadline - 300),  # 100 s
                CandidateLeft(ts=deadline - 250), CandidateRejoined(ts=deadline - 190))  # 60 s
    assert ctx.deadline == deadline + 160


def test_pause_never_subtracts_for_out_of_order_timestamps():
    ctx = at_state(S.in_qa)
    deadline = ctx.deadline
    assert apply(ctx, CandidateLeft(ts=deadline - 300), CandidateRejoined(ts=deadline - 350)).deadline == deadline


def test_pause_during_grace_extends_grace():
    s, _ = _to_qa()
    qd = s.ctx.deadline
    s.send(Tick(ts=qd + 1))
    assert s.ctx.qa_time_up
    grace = s.ctx.deadline
    s.send(CandidateLeft(ts=qd + 10))
    s.send(CandidateRejoined(ts=qd + 50))  # 40 s away
    assert s.ctx.qa_time_up and s.ctx.deadline == grace + 40


def test_coding_clock_keeps_running_while_disconnected():
    s, _ = _to_coding()
    d = s.ctx.deadline
    s.send(CandidateLeft(ts=d - 100))
    s.send(CandidateRejoined(ts=d - 50))
    assert s.ctx.state == S.in_coding and s.ctx.deadline == d


# S6: a main question said with a prefix (bridge, refusal) is re-asked bare on rejoin.

def test_rejoin_reasks_bare_main_without_bridge():
    ctx = at_state(S.in_qa)
    main1 = planned_qa(ctx)[1].text
    ctx = apply(ctx, _agent(T0 + 122, "qa_start", planned_qa(ctx)[0].text, main_index=0),
                _agent(T0 + 140, "qa_silence", SILENT_BRIDGES[1] + main1, main_index=1),
                CandidateLeft(ts=T0 + 141))
    assert _rejoin_says(ctx, T0 + 200) == [REJOIN, main1]


def test_rejoin_after_refusal_reasks_bare_main():  # main 1 said as HINT_REFUSAL_NEXT + main1
    ctx = at_state(S.in_qa)
    main1 = planned_qa(ctx)[1].text
    ctx = apply(ctx, _agent(T0 + 122, "qa_start", planned_qa(ctx)[0].text, main_index=0),
                _agent(T0 + 140, "qa_answer", HINT_REFUSAL_NEXT + main1, main_index=1),
                CandidateLeft(ts=T0 + 141))
    assert _rejoin_says(ctx, T0 + 200) == [REJOIN, main1]


# I3 (review of Task 3): a candidate turn already answered by a side line (skip_refused, wait) is not
# an unanswered answer after a rejoin; the current main question is re-asked instead.

def _live_to_qa():
    from app.orchestrator.adapters.live import scripted_live_interview
    from app.orchestrator.scenario import LiveInterviewSpec

    spec = LiveInterviewSpec(turns=[], guards=[], prompt_version="v5")
    return _to_qa(scripted_live_interview(spec))


def _answered_side_line_then_rejoin(said, move):
    s, q0 = _live_to_qa()
    trace = s.send(CandidateSpoke(ts=T0 + 20, text=said))
    assert [q.move for q in s.ctx.question_log][-1] == move, says(trace)
    s.send(CandidateLeft(ts=T0 + 40))
    return s, q0, s.send(CandidateRejoined(ts=T0 + 100))


def test_rejoin_after_refused_skip_reasks_main_not_second_refusal():
    s, q0, trace = _answered_side_line_then_rejoin("chuyển câu đi", "skip_refused")
    assert says(trace) == [REJOIN, q0]
    assert [q.move for q in s.ctx.question_log].count("skip_refused") == 1
    assert s.ctx.question_log[-1].move == "reask"


def test_rejoin_after_wait_reasks_main():
    s, q0 = _live_to_qa()
    s.send(CandidateSpoke(ts=T0 + 20, text="ừm"))  # filler, then our check, then the candidate asks for time
    s.send(Tick(ts=T0 + 20 + TimingRules().qa_silence_s + 1))
    s.send(Tick(ts=T0 + 20 + 2 * TimingRules().qa_silence_s + 2))
    moves = [q.move for q in s.ctx.question_log]
    assert "move_on_check" in moves, moves
    s.send(CandidateSpoke(ts=T0 + 400, text="cho em suy nghĩ thêm"))
    assert s.ctx.question_log[-1].move == "wait"
    s.send(CandidateLeft(ts=T0 + 410))
    trace = s.send(CandidateRejoined(ts=T0 + 450))
    assert says(trace) == [REJOIN, q0]
    assert [q.move for q in s.ctx.question_log].count("wait") == 1



def test_rejoin_after_answer_reask_reasks_the_bare_main_and_the_reask_stays_single():
    s, q0 = _live_to_qa()
    for i, ts in enumerate((T0 + 20, T0 + 30, T0 + 40)):  # two follow-ups, then the quota is spent
        s.send(CandidateSpoke(ts=ts, text="data file"))
    assert [q.move for q in s.ctx.question_log][-1] == "answer_reask", [q.move for q in s.ctx.question_log]
    s.send(CandidateLeft(ts=T0 + 50))
    trace = s.send(CandidateRejoined(ts=T0 + 100))
    assert says(trace) == [REJOIN, q0]  # the main question, not the earlier follow-up and not the reask wording
    assert [q.move for q in s.ctx.question_log].count("answer_reask") == 1
    s.send(CandidateSpoke(ts=T0 + 110, text="vẫn là data file thôi"))
    assert s.ctx.question_log[-1].move == "no_answer"  # the one chance was used before the rejoin
    assert s.ctx.transcript.turns[-1].content.startswith(UNKNOWN_ACK)


def test_rejoin_after_the_unknown_encouragement_reasks_the_bare_main_and_the_chance_stays_used():
    # KL: the encouragement holds the pending question like answer_reask: a rejoin re-asks the main, once
    s, q0, trace = _answered_side_line_then_rejoin("em không biết ạ", "encourage_unknown")
    assert says(trace) == [REJOIN, q0]
    assert [q.move for q in s.ctx.question_log].count("encourage_unknown") == 1
    assert s.ctx.question_log[-1].move == "reask"
    s.send(CandidateSpoke(ts=T0 + 110, text="em vẫn không biết ạ"))  # the one chance was used before the leave
    assert s.ctx.question_log[-1].move == "admits_unknown"
    assert s.ctx.transcript.turns[-1].content.startswith(UNKNOWN_ACK)


# KL fix round 1: the encouragement is a plain side line; a rejoin re-asks the line before it, and the
# silence ladder restarts after any re-ask (M5) instead of moving on as "không biết" at once.

LONG_ANSWER = "em dùng index cho cột đang lọc rồi xem kế hoạch thực thi của truy vấn"
FOLLOW_UP = "Bạn nói rõ hơn về chỉ mục được không?"


def _live_to_qa_with_followup():
    from app.orchestrator.adapters.live import scripted_live_interview
    from app.orchestrator.scenario import LiveInterviewSpec

    spec = LiveInterviewSpec(turns=[{"move": "clarify", "question": FOLLOW_UP}], guards=[], prompt_version="v5")
    return _to_qa(scripted_live_interview(spec))


def test_rejoin_after_the_encouragement_on_a_followup_reasks_the_followup_not_the_main():
    s, q0 = _live_to_qa_with_followup()
    s.send(CandidateSpoke(ts=T0 + 20, text=LONG_ANSWER))
    assert [q.move for q in s.ctx.question_log][-1] == "clarify"
    s.send(CandidateSpoke(ts=T0 + 30, text="em không biết ạ"))
    assert [q.move for q in s.ctx.question_log][-1] == "encourage_unknown"
    s.send(CandidateLeft(ts=T0 + 40))
    trace = s.send(CandidateRejoined(ts=T0 + 100))
    assert says(trace) == [REJOIN, FOLLOW_UP]  # the open question, no spurious agent turn
    assert [a for step in trace for a in step["effects"] if a["type"] == "request_agent_turn"] == []
    moves = [q.move for q in s.ctx.question_log]
    assert moves.count("encourage_unknown") == 1 and moves[-1] == "reask"


def test_rejoin_after_the_encouragement_on_the_main_requests_no_agent_turn():
    s, q0, trace = _answered_side_line_then_rejoin("em không biết ạ", "encourage_unknown")
    assert says(trace) == [REJOIN, q0]
    assert [a for step in trace for a in step["effects"] if a["type"] == "request_agent_turn"] == []


def test_silence_after_a_rejoin_following_the_encouragement_nudges_first():
    s, q0, _ = _answered_side_line_then_rejoin("em không biết ạ", "encourage_unknown")
    s.send(Tick(ts=T0 + 100 + TimingRules().qa_silence_s + 1))
    moves = [q.move for q in s.ctx.question_log]
    assert moves[-2:] == ["reask", "nudge"], moves  # the normal ladder, not an at-once "admits_unknown"
    assert "admits_unknown" not in moves


def test_silence_after_a_mic_back_reask_following_the_encouragement_nudges_first():
    from app.contracts import CandidateMic

    s, q0 = _live_to_qa()
    s.send(CandidateSpoke(ts=T0 + 20, text="em không biết ạ"))
    assert [q.move for q in s.ctx.question_log][-1] == "encourage_unknown"
    s.send(CandidateMic(ts=T0 + 25, muted=True))
    s.send(Tick(ts=T0 + 31))  # the mic-off line
    s.send(CandidateMic(ts=T0 + 40, muted=False))
    assert [q.move for q in s.ctx.question_log][-1] == "reask"
    s.send(Tick(ts=T0 + 40 + TimingRules().qa_silence_s + 1))
    moves = [q.move for q in s.ctx.question_log]
    assert moves[-2:] == ["reask", "nudge"] and "admits_unknown" not in moves, moves
