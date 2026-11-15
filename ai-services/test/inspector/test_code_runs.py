"""CodeRunSummary: tests passed/total with source, rendered in the report."""

import pytest
from pydantic import ValidationError

from app.agents.inspector.domain.report import build_markdown
from app.contracts import (
    CodeRunSummary,
    CodingEval,
    CompetencyScore,
    Recommendation,
    ScoreCard,
    ScoreColumn,
    Track,
)


def _card(**extra) -> ScoreCard:
    return ScoreCard(
        candidate_name="Nguyen Test",
        position="Backend Engineer",
        track=Track.tech,
        overall_score=3.5,
        recommendation=Recommendation.hire,
        headline="Solid fundamentals.",
        summary="Nắm chắc nền tảng.",
        competencies=[
            CompetencyScore(name=ScoreColumn.technical_depth.value, score=3.0),
            CompetencyScore(name=ScoreColumn.communication.value, score=3.5),
            CompetencyScore(name=ScoreColumn.problem_solving.value, score=4.0),
        ],
        **extra,
    )


@pytest.fixture
def card_with_runs() -> ScoreCard:
    return _card(
        code_runs=CodeRunSummary(passed=5, total=7, source="raw_run")
    )


@pytest.fixture
def card_without_runs() -> ScoreCard:
    return _card()


def test_code_runs_line_in_both_languages(card_with_runs):
    en = build_markdown(card_with_runs, None, "en")
    vi = build_markdown(card_with_runs, None, "vi")
    assert "Tests passed: 5/7 (source: raw run)" in en
    assert "Số test đạt: 5/7 (nguồn: kết quả chạy thô)" in vi


def test_judge_source_label(card_with_runs):
    card_with_runs.code_runs = CodeRunSummary(
        passed=2, total=4, source="judge"
    )
    assert "Tests passed: 2/4 (source: judge)" in build_markdown(
        card_with_runs, None, "en"
    )
    assert "Số test đạt: 2/4 (nguồn: judge)" in build_markdown(
        card_with_runs, None, "vi"
    )


def test_no_problem_results_no_test_line(card_without_runs):
    md = build_markdown(card_without_runs, None, "vi")
    assert "Số test đạt" not in md


def test_code_runs_rejects_negative():
    with pytest.raises(ValidationError):
        CodeRunSummary(passed=-1, total=3, source="raw_run")


def test_code_runs_rejects_passed_over_total():
    with pytest.raises(ValidationError):
        CodeRunSummary(passed=4, total=3, source="raw_run")


def test_code_runs_line_placed_after_coding_section_when_coding_eval():
    card = _card(
        code_runs=CodeRunSummary(passed=5, total=7, source="raw_run"),
        coding_eval=CodingEval(
            correctness=3.0,
            code_quality=3.0,
            problem_solving=3.0,
            communication=3.0,
        ),
    )
    md = build_markdown(card, None, "en")
    line = "Tests passed: 5/7 (source: raw run)"
    assert md.count(line) == 1
    assert md.index("## Coding Assessment") < md.index(line)
    # under the coding section, not above the competency profile
    assert md.index("## Competency Profile") < md.index(line)


def test_code_runs_line_before_profile_without_coding_eval(card_with_runs):
    md = build_markdown(card_with_runs, None, "en")
    assert md.index("Tests passed: 5/7") < md.index("## Competency Profile")
