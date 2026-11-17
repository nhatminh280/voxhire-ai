"""score_competency drops quotes that are not in the session, keeps score."""

import pytest

from app.agents.inspector.domain.rules import verify_quote
from app.agents.inspector.domain.tools import make_inspector_tools
from app.contracts import ScoreColumn
from app.schemas.evaluation import EvaluationRequest, IntegritySummary

WARNING = "(chưa có trích dẫn khớp với transcript)"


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
        language="vi",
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
        language="vi",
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
    tools, result = _holder(EvaluationRequest(interview_id="iv-3", language="vi"))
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
    assert comp.rationale.endswith(" (chưa có trích dẫn khớp với transcript)")


def _five_column_holder(transcript):
    req = EvaluationRequest(
        interview_id="iv-5",
        language="vi",
        transcript=transcript,
        score_columns=list(ScoreColumn),
    )
    return _holder(req)


def test_orchestrator_no_evidence_forces_zero():
    tools, result = _five_column_holder(
        [{"role": "agent", "content": "Bạn dùng ngôn ngữ nào?"}]
    )
    tools["score_competency"](
        name="communication", score=4, weight=0.3,
        rationale="nói khá rõ", evidence="",
    )
    for filler in ("technical_depth", "problem_solving"):
        tools["score_competency"](
            name=filler, score=3, weight=0.3, rationale="f",
            evidence="",
        )
    tools["finalize_scorecard"](
        headline="h", summary="s", recommendation="hire",
        strengths=[], concerns=[],
    )
    comp = next(
        c for c in result["scorecard"].competencies if c.name == "communication"
    )
    assert comp.score == 0
    assert comp.rationale.startswith("không có bằng chứng quan sát được")
    assert "nói khá rõ" in comp.rationale
    assert WARNING not in comp.rationale


def test_orchestrator_dropped_quote_keeps_score():
    tools, result = _five_column_holder(
        [{"role": "candidate", "content": "Tôi dùng Python."}]
    )
    for filler in ("technical_depth", "problem_solving"):
        tools["score_competency"](
            name=filler, score=3, weight=0.3, rationale="f", evidence="Tôi dùng"
        )
    tools["score_competency"](
        name="communication", score=4, weight=0.3,
        rationale="x", evidence="tôi dùng java",
    )
    tools["finalize_scorecard"](
        headline="h", summary="s", recommendation="hire",
        strengths=[], concerns=[],
    )
    comp = result["scorecard"].competencies[-1]
    assert comp.score == 4
    assert comp.evidence is None


def test_http_path_accepts_score_without_evidence(tools_with_silent_transcript):
    tools, result = tools_with_silent_transcript
    comp = _score_last(
        tools,
        result,
        name="communication",
        score=4,
        weight=0.3,
        rationale="nói khá rõ",
        evidence="",
    )
    assert comp.score == 4
    assert comp.rationale == "nói khá rõ"


def test_warning_is_localised_by_request_language():
    from app.agents.inspector.domain.tools import _QUOTE_WARNING, quote_warning

    assert quote_warning("vi") == _QUOTE_WARNING
    assert quote_warning("en") == " (no quote matching the transcript)"
    assert quote_warning(None) == quote_warning("en")
    tools, result = _holder(
        EvaluationRequest(
            interview_id="iv-6",
            language="en",
            transcript=[{"role": "candidate", "content": "I use Python."}],
        )
    )
    comp = _score_last(
        tools, result, name="communication", score=3, weight=0.3,
        rationale="x", evidence="I use Java",
    )
    assert comp.rationale == "x (no quote matching the transcript)"


def test_verify_quote_matches_whole_words_only():
    assert not verify_quote("java", ["tôi dùng javascript"])
    assert verify_quote("java", ["tôi dùng java và python"])
    assert not verify_quote("", ["tôi dùng java"])


def test_verify_quote_matches_nfd_against_nfc():
    import unicodedata

    nfc = "Tôi đã làm việc với cơ sở dữ liệu"
    nfd = unicodedata.normalize("NFD", nfc)
    assert nfd != nfc
    assert verify_quote(nfd, [nfc])
    assert verify_quote(nfc, [nfd])


def _evidence_for(quote: str, content: str):
    req = EvaluationRequest(
        interview_id="iv-i2",
        language="vi",
        transcript=[{"role": "candidate", "content": content}],
    )
    tools, result = _holder(req)
    return _score_last(
        tools,
        result,
        name="communication",
        score=4,
        weight=0.3,
        rationale="x",
        evidence=quote,
    )


def test_bracket_text_never_reaches_stored_evidence():
    comp = _evidence_for(
        "em [không] biết dùng index cho bảng lớn",
        "em biết dùng index cho bảng lớn trong production",
    )
    assert comp.evidence == "em biết dùng index cho bảng lớn"
    assert "không" not in comp.evidence
    assert WARNING not in comp.rationale


def test_whole_quote_match_is_stored_raw():
    comp = _evidence_for("Tôi  dùng Python", "Tôi dùng Python và FastAPI.")
    assert comp.evidence == "Tôi  dùng Python"
