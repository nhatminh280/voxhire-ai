"""v2: in oa and quan_sat sessions the AI never speaks; worker faults only notify HR (spec 3.1, 3.4)."""

import pytest

from app.contracts import (
    AgentFailed,
    AgentTurn,
    AsrSegment,
    CandidateJoined,
    CandidateLeft,
    CandidateMic,
    CandidateRejoined,
    CandidateSpoke,
    CodeRun,
    EndReason,
    NotifyHr,
    PartSubmitted,
    PrecheckResult,
    RequestAgentTurn,
    Tick,
    WorkerDegraded,
)
from app.orchestrator.fsm import AI_DEGRADED, transition
from test.orchestrator.factories import RULES, S, V2_T0, make_spec, v2_ctx
from test.orchestrator.test_fsm_v2_flow import _run, _types

SILENT = [("oa", None), ("screening", "quan_sat"), ("human", "quan_sat")]
IDS = ["oa", "screening-quan_sat", "human"]
JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)
IN_PARTS = V2_T0 + 60
VOICE = ("say", "request_agent_turn", "part_intro")


def _submit(ctx, ts: float) -> PartSubmitted:
    """The v2 ``part_submitted`` of the part that is open in ``ctx``."""
    if ctx.state == S.in_quiz:
        return PartSubmitted(ts=ts, part="quiz")
    return PartSubmitted(ts=ts, part="coding", problem_index=ctx.problem_index)


def voice(effects) -> list:
    return [e for e in effects if e.type in VOICE]


def _human_coding_spec():
    spec = make_spec("human")
    return spec.model_copy(update={"human": spec.human.model_copy(update={"start_section": "coding"})})


def _running(kind):
    """A silent session in the part where it spends its time (oa: the first problem, after its quiz)."""
    ctx, _ = _run(v2_ctx(make_spec(*kind)), JOIN, PRECHECK)
    if kind[0] == "oa":
        ctx, _ = _run(ctx, PartSubmitted(ts=IN_PARTS + 30, part="quiz"))
        assert ctx.state == S.in_coding
    return ctx


@pytest.mark.parametrize("kind", SILENT, ids=IDS)
def test_no_voice_from_precheck_to_end(kind):
    ctx, effects = _run(v2_ctx(make_spec(*kind)), JOIN, PRECHECK)
    for _ in range(10):
        if ctx.state == S.evaluating:
            break
        end = _submit(ctx, ctx.deadline - 5) if kind[0] == "oa" else Tick(ts=ctx.deadline)
        ctx, more = _run(ctx, end)
        effects += more
    assert ctx.state == S.evaluating
    assert voice(effects) == []
    assert "say" not in _types(effects)  # no THANKS either


def test_oa_auto_submit_has_no_time_up_and_no_review_window():
    ctx = _running(("oa", None))
    ctx, effects = _run(ctx, Tick(ts=ctx.deadline))
    assert ctx.problem_index == 1 and ctx.post_problem_open is False
    assert [p.auto_submitted for p in ctx.problem_results] == [True]
    assert voice(effects) == []


def test_oa_code_run_asks_no_agent_turn():
    ctx = _running(("oa", None))
    ctx, effects = _run(ctx, CodeRun(ts=IN_PARTS + 100, problem_index=0, passed=1, total=3))
    assert effects == []
    assert (ctx.last_run.passed, ctx.last_run.total) == (1, 3)


def test_observe_code_run_only_records_the_run():
    ctx, _ = _run(v2_ctx(_human_coding_spec()), JOIN, PRECHECK)
    ctx, effects = _run(ctx, CodeRun(ts=IN_PARTS + 100, problem_index=0, passed=2, total=2))
    assert effects == [] and ctx.last_run.passed == 2


