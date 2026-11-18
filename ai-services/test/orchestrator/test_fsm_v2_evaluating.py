"""v2 ``evaluating`` is bounded (spec 8.1, plan đợt 3 Task 5): wait for the last evidence, then issue a grading job.

The evidence is waited for until the worker's ``worker_closed`` (or 10 s) and each closed problem's ``judge_result``
(or 2' after it closed). Then a ``SlowJob(kind="evaluation")`` is recorded; its result (``evaluation_done`` /
``evaluation_failed``, with ``job_id`` + ``evidence_version``) completes or fails the session. A late judge result
and HR's ``rescore`` issue a regrade. All times are fake (event timestamps); no LLM.
"""

import hashlib
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import (
    AgentFailed,
    AgentTurn,
    CandidateJoined,
    EndReason,
    EndRequested,
    EvaluationContract,
    EvaluationDone,
    EvaluationFailed,
    HrChoice,
    HrDecision,
    JOB_EVENTS,
    JudgeResult,
    PartSubmitted,
    PrecheckResult,
    RiskLevel,
    RiskScore,
    RunEvaluation,
    Tick,
    WorkerClosed,
)
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.background.webhooks import build_webhooks
from app.orchestrator.config import TimingRules, evaluation_waits
from app.orchestrator.evidence_pack import build_evidence
from app.orchestrator.fsm import ai_speaks, evidence_due, transition
from app.orchestrator.hr_decision import hr_decision_of
from app.orchestrator.store.runner import Runner
from app.orchestrator.store.sessions import SessionStore, next_due, sweep_due_at, tick_due_at
from test.orchestrator.factories import (
    RULES,
    S,
    T0,
    V2_T0,
    FakeClock,
    at_state,
    make_spec,
    oa_in_coding,
    v2_apply,
    v2_ctx,
)
from test.orchestrator.test_report import _card

JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)
CODE = "def solution(a, b):\n    return a + b\n"
SHA = hashlib.sha256(CODE.encode("utf-8")).hexdigest()
P0_CLOSED, P1_CLOSED = V2_T0 + 100, V2_T0 + 200  # oa: the two problems are submitted here; the second ends it
END = P1_CLOSED
WAIT, JUDGE_WAIT = RULES.evidence_wait_s, RULES.judge_wait_s  # 10 s, 120 s


def _judge(ts: float, index: int, score: int = 88) -> JudgeResult:
    return JudgeResult(ts=ts, problem_index=index, problem_id=f"p{index + 1}", version=1, language="python",
                       trigger="submit", status="ok", code=CODE, code_sha256=SHA, groups={}, score=score,
                       judge_version="1.0.0")


def _oa_ended():
    """oa without quiz: problem 0 closed at ``P0_CLOSED``, problem 1 at ``END``, which ends the session."""
    return v2_apply(oa_in_coding(), PartSubmitted(ts=P0_CLOSED, part="coding", problem_index=0),
                    PartSubmitted(ts=P1_CLOSED, part="coding", problem_index=1))


SCREENING_END = V2_T0 + 61


def _screening_ended():
    """screening / ai, no coding: the Q&A runs out of questions at ``SCREENING_END``."""
    return v2_apply(v2_ctx(), JOIN, PRECHECK, AgentTurn(ts=SCREENING_END, trigger="qa_start", text=None))


def _quan_sat_ended(session_type: str):
    spec = make_spec(session_type, "quan_sat")
    return v2_apply(v2_ctx(spec), JOIN, PRECHECK, EndRequested(ts=SCREENING_END))


def _grading_jobs(c):
    return [j for j in c.pending_jobs if j.kind == "evaluation"]


def _graded(c, at):
    """``c`` (in ``evaluating``) with its first grading job issued by a tick at ``at``."""
    c = v2_apply(c, Tick(ts=at))
    assert len(_grading_jobs(c)) == 1
    return c


def _done(c, ts, job=None, version=None, evaluation=None) -> EvaluationDone:
    job = job or _grading_jobs(c)[0]
    version = job.evidence_version if version is None else version
    return EvaluationDone(ts=ts, job_id=job.job_id, evidence_version=version,
                          evaluation=evaluation or EvaluationContract(interview_id=c.interview_id, scorecard=_card()))


def _failed(c, ts, job=None) -> EvaluationFailed:
    job = job or _grading_jobs(c)[0]
    return EvaluationFailed(ts=ts, job_id=job.job_id, evidence_version=job.evidence_version, error="timeout")


