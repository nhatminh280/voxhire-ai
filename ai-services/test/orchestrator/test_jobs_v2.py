"""v2: an AI turn is a recorded job (``ctx.pending_jobs``), not a port call inside the step; a result applies
only while its job is still the pending one (no LLM, no clock)."""

import pytest

from app.contracts import (
    AgentFailed,
    AgentReply,
    AgentTurn,
    CandidateJoined,
    CandidateLeft,
    CandidateSpoke,
    ClosingBlock,
    InterviewContext,
    PrecheckResult,
    ScreeningBlock,
    SlowJob,
    Tick,
)
from app.orchestrator.actions import actions_from_trace
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.fsm import LIVE_FIELDS, transition
from app.orchestrator.store.runner import Runner
from test.orchestrator.factories import RULES, S, T0, V2_T0, at_state, apply, make_spec, v2_apply, v2_ctx

IN_QA = V2_T0 + 60  # the device check passes: Q&A opens
ASKED = IN_QA + 1   # the first question is said
ANSWER = ASKED + 20  # the candidate answers it


class FakeInterview:
    """Records every ``next_turn`` call; raises ``fail`` times first, then answers ``text``."""

    def __init__(self, text: str | None = "Cau tiep theo?", fail: int = 0) -> None:
        self.calls: list[str] = []
        self.text, self.fail = text, fail

    def next_turn(self, ctx: InterviewContext, trigger: str) -> AgentReply:
        self.calls.append(trigger)
        if len(self.calls) <= self.fail:
            raise TimeoutError("llm timed out")
        return AgentReply(text=self.text)


def _runner(fake: FakeInterview) -> Runner:
    ports = mock_ports()
    ports.interview = fake
    return Runner(ports, RULES)


def _in_qa(closing: bool = False) -> InterviewContext:
    """A screening/ai session in Q&A whose first question was asked (no job pending)."""
    spec = make_spec("screening", "ai")
    if closing:
        block = ScreeningBlock(questions=spec.screening.questions, closing=ClosingBlock(minutes=5))
        spec = make_spec("screening", "ai", screening=block)
    return v2_apply(v2_ctx(spec), CandidateJoined(ts=V2_T0), PrecheckResult(ts=IN_QA, passed=True, consent=True),
                    AgentTurn(ts=ASKED, trigger="qa_start", text="Cau hoi 1?"))


def _with_job(c: InterviewContext, fake: FakeInterview, at: float = ANSWER) -> tuple[InterviewContext, SlowJob]:
    c, _ = _runner(fake).process(c, [CandidateSpoke(ts=at, text="Em toi uu truy van bang index")])
    assert len(c.pending_jobs) == 1
    return c, c.pending_jobs[0]


def test_v2_agent_turn_becomes_a_job_not_a_port_call():
    fake = FakeInterview()
    c, trace = _runner(fake).process(_in_qa(), [CandidateSpoke(ts=ANSWER, text="Em dung index")])
    assert fake.calls == []
    assert c.pending_jobs == [SlowJob(job_id=f"{c.interview_id}:j1", kind="agent_turn", trigger="qa_answer",
                                      evidence_version=None, issued_at=ANSWER)]
    assert c.job_seq == 1
    assert [t["event"]["type"] for t in trace] == ["candidate_spoke"]  # no agent_turn follows inside the step
    assert trace[0]["job_started"] == f"{c.interview_id}:j1"
    assert c.transcript.turns[-1].role == "candidate"


def test_v1_agent_turn_still_runs_inline():
    fake = FakeInterview()
    c, trace = _runner(fake).process(at_state(S.in_qa), [CandidateSpoke(ts=T0 + 130, text="Em dung index")])
    assert fake.calls == ["qa_answer"]
    assert [t["event"]["type"] for t in trace] == ["candidate_spoke", "agent_turn"]
    assert all("job_started" not in t for t in trace)
    assert trace[1]["event"]["job_id"] is None
    assert c.pending_jobs == [] and c.job_seq == 0
    assert c.transcript.turns[-1].content == "Cau tiep theo?"


def test_new_turn_request_replaces_the_pending_job():
    fake = FakeInterview()
    c, first = _with_job(_in_qa(), fake)
    c, trace = _runner(fake).process(c, [CandidateSpoke(ts=ANSWER + 5, text="Va em con dung cache")])
    assert fake.calls == []
    assert [j.job_id for j in c.pending_jobs] == [f"{c.interview_id}:j2"] != [first.job_id]
    assert c.pending_jobs[0].issued_at == ANSWER + 5 and c.pending_jobs[0].trigger == "qa_answer"
    assert trace[0]["job_started"] == f"{c.interview_id}:j2"


