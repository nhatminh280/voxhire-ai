"""S2: the candidate muted their own mic. FSM rules: one fixed line after 5 s while an answer is
awaited, the silence clock frozen while muted, a re-ask (trigger ``mic_back``) when the mic is back."""

from app.contracts import (
    AgentTurn,
    CandidateLeft,
    CandidateMic,
    CandidateRejoined,
    CandidateSpoke,
    GuardResult,
    InterviewState as S,
    PartSubmitted,
    QuestionDraft,
    QuestionSource,
    Tick,
)
from app.orchestrator.fsm import MIC_BACK, MIC_OFF, REJOIN, mic_line_due, transition
from test.orchestrator.factories import RULES, T0, apply, at_state

MAIN = "Câu 1?"
FOLLOW_UP = "Bạn xử lý lỗi đó thế nào?"


def _says(step):
    return [e.text for e in step.effects if e.type == "say"]


def _requests(step):
    return [e.trigger for e in step.effects if e.type == "request_agent_turn"]


def _draft(main_index=None, source=QuestionSource.generated, move=""):
    return QuestionDraft(source=source, guard=GuardResult.passed, main_index=main_index, move=move)


def _asked(ts=T0 + 130):
    """In Q&A, the agent has just asked main question 0."""
    return apply(at_state(S.in_qa), AgentTurn(
        ts=ts, trigger="qa_start", text=MAIN, log=_draft(0, QuestionSource.prewritten)))


def _muted_with_line(muted_at=T0 + 131):
    """Muted at ``muted_at`` and the mic line said; returns the ctx."""
    ctx = apply(_asked(), CandidateMic(ts=muted_at, muted=True))
    return transition(ctx, Tick(ts=muted_at + RULES.mic_muted_s), RULES).ctx


def test_muted_while_waiting_says_mic_line_after_5s():
    ctx = apply(_asked(), CandidateMic(ts=T0 + 131, muted=True))
    assert ctx.mic_muted_at == T0 + 131 and not ctx.mic_line_said
    assert _says(transition(ctx, Tick(ts=T0 + 135), RULES)) == []
    step = transition(ctx, Tick(ts=T0 + 136), RULES)
    assert _says(step) == [MIC_OFF] and step.ctx.mic_line_said
    assert _says(transition(step.ctx, Tick(ts=T0 + 140), RULES)) == []  # once per mute


def test_mic_line_is_not_written_to_the_transcript():
    ctx = _muted_with_line()
    assert [t.content for t in ctx.transcript.turns] == [MAIN]


def test_silence_nudge_frozen_while_muted():
    ctx = apply(_asked(), CandidateMic(ts=T0 + 131, muted=True))
    step = transition(ctx, Tick(ts=T0 + 131 + RULES.qa_silence_s + 10), RULES)
    assert "qa_silence" not in _requests(step) and _requests(step) == []


def test_unmute_after_mic_line_reasks_open_question():
    ctx = _muted_with_line()
    step = transition(ctx, CandidateMic(ts=T0 + 150, muted=False), RULES)
    assert _says(step) == [MIC_BACK, MAIN]
    last = step.ctx.question_log[-1]
    assert (last.move, last.trigger, last.final_source) == ("reask", "mic_back", "reask")
    assert step.ctx.silence_due == T0 + 150 + RULES.qa_silence_s
    assert step.ctx.mic_muted_at is None and not step.ctx.mic_line_said


def test_short_mute_only_restarts_silence():
    ctx = apply(_asked(), CandidateMic(ts=T0 + 140, muted=True))
    step = transition(ctx, CandidateMic(ts=T0 + 142, muted=False), RULES)
    assert step.effects == [] and step.rejected is None
    assert step.ctx.silence_due == T0 + 142 + RULES.qa_silence_s
    assert step.ctx.mic_muted_at is None


def test_unmute_without_a_mute_is_a_noop():
    ctx = _asked()
    step = transition(ctx, CandidateMic(ts=T0 + 140, muted=False), RULES)
    assert step.effects == [] and step.ctx.silence_due == ctx.silence_due


