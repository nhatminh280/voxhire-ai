"""R2: the FSM's own spoken lines (thanks, mic, rejoin, time-up) follow the session language.

Everything the candidate hears is in the case language: an English session gets English lines with no
Vietnamese marks; a Vietnamese session (and a v1 one, no spec) keeps the Vietnamese constants unchanged."""

import pytest

from app.contracts import (
    AgentTurn,
    CandidateJoined,
    CandidateLeft,
    CandidateMic,
    CandidateRejoined,
    GuardResult,
    PrecheckResult,
    QuestionDraft,
    QuestionSource,
    Tick,
)
from app.orchestrator.fsm import (
    MIC_BACK,
    MIC_BACK_EN,
    MIC_OFF,
    MIC_OFF_EN,
    REJOIN,
    REJOIN_EN,
    THANKS,
    THANKS_EN,
    TIME_UP,
    TIME_UP_EN,
    transition,
)
from app.text_vi import has_vietnamese_marks
from test.orchestrator.factories import RULES, S, V2_T0, at_state, make_spec, v2_ctx

JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)
VI_LINES = {"thanks": THANKS, "mic_off": MIC_OFF, "mic_back": MIC_BACK, "rejoin": REJOIN}
EN_LINES = {"thanks": THANKS_EN, "mic_off": MIC_OFF_EN, "mic_back": MIC_BACK_EN, "rejoin": REJOIN_EN}


def _run(ctx, *events):
    says = []
    for ev in events:
        step = transition(ctx, ev, RULES)
        assert step.rejected is None, f"{ev.type} rejected: {step.rejected}"
        ctx, says = step.ctx, says + [e.text for e in step.effects if e.type == "say"]
    return ctx, says


def _asked(lang):
    """A screening/ai session in ``lang`` with main question 0 just asked."""
    draft = QuestionDraft(source=QuestionSource.prewritten, guard=GuardResult.not_applicable, main_index=0)
    ctx, _ = _run(v2_ctx(make_spec("screening", "ai", language=lang)), JOIN, PRECHECK,
                  AgentTurn(ts=V2_T0 + 61, trigger="qa_start", text="Question 1?", log=draft))
    assert ctx.state == S.in_qa
    return ctx


def _spoken(lang) -> dict[str, list[str]]:
    """Every fixed FSM line one session in ``lang`` says, by kind."""
    ctx = _asked(lang)
    ctx, _ = _run(ctx, CandidateMic(ts=V2_T0 + 62, muted=True))
    ctx, mic_off = _run(ctx, Tick(ts=V2_T0 + 62 + RULES.mic_muted_s))
    ctx, mic_back = _run(ctx, CandidateMic(ts=V2_T0 + 70, muted=False))
    ctx, _ = _run(ctx, CandidateLeft(ts=V2_T0 + 80))
    ctx, rejoin = _run(ctx, CandidateRejoined(ts=V2_T0 + 90))
    _, thanks = _run(ctx, AgentTurn(ts=V2_T0 + 100, trigger="qa_answer", text=None))
    return {"mic_off": mic_off, "mic_back": mic_back, "rejoin": rejoin, "thanks": thanks}


def test_english_session_speaks_english_fsm_lines():
    said = _spoken("en")
    for kind, line in EN_LINES.items():
        assert line in said[kind], kind
    every = [text for texts in said.values() for text in texts]
    assert every and not any(has_vietnamese_marks(text) for text in every)


def test_vietnamese_session_keeps_the_vietnamese_lines():
    said = _spoken("vi")
    for kind, line in VI_LINES.items():
        assert line in said[kind], kind


@pytest.mark.parametrize("line", [THANKS_EN, MIC_OFF_EN, MIC_BACK_EN, REJOIN_EN, TIME_UP_EN])
def test_english_lines_have_no_vietnamese_marks(line):
    assert line.strip() and not has_vietnamese_marks(line)


def test_vietnamese_constants_are_unchanged():
    assert THANKS == "Cảm ơn bạn đã tham gia buổi phỏng vấn. Buổi phỏng vấn đến đây là kết thúc."
    assert MIC_OFF == "Hình như micro của bạn đang tắt, bạn bật lên giúp mình nhé."
    assert MIC_BACK == "Micro của bạn bật lại rồi, mình nhắc lại câu hỏi nhé."
    assert TIME_UP == "Hết giờ bài này rồi, mình đã lưu bài của bạn."
    assert REJOIN == "Chào mừng bạn quay lại, mình tiếp tục nhé."


@pytest.mark.parametrize("lang, line", [("en", TIME_UP_EN), ("vi", TIME_UP)])
def test_time_up_follows_the_session_language(lang, line):
    # Only a coding part with a spoken AI says it (a v1 session today); the spec only carries the language here.
    ctx = at_state(S.in_coding)
    ctx = ctx.model_copy(update={"spec": make_spec("screening", "ai", language=lang)})
    _, says = _run(ctx, Tick(ts=ctx.deadline))
    assert says == [line]


def test_v1_session_time_up_is_vietnamese():
    ctx = at_state(S.in_coding)
    assert ctx.spec is None
    _, says = _run(ctx, Tick(ts=ctx.deadline))
    assert says == [TIME_UP]
