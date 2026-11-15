"""LiveInspector: InspectorPort over the real Inspector agent (agent faked, no LLM)."""

import pytest

from app.contracts import (
    Recommendation,
    ProblemResult,
    QuizResult,
    RunResult,
    ScoreColumn,
    TranscriptContract,
    TranscriptTurn,
)
from app.orchestrator.adapters.live import inspector as live_inspector
from app.orchestrator.adapters.live.inspector import LiveInspector
from app.orchestrator.ports import inspector_input
from app.schemas.evaluation import EvaluationResponse
from test.orchestrator.factories import S, at_state

NOT_ASSESSED = "không được đánh giá trong buổi này"


def _comp(name, score, weight, rationale="r", evidence=None):
    return {
        "name": name,
        "score": score,
        "weight": weight,
        "rationale": rationale,
        "evidence": evidence,
    }


def _response(competencies, recommendation="strong_hire"):
    return EvaluationResponse(
        interview_id="t-1",
        report={
            "candidate_name": "LLM name",
            "position": "LLM position",
            "track": "tech",
            "overall_score": 5.0,
            "recommendation": recommendation,
            "headline": "Nền tảng khá chắc.",
            "summary": "Trả lời rõ ràng.",
            "competencies": competencies,
            "strengths": ["SQL"],
            "concerns": ["Docker"],
            "red_flags": [],
            "coding_eval": None,
            "next_steps": "Vòng 2",
            "is_mock": False,
        },
        report_markdown="LLM markdown",
        pdf_base64="UERG",
    )


THREE = [
    _comp("technical_depth", 4.0, 0.4),
    _comp("problem_solving", 3.0, 0.4),
    _comp("communication", 5.0, 0.2),
]


class Spy:
    def __init__(self, competencies):
        self.competencies = competencies
        self.requests = []

    @property
    def last_request(self):
        return self.requests[-1]

    async def __call__(self, req):
        self.requests.append(req)
        return _response(self.competencies)


@pytest.fixture
def spy_agent(monkeypatch):
    spy = Spy(THREE)
    monkeypatch.setattr(live_inspector, "run_inspector_agent", spy)
    return spy


@pytest.fixture
def fake_agent_three_columns(spy_agent):
    return spy_agent


@pytest.fixture
def failing_agent(monkeypatch):
    async def boom(req):
        raise ValueError("agent never called finalize_scorecard()")

    monkeypatch.setattr(live_inspector, "run_inspector_agent", boom)


@pytest.fixture
def inspector_input_fx():
    ctx = at_state(S.in_coding)
    inp = inspector_input(ctx)
    turns = [
        TranscriptTurn(role="agent", content="Bạn tối ưu truy vấn thế nào?"),
        TranscriptTurn(role="candidate", content="Tôi dùng index và EXPLAIN."),
    ]
    return inp.model_copy(
        update={
            "transcript": TranscriptContract(interview_id="t-1", turns=turns),
            "quiz_result": QuizResult(
                correct=3, total=4, wrong_skills=["docker"],
                submitted_at=100.0, early=True,
            ),
            "problem_results": [
                ProblemResult(
                    index=0, started_at=1.0, submitted_at=2.0, early=True,
                    auto_submitted=False, code="def solution(): return 1",
                    last_run=RunResult(passed=2, total=3, ts=1.5),
                )
            ],
        }
    )


def test_live_inspector_returns_five_fixed_columns(
    fake_agent_three_columns, inspector_input_fx
):
    ev = LiveInspector().evaluate(inspector_input_fx)
    comps = ev.scorecard.competencies
    assert [c.name for c in comps] == [c.value for c in ScoreColumn]
    assert sum(1 for c in comps if not c.assessed) == 2
    missing = [c for c in comps if not c.assessed]
    assert all(c.score == 0 and c.rationale == NOT_ASSESSED for c in missing)
    assert {c.name for c in missing} == {"domain_knowledge", "collaboration"}


def test_live_inspector_sends_no_proctoring_to_agent(spy_agent, inspector_input_fx):
    LiveInspector().evaluate(inspector_input_fx)
    req = spy_agent.last_request
    assert req.proctor_events in (None, [])
    # The empty proctor_events field name itself is excluded from the scan.
    blob = req.model_dump_json(exclude={"proctor_events"}).lower()
    for word in ("proctor", "integrity", "risk", "episode", "signal"):
        assert word not in blob, word
    assert req.score_columns == list(ScoreColumn)
    assert req.phases is None
    assert req.language == "vi"


def test_live_inspector_fills_both_languages(
    fake_agent_three_columns, inspector_input_fx
):
    ev = LiveInspector().evaluate(inspector_input_fx)
    assert set(ev.report_markdown) == {"vi", "en"}
    assert ev.report_markdown["vi"] != ev.report_markdown["en"]
    assert "LLM markdown" not in ev.report_markdown.values()
    for md in ev.report_markdown.values():
        assert "Interview Integrity" not in md
        assert "Liêm chính buổi thi" not in md


def test_live_inspector_recommendation_follows_thresholds(
    fake_agent_three_columns, inspector_input_fx
):
    sc = LiveInspector().evaluate(inspector_input_fx).scorecard
    # Plan weights 40/40/20: 4.0*0.4 + 3.0*0.4 + 5.0*0.2 = 1.6 + 1.2 + 1.0
    assert sc.overall_score == 3.8
    assert sc.recommendation == Recommendation.hire  # LLM said strong_hire


