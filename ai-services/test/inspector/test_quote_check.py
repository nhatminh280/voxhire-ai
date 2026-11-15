"""score_competency drops quotes that are not in the session, keeps score."""

import pytest

from app.agents.inspector.domain.rules import verify_quote
from app.agents.inspector.domain.tools import make_inspector_tools
from app.schemas.evaluation import EvaluationRequest, IntegritySummary

WARNING = "[cảnh báo: trích dẫn không khớp]"


def _holder(req: EvaluationRequest):
    tools, result = make_inspector_tools(req, IntegritySummary(), None)
    return {t.name: t.func for t in tools}, result


def _score_last(tools, result, **kwargs):
    """Score one competency and read it back from the tool's own state.

    ScoreCard needs at least 3 competencies, so two quote-free fillers are
    recorded first; finalize_scorecard exposes what the tool stored.
    """
    for filler in ("domain_knowledge", "problem_solving"):
        tools["score_competency"](
            name=filler, score=3, weight=0.2, rationale="f", evidence=""
        )
    tools["score_competency"](**kwargs)
    tools["finalize_scorecard"](
        headline="h",
        summary="s",
        recommendation="hire",
        strengths=[],
        concerns=[],
    )
    return result["scorecard"].competencies[-1]


@pytest.fixture
def tools_with_transcript():
    req = EvaluationRequest(
        interview_id="iv-1",
        transcript=[
            {"role": "agent", "content": "Bạn dùng ngôn ngữ nào?"},
            {"role": "candidate", "content": "Tôi dùng Python và FastAPI."},
        ],
    )
    return _holder(req)


@pytest.fixture
def tools_with_silent_transcript():
    req = EvaluationRequest(
        interview_id="iv-2",
        transcript=[{"role": "agent", "content": "Bạn dùng ngôn ngữ nào?"}],
    )
    return _holder(req)


def test_bad_quote_is_dropped_score_kept(tools_with_transcript):
    tools, result = tools_with_transcript
    comp = _score_last(
        tools,
        result,
        name="communication",
        score=4,
        weight=0.3,
        rationale="x",
        evidence="tôi dùng java",
    )
    assert comp.evidence is None
    assert comp.score == 4
    assert comp.rationale == f"x {WARNING}"


def test_good_quote_is_kept(tools_with_transcript):
    tools, result = tools_with_transcript
    comp = _score_last(
        tools,
        result,
        name="communication",
        score=4,
        weight=0.3,
        rationale="x",
        evidence="Tôi dùng Python",
    )
    assert comp.evidence == "Tôi dùng Python"
    assert WARNING not in comp.rationale


def test_quote_from_candidate_code_is_kept():
    req = EvaluationRequest(
        interview_id="iv-3",
        assignment_result={"type": "coding", "code": "def add(a, b): return a + b"},
    )
    tools, result = _holder(req)
    comp = _score_last(
        tools,
        result,
        name="technical_depth",
        score=3,
        weight=0.3,
        rationale="x",
        evidence="def add(a, b)",
    )
    assert comp.evidence == "def add(a, b)"


def test_agent_turn_is_not_a_valid_source(tools_with_transcript):
    tools, result = tools_with_transcript
    comp = _score_last(
        tools,
        result,
        name="communication",
        score=3,
        weight=0.3,
        rationale="x",
        evidence="Bạn dùng ngôn ngữ nào",
    )
    assert comp.evidence is None
    assert comp.rationale.endswith(WARNING)


def test_no_sources_drops_quote():
    tools, result = _holder(EvaluationRequest(interview_id="iv-3"))
    comp = _score_last(
        tools,
        result,
        name="communication",
        score=3,
        weight=0.3,
        rationale="x",
        evidence="Tôi dùng Python",
    )
    assert comp.evidence is None
    assert comp.rationale.endswith(" [cảnh báo: trích dẫn không khớp]")


def test_silent_candidate_gives_zero_with_note(tools_with_silent_transcript):
    tools, result = tools_with_silent_transcript
    comp = _score_last(
        tools,
        result,
        name="communication",
        score=0,
        weight=0.3,
        rationale="không có bằng chứng quan sát được",
        evidence="",
    )
    assert comp.score == 0
    assert "không có bằng chứng" in comp.rationale
    assert WARNING not in comp.rationale


def test_verify_quote_matches_whole_words_only():
    assert not verify_quote("java", ["tôi dùng javascript"])
    assert verify_quote("java", ["tôi dùng java và python"])
    assert not verify_quote("", ["tôi dùng java"])
