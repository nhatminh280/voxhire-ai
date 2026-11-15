"""build_markdown renders labels in vi/en and works without integrity."""

import pytest

from app.agents.inspector.domain.report import build_markdown
from app.schemas.evaluation import (
    CompetencyScore,
    IntegritySummary,
    Recommendation,
    ScoreCard,
)
from app.skills.inspector_report.scripts.pdf_builder import _L


@pytest.fixture
def card() -> ScoreCard:
    return ScoreCard(
        candidate_name="Nguyen Test",
        position="Backend Engineer",
        overall_score=3.5,
        recommendation=Recommendation.hire,
        headline="Solid fundamentals.",
        summary="Nắm chắc nền tảng.",
        competencies=[
            CompetencyScore(
                name="Core engineering",
                score=3.0,
                weight=0.5,
                rationale="Giải thích rõ ràng.",
                evidence="I would use a queue",
            ),
            CompetencyScore(
                name="Communication", score=3.5, weight=0.3, rationale="r"
            ),
            CompetencyScore(
                name="Problem solving", score=4.0, weight=0.2, rationale="r"
            ),
        ],
    )


def test_markdown_in_both_languages_has_localised_headings(card):
    vi = build_markdown(card, None, "vi")
    en = build_markdown(card, None, "en")
    assert f"## {_L['vi']['sec_summary']}" in vi
    assert f"## {_L['en']['sec_summary']}" in en
    assert "## Executive Summary" in en
    assert "## Executive Summary" not in vi
    assert "## Tóm tắt điều hành" not in en


def test_no_integrity_section_when_integrity_is_none(card):
    for lang in ("vi", "en"):
        md = build_markdown(card, None, lang)
        assert "Interview Integrity" not in md
        assert "Giám sát" not in md and "Liêm chính" not in md
    headings = {"en": "Interview Integrity", "vi": "Liêm chính buổi thi"}
    for lang, heading in headings.items():
        with_integ = build_markdown(card, IntegritySummary(), lang)
        assert f"## {heading}" in with_integ
        assert f"## {_L[lang]['sec_integrity']}" in with_integ


def test_free_text_is_not_translated(card):
    for lang in ("vi", "en"):
        md = build_markdown(card, None, lang)
        assert "Giải thích rõ ràng." in md
        assert "I would use a queue" in md
