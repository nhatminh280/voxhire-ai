"""Structure v2 in the Orchestrator: no test part (skip_coding) and the candidate's questions.

Intern defaults: Q&A starts T0+120 (deadline T0+720); the closing part follows coding.
"""

import pytest

from app.agents.interview_core.agent import ClosingAnswer, LiveInterview
from app.agents.interview_core.lines import CLOSING_DEFER, CLOSING_INVITE
from app.contracts import (
    AgentTurn,
    AsrSegment,
    AssignmentReady,
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    CandidateSpoke,
    GuardResult,
    HrOverrides,
    InterviewState as S,
    LinkReady,
    PartSubmitted,
    PlanReady,
    PrecheckResult,
    QuestionDraft,
    QuestionSource,
    SessionPhase,
    Start,
    Tick,
)
from app.orchestrator.adapters import voxhire
from app.orchestrator.fsm import is_done_asking, new_context, transition
from app.orchestrator.progress import progress_of
from test.orchestrator.factories import RULES, T0, apply, make_assignment, make_plan, make_request


def _in_qa(**overrides):
    request = make_request(overrides=HrOverrides(**overrides))
    ctx = apply(new_context("t-1", request), Start(ts=0))
    ctx = apply(ctx, PlanReady(ts=1, plan=make_plan()))
    return apply(ctx, AssignmentReady(ts=2, assignment=make_assignment(ctx.directive)),
                 LinkReady(ts=3, link="mock://t-1"), CandidateJoined(ts=T0),
                 PrecheckResult(ts=T0 + 60, passed=True, consent=True), PartSubmitted(ts=T0 + 120))


def _types(step):
    return [e.type for e in step.effects]


def _closing(**overrides):
    """Q&A ends with nothing left; skip_coding takes the session straight to the closing part."""
    step = transition(_in_qa(skip_coding=True, closing_minutes=5, **overrides),
                      AgentTurn(ts=T0 + 130, trigger="qa_start", text=None), RULES)
    return step


def test_no_test_part_goes_from_qa_to_the_candidates_questions():
    step = _closing()
    assert step.ctx.state == S.in_closing and step.ctx.deadline == T0 + 130 + 300
    assert _types(step) == ["part_intro", "request_agent_turn"]
    assert step.effects[0].phase == SessionPhase.closing and step.effects[1].trigger == "closing_start"


def test_no_test_and_no_closing_ends_right_after_qa():
    step = transition(_in_qa(skip_coding=True), AgentTurn(ts=T0 + 130, trigger="qa_start", text=None), RULES)
    assert step.ctx.state == S.evaluating and _types(step) == ["say", "run_evaluation"]


def test_candidate_asks_agent_answers_until_no_more_questions():
    ctx = apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE))
    step = transition(ctx, CandidateSpoke(ts=T0 + 140, text="Team mình làm việc remote không ạ?"), RULES)
    assert [e.trigger for e in step.effects] == ["closing_answer"]
    ctx = apply(step.ctx, AgentTurn(ts=T0 + 145, trigger="closing_answer", text="Làm hybrid bạn nhé. Bạn còn câu hỏi nào khác không?"))
    assert ctx.state == S.in_closing and ctx.silence_due == T0 + 145 + RULES.qa_silence_s
    step = transition(ctx, CandidateSpoke(ts=T0 + 160, text="Dạ em không có câu hỏi nào nữa ạ"), RULES)
    assert step.ctx.state == S.evaluating and _types(step) == ["say", "run_evaluation"]
    assert [t.phase for t in step.ctx.transcript.turns][-1] == SessionPhase.closing


def test_closing_turn_logs_asr():
    ctx = apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE))
    seg = AsrSegment(raw="team mình làm remote không ạ")
    step = transition(ctx, CandidateSpoke(ts=T0 + 140, text="Team mình làm việc remote không ạ?", asr=[seg]), RULES)
    assert step.ctx.state == S.in_closing
    assert step.ctx.asr_log[-1].turn_index == len(step.ctx.transcript.turns) - 1
    assert step.ctx.asr_log[-1].segments == [seg]
    draft = QuestionDraft(source=QuestionSource.generated, guard=GuardResult.passed)
    ctx = apply(step.ctx, AgentTurn(ts=T0 + 145, trigger="closing_answer", text="Làm hybrid bạn nhé.", log=draft))
    n = len(ctx.transcript.turns)
    merged = transition(ctx, CandidateSpoke(ts=T0 + 150, text="và cả lương nữa ạ?", merge=True, asr=[seg]), RULES)
    turns = merged.ctx.transcript.turns  # M8: the reply was retracted, the text joined the last candidate turn
    assert len(turns) == n - 1 and turns[-1].role == "candidate" and turns[-1].content.endswith("và cả lương nữa ạ?")
    assert [e.turn_index for e in merged.ctx.asr_log] == [len(turns) - 1, len(turns) - 1]


