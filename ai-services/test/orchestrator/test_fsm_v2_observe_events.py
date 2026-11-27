"""v2 quan_sat: ``end_requested`` (the interviewer / HR ends it), ``section_switched`` (human: Q&A <-> coding) and
the closing of every part still open when a session ends (spec 3.4, 5.1, 8.1(1))."""

import hashlib

import pytest

from app.contracts import (
    EVENT_ADAPTER,
    EXTERNAL_EVENTS,
    CandidateJoined,
    CandidateLeft,
    EndReason,
    EndRequested,
    HrChoice,
    HrDecision,
    HumanProblem,
    JudgeResult,
    PartSubmitted,
    PrecheckResult,
    SectionSwitched,
    Tick,
)
from app.orchestrator.fsm import is_v2, transition
from app.orchestrator.store.sessions import BACKEND_EVENTS
from test.orchestrator.factories import RULES, S, V2_T0, at_state, make_spec, oa_in_coding, v2_apply, v2_ctx

JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)
IN_PARTS = V2_T0 + 60  # the first part opens
HR = "hr:u1"


def _human_spec(start: str = "qa", problems: int = 2):
    spec = make_spec("human")
    items = [HumanProblem(id=f"h{i}", version=1, title=f"Bai {i}", statement=f"De bai {i}")
             for i in range(1, problems + 1)]
    return spec.model_copy(update={"human": spec.human.model_copy(update={"start_section": start, "problems": items})})


def _human(start: str = "qa"):
    return v2_apply(v2_ctx(_human_spec(start)), JOIN, PRECHECK)


def _screening_quan_sat():
    return v2_apply(v2_ctx(make_spec("screening", "quan_sat")), JOIN, PRECHECK)


def _closed(ctx) -> list[tuple]:
    return [(p.part, p.problem_index, p.reason, p.closed_at) for p in ctx.closed_parts]


def _rejected(ctx, event) -> str:
    step = transition(ctx, event, RULES)
    assert step.rejected is not None, f"{event.type} was accepted"
    assert step.ctx.state == ctx.state and step.ctx.closed_parts == ctx.closed_parts
    return step.rejected


# ---------------------------------------------------------------------------
# contracts + registration
# ---------------------------------------------------------------------------


def test_new_events_are_parsed_registered_and_backend_only():
    end = EVENT_ADAPTER.validate_python({"type": "end_requested", "ts": 1.0})
    sw = EVENT_ADAPTER.validate_python({"type": "section_switched", "ts": 1.0, "section": "coding", "problem_index": 1})
    assert isinstance(end, EndRequested) and isinstance(sw, SectionSwitched) and sw.problem_index == 1
    assert EVENT_ADAPTER.validate_python({"type": "section_switched", "ts": 1.0, "section": "qa"}).problem_index is None
    assert {"end_requested", "section_switched"} <= EXTERNAL_EVENTS
    assert {"end_requested", "section_switched"} <= BACKEND_EVENTS
    assert EndReason.end_requested.value == "end_requested"
    for bad in ({"section": "closing"}, {"section": "coding", "problem_index": -1}):
        with pytest.raises(ValueError):
            EVENT_ADAPTER.validate_python({"type": "section_switched", "ts": 1.0, **bad})


# ---------------------------------------------------------------------------
# end_requested
# ---------------------------------------------------------------------------


def test_end_requested_in_qa_goes_evaluating_complete():
    ctx = _screening_quan_sat()
    step = transition(ctx, EndRequested(ts=IN_PARTS + 300), RULES)
    assert step.rejected is None
    assert step.ctx.state == S.evaluating and step.ctx.complete is True
    assert step.ctx.end_reason == EndReason.end_requested and step.ctx.deadline is None
    assert [e.type for e in step.effects] == []  # no THANKS: the AI never speaks in quan_sat
    assert _closed(step.ctx) == []  # nothing quiz / coding was open


def test_end_requested_in_human_qa_closes_nothing():
    step = transition(_human(), EndRequested(ts=IN_PARTS + 300), RULES)
    assert step.ctx.state == S.evaluating and _closed(step.ctx) == []


def test_end_requested_in_human_coding_closes_the_problem_as_ended():
    ctx = _human("coding")
    step = transition(ctx, EndRequested(ts=IN_PARTS + 300), RULES)
    assert step.rejected is None and step.ctx.state == S.evaluating and step.ctx.complete is True
    assert step.ctx.end_reason == EndReason.end_requested
    assert _closed(step.ctx) == [("coding", 0, "ended", IN_PARTS + 300)]