def test_plan_weights_override_llm_weights(monkeypatch, inspector_input_fx):
    llm = [_comp(c["name"], c["score"], 0.2) for c in THREE]
    monkeypatch.setattr(live_inspector, "run_inspector_agent", Spy(llm))
    sc = LiveInspector().evaluate(inspector_input_fx).scorecard
    # LLM weights all 0.2 would give (4+3+5)/3 = 4.0; plan weights give
    # 4.0*0.4 + 3.0*0.4 + 5.0*0.2 = 3.8 -> hire.
    assert [c.weight for c in sc.competencies if c.assessed] == [0.4, 0.4, 0.2]
    assert sc.overall_score == 3.8
    assert sc.recommendation == Recommendation.hire


def test_off_plan_column_is_unassessed_even_if_scored(
    monkeypatch, inspector_input_fx
):
    extra = [*THREE, _comp("collaboration", 5.0, 0.3, rationale="llm")]
    monkeypatch.setattr(live_inspector, "run_inspector_agent", Spy(extra))
    sc = LiveInspector().evaluate(inspector_input_fx).scorecard
    collab = next(c for c in sc.competencies if c.name == "collaboration")
    assert not collab.assessed
    assert collab.score == 0
    assert collab.rationale == NOT_ASSESSED
    assert sc.overall_score == 3.8


def test_zero_score_on_plan_column_stays_assessed(
    monkeypatch, inspector_input_fx
):
    zero = [
        _comp("technical_depth", 0, 0.4),
        _comp("problem_solving", 3.0, 0.4),
        _comp("communication", 5.0, 0.2),
    ]
    monkeypatch.setattr(live_inspector, "run_inspector_agent", Spy(zero))
    sc = LiveInspector().evaluate(inspector_input_fx).scorecard
    tech = next(c for c in sc.competencies if c.name == "technical_depth")
    assert tech.assessed
    assert tech.score == 0
    # 0*0.4 + 3.0*0.4 + 5.0*0.2 = 2.2 -> no_hire (>= 1.8, < 2.8)
    assert sc.overall_score == 2.2
    assert sc.recommendation == Recommendation.no_hire


def test_skill_findings_from_plan_jd_skills(
    spy_agent, inspector_input_fx
):
    sc = LiveInspector().evaluate(inspector_input_fx).scorecard
    by_skill = {f.skill: f for f in sc.skill_findings}
    assert set(by_skill) == {"sql", "docker"}
    assert by_skill["sql"].column == ScoreColumn.technical_depth
    assert by_skill["docker"].column == ScoreColumn.technical_depth
    assert by_skill["docker"].evidence is None  # never mentioned


def test_skill_finding_evidence_is_first_candidate_mention_truncated(
    spy_agent, inspector_input_fx
):
    long_text = "SQL " + "x" * 300
    turns = [
        TranscriptTurn(role="agent", content="Bạn biết SQL không?"),
        TranscriptTurn(role="candidate", content=long_text),
        TranscriptTurn(role="candidate", content="sql lần hai"),
    ]
    inp = inspector_input_fx.model_copy(
        update={"transcript": TranscriptContract(interview_id="t-1", turns=turns)}
    )
    sc = LiveInspector().evaluate(inp).scorecard
    sql = next(f for f in sc.skill_findings if f.skill == "sql")
    assert sql.evidence == long_text[:160]
    assert len(sql.evidence) == 160


def test_agent_failure_propagates_as_exception(failing_agent, inspector_input_fx):
    with pytest.raises(Exception):
        LiveInspector().evaluate(inspector_input_fx)


def test_duplicate_column_last_score_wins(monkeypatch, inspector_input_fx):
    dup = [*THREE, _comp("technical_depth", 1.0, 0.4, rationale="lần hai")]
    monkeypatch.setattr(live_inspector, "run_inspector_agent", Spy(dup))
    ev = LiveInspector().evaluate(inspector_input_fx)
    by_name = {c.name: c for c in ev.scorecard.competencies}
    assert by_name["technical_depth"].score == 1.0
    assert by_name["technical_depth"].rationale == "lần hai"


def test_identity_and_request_mapping(spy_agent, inspector_input_fx):
    inp = inspector_input_fx
    ev = LiveInspector().evaluate(inp)
    req = spy_agent.last_request
    assert req.interview_id == inp.interview_id
    assert req.candidate_name == inp.candidate_name
    assert req.position == inp.position
    assert req.track == "tech"
    assert ev.scorecard.candidate_name == inp.candidate_name
    assert ev.scorecard.position == inp.position
    assert [t["role"] for t in req.transcript] == ["agent", "candidate"]
    assert req.transcript[1]["content"] == "Tôi dùng index và EXPLAIN."
    assert "technical_depth" in req.evaluation_brief
    assert "sql" in req.evaluation_brief
    assert "3/4" in req.interview_brief
    assert req.assignment["type"] == "coding"
    assert req.assignment_result["problems"][0]["code"] == "def solution(): return 1"
    assert req.last_run_result == {"tests_passed": 2, "tests_total": 3}


def test_no_run_result_means_none(spy_agent, inspector_input_fx):
    inp = inspector_input_fx.model_copy(update={"problem_results": []})
    LiveInspector().evaluate(inp)
    assert spy_agent.last_request.last_run_result is None
    assert spy_agent.last_request.assignment_result is None