def test_closing_ends_on_time_and_on_silence():
    ctx = apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE))
    assert transition(ctx, Tick(ts=T0 + 131 + RULES.qa_silence_s), RULES).ctx.state == S.evaluating
    ctx.silence_due = None
    assert transition(ctx, Tick(ts=T0 + 130 + 300), RULES).ctx.state == S.evaluating


def test_agent_can_close_the_part_and_wrong_triggers_are_refused():
    ctx = apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE))
    assert transition(ctx, AgentTurn(ts=T0 + 140, trigger="qa_answer", text="?"), RULES).rejected
    step = transition(ctx, AgentTurn(ts=T0 + 140, trigger="closing_answer", text="Cảm ơn bạn.", end_qa=True), RULES)
    assert step.ctx.state == S.evaluating


def test_rejoining_the_closing_part_reinvites():
    ctx = apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE),
                CandidateLeft(ts=T0 + 135))
    step = transition(ctx, CandidateRejoined(ts=T0 + 150), RULES)
    assert step.ctx.state == S.in_closing
    assert [e.trigger for e in step.effects if e.type == "request_agent_turn"] == ["closing_start"]


def test_done_asking_detection():
    assert is_done_asking("Dạ em không có câu hỏi gì ạ")
    assert is_done_asking("No more questions, thanks")
    assert is_done_asking("Dạ không ạ.")
    assert not is_done_asking("Lương khởi điểm bao nhiêu ạ?")
    assert not is_done_asking("Team mình làm việc remote không ạ")  # a real question (STT drops the "?")
    assert not is_done_asking("Không ạ, em muốn hỏi về lộ trình thăng tiến")


@pytest.mark.parametrize("said", ["No, I don't have any questions.", "I'm good, thanks.", "That's it, thank you.", "I don't have any more questions", "No more questions.", "I'm all set.", "Nope, I'm good.", "I don’t have any questions, thank you"])
def test_done_asking_english_phrases(said):
    assert is_done_asking(said)


@pytest.mark.parametrize("said", ["I'm good at Python but what does the team use", "That's its main selling point right", "What is the stack you use"])
def test_done_asking_english_real_questions(said):
    assert not is_done_asking(said)


def test_progress_shows_the_closing_part_and_hides_a_skipped_test():
    ctx = _closing().ctx
    parts = [(p["phase"], p["status"]) for p in progress_of(ctx)["parts"]]
    assert parts == [("quiz", "done"), ("qa", "done"), ("closing", "current")]


class _FakeClient:
    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.messages = reply, error, None

    def call(self, agent, messages, result_type, *, interview_id=None):
        self.messages = messages
        if self.error:
            raise self.error
        return self.reply


def test_live_agent_answers_only_from_hr_facts_and_defers_on_failure():
    ctx = apply(_closing(closing_facts=["Hybrid: 3 ngày lên văn phòng"]).ctx,
                AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE),
                CandidateSpoke(ts=T0 + 140, text="Có làm remote không ạ?"))
    client = _FakeClient(ClosingAnswer(answer="Bên mình làm hybrid 3 ngày. Bạn còn câu hỏi nào khác không?"))
    agent = LiveInterview(client)
    assert agent.next_turn(ctx, "closing_start").text == CLOSING_INVITE
    reply = agent.next_turn(ctx, "closing_answer")
    assert reply.text.startswith("Bên mình làm hybrid") and reply.end_qa is False
    assert "Hybrid: 3 ngày lên văn phòng" in client.messages[1]["content"]
    assert "Có làm remote không ạ?" in client.messages[1]["content"]
    assert LiveInterview(_FakeClient(error=RuntimeError("down"))).next_turn(ctx, "closing_answer").text == CLOSING_DEFER