def test_end_requested_closes_the_problem_the_interviewer_switched_to():
    ctx = v2_apply(_human(), SectionSwitched(ts=IN_PARTS + 100, section="coding", problem_index=1))
    ctx = v2_apply(ctx, EndRequested(ts=IN_PARTS + 400))
    assert _closed(ctx) == [("coding", 1, "ended", IN_PARTS + 400)]


def test_end_requested_in_precheck_cancels():
    ctx = v2_apply(v2_ctx(make_spec("human")), JOIN)
    assert ctx.state == S.precheck
    step = transition(ctx, EndRequested(ts=V2_T0 + 30), RULES)
    assert step.rejected is None and step.ctx.state == S.canceled
    assert step.ctx.end_reason == EndReason.end_requested and step.ctx.deadline is None
    assert [e.kind for e in step.effects if e.type == "notify_hr"] == ["canceled"]


def test_end_requested_while_disconnected_waits_for_hr():
    ctx = v2_apply(_human(), CandidateLeft(ts=IN_PARTS + 200))
    resume_to, saved, left_at = ctx.resume_to, ctx.saved_deadline, ctx.disconnected_at
    step = transition(ctx, EndRequested(ts=IN_PARTS + 230), RULES)
    assert step.rejected is None and step.ctx.state == S.awaiting_hr
    assert step.ctx.hr_reason == "candidate_left" and step.ctx.deadline is None
    assert (step.ctx.resume_to, step.ctx.saved_deadline, step.ctx.disconnected_at) == (resume_to, saved, left_at)
    assert step.ctx.end_reason is None and _closed(step.ctx) == []  # HR still decides: continue / score_partial / cancel


@pytest.mark.parametrize("kind", [("oa", None), ("screening", "ai")], ids=["oa", "screening-ai"])
def test_end_requested_is_rejected_outside_quan_sat(kind):
    ctx = v2_apply(v2_ctx(make_spec(*kind)), JOIN, PRECHECK)
    assert "quan_sat" in _rejected(ctx, EndRequested(ts=IN_PARTS + 30))


def test_end_requested_while_scheduled_is_rejected():
    scheduled = v2_ctx(make_spec("human"))
    assert "does not accept" in _rejected(scheduled, EndRequested(ts=V2_T0 - 1000))


def test_end_requested_in_awaiting_hr_or_screening_ai_is_rejected():
    waiting = v2_apply(_human(), CandidateLeft(ts=IN_PARTS + 200), Tick(ts=IN_PARTS + 200 + RULES.rejoin_window_s))
    assert waiting.state == S.awaiting_hr
    assert "does not accept" in _rejected(waiting, EndRequested(ts=IN_PARTS + 900))  # HR uses hr_decision
    ended = v2_apply(_human(), EndRequested(ts=IN_PARTS + 300))
    assert "does not accept" in _rejected(ended, EndRequested(ts=IN_PARTS + 310))
    ai = v2_apply(v2_ctx(make_spec("screening", "ai")), JOIN, PRECHECK)
    assert "quan_sat" in _rejected(ai, EndRequested(ts=IN_PARTS + 30))


def test_end_requested_on_a_v1_session_is_rejected():
    ctx = at_state(S.in_qa)
    assert not is_v2(ctx)
    assert transition(ctx, EndRequested(ts=3700.0), RULES).rejected is not None


# ---------------------------------------------------------------------------
# section_switched
# ---------------------------------------------------------------------------


def test_section_switch_qa_to_coding_and_back_closes_with_section_end():
    ctx = _human()
    cap = ctx.deadline
    step = transition(ctx, SectionSwitched(ts=IN_PARTS + 100, section="coding", problem_index=0), RULES)
    assert step.rejected is None and step.effects == []
    assert (step.ctx.state, step.ctx.problem_index, step.ctx.problem_started_at) == (S.in_coding, 0, IN_PARTS + 100)
    assert _closed(step.ctx) == []
    back = transition(step.ctx, SectionSwitched(ts=IN_PARTS + 500, section="qa"), RULES)
    assert back.rejected is None and back.ctx.state == S.in_qa
    assert _closed(back.ctx) == [("coding", 0, "section_end", IN_PARTS + 500)]
    assert back.ctx.deadline == cap


