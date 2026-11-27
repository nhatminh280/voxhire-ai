"""Turn pieces and ``transcript_revised``: the post-session text of a candidate turn (STT báo cáo, Task 2).

The live text stays in ``content``; a re-transcribed piece (by its ``ref``) is kept in ``InterviewContext.report_texts``
and read only by what HR sees after the session: the evidence pack, the quote-to-turn match, ``session.transcript_ready``.
"""

import pytest
from pydantic import ValidationError

from app.contracts import (
    EVENT_ADAPTER,
    EXTERNAL_EVENTS,
    REPORT_TEXTS_MAX,
    AgentTurn,
    CandidateJoined,
    CandidateSpoke,
    CompetencyScore,
    GuardResult,
    InterviewContext,
    ProctorEpisode,
    QuestionDraft,
    QuestionSource,
    Recommendation,
    ScoreCard,
    Tick,
    Track,
    TranscriptContract,
    TranscriptRevised,
    TranscriptTurn,
    TurnPart,
    post_session_text,
)
from app.orchestrator.api.auth import WORKER_EVENTS_V2, allowed_for_session
from app.orchestrator.evidence import evidence_flags
from app.orchestrator.evidence_pack import build_evidence
from app.orchestrator.fsm import LIVE_FIELDS, transition
from test.orchestrator.factories import RULES, S, T0, V2_T0, apply, at_state, make_spec, v2_apply, v2_ctx

JOIN = CandidateJoined(ts=V2_T0)
GRADING_AT = 10_000.0


def _parts(*pairs):
    return [TurnPart(ref=ref, text=text) for ref, text in pairs]


def _step(ctx, event):
    step = transition(ctx, event, RULES)
    assert step.rejected is None, step.rejected
    return step


def _revised(ref, text="chữ mới", ts=V2_T0 + 5):
    return TranscriptRevised(ts=ts, ref=ref, text=text)


def _reply(ts, text):
    draft = QuestionDraft(source=QuestionSource.generated, guard=GuardResult.passed)
    return AgentTurn(ts=ts, trigger="qa_answer", text=text, log=draft)


def _in_qa():
    return at_state(S.in_qa)


# ----- the contract -----------------------------------------------------------------------------------------


def test_spoke_parts_not_matching_text_become_one_unknown_piece():
    e = CandidateSpoke(ts=1.0, text="em dùng index", parts=_parts(("a1", "em dùng"), ("a2", "cache")))
    assert e.parts == [TurnPart(ref=None, text="em dùng index")]
    ok = CandidateSpoke(ts=1.0, text="em dùng index", parts=_parts(("a1", "em dùng"), ("a2", "index")))
    assert [p.ref for p in ok.parts] == ["a1", "a2"]
    assert CandidateSpoke(ts=1.0, text="em dùng index").parts is None  # an old worker sends none


def test_oversize_or_malformed_parts_never_refuse_the_turn():
    one_unknown = [TurnPart(ref=None, text="em dùng index")]
    too_many = [{"ref": f"a{i}", "text": "x"} for i in range(21)]
    bad_ref = [{"ref": "t 1", "text": "em dùng"}, {"ref": "t2", "text": "index"}]
    no_text = [{"ref": "t1"}]
    for bad in (too_many, bad_ref, no_text, "not a list", [5]):
        e = CandidateSpoke.model_validate({"ts": 1.0, "text": "em dùng index", "parts": bad})
        assert e.text == "em dùng index" and e.parts == one_unknown, bad
    good = [{"ref": "t1", "text": "em dùng"}, {"ref": "t2", "text": "index"}]
    assert [p.ref for p in CandidateSpoke.model_validate({"ts": 1.0, "text": "em dùng index", "parts": good}).parts] \
        == ["t1", "t2"]
    twenty = [{"ref": f"a{i}", "text": "x"} for i in range(20)]
    text = " ".join(["x"] * 20)
    assert len(CandidateSpoke.model_validate({"ts": 1.0, "text": text, "parts": twenty}).parts) == 20
    ctx = _step(_in_qa(), CandidateSpoke.model_validate({"ts": T0 + 140, "text": "em dùng index", "parts": bad_ref})).ctx
    turn = ctx.transcript.turns[-1]
    assert turn.content == "em dùng index" and [(p.ref, p.text) for p in turn.parts] == [(None, "em dùng index")]