def test_voxhire_structure_maps_onto_the_orchestrator_overrides():
    detail = {
        "position": "Backend", "plan": {"phases": [
            {"kind": "intro", "questions": [{"text": "Giới thiệu bản thân?"}]},
            {"kind": "qa", "questions": [{"text": "Index là gì?", "required": True}]},
        ]},
        "assignment": {"type": "coding", "problems": [
            {"title": "A", "statement": "s", "difficulty": "easy"},
            {"title": "B", "statement": "s", "difficulty": "easy"}]},
        "config": {"sections": {
            "intro": {"minutes": 5}, "technical": {"minutes": 15}, "behavioral": {"enabled": False, "minutes": 10},
            "assignment": {"minutes": 40},
            "candidate_questions": {"minutes": 6, "facts": ["Hybrid", " "]},
        }},
    }
    req = voxhire.request_from_detail(detail, voxhire.SeniorityLevel.junior)
    o = req.overrides
    assert [q.text for q in o.qa_questions] == ["Giới thiệu bản thân?", "Index là gì?"]  # warm-up first
    assert o.qa_minutes == 20 and o.skip_coding is False
    assert [p.minutes for p in o.problems] == [20, 20]
    assert (o.closing_minutes, o.closing_facts) == (6, ["Hybrid"])
    off = {**detail, "config": {"sections": {"assignment": {"enabled": False},
                                             "candidate_questions": {"enabled": False}}}}
    o2 = voxhire.request_from_detail(off, voxhire.SeniorityLevel.junior).overrides
    assert o2.skip_coding is True and o2.closing_minutes is None


# --- merge: the candidate's own mic (S2) in the closing part ---------------------------------

def test_muted_mic_does_not_freeze_the_closing_silence():
    from app.contracts import CandidateMic
    from app.orchestrator.store.sessions import next_due

    ctx = apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE),
                CandidateMic(ts=T0 + 132, muted=True))
    assert ctx.state == S.in_closing and ctx.mic_muted_at == T0 + 132
    ctx = apply(ctx, Tick(ts=T0 + 132 + RULES.mic_muted_s))  # M1: the "mic is off" line, then the clock runs
    assert next_due(ctx, RULES) == ctx.silence_due  # the tick that ends a silent closing still comes
    assert apply(ctx, Tick(ts=ctx.silence_due)).state == S.evaluating


def test_unmute_in_the_closing_restarts_the_qa_silence_window():
    from app.contracts import CandidateMic

    ctx = apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE),
                CandidateMic(ts=T0 + 132, muted=True), CandidateMic(ts=T0 + 140, muted=False))
    assert ctx.silence_due == T0 + 140 + RULES.qa_silence_s  # the closing counts silence like Q&A


# --- M1 (option B): one "mic is off" line in the closing part, silence still ends it --------

def _invited_muted(muted_at=T0 + 132):
    from app.contracts import CandidateMic

    return apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE),
                 CandidateMic(ts=muted_at, muted=True))


def _says(step):
    return [e.text for e in step.effects if e.type == "say"]


def test_muted_mic_in_the_closing_gets_the_mic_off_line_once():
    from app.orchestrator.fsm import MIC_OFF
    from app.orchestrator.store.sessions import next_due

    ctx = _invited_muted()
    assert next_due(ctx, RULES) == T0 + 132 + RULES.mic_muted_s  # the line comes before the silence end
    step = transition(ctx, Tick(ts=T0 + 132 + RULES.mic_muted_s), RULES)
    assert step.ctx.state == S.in_closing and _says(step) == [MIC_OFF]
    assert step.ctx.mic_line_said is True
    again = transition(step.ctx, Tick(ts=T0 + 132 + RULES.mic_muted_s + 3), RULES)
    assert _says(again) == [] and again.ctx.state == S.in_closing  # not repeated


def test_mic_muted_before_the_closing_gets_the_line_after_the_invitation():
    from app.contracts import CandidateMic
    from app.orchestrator.fsm import MIC_OFF

    step = transition(_in_qa(skip_coding=True, closing_minutes=5), CandidateMic(ts=T0 + 125, muted=True), RULES)
    ctx = apply(step.ctx, AgentTurn(ts=T0 + 130, trigger="qa_start", text=None),
                AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE))
    step = transition(ctx, Tick(ts=T0 + 132), RULES)
    assert step.ctx.state == S.in_closing and _says(step) == [MIC_OFF]