def test_section_switch_to_another_problem_closes_the_old_one():
    ctx = v2_apply(_human("coding"), SectionSwitched(ts=IN_PARTS + 200, section="coding", problem_index=1))
    assert ctx.state == S.in_coding and ctx.problem_index == 1 and ctx.problem_started_at == IN_PARTS + 200
    assert _closed(ctx) == [("coding", 0, "section_end", IN_PARTS + 200)]
    ctx = v2_apply(ctx, SectionSwitched(ts=IN_PARTS + 300, section="qa"),
                   SectionSwitched(ts=IN_PARTS + 400, section="coding", problem_index=1))
    assert _closed(ctx) == [("coding", 0, "section_end", IN_PARTS + 200), ("coding", 1, "section_end", IN_PARTS + 300)]
    assert ctx.state == S.in_coding and ctx.problem_started_at == IN_PARTS + 400  # reopened: a second close later


def test_section_switch_keeps_the_cap():
    ctx = _human()
    cap = ctx.deadline
    for ev in (SectionSwitched(ts=IN_PARTS + 100, section="coding", problem_index=0),
               SectionSwitched(ts=IN_PARTS + 200, section="coding", problem_index=1),
               SectionSwitched(ts=IN_PARTS + 300, section="qa")):
        ctx = v2_apply(ctx, ev)
        assert ctx.deadline == cap and ctx.warned is True
    ctx = v2_apply(ctx, SectionSwitched(ts=IN_PARTS + 400, section="coding", problem_index=1), Tick(ts=cap))
    assert ctx.state == S.evaluating and ctx.end_reason == EndReason.time_cap


def test_section_switch_bad_index_or_same_section_is_rejected():
    qa = _human()
    assert "problem_index" in _rejected(qa, SectionSwitched(ts=IN_PARTS + 100, section="coding"))
    assert "problem_index" in _rejected(qa, SectionSwitched(ts=IN_PARTS + 100, section="coding", problem_index=2))
    assert "already" in _rejected(qa, SectionSwitched(ts=IN_PARTS + 100, section="qa"))
    coding = _human("coding")
    assert "already" in _rejected(coding, SectionSwitched(ts=IN_PARTS + 100, section="coding", problem_index=0))
    assert "problem_index" in _rejected(coding, SectionSwitched(ts=IN_PARTS + 100, section="coding", problem_index=9))


def test_section_switch_is_for_human_sessions_in_a_part_only():
    obs = _screening_quan_sat()
    assert "human" in _rejected(obs, SectionSwitched(ts=IN_PARTS + 10, section="coding", problem_index=0))
    oa = oa_in_coding()
    assert "human" in _rejected(oa, SectionSwitched(ts=IN_PARTS + 10, section="qa"))
    away = v2_apply(_human(), CandidateLeft(ts=IN_PARTS + 100))
    assert "does not accept" in _rejected(away, SectionSwitched(ts=IN_PARTS + 110, section="coding", problem_index=0))
    no_problems = v2_apply(v2_ctx(_human_spec(problems=0)), JOIN, PRECHECK)
    assert "problem_index" in _rejected(no_problems, SectionSwitched(ts=IN_PARTS + 10, section="coding", problem_index=0))


# ---------------------------------------------------------------------------
# every part still open closes when the session ends (spec 8.1(1))
# ---------------------------------------------------------------------------


def test_time_cap_on_a_human_session_in_coding_closes_the_problem_as_ended_at_the_cap():
    ctx = _human("coding")
    cap = ctx.deadline
    step = transition(ctx, Tick(ts=cap + 50), RULES)
    assert step.ctx.state == S.evaluating and step.ctx.end_reason == EndReason.time_cap
    assert _closed(step.ctx) == [("coding", 0, "ended", cap)]  # the real deadline, not the late tick


def test_score_partial_on_an_oa_session_in_coding_closes_the_problem_as_ended():
    ctx = v2_apply(oa_in_coding(), CandidateLeft(ts=IN_PARTS + 100))
    ctx = v2_apply(ctx, Tick(ts=IN_PARTS + 100 + RULES.rejoin_window_s))
    assert ctx.state == S.awaiting_hr and ctx.hr_reason == "candidate_left" and _closed(ctx) == []
    decided = IN_PARTS + 500
    assert decided < ctx.saved_deadline
    step = transition(ctx, HrDecision(ts=decided, choice=HrChoice.score_partial, actor=HR), RULES)
    assert step.rejected is None and step.ctx.state == S.evaluating and step.ctx.complete is False
    assert _closed(step.ctx) == [("coding", 0, "ended", decided)]


