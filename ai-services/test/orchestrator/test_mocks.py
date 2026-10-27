"""The mock agents behave as the spec says (§3.4) and keep V1/V2/V3 apart."""

import math

import pytest

from app.orchestrator.adapters.mock.assignment import MockAssignment
from app.orchestrator.adapters.mock.inspector import MockInspector
from app.orchestrator.adapters.mock.interview import BAD_FOLLOWUP, CHECKPOINT, LAST, REVIEW_DSA, SAFE_FOLLOWUP, MockInterview
from app.orchestrator.adapters.mock.planning import MockPlanning
from app.orchestrator.adapters.mock.proctor import MockProctor
from app.contracts import (
    AgentTurn,
    CandidateSpoke,
    CodeRun,
    GuardResult,
    InspectorInput,
    InterviewState as S,
    PartSubmitted,
    ProctorSignal,
    QaPurpose,
    QuestionSource,
    RiskLevel,
    Severity,
    SignalRecord,
    Tick,
    Variant,
)
from app.orchestrator.config import directive_for
from app.orchestrator.ports import inspector_input
from test.orchestrator.factories import T0, apply, at_state, make_request


def test_planning_maps_jd_skills_and_marks_what_the_cv_claims():
    plan = MockPlanning().plan(make_request(cv="Đồ án dùng Python và SQL"))
    assert [(s.name, s.kind.value) for s in plan.jd_skills] == [
        ("python", "verify_cv"), ("sql", "verify_cv"), ("docker", "jd_gap")]
    assert plan.domain == "backend"


def test_assignment_follows_the_directive_and_changes_on_a_new_attempt():
    req = make_request()
    plan, d = MockPlanning().plan(req), directive_for(req.level)
    a1 = MockAssignment().assign(req, plan, d, attempt=1)
    a2 = MockAssignment().assign(req, plan, d, attempt=2)
    assert len(a1.quiz) == d.quiz_count
    assert [p.difficulty for p in a1.problems] == [p.difficulty for p in d.problems]
    assert [p.title for p in a1.problems] != [p.title for p in a2.problems]  # #27
    assert {q.purpose for q in a1.qa_questions} == {QaPurpose.main, QaPurpose.check}


def test_v1_asks_only_prewritten_questions_then_stops():
    it, ctx = MockInterview(), at_state(S.in_qa, variant=Variant.V1)
    texts, ts = [], T0 + 130
    reply = it.next_turn(ctx, "qa_start")
    while reply.text is not None:
        assert reply.log.source == QuestionSource.prewritten
        trigger = "qa_answer" if texts else "qa_start"
        texts.append(reply.text)
        ctx = apply(ctx, AgentTurn(ts=ts, trigger=trigger, text=reply.text, log=reply.log),
                    CandidateSpoke(ts=ts + 5, text="ok"))
        ts += 10
        reply = it.next_turn(ctx, "qa_answer")
    assert len(texts) == 2  # main + check; no follow-up in V1


@pytest.mark.parametrize("variant, text, guard", [
    (Variant.V2, BAD_FOLLOWUP, GuardResult.off),      # no guard: the leaking question is spoken
    (Variant.V3, SAFE_FOLLOWUP, GuardResult.passed),  # the guard replaces it
])
def test_short_answer_gets_a_live_followup(variant, text, guard):
    it, ctx = MockInterview(), at_state(S.in_qa, variant=variant)
    first = it.next_turn(ctx, "qa_start")
    ctx = apply(ctx, AgentTurn(ts=T0 + 130, trigger="qa_start", text=first.text, log=first.log),
                CandidateSpoke(ts=T0 + 140, text="thêm index"))
    reply = it.next_turn(ctx, "qa_answer")
    assert reply.text == text and reply.log.source == QuestionSource.generated and reply.log.guard == guard


def test_last_question_is_announced():
    ctx = apply(at_state(S.in_qa), Tick(ts=T0 + 300))  # 2' warning sets the flag (#9)
    assert MockInterview().next_turn(ctx, "qa_start").text.startswith(LAST)


def test_v1_asks_one_fixed_checkpoint_question_per_item():
    it = MockInterview()
    ctx = apply(at_state(S.in_coding, variant=Variant.V1), CodeRun(ts=T0 + 200, passed=1, total=3))
    first = it.next_turn(ctx, "code_run")
    assert first.text == CHECKPOINT and first.log.source == QuestionSource.prewritten
    ctx = apply(ctx, AgentTurn(ts=T0 + 200, trigger="code_run", text=first.text, log=first.log),
                CodeRun(ts=T0 + 260, passed=2, total=3))
    assert it.next_turn(ctx, "code_run").text is None


def test_v3_asks_about_failing_tests_but_not_too_often():
    it = MockInterview()
    ctx = apply(at_state(S.in_coding), CodeRun(ts=T0 + 200, passed=1, total=3))
    first = it.next_turn(ctx, "code_run")
    assert "1/3" in first.text and first.log.move == "test_fail"
    ctx = apply(ctx, AgentTurn(ts=T0 + 200, trigger="code_run", text=first.text, log=first.log),
                CodeRun(ts=T0 + 260, passed=2, total=3))
    assert it.next_turn(ctx, "code_run").text is None  # less than 2' since the last one (I14)


def test_after_submit_the_agent_asks_complexity_and_optimisation():
    ctx = apply(at_state(S.in_coding), PartSubmitted(ts=T0 + 300))
    assert MockInterview().next_turn(ctx, "problem_submitted").text == REVIEW_DSA


def test_inspector_input_has_no_proctoring_data():
    assert not {"risk", "episodes", "signals"} & set(InspectorInput.model_fields)


def test_inspector_quotes_real_answers_and_weights_sum_to_one():
    ctx = apply(at_state(S.in_qa), AgentTurn(ts=T0 + 130, trigger="qa_start", text="Câu 1?"),
                CandidateSpoke(ts=T0 + 140, text="Em sẽ xem kế hoạch truy vấn bằng explain trước"))
    card = MockInspector().evaluate(inspector_input(ctx)).scorecard
    said = " ".join(t.content for t in ctx.transcript.turns)
    assert all(c.evidence in said for c in card.competencies if c.evidence)
    assert abs(sum(c.weight for c in card.competencies) - 1) < 1e-9


def test_mock_risk_keeps_the_contribution_identity():
    recs = [SignalRecord(signal=ProctorSignal(kind=k, severity=Severity.high, ts=t))
            for k, t in [("tab_switch", 0), ("tab_switch", 30), ("phone_detected", 40)]]
    risk = MockProctor(10).assess(recs)
    assert len(risk.episodes) == 3 and risk.level == RiskLevel.medium
    assert abs(risk.score - (1 - math.exp(-sum(risk.contributions.values())))) < 1e-9
    assert MockProctor(10).assess([]).level == RiskLevel.clean


def test_the_mock_proctor_gap_comes_from_config():
    from app.orchestrator.adapters.mock import mock_ports
    from app.orchestrator.config import TimingRules
    assert mock_ports().proctor.gap_s == TimingRules().episode_gap_s
    assert mock_ports(gap_s=30.0).proctor.gap_s == 30.0
