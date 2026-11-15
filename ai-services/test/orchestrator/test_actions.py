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


def test_quiz_intro_is_silent_and_timer_warning_is_a_ui_action():
    trace = [_e("in_precheck", "in_quiz", {"type": "precheck_result"},
                [_intro("quiz", 8, 10), {"type": "timer_warning", "phase": "quiz"}])]
    assert actions_from_trace(trace) == [{"ui": {"type": "ui:timer_warning", "payload": {"phase": "quiz"}}}]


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


# ---------- ui:problem / ui:timer_warning ----------

PROBLEM = {"index": 0, "total": 2, "deadline": 1000.0}
UI_PROBLEM = {"ui": {"type": "ui:problem", "payload": PROBLEM}}


def _problem_start_trace(agent_text, frm="in_coding"):
    """The request step, then the step that carries the agent's line (as Runner.process builds it)."""
    return [
        _e(frm, "in_coding", {"type": "candidate_rejoined"},
           [{"type": "request_agent_turn", "trigger": "problem_start"}]),
        _turn("in_coding", "in_coding", agent_text),
    ]


def test_problem_start_emits_ui_problem_before_say():
    acts = actions_from_trace(_problem_start_trace("Bài 1: ..."), problem=PROBLEM)
    assert acts[0] == UI_PROBLEM
    assert acts[1] == {"say": "Bài 1: ..."}
    assert len(acts) == 2


def test_ui_problem_follows_screen_switch_and_precedes_intro():
    trace = [
        _e("in_qa", "in_coding", {"type": "part_submitted"},
           [_intro("coding", 1, 15), {"type": "request_agent_turn", "trigger": "problem_start"}]),
        _turn("in_coding", "in_coding", "Bài 1: ..."),
    ]
    assert actions_from_trace(trace, problem=PROBLEM) == [
        {"switch_mode": "code"}, UI_PROBLEM, {"say": CODING_INTRO}, {"say": "Bài 1: ..."}]


def test_ui_problem_comes_after_last_qa_line_in_the_same_step():
    # the closing Q&A turn and the start of coding land in one step: its text is said first
    trace = [
        _e("in_qa", "in_coding", {"type": "agent_turn", "trigger": "qa_answer", "text": "Hết phần hỏi đáp"},
           [_intro("coding", 1, 15), {"type": "request_agent_turn", "trigger": "problem_start"}]),
        _turn("in_coding", "in_coding", "Bài 1: ..."),
    ]
    acts = actions_from_trace(trace, problem=PROBLEM)
    assert acts == [{"say": "Hết phần hỏi đáp"}, {"switch_mode": "code"}, UI_PROBLEM,
                    {"say": CODING_INTRO}, {"say": "Bài 1: ..."}]


def test_second_item_has_ui_problem_then_item_line_without_intro():
    problem = {"index": 1, "total": 2, "deadline": 2000.0}
    trace = [
        _e("in_coding", "in_coding", {"type": "agent_turn", "trigger": "problem_submitted", "text": None},
           [{"type": "request_agent_turn", "trigger": "problem_start"}]),
        _turn("in_coding", "in_coding", "Bài 2: ..."),
    ]
    assert actions_from_trace(trace, problem=problem) == [
        {"ui": {"type": "ui:problem", "payload": problem}}, {"say": "Bài 2: ..."}]


def test_rejoin_mid_item_puts_ui_problem_before_rejoin_line():
    trace = [
        _e("disconnected", "in_coding", {"type": "candidate_rejoined"},
           [{"type": "notify_hr"}, _say(REJOIN), {"type": "request_agent_turn", "trigger": "problem_start"}]),
        _turn("in_coding", "in_coding", "Bài 1: ..."),
    ]
    assert actions_from_trace(trace, problem=PROBLEM) == [
        {"switch_mode": "code"}, UI_PROBLEM, {"say": REJOIN}, {"say": "Bài 1: ..."}]


def test_silent_problem_start_turn_still_emits_ui_problem():
    assert actions_from_trace(_problem_start_trace(None), problem=PROBLEM) == [UI_PROBLEM]


def test_other_triggers_do_not_emit_ui_problem():
    trace = [_e("in_coding", "in_coding", {"type": "candidate_spoke"},
                [{"type": "request_agent_turn", "trigger": "coding_speech"}]),
             _turn("in_coding", "in_coding", "Ok")]
    assert actions_from_trace(trace, problem=PROBLEM) == [{"say": "Ok"}]


