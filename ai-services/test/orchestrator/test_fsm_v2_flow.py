"""v2: which parts a session goes through, by session_type, and the quan_sat time cap (no LLM, no clock)."""

from app.contracts import (
    AgentTurn,
    CandidateJoined,
    ClosingBlock,
    EndReason,
    PartSubmitted,
    PrecheckResult,
    QuizAnswered,
    ScreeningBlock,
    Tick,
)
from app.orchestrator.fsm import THANKS, TIME_UP, transition
from test.orchestrator.factories import RULES, S, V2_T0, make_spec, v2_apply, v2_ctx

JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)
IN_PARTS = V2_T0 + 60  # the first part opens when the device check passes


def _types(effects) -> list[str]:
    return [e.type for e in effects]


def _run(ctx, *events):
    """Apply events one by one; return the final context and every effect they produced."""
    effects = []
    for ev in events:
        step = transition(ctx, ev, RULES)
        assert step.rejected is None, f"{ev.type} rejected: {step.rejected}"
        ctx, effects = step.ctx, effects + step.effects
    return ctx, effects


def _screening_ai_with_closing():
    closing = ClosingBlock(minutes=5, facts=["Lam viec hybrid"])
    base = make_spec("screening", "ai")
    block = ScreeningBlock(questions=base.screening.questions, closing=closing)
    return v2_ctx(make_spec("screening", "ai", screening=block))


def test_screening_ai_opens_qa_with_duration():
    c = v2_apply(v2_ctx(make_spec("screening", "ai")), JOIN, PRECHECK)
    assert c.state == S.in_qa and c.deadline == V2_T0 + 60 + 25 * 60


def test_screening_ai_qa_end_goes_to_closing_then_evaluating_without_inspector():
    c = _screening_ai_with_closing()
    c, effects = _run(c, JOIN, PRECHECK, AgentTurn(ts=V2_T0 + 61, trigger="qa_start", text=None))
    assert c.state == S.in_closing  # skip_coding: no test, straight to the candidate's questions
    assert c.deadline == V2_T0 + 61 + 5 * 60
    c, more = _run(c, Tick(ts=c.deadline))
    assert c.state == S.evaluating
    assert "run_evaluation" not in _types(effects + more)


def test_screening_ai_without_closing_finishes_with_thanks():
    c = v2_ctx(make_spec("screening", "ai"))
    c, effects = _run(c, JOIN, PRECHECK, AgentTurn(ts=V2_T0 + 61, trigger="qa_start", text=None))
    assert c.state == S.evaluating
    says = [e.text for e in effects if e.type == "say"]
    assert says == [THANKS]
    assert "run_evaluation" not in _types(effects)


def test_oa_quiz_then_each_problem_then_evaluating():
    c = v2_ctx(make_spec("oa"))
    c, _ = _run(c, JOIN, PRECHECK)
    assert c.state == S.in_quiz and c.deadline == IN_PARTS + 2 * 60
    t1 = IN_PARTS + 30
    c, _ = _run(c, QuizAnswered(ts=t1 - 2, index=0, choice="A"), QuizAnswered(ts=t1 - 1, index=1, choice="B"),
                PartSubmitted(ts=t1, part="quiz"))
    assert c.state == S.in_coding and c.problem_index == 0
    assert c.deadline == t1 + 20 * 60
    assert (c.quiz_result.correct, c.quiz_result.total) == (1, 2)
    t2 = t1 + 300
    c, _ = _run(c, PartSubmitted(ts=t2, part="coding", problem_index=0))
    assert c.state == S.in_coding and c.problem_index == 1 and not c.post_problem_open
    assert c.deadline == t2 + 20 * 60
    t3 = t2 + 300
    c, effects = _run(c, PartSubmitted(ts=t3, part="coding", problem_index=1))
    assert c.state == S.evaluating
    assert [(p.index, p.early, p.auto_submitted) for p in c.problem_results] == [(0, True, False), (1, True, False)]
    assert "run_evaluation" not in _types(effects)


def test_oa_without_quiz_starts_coding():
    spec = make_spec("oa")
    c = v2_ctx(spec.model_copy(update={"oa": spec.oa.model_copy(update={"quiz": None})}))
    c = v2_apply(c, JOIN, PRECHECK)
    assert c.state == S.in_coding and c.problem_index == 0
    assert c.deadline == IN_PARTS + 20 * 60 and c.problem_started_at == IN_PARTS