@pytest.mark.parametrize("kind", SILENT, ids=IDS)
def test_rejoin_says_nothing(kind):
    ctx = _running(kind)
    ctx, _ = _run(ctx, CandidateLeft(ts=IN_PARTS + 100))
    step = transition(ctx, CandidateRejoined(ts=IN_PARTS + 160), RULES)
    assert step.rejected is None
    assert _types(step.effects) == ["notify_hr"]  # only "rejoined", no REJOIN line, no re-ask, no agent turn
    assert step.ctx.state == ctx.resume_to


def test_rejoin_in_observe_coding_does_not_touch_the_resume_logic():
    """problem_started_at is None in an observed coding part: the v1 re-ask would compare against it."""
    ctx, _ = _run(v2_ctx(_human_coding_spec()), JOIN, PRECHECK)
    assert ctx.problem_started_at is None
    ctx, effects = _run(ctx, CandidateLeft(ts=IN_PARTS + 100), CandidateRejoined(ts=IN_PARTS + 160))
    assert ctx.state == S.in_coding and voice(effects) == []


@pytest.mark.parametrize("which", ["screening-qa", "human-qa", "human-coding"])
def test_quan_sat_cap_pauses_while_disconnected(which):
    spec = {"screening-qa": make_spec("screening", "quan_sat"), "human-qa": make_spec("human"),
            "human-coding": _human_coding_spec()}[which]
    ctx, _ = _run(v2_ctx(spec), JOIN, PRECHECK)
    cap = ctx.deadline
    ctx, _ = _run(ctx, CandidateLeft(ts=IN_PARTS + 600))
    ctx, _ = _run(ctx, CandidateRejoined(ts=IN_PARTS + 720))
    assert ctx.state in (S.in_qa, S.in_coding) and ctx.deadline == cap + 120
    ctx, _ = _run(ctx, Tick(ts=cap + 119))
    assert ctx.state != S.evaluating
    ctx, _ = _run(ctx, Tick(ts=cap + 120))
    assert ctx.state == S.evaluating and ctx.end_reason == EndReason.time_cap


@pytest.mark.parametrize("stage", ["quiz", "coding"])
def test_oa_clock_keeps_running_while_disconnected(stage):
    ctx, _ = _run(v2_ctx(make_spec("oa")), JOIN, PRECHECK)
    if stage == "coding":
        ctx, _ = _run(ctx, PartSubmitted(ts=IN_PARTS + 10, part="quiz"))
    deadline, state = ctx.deadline, ctx.state
    ctx, _ = _run(ctx, CandidateLeft(ts=IN_PARTS + 30), CandidateRejoined(ts=IN_PARTS + 90))
    assert ctx.state == state and ctx.deadline == deadline


def test_quan_sat_candidate_spoke_only_records_transcript():
    ctx = _running(("screening", "quan_sat"))
    seg = [AsrSegment(raw="toi lam backend")]
    ctx, effects = _run(ctx, CandidateSpoke(ts=IN_PARTS + 50, text="toi lam backend", asr=seg))
    assert [(t.role, t.content) for t in ctx.transcript.turns] == [("candidate", "toi lam backend")]
    assert effects == [] and ctx.silence_due is None
    assert [a.turn_index for a in ctx.asr_log] == [0]


def test_oa_candidate_spoke_is_rejected():
    ctx = _running(("oa", None))
    step = transition(ctx, CandidateSpoke(ts=IN_PARTS + 50, text="xin chao"), RULES)
    assert step.rejected is not None
    assert step.ctx.transcript.turns == []


def test_part_submitted_in_observe_is_rejected():
    ctx, _ = _run(v2_ctx(_human_coding_spec()), JOIN, PRECHECK)
    step = transition(ctx, PartSubmitted(ts=IN_PARTS + 100), RULES)
    assert step.rejected is not None
    assert step.ctx.state == S.in_coding and step.ctx.problem_results == []


