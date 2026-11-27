"""v2 worker events: ``t0`` of ``candidate_joined`` and the interviewer's ``interviewer_joined`` / ``_left`` /
``_spoke`` (spec 5.2, 6.3, 8.1)."""

import pytest
from pydantic import ValidationError

from app.contracts import (
    EVENT_ADAPTER,
    EXTERNAL_EVENTS,
    AsrSegment,
    CandidateJoined,
    CandidateSpoke,
    InterviewerJoined,
    InterviewerLeft,
    InterviewerSpoke,
    PrecheckResult,
    TranscriptTurn,
)
from app.orchestrator.fsm import LIVE_FIELDS, transition
from app.orchestrator.store.sessions import BACKEND_EVENTS
from app.orchestrator.background.webhooks import t0_of
from test.orchestrator.factories import RULES, S, V2_T0, at_state, make_spec, v2_apply, v2_ctx

PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)
IN_PARTS = V2_T0 + 60
EPOCH_A, EPOCH_B = 1_794_600_000.0, 1_794_600_123.5
IV = "iv-s-1-1"
IV_NAME = "Nguyen Van Phong-Vấn"


def _quan_sat():
    return v2_apply(v2_ctx(make_spec("screening", "quan_sat")), CandidateJoined(ts=V2_T0), PRECHECK)


def _step(ctx, event):
    step = transition(ctx, event, RULES)
    assert step.rejected is None, step.rejected
    return step


def _rejected(ctx, event) -> str:
    step = transition(ctx, event, RULES)
    assert step.rejected is not None, f"{event.type} was accepted"
    assert step.ctx.transcript.turns == ctx.transcript.turns
    return step.rejected


def _joined(at=IN_PARTS, name=IV_NAME):
    return InterviewerJoined(ts=at, participant_id=IV, name=name)


# ---------------------------------------------------------------------------
# t0
# ---------------------------------------------------------------------------


def test_t0_from_the_first_join_is_kept():
    ctx = v2_ctx()
    early = V2_T0 - 3600  # before the link opens: the candidate waits in ``scheduled``
    ctx = v2_apply(ctx, CandidateJoined(ts=early, t0=EPOCH_A))
    assert ctx.state == S.scheduled and ctx.t0 == EPOCH_A
    ctx = v2_apply(ctx, CandidateJoined(ts=early + 60, t0=EPOCH_B))  # the worker restarted and joins again
    assert ctx.t0 == EPOCH_A
    assert ctx.t0 == EPOCH_A and t0_of(ctx) == EPOCH_A


def test_t0_is_taken_by_the_first_join_that_has_one():
    ctx = v2_apply(v2_ctx(), CandidateJoined(ts=V2_T0 - 3600), CandidateJoined(ts=V2_T0 - 3500, t0=EPOCH_B))
    assert ctx.state == S.scheduled and ctx.t0 == EPOCH_B


def test_t0_missing_falls_back_to_joined_at_then_scheduled_at():
    ctx = v2_ctx()
    assert ctx.t0 is None and t0_of(ctx) == ctx.request.scheduled_at
    ctx = v2_apply(ctx, CandidateJoined(ts=V2_T0))
    assert ctx.t0 is None and t0_of(ctx) == ctx.joined_at == V2_T0


def test_t0_in_milliseconds_is_rejected():
    for bad in (EPOCH_A * 1000, 5.0, -1.0):
        with pytest.raises(ValidationError):
            CandidateJoined(ts=1.0, t0=bad)
        with pytest.raises(ValueError):
            EVENT_ADAPTER.validate_python({"type": "candidate_joined", "ts": 1.0, "t0": bad})
    assert EVENT_ADAPTER.validate_python({"type": "candidate_joined", "ts": 1.0}).t0 is None


def test_t0_is_a_live_field():
    assert "t0" in LIVE_FIELDS


# ---------------------------------------------------------------------------
# interviewer_joined / interviewer_left
# ---------------------------------------------------------------------------


def test_new_events_are_parsed_registered_and_worker_sent():
    j = EVENT_ADAPTER.validate_python({"type": "interviewer_joined", "ts": 1.0, "participant_id": IV})
    left = EVENT_ADAPTER.validate_python({"type": "interviewer_left", "ts": 1.0, "participant_id": "hr-u_1"})
    s = EVENT_ADAPTER.validate_python({"type": "interviewer_spoke", "ts": 1.0, "participant_id": IV, "text": "Xin chào"})
    assert isinstance(j, InterviewerJoined) and isinstance(left, InterviewerLeft) and isinstance(s, InterviewerSpoke)
    assert j.name == "" and s.asr is None
    kinds = {"interviewer_joined", "interviewer_left", "interviewer_spoke"}
    assert kinds <= EXTERNAL_EVENTS and not kinds & BACKEND_EVENTS  # the worker sends them
    for bad in ({"participant_id": "cand-1"}, {"participant_id": "iv-"}, {"participant_id": "iv-" + "a" * 161},
                {"participant_id": IV, "name": "n" * 201}):
        with pytest.raises(ValueError):
            EVENT_ADAPTER.validate_python({"type": "interviewer_joined", "ts": 1.0, **bad})
    for bad in ("", "x" * 4001):
        with pytest.raises(ValueError):
            EVENT_ADAPTER.validate_python({"type": "interviewer_spoke", "ts": 1.0, "participant_id": IV, "text": bad})


