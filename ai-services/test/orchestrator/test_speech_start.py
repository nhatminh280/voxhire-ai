"""Candidate turns carry their real speech start (``speech_s`` on the event, ``started_at`` on the turn).

The worker sends a duration (no clock skew between machines); the FSM stores ``started_at = e.ts - speech_s``; the
evidence pack and ``answer_record`` read it, so the report's play button lands at the start of the answer.
"""

import pytest

from app.contracts import (
    AgentTurn,
    AsrLogEntry,
    AsrSegment,
    CandidateJoined,
    CandidateSpoke,
    InterviewContext,
    PrecheckResult,
    SessionPhase,
    TranscriptTurn,
)
from app.orchestrator.background.webhooks import answer_record
from app.orchestrator.evidence_pack import _transcript

from .factories import V2_T0, apply, v2_apply, v2_ctx
from .test_webhooks_answers import _agent, _cand, _qa_ctx


def _spoke(at, text="tra loi cua toi", **kw):
    return CandidateSpoke(ts=V2_T0 + at, text=text, **kw)


def _candidate_turns(ctx):
    return [t for t in ctx.transcript.turns if t.role == "candidate"]


# ----- the event field: a bad value is dropped, the turn is kept (like ``asr`` / ``parts``) -----


@pytest.mark.parametrize("value, kept", [(0, 0.0), (12.5, 12.5), (600, 600.0)])
def test_speech_s_in_range_is_kept(value, kept):
    assert CandidateSpoke.model_validate({"ts": 1, "text": "x", "speech_s": value}).speech_s == kept


@pytest.mark.parametrize("bad", [-0.1, 600.01, 1e9, "lau", "3.5", "", [3], {"a": 1}, float("nan"), float("inf"), True, None])
def test_speech_s_out_of_range_or_wrong_type_is_dropped_and_the_turn_kept(bad):
    e = CandidateSpoke.model_validate({"ts": 1, "text": "x", "speech_s": bad})
    assert e.speech_s is None and e.text == "x"


def test_no_speech_s_means_none():
    assert CandidateSpoke.model_validate({"ts": 1, "text": "x"}).speech_s is None


# ----- the FSM: started_at = ts - speech_s -----


def test_a_turn_with_speech_s_is_stamped_with_its_start():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    ctx = apply(ctx, _spoke(40, speech_s=12.5))
    (turn,) = _candidate_turns(ctx)
    assert turn.ts == V2_T0 + 40 and turn.started_at == pytest.approx(V2_T0 + 27.5, abs=1e-6)


def test_a_turn_without_speech_s_has_no_started_at():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    (turn,) = _candidate_turns(apply(ctx, _spoke(40)))
    assert turn.started_at is None


def test_a_bad_speech_s_still_gives_a_turn_without_started_at():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    ctx = apply(ctx, CandidateSpoke.model_validate({"ts": V2_T0 + 40, "text": "tra loi", "speech_s": -5}))
    (turn,) = _candidate_turns(ctx)
    assert turn.started_at is None and turn.content == "tra loi"


def test_the_start_is_not_earlier_than_the_agent_line_before_it():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 30, main=0)
    ctx = apply(ctx, _spoke(40, speech_s=500))  # a wild VAD value: before the question was even asked
    (turn,) = _candidate_turns(ctx)
    assert turn.started_at == V2_T0 + 30 and turn.started_at <= turn.ts


def test_a_quan_sat_candidate_turn_carries_the_start_too():
    from .test_fsm_v2_silent import IN_PARTS, _run, _running

    ctx, _ = _run(_running(("screening", "quan_sat")), CandidateSpoke(ts=IN_PARTS + 50, text="toi lam backend", speech_s=4))
    assert ctx.transcript.turns[0].started_at == pytest.approx(IN_PARTS + 46, abs=1e-6)


# ----- merge (S4): the earliest start stays -----


def _merge_ctx(first_speech_s):
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    ctx = apply(ctx, _spoke(40, "phan mot", **({} if first_speech_s is None else {"speech_s": first_speech_s})))
    ctx = ctx.model_copy(deep=True)
    _agent(ctx, "Ban noi ro hon?", 42, move="probe")  # the reply to the first part, never played
    return ctx


def test_a_merged_turn_keeps_the_earliest_start():
    ctx = _merge_ctx(10)  # started at 30
    ctx = apply(ctx, _spoke(50, "phan hai", merge=True, speech_s=6))  # the continuation began at 44
    (turn,) = _candidate_turns(ctx)
    assert turn.content == "phan mot phan hai" and turn.ts == V2_T0 + 50
    assert turn.started_at == pytest.approx(V2_T0 + 30, abs=1e-6)