def _completed():
    c = _graded(_screening_ended(), SCREENING_END + WAIT)
    return v2_apply(c, _done(c, SCREENING_END + 60))


def _rescore(ts):
    return HrDecision(ts=ts, choice=HrChoice.rescore, actor="hr:u1")


# ----- the wait for evidence ----------------------------------------------------------------------------


def test_waits_for_worker_closed_or_10s():
    c = _screening_ended()
    assert c.state == S.evaluating and c.ended_at == SCREENING_END
    assert evidence_due(c, RULES) == SCREENING_END + WAIT and _grading_jobs(c) == []
    early = v2_apply(c, Tick(ts=SCREENING_END + WAIT - 1))
    assert _grading_jobs(early) == []  # nothing yet: the worker may still push its last marks
    late = v2_apply(c, Tick(ts=SCREENING_END + WAIT))
    assert [j.evidence_version for j in _grading_jobs(late)] == [1]  # 10 s and no worker_closed: pack anyway
    closed = v2_apply(c, WorkerClosed(ts=SCREENING_END + 3, job_id="lk-job-1"))
    (job,) = _grading_jobs(closed)  # the worker said it is done: no need to wait out the 10 s
    assert job.issued_at == SCREENING_END + 3


def test_worker_closed_before_the_end_does_not_count():
    c = v2_apply(v2_ctx(), JOIN, PRECHECK, WorkerClosed(ts=V2_T0 + 61, job_id="lk-job-0"),
                 AgentTurn(ts=V2_T0 + 70, trigger="qa_start", text=None))
    assert c.state == S.evaluating and evidence_due(c, RULES) == V2_T0 + 70 + WAIT
    assert _grading_jobs(c) == []


def test_waits_for_each_closed_problem_judge_up_to_2m():
    c = v2_apply(_oa_ended(), WorkerClosed(ts=END + 1, job_id="lk-job-1"))
    assert c.closed_parts[-1].closed_at == END and _grading_jobs(c) == []
    assert evidence_due(c, RULES) == END + JUDGE_WAIT  # neither problem has its judge result yet
    c = v2_apply(c, _judge(END + 5, 0))
    assert evidence_due(c, RULES) == END + JUDGE_WAIT and _grading_jobs(c) == []  # problem 1 still out
    waiting = v2_apply(c, Tick(ts=END + JUDGE_WAIT - 1))
    assert _grading_jobs(waiting) == []
    timed_out = v2_apply(c, Tick(ts=END + JUDGE_WAIT))
    assert len(_grading_jobs(timed_out)) == 1  # 2' after problem 1 closed: grade without it
    judged = v2_apply(c, _judge(END + 30, 1))
    (job,) = _grading_jobs(judged)  # every closed problem has its judge result and the worker closed: grade now
    assert job.issued_at == END + 30


def test_problem_judged_before_the_end_counts_and_its_wait_runs_from_its_own_close():
    c = v2_apply(oa_in_coding(), PartSubmitted(ts=P0_CLOSED, part="coding", problem_index=0), _judge(P0_CLOSED + 4, 0))
    c = v2_apply(c, PartSubmitted(ts=P1_CLOSED, part="coding", problem_index=1))
    assert evidence_due(c, RULES) == P1_CLOSED + JUDGE_WAIT  # problem 0 is in; problem 1 closed at the end
    c = oa_in_coding()
    c = v2_apply(c, PartSubmitted(ts=P0_CLOSED, part="coding", problem_index=0),
                 PartSubmitted(ts=P0_CLOSED + 115, part="coding", problem_index=1))
    # problem 0 closed 115 s before the end: its 2' runs from the end too (Task 6), like problem 1's
    assert evidence_due(c, RULES) == P0_CLOSED + 115 + JUDGE_WAIT


def test_evidence_due_starts_the_grading_job():
    c = _oa_ended()
    c = v2_apply(c, Tick(ts=END + JUDGE_WAIT + 7))
    (job,) = c.pending_jobs
    assert job.kind == "evaluation" and job.trigger == "first" and job.evidence_version == 1
    assert job.job_id == f"{c.interview_id}:j{c.job_seq}" and job.issued_at == END + JUDGE_WAIT + 7
    assert c.evidence_version == 1 and c.state == S.evaluating
    assert evidence_due(c, RULES) is None  # issued once: the next tick issues nothing more
    again = v2_apply(c, Tick(ts=END + JUDGE_WAIT + 600))
    assert again.pending_jobs == [job] and again.evidence_version == 1