def test_second_mute_event_keeps_the_first_time():
    ctx = apply(_asked(), CandidateMic(ts=T0 + 131, muted=True), CandidateMic(ts=T0 + 133, muted=True))
    assert ctx.mic_muted_at == T0 + 131


def test_no_mic_line_while_candidate_is_answering():
    ctx = apply(_asked(), CandidateSpoke(ts=T0 + 140, text="Em nghĩ là"), CandidateMic(ts=T0 + 141, muted=True))
    assert mic_line_due(ctx, RULES) is None
    assert _says(transition(ctx, Tick(ts=T0 + 151), RULES)) == []


def test_no_mic_line_after_qa_ran_out():
    ctx = apply(_asked(), CandidateMic(ts=T0 + 131, muted=True))
    ctx = ctx.model_copy(update={"qa_time_up": True})
    assert mic_line_due(ctx, RULES) is None


def test_mic_line_due_value():
    ctx = apply(_asked(), CandidateMic(ts=T0 + 131, muted=True))
    assert mic_line_due(ctx, RULES) == T0 + 131 + RULES.mic_muted_s
    assert mic_line_due(ctx.model_copy(update={"mic_line_said": True}), RULES) is None
    assert mic_line_due(_asked(), RULES) is None  # not muted


def test_coding_mute_is_silent_but_freezes_nudges():
    ctx = at_state(S.in_coding)
    ctx = apply(ctx, CandidateMic(ts=ctx.problem_started_at + 1, muted=True))
    step = transition(ctx, Tick(ts=ctx.problem_started_at + RULES.coding_silence_s + 5), RULES)
    assert _says(step) == [] and _requests(step) == []
    assert mic_line_due(ctx, RULES) is None


def test_review_window_mute_gets_mic_line():
    ctx = at_state(S.in_coding)
    ctx = apply(ctx, PartSubmitted(ts=T0 + 300),
                AgentTurn(ts=T0 + 302, trigger="problem_submitted", text="Độ phức tạp là gì?"),
                CandidateMic(ts=T0 + 303, muted=True))
    assert _says(transition(ctx, Tick(ts=T0 + 307), RULES)) == []
    step = transition(ctx, Tick(ts=T0 + 308), RULES)
    assert _says(step) == [MIC_OFF]
    back = transition(step.ctx, CandidateMic(ts=T0 + 320, muted=False), RULES)
    assert _says(back) == [MIC_BACK, "Độ phức tạp là gì?"]


def test_left_clears_mic_state():
    ctx = apply(_muted_with_line(), CandidateLeft(ts=T0 + 200))
    assert ctx.mic_muted_at is None and not ctx.mic_line_said


def test_mic_event_outside_session_is_a_noop():
    ctx = at_state(S.scheduled)
    step = transition(ctx, CandidateMic(ts=T0 - 100, muted=True), RULES)
    assert step.rejected is None and step.effects == []
    assert step.ctx.mic_muted_at is None


def test_mic_event_while_disconnected_is_a_noop():
    ctx = apply(_asked(), CandidateLeft(ts=T0 + 140))
    step = transition(ctx, CandidateMic(ts=T0 + 141, muted=True), RULES)
    assert step.rejected is None and step.effects == [] and step.ctx.mic_muted_at is None


def test_rejoin_after_mic_back_reask_keeps_followup():
    ctx = apply(
        _asked(),
        CandidateSpoke(ts=T0 + 140, text="Em dùng cache"),
        AgentTurn(ts=T0 + 141, trigger="qa_answer", text=FOLLOW_UP, log=_draft(move="probe")),
        CandidateMic(ts=T0 + 145, muted=True),
    )
    ctx = transition(ctx, Tick(ts=T0 + 150), RULES).ctx  # MIC_OFF
    step = transition(ctx, CandidateMic(ts=T0 + 160, muted=False), RULES)
    assert _says(step) == [MIC_BACK, FOLLOW_UP]
    ctx = apply(step.ctx, CandidateLeft(ts=T0 + 170))
    rejoined = transition(ctx, CandidateRejoined(ts=T0 + 200), RULES)
    assert _says(rejoined) == [REJOIN, FOLLOW_UP]  # not main question 0
