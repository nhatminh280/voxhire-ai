"""Offline demo (no LLM calls): build sample ScoreCards → render PDF + markdown.

Run: python -m app.test.inspector.demo_report
Writes app/test/inspector/_out/{tech,nontech}.pdf + .md
"""

from pathlib import Path

from app.agents.inspector.agent import _summarize_integrity
from app.agents.inspector.domain import report as R
from app.schemas.evaluation import (
    CodingEval,
    CompetencyScore,
    IntegritySummary,
    Recommendation,
    ScoreCard,
    Track,
)

_OUT = Path(__file__).resolve().parent / "_out"
_OUT.mkdir(parents=True, exist_ok=True)


def _tech() -> ScoreCard:
    return ScoreCard(
        candidate_name="Nguyễn Minh Tuấn",
        position="Senior AI Engineer",
        track=Track.tech,
        overall_score=4.1,
        recommendation=Recommendation.hire,
        headline="Technically strong with good systems thinking; communication while coding needs work.",
        summary=(
            "The candidate shows a solid ML and backend engineering foundation and "
            "solved the sliding-window problem correctly in optimal O(n). System "
            "design thinking stood out when describing the model-serving pipeline. "
            "On the downside, explanations while coding were brief, with little "
            "reasoning about choices. A fit for Senior with light communication coaching."
        ),
        competencies=[
            CompetencyScore(name="Core engineering", score=4.6, weight=0.30,
                            rationale="Strong on data structures and complexity; correct O(n) solution.",
                            evidence="clearly explained why a hash map suits the sliding window"),
            CompetencyScore(name="Systems thinking", score=4.3, weight=0.25,
                            rationale="Described the serving pipeline clearly, weighing trade-offs."),
            CompetencyScore(name="Problem solving", score=4.0, weight=0.20,
                            rationale="Methodical approach with thorough edge-case testing."),
            CompetencyScore(name="Communication", score=3.2, weight=0.15,
                            rationale="Correct but terse answers; rarely explained unprompted."),
            CompetencyScore(name="JD fit", score=3.8, weight=0.10,
                            rationale="Experience maps well to the role requirements."),
        ],
        strengths=[
            "Solid algorithms and ML foundation; clean code.",
            "System design thinking above expectations for the level.",
        ],
        concerns=[
            "Terse when walking through code; worth probing further.",
            "Did not state assumptions before solving.",
        ],
        red_flags=[],
        coding_eval=CodingEval(
            correctness=4.5, code_quality=3.8, problem_solving=4.2, communication=3.2,
            tests_passed=9, tests_total=10,
            notes="Correct, optimal solution; missed the empty-string edge case on the first run.",
        ),
        next_steps="Invite to a system design round with the team lead; verify communication skills.",
    )


def _nontech() -> ScoreCard:
    return ScoreCard(
        candidate_name="Nguyễn Thị Uyên",
        position="Marketing Executive",
        track=Track.nontech,
        overall_score=3.4,
        recommendation=Recommendation.lean_hire,
        headline="Strong market sense and engaging communication; data analysis needs strengthening.",
        summary=(
            "The candidate has a good brand sense and persuasive storytelling, and "
            "proposed creative, insight-driven campaigns. Data analysis and "
            "performance measurement are still basic. A fit for the executive role "
            "with data support."
        ),
        competencies=[
            CompetencyScore(name="Market thinking", score=4.0, weight=0.25,
                            rationale="Sharp competitor and segment analysis."),
            CompetencyScore(name="Persuasion", score=4.2, weight=0.25,
                            rationale="Engaging delivery with a coherent argument."),
            CompetencyScore(name="Content creativity", score=3.6, weight=0.20,
                            rationale="Fresh campaign ideas grounded in customer insight."),
            CompetencyScore(name="Data analysis", score=2.4, weight=0.20,
                            rationale="Struggled reading ROI/CAC metrics; needs training."),
            CompetencyScore(name="Situational judgement", score=3.3, weight=0.10,
                            rationale="Handled a PR-crisis scenario adequately."),
        ],
        strengths=["Persuasive brand storytelling.", "Quick to read market trends."],
        concerns=["Weak quantitative analysis.", "Unfamiliar with measurement tools."],
        red_flags=[],
        coding_eval=None,
        next_steps="Give a marketing data-analysis test before deciding.",
    )


def main() -> None:
    clean = _summarize_integrity([])
    flagged = IntegritySummary(
        total_violations=4, high_severity_count=1,
        counts_by_kind={"tab_switch": 2, "second_monitor": 1, "look_away": 1},
        risk="high", note="Secondary monitor detected and several tab switches.",
    )
    for name, sc, integ in [("tech", _tech(), flagged), ("nontech", _nontech(), clean)]:
        (_OUT / f"{name}.pdf").write_bytes(R.build_pdf(sc, integ))
        (_OUT / f"{name}.md").write_text(R.build_markdown(sc, integ), encoding="utf-8")
        print(f"  wrote {name}.pdf + {name}.md")
    print("OK — demo reports written to", _OUT)


if __name__ == "__main__":
    main()
