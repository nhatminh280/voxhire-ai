"""Task 3.1: contracts for one session — answer capture, pause, manual drive (SOW-11)."""

import pytest
from pydantic import TypeAdapter, ValidationError

from app.contracts import (
    EVENT_ADAPTER,
    EXTERNAL_EVENTS,
    AnswerEndReason,
    Drive,
    Effect,
    InterviewContext,
    InterviewRequest,
    SeniorityLevel,
)
from app.orchestrator.config import directive_for

NEW_EVENTS = [
    {"type": "speech_started", "ts": 1},
    {"type": "speech_fragment", "ts": 2, "text": "Xin chào", "ts_start": 1.0, "ts_end": 2.0},
    {"type": "answer_done", "ts": 3},
    {"type": "mic_silent", "ts": 40, "since": 10},
    {"type": "ticket_raised", "ts": 5, "ticket_id": "t1", "category": "audio", "blocking": True},
    {"type": "resume", "ts": 6, "by": "hr"},
    {"type": "tts_failed", "ts": 7, "line_id": "are_you_done"},
    {"type": "phase_advance", "ts": 8},
    {"type": "problem_push", "ts": 9, "problem_ref": "abc@2"},
    {"type": "interviewer_spoke", "ts": 10, "text": "Tell me more"},
]


@pytest.mark.parametrize("raw", NEW_EVENTS, ids=[e["type"] for e in NEW_EVENTS])
def test_new_events_parse_and_are_external(raw):
    ev = EVENT_ADAPTER.validate_python(raw)
    assert ev.type == raw["type"]
    assert ev.event_id is None
    assert raw["type"] in EXTERNAL_EVENTS


def test_every_event_may_carry_an_event_id():
    ev = EVENT_ADAPTER.validate_python({"type": "candidate_spoke", "ts": 1, "text": "hi", "event_id": "e-1"})
    assert ev.event_id == "e-1"


def test_ticket_category_is_a_closed_set():
    with pytest.raises(ValidationError):
        EVENT_ADAPTER.validate_python({"type": "ticket_raised", "ts": 1, "ticket_id": "t", "category": "x"})


def test_new_effects_parse():
    effects = TypeAdapter(list[Effect]).validate_python([
        {"type": "play_question", "question_id": "q1", "text": "Câu 1", "audio_key": "tts/q1.wav"},
        {"type": "say_line", "line_id": "are_you_done", "text": "Bạn đã trả lời xong chưa?"},
        {"type": "show_text", "text": "Câu 1"},
        {"type": "save_answer", "question_id": "q1", "question_text": "Câu 1",
         "t_question_start": 1, "t_answer_end": 9, "transcript": "…", "end_reason": "button"},
    ])
    assert [e.type for e in effects] == ["play_question", "say_line", "show_text", "save_answer"]
    assert effects[3].end_reason is AnswerEndReason.button


def test_request_defaults_keep_the_single_session_flow():
    req = InterviewRequest(position="BE", jd="JD", level=SeniorityLevel.junior, scheduled_at=0)
    assert req.drive is Drive.auto and req.session_id is None and req.snapshot is None


def test_context_starts_unpaused_with_no_cursor():
    req = InterviewRequest(position="BE", jd="JD", level=SeniorityLevel.junior, scheduled_at=0)
    ctx = InterviewContext(interview_id="i", request=req, directive=directive_for(req.level))
    assert ctx.paused_reason is None and ctx.cursor is None and ctx.seen_event_ids == []