@pytest.mark.parametrize("ended", [_screening_ended, _oa_ended, lambda: _quan_sat_ended("screening"),
                                   lambda: _quan_sat_ended("human")],
                         ids=["screening_ai", "oa", "screening_quan_sat", "human"])
def test_evidence_due_makes_every_session_type_due_for_the_sweeper(ended):
    c = ended()
    due = evidence_due(c, RULES)
    assert c.state == S.evaluating and due is not None
    assert next_due(c, RULES) == due and tick_due_at(c, RULES) == due and sweep_due_at(c, RULES, 60.0) == due
    store = SimpleNamespace(_rules=RULES)  # ``_sweeper_ticks`` reads only the rules
    assert SessionStore._sweeper_ticks(store, c, due) is True  # screening/ai too: its in-part gate does not apply
    if ai_speaks(c):  # (other types are always let through: the row said a tick is due, the FSM checks)
        assert SessionStore._sweeper_ticks(store, c, due - 1) is False
    graded = v2_apply(c, Tick(ts=due))
    assert len(_grading_jobs(graded)) == 1
    assert next_due(graded, RULES) is None and tick_due_at(graded, RULES) is None  # nothing left to tick


async def test_sweeper_issues_the_grading_job_of_a_session_nobody_calls(tmp_path):
    clock = FakeClock(V2_T0)
    store = SessionStore(mock_ports, MemorySaver(), clock, report_dir=tmp_path)
    spec = make_spec("oa")
    sid = spec.session_id
    await store.create_v2(spec)
    for event in ({"type": "candidate_joined"}, {"type": "precheck_result", "passed": True, "consent": True},
                  {"type": "part_submitted", "part": "quiz"},
                  {"type": "part_submitted", "part": "coding", "problem_index": 0},
                  {"type": "part_submitted", "part": "coding", "problem_index": 1}):
        await store.send(sid, event, caller="backend")
    ctx = await store._ctx(await store._open(sid))
    assert ctx.state == S.evaluating and _grading_jobs(ctx) == []
    clock.advance(JUDGE_WAIT - 1)
    assert (await store.sweep_due()).ticked == 0
    clock.advance(1)
    assert (await store.sweep_due()).ticked == 1
    ctx = await store._ctx(await store._open(sid))
    assert [(j.kind, j.trigger, j.evidence_version) for j in ctx.pending_jobs] == [("evaluation", "first", 1)]


async def test_late_sweep_closes_the_part_first_and_grades_after_the_judge_window(tmp_path):
    """Task 5 review, Minor 1: the server was down past every deadline. The sweep that finds the session ends it and
    sends ``part_closed`` (the BE judges only after that); the waits run from that moment, not from the deadlines."""
    clock = FakeClock(V2_T0)
    store = SessionStore(mock_ports, MemorySaver(), clock, report_dir=tmp_path)
    spec = make_spec("oa")
    sid = spec.session_id
    await store.create_v2(spec)
    for event in ({"type": "candidate_joined"}, {"type": "precheck_result", "passed": True, "consent": True}):
        await store.send(sid, event, caller="backend")
    clock.advance(100_000)
    await store.sweep_due()
    ctx = await store._ctx(await store._open(sid))
    assert ctx.state == S.evaluating and _grading_jobs(ctx) == []
    assert ctx.ended_at < ctx.evaluating_since == clock()  # the evidence keeps the logical end
    closed = [r.body["data"] for r in store.webhook_outbox._rows.values() if r.type == "session.part_closed"]
    assert [d.get("problem_id") for d in closed if d.get("part") == "coding"] == ["p1", "p2"]
    clock.advance(JUDGE_WAIT - 1)
    await store.sweep_due()
    assert _grading_jobs(await store._ctx(await store._open(sid))) == []  # the BE still has time to judge
    clock.advance(1)
    await store.sweep_due()
    (job,) = _grading_jobs(await store._ctx(await store._open(sid)))
    assert job.issued_at == clock()