def test_score_partial_after_the_problem_clock_ran_out_closes_it_at_its_own_deadline():
    ctx = v2_apply(oa_in_coding(), CandidateLeft(ts=IN_PARTS + 100))
    ctx = v2_apply(ctx, Tick(ts=IN_PARTS + 100 + RULES.rejoin_window_s))
    saved = ctx.saved_deadline
    step = transition(ctx, HrDecision(ts=saved + 5000, choice=HrChoice.score_partial, actor=HR), RULES)
    assert _closed(step.ctx) == [("coding", 0, "ended", saved)]


def test_score_partial_on_an_oa_session_in_the_quiz_closes_and_scores_the_quiz():
    ctx = v2_apply(v2_ctx(make_spec("oa")), JOIN, PRECHECK)
    ctx = v2_apply(ctx, CandidateLeft(ts=IN_PARTS + 20))
    ctx = v2_apply(ctx, Tick(ts=IN_PARTS + 20 + RULES.rejoin_window_s))
    assert ctx.state == S.awaiting_hr and ctx.resume_to == S.in_quiz
    step = transition(ctx, HrDecision(ts=IN_PARTS + 400, choice=HrChoice.score_partial, actor=HR), RULES)
    assert step.rejected is None and step.ctx.state == S.evaluating
    assert _closed(step.ctx) == [("quiz", None, "ended", IN_PARTS + 120)]  # the quiz ran 2' from IN_PARTS
    assert step.ctx.quiz_result is not None and step.ctx.quiz_result.submitted_at == IN_PARTS + 120


def test_score_partial_when_nothing_is_open_closes_nothing():
    ctx = v2_apply(v2_ctx(), JOIN, PRECHECK, CandidateLeft(ts=IN_PARTS + 100))  # screening / ai: only Q&A
    ctx = v2_apply(ctx, Tick(ts=IN_PARTS + 100 + RULES.rejoin_window_s))
    step = transition(ctx, HrDecision(ts=IN_PARTS + 900, choice=HrChoice.score_partial, actor=HR), RULES)
    assert step.ctx.state == S.evaluating and _closed(step.ctx) == []


def test_a_finished_oa_session_does_not_close_its_last_problem_twice():
    ctx = v2_apply(oa_in_coding(), PartSubmitted(ts=IN_PARTS + 100, part="coding", problem_index=0),
                   PartSubmitted(ts=IN_PARTS + 200, part="coding", problem_index=1))
    assert ctx.state == S.evaluating
    assert _closed(ctx) == [("coding", 0, "submitted", IN_PARTS + 100), ("coding", 1, "submitted", IN_PARTS + 200)]


def test_an_oa_session_without_coding_does_not_close_its_quiz_twice():
    spec = make_spec("oa")
    spec = spec.model_copy(update={"oa": spec.oa.model_copy(update={"coding": None})})
    ctx = v2_apply(v2_ctx(spec), JOIN, PRECHECK)
    ctx = v2_apply(ctx, PartSubmitted(ts=IN_PARTS + 30, part="quiz"))
    assert ctx.state == S.evaluating and _closed(ctx) == [("quiz", None, "submitted", IN_PARTS + 30)]


# ---------------------------------------------------------------------------
# F11: a judge result still arrives after a human section ended
# ---------------------------------------------------------------------------

CODE = "def solution(a, b):\n    return a + b\n"


def test_judge_result_after_section_end_is_stored():
    ctx = v2_apply(_human("coding"), SectionSwitched(ts=IN_PARTS + 200, section="qa"))
    assert ctx.spec.oa is None and _closed(ctx) == [("coding", 0, "section_end", IN_PARTS + 200)]
    event = JudgeResult(ts=IN_PARTS + 210, problem_index=0, problem_id="h1", version=1, language="python",
                        trigger="section_end", status="ok", code=CODE,
                        code_sha256=hashlib.sha256(CODE.encode("utf-8")).hexdigest(), groups={}, score=70,
                        judge_version="1.0.0")
    step = transition(ctx, event, RULES)
    assert step.rejected is None and step.effects == []
    record = step.ctx.judge_results["0"]
    assert (record.problem_id, record.trigger, record.score, record.received_at) == ("h1", "section_end", 70, IN_PARTS + 210)
    other = event.model_copy(update={"problem_id": "h2"})
    assert "does not match" in (transition(ctx, other, RULES).rejected or "")