def test_interviewer_joined_in_quan_sat_notifies_without_name():
    ctx = _quan_sat()
    step = _step(ctx, _joined())
    assert step.ctx.state == ctx.state and step.ctx.deadline == ctx.deadline
    assert [(e.type, e.kind, e.message) for e in step.effects] == [
        ("notify_hr", "interviewer_joined", "Người phỏng vấn đã vào phòng")]
    left = _step(step.ctx, InterviewerLeft(ts=IN_PARTS + 60, participant_id=IV, name=IV_NAME))
    assert [(e.kind, e.message) for e in left.effects] == [("interviewer_left", "Người phỏng vấn đã rời phòng")]
    for e in step.effects + left.effects:
        assert IV_NAME not in e.message and IV not in e.message


def test_interviewer_joined_before_the_candidate_is_a_notice_in_any_state():
    ctx = v2_ctx(make_spec("screening", "quan_sat"))
    assert ctx.state == S.scheduled
    step = _step(ctx, _joined(at=V2_T0 - 600))
    assert step.ctx.state == S.scheduled and [e.kind for e in step.effects] == ["interviewer_joined"]


def test_interviewer_joined_in_oa_only_logs():
    ctx = v2_apply(v2_ctx(make_spec("oa")), CandidateJoined(ts=V2_T0), PRECHECK)
    for event in (_joined(), InterviewerLeft(ts=IN_PARTS + 5, participant_id=IV)):
        step = _step(ctx, event)
        assert [e for e in step.effects if e.type == "notify_hr"] == [] and step.ctx.state == ctx.state


def test_interviewer_joined_in_screening_ai_only_logs():
    ctx = v2_apply(v2_ctx(), CandidateJoined(ts=V2_T0), PRECHECK)
    assert _step(ctx, _joined()).effects == []
    assert _step(ctx, InterviewerLeft(ts=IN_PARTS + 5, participant_id=IV)).effects == []


def test_interviewer_events_are_rejected_in_a_v1_session():
    ctx = at_state(S.in_qa)
    assert ctx.spec is None
    for event in (_joined(), InterviewerLeft(ts=IN_PARTS, participant_id=IV),
                  InterviewerSpoke(ts=IN_PARTS, participant_id=IV, text="Xin chào")):
        assert "v2" in _rejected(ctx, event)


# ---------------------------------------------------------------------------
# interviewer_spoke
# ---------------------------------------------------------------------------


def test_interviewer_spoke_goes_to_the_transcript_with_name():
    ctx = _quan_sat()
    assert ctx.state == S.in_qa
    step = _step(ctx, InterviewerSpoke(ts=IN_PARTS + 10, participant_id=IV, name=IV_NAME, text="Bạn giới thiệu về mình nhé"))
    assert step.effects == []  # the AI never speaks in quan_sat
    turn = step.ctx.transcript.turns[-1]
    assert (turn.role, turn.name, turn.content, turn.ts) == ("interviewer", IV_NAME, "Bạn giới thiệu về mình nhé", IN_PARTS + 10)
    assert turn.phase is not None
    step = _step(step.ctx, CandidateSpoke(ts=IN_PARTS + 20, text="Dạ em chào anh"))
    assert [t.role for t in step.ctx.transcript.turns] == ["interviewer", "candidate"]
    assert step.ctx.transcript.turns[-1].name is None


def test_interviewer_spoke_keeps_the_asr_log_of_its_turn():
    seg = AsrSegment(raw="xin chao")
    step = _step(_quan_sat(), InterviewerSpoke(ts=IN_PARTS + 10, participant_id=IV, text="xin chào", asr=[seg]))
    assert [(a.turn_index, a.ts) for a in step.ctx.asr_log] == [(0, IN_PARTS + 10)]


def test_interviewer_spoke_in_human_coding():
    spec = make_spec("human")
    spec = spec.model_copy(update={"human": spec.human.model_copy(update={"start_section": "coding"})})
    ctx = v2_apply(v2_ctx(spec), CandidateJoined(ts=V2_T0), PRECHECK)
    assert ctx.state == S.in_coding
    step = _step(ctx, InterviewerSpoke(ts=IN_PARTS + 10, participant_id=IV, name="A", text="Bạn chạy thử xem"))
    assert step.effects == [] and step.ctx.transcript.turns[-1].role == "interviewer"


def test_interviewer_spoke_outside_a_part_is_rejected():
    event = InterviewerSpoke(ts=V2_T0 + 5, participant_id=IV, text="Xin chào")
    assert "does not accept" in _rejected(v2_ctx(make_spec("screening", "quan_sat")), event)  # scheduled
    ctx = v2_apply(v2_ctx(make_spec("screening", "quan_sat")), CandidateJoined(ts=V2_T0))
    assert ctx.state == S.precheck
    _rejected(ctx, event)  # precheck


def test_interviewer_spoke_outside_quan_sat_is_rejected():
    ai = v2_apply(v2_ctx(), CandidateJoined(ts=V2_T0), PRECHECK)
    assert "quan_sat" in _rejected(ai, InterviewerSpoke(ts=IN_PARTS + 5, participant_id=IV, text="Xin chào"))


def test_v1_transcript_turns_unchanged():
    agent = TranscriptTurn(role="agent", content="Chào bạn")
    cand = TranscriptTurn(role="candidate", content="Dạ chào")
    assert agent.name is None and cand.name is None and agent.model_dump()["role"] == "agent"
    assert TranscriptTurn(role="interviewer", content="x", name="A").role == "interviewer"
    with pytest.raises(ValidationError):
        TranscriptTurn(role="hr", content="x")