def test_a_merge_with_an_earlier_start_than_the_turn_moves_it_earlier():
    ctx = _merge_ctx(2)  # started at 38
    ctx = apply(ctx, _spoke(50, "phan hai", merge=True, speech_s=20))  # clamped by the question at 10: 30
    (turn,) = _candidate_turns(ctx)
    assert turn.started_at == pytest.approx(V2_T0 + 30, abs=1e-6)


def test_a_merge_into_a_turn_without_start_takes_the_continuations_but_never_after_the_old_end():
    ctx = _merge_ctx(None)  # an old worker sent the first part: no start, ts 40
    ctx = apply(ctx, _spoke(50, "phan hai", merge=True, speech_s=3))  # starts at 47, later than the first part's end
    (turn,) = _candidate_turns(ctx)
    assert turn.started_at == V2_T0 + 40  # the first part's own time is the bound


def test_a_merge_without_speech_s_keeps_the_turns_start():
    ctx = _merge_ctx(10)
    ctx = apply(ctx, _spoke(50, "phan hai", merge=True))
    (turn,) = _candidate_turns(ctx)
    assert turn.started_at == pytest.approx(V2_T0 + 30, abs=1e-6)


def test_a_merge_clamps_to_the_agent_line_before_the_merged_turn():
    ctx = _merge_ctx(None)
    ctx = apply(ctx, _spoke(50, "phan hai", merge=True, speech_s=45))  # would start at 5, before the question at 10
    (turn,) = _candidate_turns(ctx)
    assert turn.started_at == V2_T0 + 10


# ----- evidence pack and answer_record read it -----


def test_transcript_start_is_the_speech_start():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    ctx = apply(ctx, _spoke(40, speech_s=12.5))
    turns = _transcript(ctx, V2_T0)
    cand = [t for t in turns if t.speaker == "candidate"][0]
    assert cand.start_s == 27.5 and cand.end_s == 40.0 and cand.start_s < cand.end_s


def test_transcript_without_started_at_is_as_before():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    ctx = apply(ctx, _spoke(40))
    cand = [t for t in _transcript(ctx, V2_T0) if t.speaker == "candidate"][0]
    assert cand.start_s == cand.end_s == 40.0


def test_transcript_start_is_the_earliest_of_started_at_first_heard_and_ts():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    ctx = apply(ctx, _spoke(40, speech_s=12.5, asr=[AsrSegment(raw="a")]))
    i = len(ctx.transcript.turns) - 1
    ctx.asr_log[:] = [AsrLogEntry(turn_index=i, ts=V2_T0 + 20, segments=[AsrSegment(raw="a")])]  # heard before
    assert [t for t in _transcript(ctx, V2_T0) if t.speaker == "candidate"][0].start_s == 20.0


def test_agent_turns_are_not_affected():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    ag = _transcript(ctx, V2_T0)[0]
    assert ag.start_s == ag.end_s == 10.0


def test_answer_record_start_uses_the_speech_start():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    ctx = apply(ctx, _spoke(40, speech_s=12.5))
    _agent(ctx, "Cau hoi 2?", 50, main=1)
    record = answer_record(ctx, 0)
    assert record["answer_start_s"] == 27.5 and record["answer_end_s"] == 40.0


def test_answer_record_without_started_at_is_as_before():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    _cand(ctx, "tra loi", 40)
    _agent(ctx, "Cau hoi 2?", 50, main=1)
    record = answer_record(ctx, 0)
    assert record["answer_start_s"] == record["answer_end_s"] == 40.0


def test_evidence_and_answer_record_agree_on_the_start():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    ctx = apply(ctx, _spoke(40.04, speech_s=12.46))
    _agent(ctx, "Cau hoi 2?", 50, main=1)
    cand = [t for t in _transcript(ctx, V2_T0) if t.speaker == "candidate"][0]
    assert cand.start_s == answer_record(ctx, 0)["answer_start_s"]


# ----- persistence: the field survives a dump / load -----


def test_started_at_round_trips_through_json():
    ctx = _qa_ctx()
    _agent(ctx, "Cau hoi 1?", 10, main=0)
    ctx = apply(ctx, _spoke(40, speech_s=12.5))
    back = InterviewContext.model_validate_json(ctx.model_dump_json())
    assert _candidate_turns(back)[0].started_at == _candidate_turns(ctx)[0].started_at is not None
    old = TranscriptTurn.model_validate({"role": "candidate", "content": "x", "ts": 1.0})
    assert old.started_at is None
