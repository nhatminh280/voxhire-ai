"""OA code review (#78) on the Orchestrator path: ``LiveInspector.evaluate_session`` adds ``code_reviews`` (fake LLM),
the switch, failures, and the v2 report's ``ai_review`` next to each problem; no score, overall or verdict moves."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.agents.inspector.domain.code_review import CodeReviewSheet
from app.agents.inspector.domain.session_eval import SessionSheet
from app.contracts import (
    EvidenceCoding,
    EvidenceJob,
    EvidenceJudge,
    EvidenceJudgeGroup,
    EvidenceQuiz,
    EvidenceTurn,
    ProblemCodeReview,
    SessionEvidence,
)
from app.llm.errors import LlmTransportError
from app.orchestrator.adapters.live.inspector import LiveInspector
from app.orchestrator.config import (
    CODE_REVIEW_BUDGET_S,
    check_code_review_env,
    code_review_budget_s,
    code_review_enabled,
)
from app.orchestrator.evidence_pack import build_evidence
from app.orchestrator.report_v2 import build_report_v2
from test.orchestrator.factories import v2_apply
from test.orchestrator.test_fsm_v2_evaluating import END, _judge, _oa_ended

CODE_1 = "def solve(xs):\n    total = 0\n    for x in xs[1:]:\n        total += x\n    return total\n"
CODE_2 = "def solve(s):\n    return s[::-1]\n"


@pytest.fixture(autouse=True)
def _real_path(monkeypatch):
    """The real path even where LLM_PROVIDER=mock, and the switch at its default (unset)."""
    from app.orchestrator.adapters.live import inspector as live

    monkeypatch.setattr(live, "get_agent_runner", lambda agent: None)
    monkeypatch.delenv("ORCH_CODE_REVIEW", raising=False)
    monkeypatch.delenv("ORCH_CODE_REVIEW_BUDGET_S", raising=False)


class FakeLlm:
    """LlmClient stand-in: the session sheet for the grade, a code review sheet (or an error) for each review."""

    def __init__(self, review: CodeReviewSheet | None = None, review_error: BaseException | None = None) -> None:
        self.review = review or CodeReviewSheet(
            approach="Sums the list in one pass.", quality="Short and clear.",
            failure_cause="The loop skips the first element.",
            snippets=[{"code": "for x in xs[1:]:", "note": "starts at index 1"},
                      {"code": "for x in xs:", "note": "invented: not in the code"}])
        self.review_error = review_error
        self.calls: list[dict] = []
        self.settings = SimpleNamespace(for_agent=lambda agent: SimpleNamespace(model="m-1", timeout_s=180))

    def call_with_record(self, agent, messages, result_type, *, interview_id=None, timeout_s=None):
        self.calls.append({"agent": agent, "type": result_type, "timeout_s": timeout_s})
        if result_type is CodeReviewSheet:
            if self.review_error is not None:
                raise self.review_error
            return self.review, None
        return SessionSheet(summary="Quiz 1/2.", code_review="Readable code."), None

    def reviews(self) -> int:
        return sum(1 for c in self.calls if c["type"] is CodeReviewSheet)


def _judge_ok(passed: int, total: int, score: int) -> EvidenceJudge:
    return EvidenceJudge(status="ok", score=score, judge_version="1",
                         groups={"all": EvidenceJudgeGroup(passed=passed, total=total)})


def oa(language: str = "en") -> SessionEvidence:
    return SessionEvidence(
        evidence_version=1, session_id="s-oa", application_id="a-1", session_type="oa", language=language,
        job=EvidenceJob(position="Backend", level="junior", jd_text="Python"), t0=0.0,
        quiz=EvidenceQuiz(correct=1, total=2),
        coding=[
            EvidenceCoding(problem_id="p1", version=1, title="Sum", closed_reason="submitted", final_code=CODE_1,
                           judge=_judge_ok(3, 5, 60)),
            EvidenceCoding(problem_id="p2", version=1, title="Reverse", closed_reason="submitted", final_code=CODE_2,
                           judge=_judge_ok(4, 4, 100)),
            EvidenceCoding(problem_id="p3", version=1, title="Empty", closed_reason="timeout", final_code="",
                           judge=_judge_ok(0, 4, 0)),
        ],
    )


def _scores(contract):
    card = contract.scorecard
    return ([(c.name, c.score, c.assessed, c.weight, c.rationale) for c in card.competencies], card.overall_score,
            card.recommendation, card.headline, card.summary, card.red_flags, contract.report_markdown)


def test_oa_gets_one_grounded_review_per_problem_with_code():
    llm = FakeLlm()
    contract = LiveInspector(llm=llm).evaluate_session(oa())
    assert llm.reviews() == 2  # p3 has no code: no call
    by_id = {r.problem_id: r for r in contract.code_reviews}
    assert sorted(by_id) == ["p1", "p2"]
    assert [s.code for s in by_id["p1"].snippets] == ["for x in xs[1:]:"]  # the invented snippet is dropped
    assert by_id["p1"].failure_cause == "The loop skips the first element."
    assert by_id["p2"].failure_cause == ""  # every test passed
    assert by_id["p2"].snippets == []  # "for x in xs[1:]:" is not in p2's code


def test_the_review_never_changes_a_score_the_overall_or_the_verdict():
    reviewed = LiveInspector(llm=FakeLlm(), code_review=True).evaluate_session(oa())
    plain = LiveInspector(llm=FakeLlm(), code_review=False).evaluate_session(oa())
    assert reviewed.code_reviews and not plain.code_reviews
    assert _scores(reviewed) == _scores(plain)
    assert reviewed.model_dump(exclude={"code_reviews"}) == plain.model_dump(exclude={"code_reviews"})


@pytest.mark.parametrize("value", ["0", "false", "OFF"])
def test_the_switch_off_means_no_review_and_no_call(monkeypatch, value):
    monkeypatch.setenv("ORCH_CODE_REVIEW", value)
    llm = FakeLlm()
    contract = LiveInspector(llm=llm).evaluate_session(oa())
    assert llm.reviews() == 0 and contract.code_reviews == []


def test_a_bad_switch_value_skips_the_review_and_keeps_the_grade(monkeypatch):
    monkeypatch.setenv("ORCH_CODE_REVIEW", "maybe")
    llm = FakeLlm()
    contract = LiveInspector(llm=llm).evaluate_session(oa())
    assert llm.reviews() == 0 and contract.code_reviews == []
    assert _scores(contract) == _scores(LiveInspector(llm=FakeLlm(), code_review=False).evaluate_session(oa()))


@pytest.mark.parametrize("error", [LlmTransportError("HTTP 500", status_code=500),
                                   LlmTransportError("HTTP 429", status_code=429), TimeoutError()])
def test_a_failed_review_call_leaves_the_grade_whole_and_the_review_absent(error):
    contract = LiveInspector(llm=FakeLlm(review_error=error)).evaluate_session(oa())
    assert contract.code_reviews == []
    assert _scores(contract) == _scores(LiveInspector(llm=FakeLlm(), code_review=False).evaluate_session(oa()))


def test_reviews_run_inside_the_grading_deadline():
    llm = FakeLlm()
    LiveInspector(llm=llm, regrade_deadline_s=40).evaluate_session(oa())
    assert all(c["timeout_s"] <= 40 for c in llm.calls if c["type"] is CodeReviewSheet)
    late = FakeLlm()
    contract = LiveInspector(llm=late, regrade_deadline_s=5).evaluate_session(oa())  # less than one review call
    assert late.reviews() == 0 and contract.code_reviews == []


def test_the_reviews_delay_the_grade_by_at_most_their_own_budget(monkeypatch):
    llm = FakeLlm()  # no grading deadline at all: the budget alone bounds the wait
    LiveInspector(llm=llm).evaluate_session(oa())
    assert all(0 < c["timeout_s"] <= CODE_REVIEW_BUDGET_S for c in llm.calls if c["type"] is CodeReviewSheet)
    monkeypatch.setenv("ORCH_CODE_REVIEW_BUDGET_S", "20")
    short = FakeLlm()
    LiveInspector(llm=short, regrade_deadline_s=240).evaluate_session(oa())
    assert short.reviews() == 2 and all(c["timeout_s"] <= 20 for c in short.calls if c["type"] is CodeReviewSheet)


def test_a_budget_below_one_call_skips_the_review(monkeypatch):
    monkeypatch.setenv("ORCH_CODE_REVIEW_BUDGET_S", "3")
    llm = FakeLlm()
    contract = LiveInspector(llm=llm).evaluate_session(oa())
    assert llm.reviews() == 0 and contract.code_reviews == []


def test_the_review_budget_ends_a_slow_review_on_time(monkeypatch):
    import time as clock

    monkeypatch.setenv("ORCH_CODE_REVIEW_BUDGET_S", "12")
    llm = FakeLlm()
    original = llm.call_with_record

    def slow(agent, msgs, result_type, **kw):  # a real client gives up at timeout_s; this one sleeps until then
        if result_type is CodeReviewSheet:
            clock.sleep(min(kw["timeout_s"], 0.2))
        return original(agent, msgs, result_type, **kw)

    llm.call_with_record = slow
    started = clock.monotonic()
    LiveInspector(llm=llm).evaluate_session(oa())
    assert clock.monotonic() - started < 12


def test_a_bad_budget_skips_the_review_and_keeps_the_grade(monkeypatch):
    monkeypatch.setenv("ORCH_CODE_REVIEW_BUDGET_S", "soon")
    llm = FakeLlm()
    contract = LiveInspector(llm=llm).evaluate_session(oa())
    assert llm.reviews() == 0 and contract.code_reviews == []
    assert _scores(contract) == _scores(LiveInspector(llm=FakeLlm(), code_review=False).evaluate_session(oa()))


@pytest.mark.parametrize("raw,want", [("", CODE_REVIEW_BUDGET_S), (" 30 ", 30.0), ("7.5", 7.5)])
def test_code_review_budget_parses(raw, want):
    assert code_review_budget_s({"ORCH_CODE_REVIEW_BUDGET_S": raw}) == want


@pytest.mark.parametrize("env", [{"ORCH_CODE_REVIEW_BUDGET_S": "0"}, {"ORCH_CODE_REVIEW_BUDGET_S": "-1"},
                                 {"ORCH_CODE_REVIEW_BUDGET_S": "inf"}, {"ORCH_CODE_REVIEW": "yes please"}])
def test_a_bad_code_review_setting_stops_the_start(env):
    with pytest.raises(ValueError, match=next(iter(env))):
        check_code_review_env(env)


def test_the_ai_services_app_refuses_to_start_with_a_bad_switch(monkeypatch):
    import asyncio

    from app import main

    async def start():
        async with main.lifespan(main.app):
            pass

    monkeypatch.setenv("ORCH_CODE_REVIEW", "maybe")
    with pytest.raises(ValueError, match="ORCH_CODE_REVIEW"):
        asyncio.run(start())
    monkeypatch.setenv("ORCH_CODE_REVIEW", "off")
    asyncio.run(start())


def test_a_screening_is_never_code_reviewed():
    screening = SessionEvidence(
        evidence_version=1, session_id="s-1", application_id="a-1", session_type="screening", mode="ai",
        language="vi", job=EvidenceJob(position="BE", level="junior", jd_text="x"), t0=0.0,
        transcript=[EvidenceTurn(turn=0, speaker="candidate", text="Toi viet test", start_s=1, end_s=2)])
    llm = FakeLlm()
    LiveInspector(llm=llm).evaluate_session(screening)
    assert llm.reviews() == 0


def test_the_review_follows_the_session_language():
    llm = FakeLlm()
    messages = []
    original = llm.call_with_record

    def spy(agent, msgs, result_type, **kw):
        if result_type is CodeReviewSheet:
            messages.append(msgs[0]["content"])
        return original(agent, msgs, result_type, **kw)

    llm.call_with_record = spy
    LiveInspector(llm=llm).evaluate_session(oa("vi"))
    assert messages and all("Vietnamese" in m for m in messages)


@pytest.mark.parametrize("raw,want", [("", True), ("1", True), ("on", True), ("TRUE", True), (" 0 ", False),
                                      ("off", False)])
def test_code_review_enabled_parses_the_switch(raw, want):
    assert code_review_enabled({"ORCH_CODE_REVIEW": raw}) is want
    assert code_review_enabled({}) is True


def test_code_review_enabled_names_the_variable_on_a_bad_value():
    with pytest.raises(ValueError, match="ORCH_CODE_REVIEW"):
        code_review_enabled({"ORCH_CODE_REVIEW": "maybe"})


# ----- the v2 report ---------------------------------------------------------------------------------------------------


def _report(reviews: list[ProblemCodeReview]):
    from app.agents.inspector.domain.session_eval import build_contract

    ctx = v2_apply(_oa_ended(), _judge(END + 30, 0), _judge(END + 31, 1))
    evidence = build_evidence(ctx, 1)
    contract = build_contract(evidence, SessionSheet(summary="s", code_review="c"), model="m")
    return build_report_v2(contract.model_copy(update={"code_reviews": reviews}), evidence, ctx)


def test_the_report_shows_each_review_next_to_its_problem():
    review = ProblemCodeReview(problem_id="p2", approach="Adds a and b.", quality="Fine.",
                               snippets=[{"code": "return a + b", "note": "one line"}])
    coding = _report([review]).sections["coding"]
    assert "ai_review" not in coding[0]
    assert coding[1]["ai_review"] == {"approach": "Adds a and b.", "quality": "Fine.", "failure_cause": "",
                                      "snippets": [{"code": "return a + b", "note": "one line"}]}


def test_a_review_for_an_unknown_problem_or_a_repeat_is_not_shown():
    reviews = [ProblemCodeReview(problem_id="p9", approach="x"), ProblemCodeReview(problem_id="p1", approach="first"),
               ProblemCodeReview(problem_id="p1", approach="second")]
    coding = _report(reviews).sections["coding"]
    assert coding[0]["ai_review"]["approach"] == "first" and "ai_review" not in coding[1]


def test_reviews_never_move_the_report_overall_or_verdict():
    with_review = _report([ProblemCodeReview(problem_id="p1", approach="x", failure_cause="bug")])
    without = _report([])
    assert (with_review.overall, with_review.verdict, with_review.criteria, with_review.markdown) == \
        (without.overall, without.verdict, without.criteria, without.markdown)


def test_a_bad_review_row_is_dropped_alone():
    from app.contracts import EvaluationContract

    contract = EvaluationContract.model_validate({
        "interview_id": "s", "scorecard": LiveInspector(llm=FakeLlm(), code_review=False)
        .evaluate_session(oa()).scorecard.model_dump(),
        "code_reviews": [{"problem_id": "p1", "approach": "ok"}, {"approach": "no id"}, "junk",
                         {"problem_id": "p2", "snippets": [{"code": ""}]}]})
    assert [r.problem_id for r in contract.code_reviews] == ["p1"]