def test_oa_without_coding_finishes_after_quiz():
    spec = make_spec("oa")
    c = v2_ctx(spec.model_copy(update={"oa": spec.oa.model_copy(update={"coding": None})}))
    c, effects = _run(c, JOIN, PRECHECK, PartSubmitted(ts=IN_PARTS + 10, part="quiz"))
    assert c.state == S.evaluating and c.problem_results == []
    assert "run_evaluation" not in _types(effects)


def test_oa_problem_deadline_moves_to_next_problem():
    c = v2_apply(v2_ctx(make_spec("oa")), JOIN, PRECHECK, PartSubmitted(ts=IN_PARTS + 10, part="quiz"))
    first_deadline = c.deadline
    c = v2_apply(c, Tick(ts=first_deadline))
    assert c.state == S.in_coding and c.problem_index == 1
    assert [(p.index, p.auto_submitted) for p in c.problem_results] == [(0, True)]
    assert c.deadline == first_deadline + 20 * 60


def test_quan_sat_cap_is_duration_plus_15():
    c = v2_apply(v2_ctx(make_spec("screening", "quan_sat", duration_minutes=40)), JOIN, PRECHECK)
    assert c.state == S.in_qa and c.deadline == V2_T0 + 60 + 40 * 60 + 900


def test_quan_sat_opens_without_part_intro_or_agent_turn():
    c, effects = _run(v2_ctx(make_spec("screening", "quan_sat")), JOIN, PRECHECK)
    assert c.state == S.in_qa
    assert not {"part_intro", "request_agent_turn", "say"} & set(_types(effects))


def test_quan_sat_cap_ends_with_time_cap():
    c = v2_apply(v2_ctx(make_spec("screening", "quan_sat", duration_minutes=40)), JOIN, PRECHECK)
    cap = c.deadline
    c, effects = _run(c, Tick(ts=cap - 1))
    assert c.state == S.in_qa  # still running one second before the cap
    c, effects = _run(c, Tick(ts=cap))
    assert c.state == S.evaluating and c.end_reason == EndReason.time_cap and c.deadline is None
    assert "run_evaluation" not in _types(effects)
    assert "say" not in _types(effects)  # a silent session ends without THANKS


def test_quan_sat_gives_no_candidate_countdown_before_the_cap():
    """No ``2m_left``: the candidate sees no countdown. The HR-only cap warnings are in test_fsm_v2_observe_warn."""
    c = v2_apply(v2_ctx(make_spec("screening", "quan_sat", duration_minutes=40)), JOIN, PRECHECK)
    c, effects = _run(c, Tick(ts=c.deadline - 60))
    assert c.state == S.in_qa
    assert [e.kind for e in effects if e.type == "timer_warning"] == ["duration_reached", "cap_in_5m"]


def test_human_start_section_qa_has_cap():
    c = v2_apply(v2_ctx(make_spec("human")), JOIN, PRECHECK)
    assert c.state == S.in_qa and c.deadline == V2_T0 + 60 + 60 * 60 + 900


def test_human_start_section_coding_has_cap_not_problem_clock():
    spec = make_spec("human")
    c = v2_ctx(spec.model_copy(update={"human": spec.human.model_copy(update={"start_section": "coding"})}))
    c, effects = _run(c, JOIN, PRECHECK)
    assert c.state == S.in_coding and c.deadline == V2_T0 + 60 + 60 * 60 + 900
    assert c.problem_started_at is None and c.problem_results == []
    assert not {"part_intro", "request_agent_turn", "say"} & set(_types(effects))
    c, _ = _run(c, Tick(ts=c.deadline))
    assert c.state == S.evaluating and c.end_reason == EndReason.time_cap


def test_v1_session_does_not_use_the_cap_rule():
    from test.orchestrator.factories import at_state

    c = at_state(S.in_qa)
    assert c.spec is None and c.end_reason is None
    # v1 Q&A deadline: no time_cap, the part simply hands over to coding with the agent speaking
    c, effects = _run(c, Tick(ts=c.deadline))
    assert c.state == S.in_coding and c.end_reason is None
    assert {"part_intro", "request_agent_turn"} <= set(_types(effects))
    # v1 coding deadline: the item is saved, TIME_UP is said and a review window opens (no silent branch)
    c, effects = _run(c, Tick(ts=c.deadline))
    assert c.state == S.in_coding and c.end_reason is None and c.post_problem_open
    assert [e.text for e in effects if e.type == "say"] == [TIME_UP]
    assert "request_agent_turn" in _types(effects)