def test_no_problem_info_no_ui_problem():
    assert actions_from_trace(_problem_start_trace("Bài 1: ...")) == [{"say": "Bài 1: ..."}]
    assert actions_from_trace(_problem_start_trace("Bài 1: ..."), problem=None) == [{"say": "Bài 1: ..."}]


def test_ui_problem_once_per_request_and_before_end():
    trace = _problem_start_trace("Bài 1") + [_e("in_coding", "evaluating", {"type": "part_submitted"})]
    acts = actions_from_trace(trace, problem=PROBLEM)
    assert acts == [UI_PROBLEM, {"say": "Bài 1"}, {"end": True}]


def test_timer_warning_emits_ui_timer_warning():
    trace = [_e("in_coding", "in_coding", {"type": "tick"},
                [{"type": "timer_warning", "phase": "coding", "remaining_s": 120.0}])]
    assert actions_from_trace(trace, problem=PROBLEM) == [
        {"ui": {"type": "ui:timer_warning", "payload": {"phase": "coding"}}}]


def test_timer_warning_without_problem_info_still_emitted():
    trace = [_e("in_qa", "in_qa", {"type": "tick"}, [{"type": "timer_warning", "phase": "qa"}])]
    assert actions_from_trace(trace) == [{"ui": {"type": "ui:timer_warning", "payload": {"phase": "qa"}}}]


def test_rejoin_reasking_open_item_emits_ui_problem_after_switch():
    """M2: the item was already read out, so the rejoin re-asks with a Say: the screen still follows."""
    trace = [
        _e("disconnected", "in_coding", {"type": "candidate_rejoined"},
           [{"type": "notify_hr"}, _say(REJOIN), _say("Bài 1: ...")]),
    ]
    assert actions_from_trace(trace, problem=PROBLEM) == [
        {"switch_mode": "code"}, UI_PROBLEM, {"say": REJOIN}, {"say": "Bài 1: ..."}]


def test_entering_coding_with_problem_start_emits_one_ui_problem():
    trace = [_e("in_qa", "in_coding", {"type": "part_submitted"},
                [_intro("coding", 1, 15), {"type": "request_agent_turn", "trigger": "problem_start"}]),
             _turn("in_coding", "in_coding", "Bài 1: ...")]
    acts = actions_from_trace(trace, problem=PROBLEM)
    assert acts.count(UI_PROBLEM) == 1 and acts[:2] == [{"switch_mode": "code"}, UI_PROBLEM]


# ---------- session flow effects (task 3.6) ----------

def test_session_flow_effects_become_worker_actions():
    trace = [_e("in_phase", "in_phase", {"type": "tick"}, [
        {"type": "phase_started", "phase_id": "quiz", "kind": "quiz", "deadline": 99.0, "problem_refs": []},
        {"type": "play_question", "question_id": "q:0", "text": "Q1?", "audio_key": None},
        {"type": "say_line", "line_id": "are_you_done", "text": "Xong chưa?", "audio_key": "tts/a.wav"},
        {"type": "show_text", "text": "Q1?"},
        {"type": "save_answer", "question_id": "q:0", "question_text": "Q1?", "t_question_start": 1,
         "t_question_end": 2, "t_answer_start": 3, "t_answer_end": 9, "transcript": "x",
         "end_reason": "button"},
    ])]
    assert actions_from_trace(trace) == [
        {"ui": {"type": "ui:phase", "payload": {"phase_id": "quiz", "kind": "quiz", "deadline": 99.0,
                                                 "problem_refs": []}}},
        {"play": {"question_id": "q:0", "text": "Q1?", "audio_key": None}},
        {"say_line": {"line_id": "are_you_done", "text": "Xong chưa?", "audio_key": "tts/a.wav"}},
        {"ui": {"type": "ui:show_text", "payload": {"text": "Q1?"}}},
        {"save_answer": {"question_id": "q:0", "question_text": "Q1?", "t_question_start": 1,
                         "t_question_end": 2, "t_answer_start": 3, "t_answer_end": 9,
                         "transcript": "x", "end_reason": "button"}},
    ]


def test_pause_and_resume_reach_the_screen_and_never_end():
    trace = [_e("in_phase", "paused", {"type": "agent_failed"},
                [{"type": "notify_hr", "kind": "paused", "message": "Buổi tạm dừng: x"}]),
             _e("paused", "in_phase", {"type": "resume"},
                [{"type": "notify_hr", "kind": "resumed", "message": "Buổi tiếp tục"}])]
    assert actions_from_trace(trace) == [
        {"ui": {"type": "ui:paused", "payload": {"reason": "Buổi tạm dừng: x"}}},
        {"ui": {"type": "ui:resumed", "payload": {}}},
    ]
