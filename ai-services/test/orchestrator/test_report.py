"""EvidenceFlag window/overlap, report validity, and the evaluating/review states."""

import pytest

from app.contracts import (
    AgentTurn,
    CandidateLeft,
    CompetencyScore,
    EndReason,
    EvaluationContract,
    EvaluationDone,
    IntegrityReview,
    InterviewState as S,
    PartSubmitted,
    ProctorEpisode,
    Recommendation,
    ReviewSubmitted,
    RiskLevel,
    RiskScore,
    ScoreCard,
    SessionValidity,
    Tick,
    Track,
    TranscriptContract,
    TranscriptTurn,
)
from app.orchestrator.evidence import evidence_flags
from app.orchestrator.fsm import transition
from test.orchestrator.factories import RULES, T0, apply, at_state


def _transcript():
    return TranscriptContract(interview_id="t", turns=[
        TranscriptTurn(role="agent", content="Bạn tối ưu truy vấn thế nào?", ts=100),
        TranscriptTurn(role="candidate", content="Em dùng index cho cột email.", ts=160),
        TranscriptTurn(role="agent", content="Còn kiểm thử?", ts=170),
        TranscriptTurn(role="candidate", content="Em viết test trước khi sửa.", ts=230),
    ])


def _card(a=None, b=None):
    return ScoreCard(track=Track.tech, overall_score=3, recommendation=Recommendation.hire, competencies=[
        CompetencyScore(name="technical_depth", score=3, weight=0.5, evidence=a),
        CompetencyScore(name="problem_solving", score=3, weight=0.3, evidence=b),
        CompetencyScore(name="communication", score=3, weight=0.2),
    ])


def test_flag_when_an_episode_overlaps_the_question_to_answer_window():
    ep = ProctorEpisode(kind="phone_detected", start_ts=150, end_ts=155)
    flags = evidence_flags(_transcript(), _card("dùng index cho cột email", "viết test trước"), [ep])
    assert [(f.competency, f.turn_index, f.episode_kind, f.overlap_s) for f in flags] == [
        ("technical_depth", 1, "phone_detected", 5.0)]


def test_no_flag_outside_every_window():
    ep = ProctorEpisode(kind="tab_switch", start_ts=300, end_ts=310)
    assert evidence_flags(_transcript(), _card("dùng index cho cột email", "viết test trước"), [ep]) == []


def test_a_one_signal_episode_inside_the_window_counts():
    ep = ProctorEpisode(kind="gaze_away", start_ts=200, end_ts=200)
    flags = evidence_flags(_transcript(), _card(None, "viết test trước"), [ep])
    assert [(f.competency, f.turn_index, f.overlap_s) for f in flags] == [("problem_solving", 3, 0.0)]


EP = ProctorEpisode(kind="phone_detected", start_ts=T0 + 250, end_ts=T0 + 260, n_signals=4)


def _ended():
    """A session that finished both items normally (state ``evaluating``)."""
    ctx = at_state(S.in_coding)
    for t in (T0 + 200, T0 + 400):
        ctx = apply(ctx, PartSubmitted(ts=t), AgentTurn(ts=t, trigger="problem_submitted", text=None))
    return ctx


def _done(ctx, episodes):
    risk = RiskScore(score=0.3 if episodes else 0.0,
                     level=RiskLevel.low if episodes else RiskLevel.clean, episodes=episodes)
    return EvaluationDone(ts=T0 + 700, risk=risk,
                          evaluation=EvaluationContract(interview_id=ctx.interview_id, scorecard=_card()))


def test_no_episode_completes_valid():
    ctx = _ended()
    ctx = apply(ctx, _done(ctx, []))
    assert ctx.state == S.completed and ctx.end_reason == EndReason.completed
    assert ctx.report.validity == SessionValidity.valid and ctx.report.complete


def test_episodes_wait_for_a_human_review():
    ctx = _ended()
    step = transition(ctx, _done(ctx, [EP]), RULES)
    assert step.ctx.state == S.awaiting_review
    assert step.ctx.report.validity == SessionValidity.pending_review
    assert [e.kind for e in step.effects] == ["needs_review"]


@pytest.mark.parametrize("confirmed, validity", [(True, SessionValidity.invalidated), (False, SessionValidity.valid)])
def test_the_review_decides_validity(confirmed, validity):
    ctx = _ended()
    ctx = apply(ctx, _done(ctx, [EP]))
    review = IntegrityReview(reviewer="author", confirmed=[EP] if confirmed else [],
                             dismissed=[] if confirmed else [EP])
    ctx = apply(ctx, ReviewSubmitted(ts=T0 + 900, review=review))
    assert ctx.state == S.completed and ctx.report.validity == validity
    assert ctx.report.integrity_review == review


def test_the_review_must_decide_every_episode():
    ctx = _ended()
    ctx = apply(ctx, _done(ctx, [EP]))
    step = transition(ctx, ReviewSubmitted(ts=T0 + 900, review=IntegrityReview(reviewer="author")), RULES)
    assert step.rejected and step.ctx.state == S.awaiting_review


def test_the_report_carries_partial_and_auto_decision_flags():
    ctx = apply(at_state(S.in_coding), CandidateLeft(ts=T0 + 200), Tick(ts=T0 + 500), Tick(ts=T0 + 500 + 86_400))
    ctx = apply(ctx, _done(ctx, []))
    assert ctx.report.complete is False and ctx.report.hr_auto_decided is True


def test_an_evaluation_result_outside_evaluating_is_refused():
    ctx = at_state(S.in_qa)
    assert transition(ctx, _done(ctx, []), RULES).rejected


def test_a_late_agent_failure_keeps_the_report_waiting_for_review():
    from app.contracts import AgentFailed
    ctx = _ended()
    ctx = apply(ctx, _done(ctx, [EP]))
    step = transition(ctx, AgentFailed(ts=T0 + 800, agent="interview", error="late"), RULES)
    assert step.rejected and step.ctx.state == S.awaiting_review
    assert step.ctx.report.validity == SessionValidity.pending_review


def test_final_report_keeps_bilingual_markdown():
    ctx = _ended()
    md = {"vi": "# Báo cáo", "en": "# Report"}
    done = EvaluationDone(ts=T0 + 700, risk=RiskScore(score=0.0, level=RiskLevel.clean),
                          evaluation=EvaluationContract(interview_id=ctx.interview_id, scorecard=_card(),
                                                        report_markdown=md))
    ctx = apply(ctx, done)
    assert ctx.report.report_markdown == md
    assert apply(_ended(), _done(_ended(), [])).report.report_markdown == {}


@pytest.mark.parametrize("quote", [
    "dùng index cho cột email / viết test trước",
    "dùng index cho cột email ... viết test trước",
    "dùng index cho cột email … viết test trước",
])
def test_evidence_flags_locates_multi_segment_quote(quote):
    # The longest segment lives in turn 1; the shorter one is in turn 3 and does not decide the turn.
    ep = ProctorEpisode(kind="phone_detected", start_ts=150, end_ts=155)
    flags = evidence_flags(_transcript(), _card(quote), [ep])
    assert [(f.competency, f.turn_index, f.overlap_s) for f in flags] == [("technical_depth", 1, 5.0)]
