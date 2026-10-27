"""FSM trace -> worker actions: a pure translation, no VoxHire, no I/O."""

from langgraph.checkpoint.memory import MemorySaver

from app.contracts import (
    CandidateJoined,
    PartSubmitted,
    PrecheckResult,
    SeniorityLevel,
    Variant,
)
from app.orchestrator.actions import (
    END_STATES,
    FAILED_LINE,
    actions_from_trace,
    intro_line,
)
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm import REJOIN
from app.orchestrator.graph import Session
from test.orchestrator.factories import T0, make_request

CODING_INTRO = "Bây giờ là phần làm bài: 1 bài trong 15 phút. Đề đã hiện trên màn hình."


def _e(frm, to, event, effects=()):
    """One trace element in the format Runner.process produces."""
    return {"event": event, "from": frm, "to": to, "rejected": None, "effects": list(effects)}


def _turn(frm, to, text, effects=()):
    return _e(frm, to, {"type": "agent_turn", "trigger": "x", "text": text}, effects)


def _intro(phase, items, minutes):
    return {"type": "part_intro", "phase": phase, "items": items, "minutes": minutes}


def _say(text):
    return {"type": "say", "text": text}


def test_quiz_intro_and_timer_warning_are_silent():
    trace = [_e("in_precheck", "in_quiz", {"type": "precheck_result"},
                [_intro("quiz", 8, 10), {"type": "timer_warning"}])]
    assert actions_from_trace(trace) == []


def test_agent_turn_text_is_said_and_empty_turn_is_not():
    trace = [_turn("in_qa", "in_qa", "Câu 1?"), _turn("in_qa", "in_qa", None),
             _turn("in_qa", "in_qa", "")]
    assert actions_from_trace(trace) == [{"say": "Câu 1?"}]


def test_entering_coding_switches_screen_before_intro():
    trace = [
        _e("in_qa", "in_coding", {"type": "part_submitted"},
           [_intro("coding", 1, 15), {"type": "request_agent_turn"}]),
        _turn("in_coding", "in_coding", "Bài 1: ..."),
    ]
    assert actions_from_trace(trace) == [
        {"switch_mode": "code"}, {"say": CODING_INTRO}, {"say": "Bài 1: ..."}]


def test_rejoin_into_coding_switches_screen():
    trace = [
        _e("disconnected", "in_coding", {"type": "candidate_rejoined"},
           [{"type": "notify_hr"}, _say(REJOIN), _say("Bài 1: ...")]),
    ]
    assert actions_from_trace(trace) == [
        {"switch_mode": "code"}, {"say": REJOIN}, {"say": "Bài 1: ..."}]


def test_staying_in_coding_does_not_switch_again():
    trace = [_e("in_coding", "in_coding", {"type": "candidate_spoke"}, [_say("Ok")])]
    assert actions_from_trace(trace) == [{"say": "Ok"}]


def test_project_phase_uses_coding_intro():
    assert intro_line("project", 2, 30) == (
        "Bây giờ là phần làm bài: 2 bài trong 30 phút. Đề đã hiện trên màn hình.")
    assert intro_line("coding", 1, 15) == CODING_INTRO
    assert intro_line("qa", 5, 12) == "Phần hỏi đáp có 5 câu, trong khoảng 12 phút."
    assert intro_line("quiz", 8, 10) is None
    assert intro_line("nope", 1, 1) is None


def test_thanks_comes_before_end_and_end_once():
    trace = [
        _e("in_coding", "evaluating", {"type": "part_submitted"}, [_say("Cảm ơn bạn")]),
        _e("evaluating", "awaiting_review", {"type": "evaluation_done"}),
    ]
    assert actions_from_trace(trace) == [{"say": "Cảm ơn bạn"}, {"end": True}]


def test_end_is_emitted_once_and_last_even_with_several_end_entries():
    trace = [
        _e("in_coding", "evaluating", {"type": "part_submitted"}),
        _e("evaluating", "awaiting_hr", {"type": "evaluation_done"}),
        _turn("awaiting_hr", "awaiting_hr", "late"),
    ]
    assert actions_from_trace(trace) == [{"say": "late"}, {"end": True}]


def test_failed_says_failed_line_then_end():
    trace = [_e("in_qa", "failed", {"type": "agent_failed"})]
    assert actions_from_trace(trace) == [{"say": FAILED_LINE}, {"end": True}]
    assert FAILED_LINE.startswith("Xin lỗi, hệ thống đang gặp sự cố")


def test_awaiting_hr_ends():
    trace = [_e("in_coding", "awaiting_hr", {"type": "evaluation_done"})]
    assert actions_from_trace(trace) == [{"end": True}]


def test_moving_between_end_states_does_not_end_again():
    trace = [_e("evaluating", "awaiting_hr", {"type": "evaluation_done"})]
    assert actions_from_trace(trace) == []


def test_end_states_constant():
    assert END_STATES == {"evaluating", "awaiting_review", "awaiting_hr",
                          "completed", "failed", "canceled"}


def test_real_trace_from_mock_session():
    s = Session.create("a-1", make_request(SeniorityLevel.junior), Variant.V3,
                       mock_ports(), TimingRules(), MemorySaver())
    s.send(CandidateJoined(ts=T0))
    s.send(PrecheckResult(ts=T0 + 1, passed=True, consent=True))
    acts = actions_from_trace(s.send(PartSubmitted(ts=T0 + 2)))
    says = [a["say"] for a in acts if "say" in a]
    assert says, acts
    assert not any("Câu hỏi trắc nghiệm" in t for t in says)
    assert {"end": True} not in acts
