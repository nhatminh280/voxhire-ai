"""score_competency honours EvaluationRequest.score_columns (orchestrator)."""

from app.agents.inspector.domain.prompts import (
    build_instructions,
    build_user_prompt,
)
from app.agents.inspector.domain.tools import make_inspector_tools
from app.contracts import ScoreColumn
from app.schemas.evaluation import EvaluationRequest, IntegritySummary


def test_unknown_column_is_rejected(tools_for_five_columns):
    tools, result = tools_for_five_columns
    reply = tools.score_competency(
        name="Giao tiếp nhóm", score=3, weight=0.2, rationale="x", evidence=""
    )
    assert "not allowed" in reply.lower() or "không hợp lệ" in reply.lower()
    assert result.get("scored", 0) == 0


def test_fixed_column_is_accepted(tools_for_five_columns):
    tools, result = tools_for_five_columns
    tools.score_competency(
        name="communication", score=3, weight=0.2, rationale="x", evidence=""
    )
    assert result["scored"] == 1


def test_http_request_without_score_columns_still_accepts_free_names(
    http_request,
):
    assert http_request.score_columns is None
    tools, result = make_inspector_tools(http_request, IntegritySummary(), None)
    by_name = {t.name: t.func for t in tools}
    by_name["score_competency"](
        name="System Design", score=3, weight=0.2, rationale="x", evidence=""
    )
    assert result["scored"] == 1


def test_prompt_lists_the_five_columns_when_set():
    req = EvaluationRequest(interview_id="iv", score_columns=list(ScoreColumn))
    prompt = build_user_prompt(req, "tech")
    for col in ScoreColumn:
        assert col.value in prompt


def test_prompt_unchanged_without_score_columns(http_request):
    assert "technical_depth" not in build_user_prompt(http_request, "tech")


_EMPTY_EVIDENCE_RULE = (
    "A column with no quote is scored 0 by the system; always quote"
    " the candidate's words or code for every column you score."
)


def _evidence_description(req: EvaluationRequest) -> str:
    tools, _ = make_inspector_tools(req, IntegritySummary(), None)
    tool = next(t for t in tools if t.name == "score_competency")
    return tool.parameters()["properties"]["evidence"]["description"]


def test_orchestrator_prompt_says_empty_evidence_scores_zero():
    text = build_instructions(
        "vi",
        [
            ScoreColumn.communication,
            ScoreColumn.technical_depth,
            ScoreColumn.problem_solving,
        ],
    )
    assert _EMPTY_EVIDENCE_RULE in text


def test_prompt_forbids_other_scripts_on_both_paths():
    for text in (
        build_instructions("vi"),
        build_instructions("vi", list(ScoreColumn)),
        build_instructions("en"),
    ):
        assert "Use only the Latin alphabet" in text
        assert "{SCRIPT_RULE}" not in text


def test_http_prompt_unchanged_by_empty_evidence_rule():
    assert "scored 0 by the system" not in build_instructions("en")


def test_orchestrator_evidence_field_says_no_quote_scores_zero():
    req = EvaluationRequest(
        interview_id="iv-1", score_columns=list(ScoreColumn)
    )
    desc = _evidence_description(req)
    assert "scored 0" in desc
    assert "leave empty" not in desc


def test_http_evidence_field_description_unchanged(http_request):
    assert _evidence_description(http_request) == (
        "Exact short quote from the candidate's words"
        " or code (leave empty if none)"
    )