def test_part_ref_and_revision_pattern_and_limits():
    with pytest.raises(ValidationError):
        TurnPart(ref="có dấu cách", text="x")
    with pytest.raises(ValidationError):
        TranscriptRevised(ts=1.0, ref="a" * 81, text="x")
    with pytest.raises(ValidationError):
        TranscriptRevised(ts=1.0, ref="a1", text="x" * 4001)
    e = EVENT_ADAPTER.validate_python({"type": "transcript_revised", "ts": 1.0, "ref": "p-1.2:3", "text": "ok"})
    assert isinstance(e, TranscriptRevised) and "transcript_revised" in EXTERNAL_EVENTS


def test_transcript_revised_comes_from_the_worker_for_screening_ai_only():
    assert "transcript_revised" in WORKER_EVENTS_V2
    allowed = {(st, m): allowed_for_session("transcript_revised", make_spec(st, m))
               for st, m in (("screening", "ai"), ("screening", "quan_sat"), ("human", "quan_sat"), ("oa", None))}
    assert allowed == {("screening", "ai"): True, ("screening", "quan_sat"): False, ("human", "quan_sat"): False,
                       ("oa", None): False}


# ----- the pieces on the turn -------------------------------------------------------------------------------


def test_spoke_keeps_parts():
    ctx = _step(_in_qa(), CandidateSpoke(ts=T0 + 140, text="em dùng index rồi đo", merge=False,
                                         parts=_parts(("a1", "em dùng index"), ("a2", "rồi đo")))).ctx
    turn = ctx.transcript.turns[-1]
    assert turn.content == "em dùng index rồi đo" and [(p.ref, p.text) for p in turn.parts] == [
        ("a1", "em dùng index"), ("a2", "rồi đo")]
    legacy = _step(_in_qa(), CandidateSpoke(ts=T0 + 140, text="không có mảnh")).ctx.transcript.turns[-1]
    assert legacy.parts == []  # empty = legacy: ``content`` is the one piece


def test_merge_into_last_appends_parts_in_order():
    ctx = apply(_in_qa(), CandidateSpoke(ts=T0 + 140, text="A", parts=_parts(("a", "A"))),
                _reply(T0 + 141, "Bạn nói tiếp đi?"))
    step = _step(ctx, CandidateSpoke(ts=T0 + 144, text="B", merge=True, parts=_parts(("b", "B"))))
    turn = step.ctx.transcript.turns[-1]
    assert turn.content == "A B" and [(p.ref, p.text) for p in turn.parts] == [("a", "A"), ("b", "B")]
    assert " ".join(p.text for p in turn.parts) == turn.content


def test_merge_with_a_side_without_pieces_keeps_the_invariant():
    ctx = apply(_in_qa(), CandidateSpoke(ts=T0 + 140, text="A"),
                _reply(T0 + 141, "Bạn nói tiếp đi?"))
    turn = _step(ctx, CandidateSpoke(ts=T0 + 144, text="B", merge=True, parts=_parts(("b", "B")))).ctx.transcript.turns[-1]
    assert [(p.ref, p.text) for p in turn.parts] == [(None, "A"), ("b", "B")]
    ctx = apply(_in_qa(), CandidateSpoke(ts=T0 + 140, text="A", parts=_parts(("a", "A"))),
                _reply(T0 + 141, "Bạn nói tiếp đi?"))
    turn = _step(ctx, CandidateSpoke(ts=T0 + 144, text="B", merge=True)).ctx.transcript.turns[-1]
    assert [(p.ref, p.text) for p in turn.parts] == [("a", "A"), (None, "B")]
    both = apply(_in_qa(), CandidateSpoke(ts=T0 + 140, text="A"),
                 _reply(T0 + 141, "Bạn nói tiếp đi?"))
    assert _step(both, CandidateSpoke(ts=T0 + 144, text="B", merge=True)).ctx.transcript.turns[-1].parts == []


