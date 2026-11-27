"""CompetencyScore.assessed and EvaluationContract.report_markdown."""

from app.contracts import (
    CompetencyScore,
    EvaluationContract,
    Recommendation,
    ScoreCard,
    Track,
)


def _card():
    return ScoreCard(track=Track.tech, overall_score=3, recommendation=Recommendation.hire, competencies=[
        CompetencyScore(name="technical_depth", score=3, weight=0.5),
        CompetencyScore(name="problem_solving", score=3, weight=0.3),
        CompetencyScore(name="communication", score=3, weight=0.2),
    ])


def test_competency_defaults_to_assessed():
    c = CompetencyScore(name="communication", score=3.0)
    assert c.assessed is True


def test_unassessed_competency_is_kept_with_flag():
    c = CompetencyScore(name="collaboration", score=0.0, assessed=False)
    assert c.assessed is False


def test_evaluation_contract_carries_two_languages():
    ev = EvaluationContract(interview_id="x", scorecard=_card(), source="inspector-agent",
                            report_markdown={"vi": "# Báo cáo", "en": "# Report"})
    assert set(ev.report_markdown) == {"vi", "en"}


def test_report_markdown_defaults_to_empty():
    ev = EvaluationContract(interview_id="x", scorecard=_card())
    assert ev.report_markdown == {}
