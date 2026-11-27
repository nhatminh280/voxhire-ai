"""Pick and render the chart set for a ScoreCard's track.

Split from report.py so the report only handles layout while this decides
"scorecard → which PNGs". Calls the ``inspector_report`` skill directly
(deterministic, no LLM).

Note: not on the current report path — pdf_builder inlines its own chart
selection to keep the skill self-contained.
"""

from app.schemas.evaluation import ScoreCard, Track
from app.skills.inspector_report.scripts import charts

# Recommendation → SHORT gauge label.
_GAUGE_LABEL = {
    "strong_hire": "STRONG HIRE",
    "hire": "HIRE",
    "lean_hire": "LEAN HIRE",
    "no_hire": "NO HIRE",
    "strong_no_hire": "STRONG NO HIRE",
}


def render_for(sc: ScoreCard) -> dict:
    """Return a name → PNG bytes dict. Track-dependent charts may be absent."""
    figs: dict = {}

    figs["gauge"] = charts.overall_gauge(
        sc.overall_score, label=_GAUGE_LABEL.get(sc.recommendation.value, "")
    )

    names = [c.name for c in sc.competencies]
    scores = [c.score for c in sc.competencies]
    figs["radar"] = charts.competency_radar(names, scores)
    figs["bars"] = charts.score_breakdown_barh(
        [{"name": c.name, "score": c.score, "weight": c.weight} for c in sc.competencies]
    )

    if sc.track == Track.tech and sc.coding_eval:
        ce = sc.coding_eval
        figs["coding"] = charts.coding_dimensions(
            {
                "Correctness": ce.correctness,
                "Code quality": ce.code_quality,
                "Problem solving": ce.problem_solving,
                "Communication": ce.communication,
            }
        )
        if ce.tests_total:
            figs["donut"] = charts.test_pass_donut(
                ce.tests_passed or 0, ce.tests_total
            )

    return figs