def test_parts_survive_a_checkpoint_round_trip():
    ctx = _step(_in_qa(), CandidateSpoke(ts=T0 + 140, text="em dùng index", parts=_parts(("a1", "em dùng"),
                                                                                         ("a2", "index")))).ctx
    ctx = v2_apply(v2_ctx(), JOIN).model_copy(update={"transcript": ctx.transcript, "report_texts": {"a1": "Em dùng"}})
    back = InterviewContext.model_validate(ctx.model_dump(mode="json"))
    assert back.report_texts == {"a1": "Em dùng"} and back.transcript.turns[-1].parts == ctx.transcript.turns[-1].parts


# ----- the event --------------------------------------------------------------------------------------------


def _screening_in_qa():
    spec_ctx = v2_ctx()
    return v2_apply(spec_ctx, JOIN, _precheck())


def _precheck():
    from app.contracts import PrecheckResult
    return PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)


def _screening_ended():
    """screening / ai whose Q&A ran out of questions: ``evaluating``, no grading job yet."""
    return v2_apply(v2_ctx(), JOIN, _precheck(), AgentTurn(ts=V2_T0 + 100, trigger="qa_start", text=None))


def test_transcript_revised_stored_until_first_grading_job():
    in_qa = _screening_in_qa()
    assert in_qa.state == S.in_qa
    stored = _step(in_qa, _revised("a1", "Em dùng index.", ts=V2_T0 + 70))
    assert stored.ctx.report_texts == {"a1": "Em dùng index."} and stored.effects == []
    assert stored.ctx.state == S.in_qa  # silent: the state never changes
    evaluating = _screening_ended()
    assert evaluating.state == S.evaluating and evaluating.evidence_version == 0
    again = _step(evaluating, _revised("a1", "v1"))
    assert again.ctx.report_texts == {"a1": "v1"}
    graded = v2_apply(evaluating, Tick(ts=V2_T0 + 100 + RULES.evidence_wait_s))
    assert graded.evidence_version == 1 and any(j.kind == "evaluation" for j in graded.pending_jobs)
    late = transition(graded, _revised("a2", "quá trễ", ts=V2_T0 + 200), RULES)
    assert late.rejected is not None and "transcript_revised" in late.rejected
    assert late.ctx.report_texts == graded.report_texts == {}  # the grade and the report read the same text


def test_transcript_revised_is_refused_in_a_v1_session():
    step = transition(at_state(S.in_qa), _revised("a1"), RULES)
    assert step.rejected is not None and "v2" in step.rejected


def test_report_texts_capped():
    ctx = v2_ctx(report_texts={f"r{i}": "x" for i in range(REPORT_TEXTS_MAX)})
    full = transition(ctx, _revised("one-more"), RULES)
    assert full.rejected is not None and "transcript_revised" in full.rejected
    assert len(full.ctx.report_texts) == REPORT_TEXTS_MAX and "one-more" not in full.ctx.report_texts


def test_a_ref_already_revised_is_refused_first_wins():
    first = _step(v2_ctx(), _revised("a1", "bản đầu")).ctx
    dup = transition(first, _revised("a1", "bản sau", ts=V2_T0 + 9), RULES)
    assert dup.rejected is not None and "transcript_revised" in dup.rejected
    assert dup.ctx.report_texts == {"a1": "bản đầu"}  # a repeated ref can never move text
    assert _step(first, _revised("a2", "khác")).ctx.report_texts == {"a1": "bản đầu", "a2": "khác"}
    full = v2_ctx(report_texts={f"r{i}": "x" for i in range(REPORT_TEXTS_MAX)})
    assert transition(full, _revised("r7", "đổi"), RULES).rejected is not None  # not replaced when full either


def test_a_reschedule_resets_the_revisions_with_the_transcript():
    from app.contracts import HrChoice, HrDecision
    c = v2_apply(v2_ctx(), Tick(ts=V2_T0 + 300))  # no_show: awaiting_hr
    assert c.state == S.awaiting_hr
    c = _step(c, _revised("a1", "chữ cũ")).ctx
    assert c.report_texts == {"a1": "chữ cũ"}
    c = v2_apply(c, HrDecision(ts=V2_T0 + 5000, choice=HrChoice.reschedule, actor="hr:u1",
                               new_scheduled_at=V2_T0 + 90_000))
    assert c.state == S.scheduled and c.report_texts == {}


