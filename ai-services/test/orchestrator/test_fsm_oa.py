"""OA phases: timed on screen, auto-submitted at the deadline (D13, task 3.4)."""

from app.contracts import (
    AgentFailed,
    AssignmentReady,
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    CodeRun,
    CodeSnapshot,
    InterviewState,
    LinkReady,
    PartSubmitted,
    PlanReady,
    PrecheckResult,
    QuizAnswered,
    Resume,
    Start,
    Tick,
)
from app.orchestrator.fsm import new_context, transition
from test.orchestrator.factories import (
    RULES,
    T0,
    make_assignment,
    make_plan,
    make_request,
)

S = InterviewState
SNAPSHOT = {"version": 1, "legacy": False, "phases": [
    {"id": "quiz", "kind": "quiz", "minutes": 10},
    {"id": "code", "kind": "coding", "minutes": 20, "refs": {"problems": ["p1@1", "p2@1"]}},
]}
START = T0 + 60


def _step(ctx, ev):
    st = transition(ctx, ev, RULES)
    assert st.rejected is None, f"{ev.type} rejected: {st.rejected}"
    return st.ctx, [e.model_dump(mode="json") for e in st.effects]


def started():
    req = make_request(mode="proctored", session_type="oa", snapshot=SNAPSHOT)
    ctx = new_context("oa-1", req)
    for ev in (Start(ts=0), PlanReady(ts=1, plan=make_plan()),
               AssignmentReady(ts=2, assignment=make_assignment(ctx.directive)),
               LinkReady(ts=3, link="mock://oa-1"), CandidateJoined(ts=T0)):
        ctx, _ = _step(ctx, ev)
    return _step(ctx, PrecheckResult(ts=START, passed=True, consent=True))


def test_the_first_phase_starts_with_its_server_deadline_and_no_voice():
    ctx, fx = started()
    assert ctx.state == S.in_phase and ctx.deadline == START + 600
    assert fx == [{"type": "phase_started", "phase_id": "quiz", "kind": "quiz",
                   "deadline": START + 600, "problem_refs": []}]


def test_submitting_early_records_the_answers_and_starts_the_next_phase():
    ctx, _ = started()
    ctx, _ = _step(ctx, QuizAnswered(ts=START + 10, index=0, choice="B"))
    ctx, fx = _step(ctx, PartSubmitted(ts=START + 100))
    [res] = ctx.phase_results
    assert (res.phase_id, res.auto_submitted, res.quiz_answers) == ("quiz", False, {0: "B"})
    assert fx[0]["phase_id"] == "code" and fx[0]["deadline"] == START + 100 + 1200
    assert fx[0]["problem_refs"] == ["p1@1", "p2@1"]


def test_timeout_auto_submits_the_last_saved_code():
    ctx, _ = started()
    ctx, _ = _step(ctx, PartSubmitted(ts=START + 60))
    ctx, _ = _step(ctx, CodeSnapshot(ts=START + 200, code="def f(): return 1"))
    ctx, _ = _step(ctx, CodeRun(ts=START + 210, passed=2, total=3))
    ctx, fx = _step(ctx, Tick(ts=START + 60 + 1200))
    res = ctx.phase_results[-1]
    assert res.auto_submitted and res.code == "def f(): return 1" and res.last_run.passed == 2
    assert ctx.state == S.evaluating and [e["type"] for e in fx] == ["run_evaluation"]  # no closing line


def test_submit_one_second_before_the_deadline_is_not_auto():
    ctx, _ = started()
    ctx, _ = _step(ctx, PartSubmitted(ts=START + 599))
    assert ctx.phase_results[0].auto_submitted is False


def test_a_pause_freezes_the_timer_and_resume_keeps_the_remaining_time():
    ctx, _ = started()
    ctx, _ = _step(ctx, AgentFailed(ts=START + 100, agent="proctor", error="x"))
    ctx, fx = _step(ctx, Resume(ts=START + 220))
    assert ctx.state == S.in_phase and ctx.deadline == START + 600 + 120
    assert fx[-1]["type"] == "phase_started" and fx[-1]["deadline"] == START + 720


def test_a_disconnect_keeps_the_timer_running_and_rejoin_restores_the_same_phase():
    ctx, _ = started()
    ctx, _ = _step(ctx, CandidateLeft(ts=START + 100))
    ctx, fx = _step(ctx, CandidateRejoined(ts=START + 300))
    assert ctx.deadline == START + 600  # not moved
    assert fx[-1]["phase_id"] == "quiz" and fx[-1]["deadline"] == START + 600


def test_a_phase_that_ran_out_while_away_is_submitted_on_rejoin():
    ctx, _ = started()
    ctx, _ = _step(ctx, QuizAnswered(ts=START + 10, index=1, choice="C"))
    ctx, _ = _step(ctx, CandidateLeft(ts=START + 100))
    ctx, _ = _step(ctx, CandidateRejoined(ts=START + 900))
    assert ctx.phase_results[0].auto_submitted and ctx.phase_results[0].quiz_answers == {1: "C"}
    assert ctx.phase_index == 1