def test_result_for_the_pending_job_is_applied():
    fake = FakeInterview()
    c, job = _with_job(_in_qa(), fake)
    reply = dict(ts=ANSWER + 3, trigger="qa_answer", text="Ban do toc do the nao?")
    done, trace = _runner(fake).process(c, [AgentTurn(**reply, job_id=job.job_id)])
    assert trace[0]["rejected"] is None and done.pending_jobs == []
    assert done.transcript.turns[-1].role == "agent" and done.transcript.turns[-1].content == reply["text"]
    # exactly what the same reply does without a job (the v1 / inline rule)
    inline = transition(c, AgentTurn(**reply), RULES)
    assert done.model_dump(exclude={"pending_jobs"}) == inline.ctx.model_dump(exclude={"pending_jobs"})
    assert trace[0]["effects"] == [e.model_dump(mode="json") for e in inline.effects]


def _move(c: InterviewContext, move: str, fake: FakeInterview) -> InterviewContext:
    """What happens after the job was issued and before its result arrives."""
    runner = _runner(fake)
    if move == "candidate_spoke_again":  # S4: one more fragment of the same answer
        c, _ = runner.process(c, [CandidateSpoke(ts=ANSWER + 2, text="va cache nua", merge=True)])
    elif move == "replaced_by_newer_job":  # a new candidate turn asks for a newer reply
        c, _ = runner.process(c, [CandidateSpoke(ts=ANSWER + 2, text="Em noi them mot y")])
    elif move == "candidate_left":
        c, _ = runner.process(c, [CandidateLeft(ts=ANSWER + 2)])
        assert c.state == S.disconnected
    elif move == "time_up":
        c, _ = runner.process(c, [Tick(ts=c.deadline)])
        assert c.state == S.evaluating
    elif move == "end_requested":  # closing part: the candidate says they have no more questions, the session ends
        c, _ = runner.process(c, [CandidateSpoke(ts=ANSWER + 2, text="Dạ em không có câu hỏi nào nữa")])
        assert c.state == S.evaluating
    return c


def _closing_with_job(fake: FakeInterview) -> tuple[InterviewContext, SlowJob]:
    c = v2_apply(_in_qa(closing=True), AgentTurn(ts=ASKED + 5, trigger="qa_silence", text=None, end_qa=True),
                 AgentTurn(ts=ASKED + 6, trigger="closing_start", text="Ban co cau hoi nao khong?"))
    assert c.state == S.in_closing
    c, _ = _runner(fake).process(c, [CandidateSpoke(ts=ANSWER, text="Cong ty lam viec hybrid khong?")])
    assert [j.trigger for j in c.pending_jobs] == ["closing_answer"]
    return c, c.pending_jobs[0]


@pytest.mark.parametrize("move", ["candidate_spoke_again", "candidate_left", "time_up", "end_requested",
                                  "replaced_by_newer_job"])
def test_stale_job_result_is_dropped(move):
    fake = FakeInterview()
    c, job = _closing_with_job(fake) if move == "end_requested" else _with_job(_in_qa(), fake)
    c = _move(c, move, fake)
    assert job not in c.pending_jobs
    after, trace = _runner(fake).process(c, [AgentTurn(ts=ANSWER + 3, trigger=job.trigger, text="Cau cu",
                                                      job_id=job.job_id)])
    assert [t["rejected"] for t in trace] == ["stale job"]  # one entry: no AgentFailed follows a stale result
    assert trace[0]["effects"] == []  # nothing is said
    assert actions_from_trace(trace) == []  # ... and the worker is not told to say the stale line
    assert after.model_dump() == c.model_dump()
    assert fake.calls == []


def test_a_refused_result_of_the_pending_job_still_settles_it():
    """Refused for another reason (here a trigger of another part): nothing applies, but the job is answered."""
    fake = FakeInterview()
    c, job = _with_job(_in_qa(), fake)
    after, trace = _runner(fake).process(c, [AgentTurn(ts=ANSWER + 3, trigger="problem_start", text="De bai",
                                                      job_id=job.job_id)])
    assert trace[0]["rejected"] == "trigger 'problem_start' does not belong to in_qa"
    assert after.pending_jobs == []
    assert after.model_dump(exclude={"pending_jobs"}) == c.model_dump(exclude={"pending_jobs"})