def test_a_reschedule_after_a_played_attempt_resets_the_revisions():
    from app.contracts import HrChoice, HrDecision
    ctx = _step(_in_qa(), CandidateSpoke(ts=T0 + 140, text="A", parts=_parts(("a1", "A")))).ctx
    ctx = ctx.model_copy(update={"report_texts": {"a1": "A+"}})
    assert "report_texts" in LIVE_FIELDS
    from app.orchestrator.fsm.lifecycle import _reset_live
    _reset_live(ctx)
    assert ctx.report_texts == {} and ctx.transcript.turns == []


# ----- the post-session text --------------------------------------------------------------------------------


def _turn(parts=(), content="một hai ba"):
    return TranscriptTurn(role="candidate", content=content, parts=_parts(*parts))


def test_post_session_text_mixes_revised_and_live_pieces():
    turn = _turn([("a", "một"), ("b", "hai"), (None, "ba")], "một hai ba")
    assert post_session_text(turn, {}) == "một hai ba"
    assert post_session_text(turn, {"b": "HAI"}) == "một HAI ba"
    assert post_session_text(turn, {"a": "Một", "b": "Hai"}) == "Một Hai ba"
    assert turn.content == "một hai ba"  # the live text is never overwritten


def test_post_session_text_of_a_legacy_turn_is_its_content():
    assert post_session_text(_turn(), {"a": "x"}) == "một hai ba"


def test_unknown_ref_is_ignored():
    turn = _turn([("a", "một"), (None, "hai ba")])
    assert post_session_text(turn, {"zzz": "sai", "None": "sai"}) == "một hai ba"  # a ref-less piece never matches


# ----- what HR reads ----------------------------------------------------------------------------------------


def _with_turns(*turns, **over):
    return v2_ctx(make_spec("screening", "ai"), t0=V2_T0,
                  transcript=TranscriptContract(interview_id="s-screening", turns=list(turns)), **over)


def _candidate(ts, content, parts=()):
    return TranscriptTurn(role="candidate", content=content, ts=V2_T0 + ts, parts=_parts(*parts))


def test_evidence_uses_post_session_text():
    agent = TranscriptTurn(role="agent", content="Bạn đã làm gì?", ts=V2_T0 + 10)
    cand = _candidate(20, "em dùng ai pi ai", [("a1", "em dùng ai pi ai")])
    ctx = _with_turns(agent, cand, report_texts={"a1": "em dùng API"})
    transcript = build_evidence(ctx, 1).transcript
    assert [t.text for t in transcript] == ["Bạn đã làm gì?", "em dùng API"]
    assert ctx.transcript.turns[1].content == "em dùng ai pi ai"  # the live text stays
    plain = build_evidence(_with_turns(agent, cand), 1).transcript
    assert plain[1].text == "em dùng ai pi ai"  # nothing revised: the live text


def test_quote_located_in_revised_text():
    turns = [TranscriptTurn(role="agent", content="Bạn tối ưu thế nào?", ts=100),
             TranscriptTurn(role="candidate", content="em dùng ai pi cho cột email", ts=160,
                            parts=_parts(("a1", "em dùng ai pi cho cột email"))),
             TranscriptTurn(role="agent", content="Còn gì nữa?", ts=170),
             TranscriptTurn(role="candidate", content="hết ạ", ts=230)]
    transcript = TranscriptContract(interview_id="t", turns=turns)
    card = ScoreCard(track=Track.tech, overall_score=3, recommendation=Recommendation.hire, competencies=[
        CompetencyScore(name="technical_depth", score=3, weight=0.5, evidence="em dùng API cho cột email"),
        CompetencyScore(name="problem_solving", score=3, weight=0.3),
        CompetencyScore(name="communication", score=3, weight=0.2)])
    episode = ProctorEpisode(kind="phone_detected", start_ts=150, end_ts=155)
    assert evidence_flags(transcript, card, [episode]) == []  # the live wording does not hold the quote
    flags = evidence_flags(transcript, card, [episode], {"a1": "em dùng API cho cột email"})
    assert [f.turn_index for f in flags] == [1]