def test_waits_run_from_when_evaluating_began_not_from_the_deadline():
    c = oa_in_coding()
    late = c.deadline + 5_000  # a tick long after the problem's time ran out (and the next one's)
    c = v2_apply(c, Tick(ts=late))
    assert c.state == S.evaluating and c.evaluating_since == late and c.ended_at < late
    assert evidence_due(c, RULES) == late + JUDGE_WAIT
    c = v2_apply(c, WorkerClosed(ts=late + 1, job_id="lk-job-1"), _judge(late + 3, 0))
    assert _grading_jobs(c) == []  # problem 1's judge is still out
    (job,) = _grading_jobs(v2_apply(c, _judge(late + 4, 1)))
    assert job.issued_at == late + 4


# ----- the job's result -----------------------------------------------------------------------------------


def test_evaluation_done_completes():
    c = _graded(_screening_ended(), SCREENING_END + WAIT)
    evaluation = EvaluationContract(interview_id=c.interview_id, scorecard=_card())
    step = transition(c, _done(c, SCREENING_END + 90, evaluation=evaluation), RULES)
    assert step.rejected is None and [e.type for e in step.effects] == ["report_changed"]  # the report webhooks (Task 7)
    done = step.ctx
    assert done.state == S.completed and done.evaluation == evaluation and done.evaluated_version == 1
    assert done.pending_jobs == [] and done.report is None
    assert done.end_reason is None  # v2 keeps the reason the session ended with (here a normal finish)


def test_evaluation_result_of_a_job_not_pending_is_stale():
    c = _graded(_screening_ended(), SCREENING_END + WAIT)
    job = _grading_jobs(c)[0]
    step = transition(c, _done(c, SCREENING_END + 90, job=job.model_copy(update={"job_id": "other:j9"})), RULES)
    assert step.rejected == "stale job" and step.ctx.state == S.evaluating and step.ctx.pending_jobs == [job]


def test_old_evidence_version_result_is_dropped():
    c = _graded(_oa_ended(), END + JUDGE_WAIT)  # graded without problem 1's judge result
    first = _grading_jobs(c)[0]
    c = v2_apply(c, _judge(END + JUDGE_WAIT + 20, 1))  # it comes late, before the first grading finished
    (newer,) = _grading_jobs(c)
    assert newer.evidence_version == 2 and newer.trigger == "first" and newer.job_id != first.job_id
    old = transition(c, _done(c, END + JUDGE_WAIT + 30, job=first), RULES)
    assert old.rejected == "stale job" and old.ctx.state == S.evaluating and old.ctx.pending_jobs == [newer]
    behind = transition(c, _done(c, END + JUDGE_WAIT + 30, job=newer, version=1), RULES)
    assert behind.rejected == "stale evidence" and behind.ctx.state == S.evaluating
    assert behind.ctx.pending_jobs == [newer]  # the job still waits for the result of its own version
    failed_old = transition(c, _failed(c, END + JUDGE_WAIT + 30, job=first), RULES)
    assert failed_old.rejected == "stale job" and failed_old.ctx.state == S.evaluating
    done = v2_apply(c, _done(c, END + JUDGE_WAIT + 40, job=newer))
    assert done.state == S.completed and done.evaluated_version == 2


def test_stale_grading_result_through_the_runner_never_fails_the_session():
    c = _graded(_oa_ended(), END + JUDGE_WAIT)
    first = _grading_jobs(c)[0]
    c = v2_apply(c, _judge(END + JUDGE_WAIT + 20, 1))
    ctx, trace = Runner(mock_ports(), RULES).process(c, [_done(c, END + JUDGE_WAIT + 30, job=first)])
    assert [t["event"]["type"] for t in trace] == ["evaluation_done"]  # no AgentFailed follows a stale result
    assert ctx.state == S.evaluating and len(_grading_jobs(ctx)) == 1


def test_failed_after_attempts_offers_rescore_cancel():
    c = _graded(_quan_sat_ended("screening"), SCREENING_END + WAIT)
    step = transition(c, _failed(c, SCREENING_END + 900), RULES)
    assert step.rejected is None
    f = step.ctx
    assert f.state == S.failed and f.end_reason == EndReason.evaluation_failed and f.failed_at == SCREENING_END + 900
    assert f.pending_jobs == []
    assert hr_decision_of(f) == {"reason": "evaluation_failed", "since": SCREENING_END + 900,
                                 "options": ["rescore", "cancel"]}
    canceled = v2_apply(f, HrDecision(ts=SCREENING_END + 1000, choice=HrChoice.cancel, actor="hr:u1"))
    assert canceled.state == S.canceled