def test_silence_after_the_mic_off_line_ends_the_closing_counted_from_the_line():
    from app.orchestrator.store.sessions import next_due

    line_at = T0 + 132 + RULES.mic_muted_s
    ctx = apply(_invited_muted(), Tick(ts=line_at))
    assert ctx.silence_due == line_at + RULES.qa_silence_s and next_due(ctx, RULES) == ctx.silence_due
    assert apply(ctx, Tick(ts=T0 + 131 + RULES.qa_silence_s)).state == S.in_closing  # the old end is gone
    step = transition(ctx, Tick(ts=line_at + RULES.qa_silence_s), RULES)
    assert step.ctx.state == S.evaluating and _types(step) == ["say", "run_evaluation"]  # never frozen


def test_mute_just_before_the_closing_silence_end_still_gets_the_line_first():
    from app.orchestrator.fsm import MIC_OFF

    silence_end = T0 + 131 + RULES.qa_silence_s
    ctx = _invited_muted(muted_at=silence_end - 1)
    assert apply(ctx, Tick(ts=silence_end)).state == S.in_closing  # waits the few seconds for the line
    step = transition(ctx, Tick(ts=silence_end - 1 + RULES.mic_muted_s), RULES)
    assert _says(step) == [MIC_OFF] and step.ctx.state == S.in_closing


def test_unmute_after_the_mic_off_line_restarts_the_closing_silence_window():
    from app.contracts import CandidateMic

    line_at = T0 + 132 + RULES.mic_muted_s
    ctx = apply(_invited_muted(), Tick(ts=line_at))
    step = transition(ctx, CandidateMic(ts=line_at + 4, muted=False), RULES)
    assert step.effects == [] and step.ctx.mic_muted_at is None  # no "re-ask the question" line here
    assert step.ctx.silence_due == line_at + 4 + RULES.qa_silence_s
    assert apply(step.ctx, Tick(ts=line_at + RULES.qa_silence_s)).state == S.in_closing
    assert apply(step.ctx, Tick(ts=line_at + 4 + RULES.qa_silence_s)).state == S.evaluating


def test_no_mic_line_in_the_closing_while_the_candidates_question_is_answered():
    from app.contracts import CandidateMic
    from app.orchestrator.fsm import mic_line_due

    ctx = apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE),
                CandidateSpoke(ts=T0 + 135, text="Team mình làm việc remote không ạ?"),
                CandidateMic(ts=T0 + 136, muted=True))
    assert mic_line_due(ctx, RULES) is None  # the agent owes the answer: nothing is awaited from the candidate


def test_mic_on_in_the_closing_keeps_the_old_silence_end():
    from app.orchestrator.fsm import mic_line_due
    from app.orchestrator.store.sessions import next_due

    ctx = apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE))
    assert mic_line_due(ctx, RULES) is None and next_due(ctx, RULES) == T0 + 131 + RULES.qa_silence_s
    assert _says(transition(ctx, Tick(ts=T0 + 140), RULES)) == []
    step = transition(ctx, Tick(ts=T0 + 131 + RULES.qa_silence_s), RULES)
    assert step.ctx.state == S.evaluating and _types(step) == ["say", "run_evaluation"]


# --- M5: skip_coding ends the R5 last-answer hold ----------------------------------------------

def test_skip_coding_after_the_held_last_answer_clears_the_hold():
    ctx = apply(_in_qa(skip_coding=True, closing_minutes=5),
                AgentTurn(ts=T0 + 125, trigger="qa_start", text="Câu hỏi duy nhất?"),
                CandidateSpoke(ts=T0 + 130, text="Dạ em trả lời thế này ạ"),
                AgentTurn(ts=T0 + 131, trigger="qa_answer", text=None, end_qa=True))  # plan ran out mid-answer
    assert ctx.state == S.in_qa and ctx.qa_end_due is not None and ctx.qa_answer_started_at == T0 + 130
    step = transition(ctx, Tick(ts=ctx.qa_end_due), RULES)
    assert step.ctx.state == S.in_closing and _types(step) == ["part_intro", "request_agent_turn"]
    assert step.ctx.qa_end_due is None and step.ctx.qa_answer_started_at is None


# --- M7: the closing silence counts from the end of the agent's playout (R6) -------------------

def _answered(spoke_at=None):
    from app.contracts import AgentSpoke

    ctx = apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE),
                CandidateSpoke(ts=T0 + 140, text="Team mình làm việc remote không ạ?"),
                AgentTurn(ts=T0 + 145, trigger="closing_answer", text="Một câu trả lời dài về cách team làm việc."))
    return apply(ctx, AgentSpoke(ts=spoke_at)) if spoke_at is not None else ctx