def test_agent_failed_with_job_id_follows_the_v1_failure_rule():
    fake = FakeInterview()
    c, job = _with_job(_in_qa(), fake)
    failed = dict(ts=ANSWER + 3, agent="interview", error="TimeoutError: llm timed out")
    done, trace = _runner(fake).process(c, [AgentFailed(**failed, job_id=job.job_id)])
    inline = transition(c, AgentFailed(**failed), RULES)  # the rule without a job
    assert done.state == inline.ctx.state == S.failed and done.end_reason == inline.ctx.end_reason
    assert trace[0]["effects"] == [e.model_dump(mode="json") for e in inline.effects]
    assert done.pending_jobs == []
    # a failure of a job that is no longer pending changes nothing
    c2, _ = _runner(fake).process(c, [CandidateSpoke(ts=ANSWER + 2, text="Em noi them")])
    after, trace = _runner(fake).process(c2, [AgentFailed(**failed, job_id=job.job_id)])
    assert [t["rejected"] for t in trace] == ["stale job"] and after.model_dump() == c2.model_dump()


def _unstamped(events: list) -> list:
    return [e.model_copy(update={"ts": 0}) for e in events]


def test_run_job_retries_then_reports_agent_failed():
    fake = FakeInterview(fail=RULES.agent_retries + 1)
    c, job = _with_job(_in_qa(), fake)
    events = _runner(fake).run_job(c, job)
    assert fake.calls == ["qa_answer"] * (RULES.agent_retries + 1)
    # ``ts`` is a placeholder: the store stamps a result when it applies it (test_job_runner, apply time)
    assert _unstamped(events) == [AgentFailed(ts=0, agent="interview", error="TimeoutError: llm timed out",
                                              job_id=job.job_id)]
    assert c.pending_jobs == [job]  # run_job reads the context, never changes it


def test_run_job_returns_the_turn_after_a_retry():
    fake = FakeInterview(fail=RULES.agent_retries)
    c, job = _with_job(_in_qa(), fake)
    events = _runner(fake).run_job(c, job)
    assert len(fake.calls) == RULES.agent_retries + 1
    assert _unstamped(events) == [AgentTurn(ts=0, trigger="qa_answer", text="Cau tiep theo?", job_id=job.job_id)]
    done, trace = _runner(fake).process(c, events)
    assert trace[0]["rejected"] is None and done.pending_jobs == []


def test_pending_jobs_survive_the_checkpoint_and_are_not_live_fields():
    c, job = _with_job(_in_qa(), FakeInterview())
    again = InterviewContext.model_validate(c.model_dump(mode="json"))
    assert again.pending_jobs == [job] and again.job_seq == 1
    assert not {"pending_jobs", "job_seq"} & set(LIVE_FIELDS)
    old = c.model_dump(mode="json")
    del old["pending_jobs"], old["job_seq"]  # a checkpoint written before jobs existed
    assert InterviewContext.model_validate(old).pending_jobs == []


def test_v1_result_without_job_id_still_applies_in_v2():
    """Results with no ``job_id`` (scenario files, direct FSM tests) keep the inline rule."""
    c = apply(_in_qa(), CandidateSpoke(ts=ANSWER, text="Em dung index"),
              AgentTurn(ts=ANSWER + 1, trigger="qa_answer", text="Cau 2?"))
    assert c.transcript.turns[-1].content == "Cau 2?"


def test_session_step_leaves_the_turn_job_pending():
    """The graph step only records the AI turn; its result is a later event of its own (``JobRunner`` sends it)."""
    from langgraph.checkpoint.memory import MemorySaver

    from app.orchestrator.store.graph import Session

    fake = FakeInterview(text="Cau hoi 1?")
    ports = mock_ports()
    ports.interview = fake
    c = v2_ctx(make_spec("screening", "ai"))
    session = Session.create_from_context(c.interview_id, c, ports, RULES, MemorySaver())
    session.send(CandidateJoined(ts=V2_T0))
    trace = session.send(PrecheckResult(ts=IN_QA, passed=True, consent=True))
    job_id = f"{c.interview_id}:j1"
    assert [t.get("job_started") for t in trace] == [job_id] and fake.calls == []
    assert [j.job_id for j in session.ctx.pending_jobs] == [job_id]
    events = session.runner.run_job(session.ctx, session.ctx.pending_jobs[0])
    assert fake.calls == ["qa_start"]
    trace = session.send(events[0].model_copy(update={"ts": IN_QA + 4}))
    assert trace[0]["event"]["job_id"] == job_id and trace[0]["rejected"] is None
    assert session.ctx.pending_jobs == [] and session.ctx.transcript.turns[-1].content == "Cau hoi 1?"
    assert session.ctx.transcript.turns[-1].ts == IN_QA + 4