def test_rescore_from_failed_goes_back_to_evaluating_and_grades_again():
    c = _graded(_quan_sat_ended("screening"), SCREENING_END + WAIT)
    f = v2_apply(c, _failed(c, SCREENING_END + 900))
    step = transition(f, _rescore(SCREENING_END + 2000), RULES)
    assert step.rejected is None and step.effects == []
    r = step.ctx
    assert r.state == S.evaluating and r.end_reason == EndReason.end_requested  # the session's own reason is back
    (job,) = _grading_jobs(r)  # the evidence is all in: no new wait
    assert job.trigger == "rescore" and job.evidence_version == 2 and r.ended_at == SCREENING_END
    assert build_evidence(r, job.evidence_version).end_reason == "end_requested"
    assert v2_apply(r, _done(r, SCREENING_END + 2100)).state == S.completed


def test_rescore_from_agent_failed_in_session_grades_what_exists():
    c = v2_apply(v2_ctx(), JOIN, PRECHECK)
    f = v2_apply(c, AgentFailed(ts=V2_T0 + 500, agent="interview", error="boom"))
    r = v2_apply(f, _rescore(V2_T0 + 900))
    assert r.state == S.evaluating and r.ended_at == V2_T0 + 500  # the session ended when the agent failed
    assert [j.trigger for j in _grading_jobs(r)] == ["rescore"]


# ----- regrades after the report ---------------------------------------------------------------------------


def test_late_judge_regrades_after_completed():
    c = _graded(_oa_ended(), END + JUDGE_WAIT)  # problem 1's judge result never came in time
    c = v2_apply(c, _done(c, END + JUDGE_WAIT + 60))
    assert c.state == S.completed and c.evaluated_version == 1
    step = transition(c, _judge(END + 900, 1), RULES)
    assert step.rejected is None and step.effects == []
    late = step.ctx
    assert late.state == S.completed and late.judge_results["1"].received_at == END + 900
    (job,) = late.pending_jobs
    assert (job.kind, job.trigger, job.evidence_version) == ("evaluation", "judge_late", 2)
    assert build_evidence(late, 2).coding[1].judge is not None  # the regrade reads the judge result
    newer = EvaluationContract(interview_id=c.interview_id, scorecard=_card("code moi"))
    regraded = v2_apply(late, _done(late, END + 960, evaluation=newer))
    assert regraded.state == S.completed and regraded.evaluation == newer and regraded.evaluated_version == 2


def test_rescore_from_completed_keeps_state():
    c = _completed()
    step = transition(c, _rescore(SCREENING_END + 3600), RULES)
    assert step.rejected is None and step.effects == []
    r = step.ctx
    assert r.state == S.completed and r.evaluation == c.evaluation  # the old report stays until the new one
    (job,) = r.pending_jobs
    assert (job.trigger, job.evidence_version) == ("rescore", 2)
    again = v2_apply(r, _rescore(SCREENING_END + 3700))  # a second request while one is pending replaces it
    (newer,) = again.pending_jobs
    assert newer.evidence_version == 3 and newer.job_id != job.job_id
    assert transition(again, _done(again, SCREENING_END + 3800, job=job), RULES).rejected == "stale job"
    done = v2_apply(again, _done(again, SCREENING_END + 3800, job=newer))
    assert done.state == S.completed and done.evaluated_version == 3 and done.pending_jobs == []


def test_regrade_that_fails_keeps_the_report_and_tells_hr():
    r = v2_apply(_completed(), _rescore(SCREENING_END + 3600))
    step = transition(r, _failed(r, SCREENING_END + 4000), RULES)
    assert step.rejected is None
    assert step.ctx.state == S.completed and step.ctx.evaluation == r.evaluation and step.ctx.pending_jobs == []
    assert [(e.type, e.kind) for e in step.effects] == [("notify_hr", "rescore_failed")]


@pytest.mark.parametrize("state", [S.in_qa, S.awaiting_hr, S.canceled])
def test_grading_results_are_refused_outside_evaluating_and_completed(state):
    c = _graded(_screening_ended(), SCREENING_END + WAIT)
    c = c.model_copy(update={"state": state})
    assert transition(c, _done(c, SCREENING_END + 90), RULES).rejected is not None
    assert transition(c, _failed(c, SCREENING_END + 90), RULES).rejected is not None


# ----- v1, contracts, config ----------------------------------------------------------------------------------