def test_long_closing_answer_counts_the_silence_from_playout_end():
    ctx = _answered(spoke_at=T0 + 175)  # the answer finished playing 30 s after the turn
    assert ctx.silence_due == T0 + 175 + RULES.qa_silence_s
    assert apply(ctx, Tick(ts=T0 + 145 + RULES.qa_silence_s)).state == S.in_closing
    assert apply(ctx, Tick(ts=T0 + 175 + RULES.qa_silence_s - 1)).state == S.in_closing
    step = transition(ctx, Tick(ts=T0 + 175 + RULES.qa_silence_s), RULES)
    assert step.ctx.state == S.evaluating and _types(step) == ["say", "run_evaluation"]


def test_closing_without_a_spoke_signal_counts_from_the_turn():
    ctx = _answered()
    assert ctx.silence_due == T0 + 145 + RULES.qa_silence_s  # unchanged when the worker sends no agent_spoke
    assert apply(ctx, Tick(ts=T0 + 145 + RULES.qa_silence_s)).state == S.evaluating


def test_agent_spoke_while_the_candidates_question_waits_keeps_the_closing_clock_off():
    from app.contracts import AgentSpoke

    ctx = apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE),
                CandidateSpoke(ts=T0 + 140, text="Team mình làm việc remote không ạ?"))
    step = transition(ctx, AgentSpoke(ts=T0 + 150), RULES)
    assert step.ctx.silence_due is None and step.effects == [] and step.rejected is None


def test_mic_off_line_playout_end_rebases_the_closing_silence():
    from app.contracts import AgentSpoke

    line_at = T0 + 132 + RULES.mic_muted_s
    ctx = apply(_invited_muted(), Tick(ts=line_at), AgentSpoke(ts=line_at + 4))
    assert ctx.silence_due == line_at + 4 + RULES.qa_silence_s


# --- M8 -------------------------------------------------------------------------------------

def test_the_invitation_is_not_merged_into():
    # M8.1: the first candidate turn of the closing part is never folded into a Q&A answer
    from app.contracts import SessionPhase

    ctx = apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE))
    step = transition(ctx, CandidateSpoke(ts=T0 + 140, text="Có làm remote không ạ?", merge=True), RULES)
    assert _types(step) == ["request_agent_turn"] and step.ctx.transcript.turns[-1].phase == SessionPhase.closing
    assert step.ctx.transcript.turns[-2].content == CLOSING_INVITE


def test_a_mic_line_said_in_coding_does_not_silence_the_closing_line():
    # M8.2: muted since an earlier part (line already said there): the closing part gets its own line
    from app.contracts import CandidateMic
    from app.orchestrator.fsm import MIC_OFF

    ctx = apply(_in_qa(skip_coding=True, closing_minutes=5), CandidateMic(ts=T0 + 121, muted=True),
                AgentTurn(ts=T0 + 122, trigger="qa_start", text="Câu hỏi?"),
                Tick(ts=T0 + 127))
    assert ctx.mic_line_said is True and ctx.state == S.in_qa
    ctx = apply(ctx, AgentTurn(ts=T0 + 128, trigger="qa_silence", text=None, end_qa=True),
                AgentTurn(ts=T0 + 129, trigger="closing_start", text=CLOSING_INVITE))
    assert ctx.state == S.in_closing and ctx.mic_line_said is False
    step = transition(ctx, Tick(ts=T0 + 130), RULES)
    assert _says(step) == [MIC_OFF]


def test_a_done_closing_reply_is_not_spoken_before_the_thanks():
    # M8.3: done=true -> no LLM goodbye; the FSM's THANKS is the only one
    from app.orchestrator.fsm import THANKS

    ctx = apply(_closing().ctx, AgentTurn(ts=T0 + 131, trigger="closing_start", text=CLOSING_INVITE),
                CandidateSpoke(ts=T0 + 140, text="Dạ vậy là đủ rồi ạ"))
    reply = LiveInterview(_FakeClient(ClosingAnswer(answer="Cảm ơn bạn nhiều nhé!", done=True))).next_turn(
        ctx, "closing_answer")
    assert reply.text is None and reply.end_qa is True
    step = transition(ctx, AgentTurn(ts=T0 + 145, trigger="closing_answer", text=reply.text, log=reply.log,
                                     end_qa=reply.end_qa), RULES)
    assert step.ctx.state == S.evaluating and _says(step) == [THANKS]
    assert step.ctx.transcript.turns[-1].role == "candidate"