@pytest.mark.parametrize("kind", SILENT, ids=IDS)
def test_silent_agent_turn_is_rejected(kind):
    ctx = _running(kind)
    trigger = "problem_start" if kind[0] == "oa" else "qa_start"  # a trigger that is legal in the state
    step = transition(ctx, AgentTurn(ts=IN_PARTS + 100, trigger=trigger, text="Chao ban"), RULES)
    assert step.rejected is not None and "silent" in step.rejected
    assert step.ctx.transcript.turns == []


@pytest.mark.parametrize("kind", SILENT, ids=IDS)
def test_silent_mic_and_long_silence_say_nothing(kind):
    ctx = _running(kind)
    ctx, effects = _run(ctx, CandidateMic(ts=IN_PARTS + 100, muted=True))
    assert effects == [] and ctx.mic_muted_at is None
    ctx, effects = _run(ctx, Tick(ts=IN_PARTS + 700))
    assert voice(effects) == []
    ctx, effects = _run(ctx, CandidateMic(ts=IN_PARTS + 710, muted=False))
    assert effects == []


def _degraded_notice(effects):
    return [e for e in effects if e.type == "notify_hr" and e.kind == AI_DEGRADED]


@pytest.mark.parametrize("kind", SILENT, ids=IDS)
def test_agent_failed_in_session_only_notifies(kind):
    ctx = _running(kind)
    ctx, effects = _run(ctx, AgentFailed(ts=IN_PARTS + 100, agent="interview", error="boom"))
    assert ctx.state in (S.in_qa, S.in_coding) and ctx.end_reason is None
    assert len(effects) == 1 and isinstance(effects[0], NotifyHr) and effects[0].kind == "ai_degraded"
    assert "boom" not in effects[0].message  # the error text may carry candidate words


@pytest.mark.parametrize("kind", SILENT, ids=IDS)
def test_agent_failed_while_evaluating_still_fails(kind):
    ctx = _running(kind)
    ctx, _ = _run(ctx, Tick(ts=ctx.deadline)) if kind[0] != "oa" else _run(
        ctx, PartSubmitted(ts=IN_PARTS + 50, part="coding", problem_index=0),
        PartSubmitted(ts=IN_PARTS + 60, part="coding", problem_index=1))
    assert ctx.state == S.evaluating
    ctx, effects = _run(ctx, AgentFailed(ts=IN_PARTS + 900, agent="inspector", error="boom"))
    assert ctx.state == S.failed and ctx.end_reason == EndReason.agent_failed
    assert [e.kind for e in effects] == ["agent_failed"]


@pytest.mark.parametrize("kind", SILENT + [("screening", "ai")], ids=IDS + ["screening-ai"])
def test_worker_degraded_only_notifies(kind):
    ctx = _running(kind)
    state, deadline = ctx.state, ctx.deadline
    ctx, effects = _run(ctx, WorkerDegraded(ts=IN_PARTS + 100, component="stt", error_code="stt_timeout"))
    assert (ctx.state, ctx.deadline) == (state, deadline)
    assert effects == [NotifyHr(kind="ai_degraded", message="Worker báo lỗi stt (stt_timeout); buổi chạy tiếp")]


def test_worker_degraded_is_accepted_before_the_session_too():
    ctx = v2_ctx(make_spec("oa"))
    ctx, effects = _run(ctx, WorkerDegraded(ts=V2_T0 - 100, component="llm", error_code="rate_limited"))
    assert ctx.state == S.scheduled
    assert [e.kind for e in effects] == ["ai_degraded"]


def test_worker_degraded_rejects_unsafe_error_code():
    with pytest.raises(ValueError):
        WorkerDegraded(ts=1, component="stt", error_code="co dau cach & ky tu la")
    with pytest.raises(ValueError):
        WorkerDegraded(ts=1, component="camera", error_code="x")


def test_screening_ai_still_speaks():
    ctx, effects = _run(v2_ctx(make_spec("screening", "ai")), JOIN, PRECHECK)
    assert ctx.state == S.in_qa
    assert RequestAgentTurn(trigger="qa_start") in effects
    assert "part_intro" in _types(effects)
