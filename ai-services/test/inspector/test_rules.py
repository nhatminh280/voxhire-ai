"""Fixed rules: overall score, recommendation thresholds, quote matching."""

import pytest

from app.agents.inspector.domain.rules import (
    overall_from,
    recommendation_for,
    verify_quote,
)
from app.contracts import CompetencyScore, Recommendation


def test_overall_ignores_unassessed_and_renormalises():
    comps = [
        CompetencyScore(name="communication", score=4.0, weight=0.5),
        CompetencyScore(name="technical_depth", score=2.0, weight=0.5),
        CompetencyScore(
            name="collaboration", score=0.0, weight=0.0, assessed=False
        ),
    ]
    assert overall_from(comps) == 3.0


def test_overall_is_zero_when_nothing_assessed():
    comps = [CompetencyScore(name="communication", score=0.0, assessed=False)]
    assert overall_from(comps) == 0.0


@pytest.mark.parametrize(
    "score,rec",
    [
        (4.5, Recommendation.strong_hire),
        (4.3, Recommendation.strong_hire),
        (3.5, Recommendation.hire),
        (2.8, Recommendation.lean_hire),
        (1.8, Recommendation.no_hire),
        (1.7, Recommendation.strong_no_hire),
    ],
)
def test_recommendation_thresholds(score, rec):
    assert recommendation_for(score) is rec


def test_verify_quote_ignores_case_spacing_and_punctuation():
    assert verify_quote("Tôi  dùng Python, FastAPI.", ["tôi dùng python fastapi"])


def test_verify_quote_rejects_other_text():
    assert not verify_quote("tôi dùng java", ["tôi dùng python"])