def test_v1_evaluation_unchanged():
    ctx = at_state(S.in_coding)
    for t in (T0 + 200, T0 + 400):
        ctx = v2_apply(ctx, PartSubmitted(ts=t), AgentTurn(ts=t, trigger="problem_submitted", text=None))
    assert ctx.state == S.evaluating
    assert ctx.ended_at is None and ctx.pending_jobs == [] and evidence_due(ctx, RULES) is None
    assert tick_due_at(ctx, RULES) is None  # v1: no sweeper tick in evaluating
    ctx = at_state(S.in_coding)
    ctx = v2_apply(ctx, PartSubmitted(ts=T0 + 200), AgentTurn(ts=T0 + 200, trigger="problem_submitted", text=None))
    effects = []
    for event in (PartSubmitted(ts=T0 + 400), AgentTurn(ts=T0 + 400, trigger="problem_submitted", text=None)):
        step = transition(ctx, event, RULES)
        ctx, effects = step.ctx, effects + step.effects
    assert ctx.state == S.evaluating
    assert any(isinstance(e, RunEvaluation) for e in effects)  # v1 still runs the Inspector in the step
    risk = RiskScore(score=0.0, level=RiskLevel.clean)
    done = v2_apply(ctx, EvaluationDone(ts=T0 + 700, risk=risk,
                                             evaluation=EvaluationContract(interview_id="t-1", scorecard=_card())))
    assert done.state == S.completed and done.end_reason == EndReason.completed and done.report is not None
    assert transition(ctx, EvaluationFailed(ts=T0 + 700, job_id="t-1:j1", evidence_version=1,
                                                 error="timeout"), RULES).rejected is not None
    rescore = transition(done, _rescore(T0 + 800), RULES)
    assert rescore.rejected == "v2 only"


def test_grading_results_are_job_events_only():
    assert {"evaluation_done", "evaluation_failed"} <= JOB_EVENTS
    body = {"type": "evaluation_failed", "ts": 1.0, "job_id": "s-oa:j3", "evidence_version": 2, "error": "timeout"}
    assert SessionStore._parse(body, job=True).type == "evaluation_failed"
    with pytest.raises(ValueError):
        SessionStore._parse(body)  # never from HTTP, a scenario or the manual prompt


def test_evidence_waits_come_from_env():
    assert (RULES.evidence_wait_s, RULES.judge_wait_s) == (10.0, 120.0)
    rules = evaluation_waits({"ORCH_EVIDENCE_WAIT_S": "4", "ORCH_JUDGE_WAIT_S": " 30 "}, TimingRules(qa_silence_s=30))
    assert (rules.evidence_wait_s, rules.judge_wait_s, rules.qa_silence_s) == (4.0, 30.0, 30)
    assert evaluation_waits({"ORCH_EVIDENCE_WAIT_S": ""}, RULES) == RULES
    for name in ("ORCH_EVIDENCE_WAIT_S", "ORCH_JUDGE_WAIT_S"):
        with pytest.raises(ValueError, match=name):
            evaluation_waits({name: "-1"}, RULES)


def test_state_webhooks_of_the_grading_results():
    runner = Runner(mock_ports(), RULES)
    c = _graded(_quan_sat_ended("screening"), SCREENING_END + WAIT)
    done, trace = runner.process(c, [_done(c, SCREENING_END + 60)])
    (hook,) = [h for h in build_webhooks(c, done, trace, start_seq=0, ts=1.0) if h["type"] == "session.state_changed"]
    assert (hook["data"]["from"], hook["data"]["to"], hook["data"]["reason"]) == ("evaluating", "completed",
                                                                                   "evaluation_done")
    failed, trace = runner.process(c, [_failed(c, SCREENING_END + 60)])
    (hook,) = [h for h in build_webhooks(c, failed, trace, start_seq=0, ts=1.0) if h["type"] == "session.state_changed"]
    assert hook["data"]["reason"] == "evaluation_failed" and hook["data"]["error_code"] == "evaluation_failed"
    assert hook["data"]["hr_decision"]["options"] == ["rescore", "cancel"]
    regrade = v2_apply(done, _rescore(SCREENING_END + 3600))
    after, trace = runner.process(regrade, [_failed(regrade, SCREENING_END + 3700)])
    hooks = build_webhooks(regrade, after, trace, start_seq=0, ts=1.0)
    assert [(h["type"], h["data"].get("kind")) for h in hooks] == [("session.notice", "rescore_failed")]
