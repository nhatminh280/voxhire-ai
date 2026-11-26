"""The v2 report (spec 8.2, plan đợt 3 Task 7): built by code when a grading is applied, the webhooks that carry it, HR's
calls on proctoring marks by ``checkpoint_id``, and the Decision 9 fields (``data_use_consent``, ``grader``).

Pure FSM and webhook tests: no LLM, no clock but event timestamps.
"""

import logging

import pytest

from app.contracts import (
    AgentTurn,
    CandidateJoined,
    CompetencyScore,
    EvaluationContract,
    EvaluationDone,
    EvaluationFailed,
    PrecheckResult,
    ProctorCheckpoint,
    ProctorCheckpoints,
    QuestionScore,
    Recommendation,
    ReportCriterion,
    ReportOverall,
    ReportV2,
    ReviewSubmitted,
    ScoreCard,
    SessionEvidence,
    Tick,
    Track,
    TranscriptContract,
    TranscriptRevised,
    TranscriptTurn,
    TurnPart,
)
from app.agents.inspector.domain.report import build_markdown
from app.contracts.report_v2 import score_100
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.background.webhooks import build_webhooks
from app.orchestrator.evidence_pack import build_evidence, inspector_content
from app.orchestrator.fsm import transition
from app.orchestrator.report_v2 import build_integrity, build_report_v2, column_check
from app.orchestrator.store.runner import Runner
from test.orchestrator.test_evidence_pack import _screening_ai
from test.orchestrator.factories import RULES, S, V2_T0, at_state, make_spec, v2_apply, v2_ctx
from test.orchestrator.test_fsm_v2_evaluating import (
    END,
    JUDGE_WAIT,
    SCREENING_END,
    WAIT,
    _done,
    _graded,
    _grading_jobs,
    _judge,
    _oa_ended,
    _rescore,
    _screening_ended,
)

SID = "s-screening"


def _joined() -> CandidateJoined:
    return CandidateJoined(ts=V2_T0)

QUOTE_A = "Em dùng index cho cột email"
QUOTE_B = "Em viết test trước khi sửa"


def _turns() -> TranscriptContract:
    return TranscriptContract(interview_id=SID, turns=[
        TranscriptTurn(role="agent", content="Bạn tối ưu truy vấn thế nào?", ts=V2_T0 + 100),
        TranscriptTurn(role="candidate", content=QUOTE_A + " rồi đo lại bằng explain.", ts=V2_T0 + 160),
        TranscriptTurn(role="agent", content="Còn kiểm thử?", ts=V2_T0 + 170),
        TranscriptTurn(role="candidate", content=QUOTE_B + " nhé.", ts=V2_T0 + 230),
    ])


def _card(**comps: float | tuple) -> ScoreCard:
    """A score card with the given columns; a tuple is ``(score, evidence quote)``."""
    rows = []
    for name, value in comps.items():
        score, quote = value if isinstance(value, tuple) else (value, None)
        rows.append(CompetencyScore(name=name, score=score, weight=0.2, rationale=f"vì {name}", evidence=quote))
    return ScoreCard(track=Track.tech, overall_score=3, recommendation=Recommendation.hire, competencies=rows)


def _evaluation(card: ScoreCard | None = None, **over) -> EvaluationContract:
    card = card or _card(technical_depth=(4.0, QUOTE_A), problem_solving=(3.0, "câu không có trong lời chép"),
                         communication=3.5)
    return EvaluationContract(interview_id=SID, scorecard=card, **over)


def _mark(n: int, kind: str = "tab_switch", start: float = 10.0, **over) -> ProctorCheckpoint:
    return ProctorCheckpoint(checkpoint_id=f"{SID}:{n}", kind=kind, start_ts=V2_T0 + start, end_ts=V2_T0 + start + 3,
                             start_s=start, end_s=start + 3, note="ghi chú", session_id=SID, **over)


def _marks(ts: float, *marks: ProctorCheckpoint) -> ProctorCheckpoints:
    return ProctorCheckpoints(ts=ts, checkpoints=list(marks))


def _ended_with_transcript():
    c = _screening_ended()
    return c.model_copy(update={"transcript": _turns(), "t0": V2_T0})


def _graded_report_ctx(card: ScoreCard | None = None, **over):
    """A completed screening session whose first grading is applied; ``over`` is passed to ``EvaluationContract``."""
    c = _graded(_ended_with_transcript(), SCREENING_END + WAIT)
    return v2_apply(c, _done(c, SCREENING_END + 60, evaluation=_evaluation(card, **over)))


def _completed(*marks: ProctorCheckpoint, **over):
    c = _ended_with_transcript()
    if marks:
        c = v2_apply(c, _marks(V2_T0 + 5, *marks))
    c = _graded(c, SCREENING_END + WAIT)
    return v2_apply(c, _done(c, SCREENING_END + 60, evaluation=_evaluation(**over)))


# ----- the report from the grader's verdict ----------------------------------------------------------------


def test_report_has_the_five_fixed_criteria_with_checked_citations():
    done = _graded_report_ctx()
    report = done.report_v2
    assert [c.key for c in report.criteria] == ["technical_depth", "domain_knowledge", "problem_solving",
                                                "communication", "collaboration"]
    by = {c.key: c for c in report.criteria}
    assert (by["technical_depth"].score, by["technical_depth"].max, by["technical_depth"].assessed) == (4.0, 5, True)
    assert by["technical_depth"].rationale == "vì technical_depth"
    (cite,) = by["technical_depth"].citations
    assert cite.turn == 1 and cite.quote == QUOTE_A and cite.start_s == 160.0  # the candidate's turn, from t0
    assert by["problem_solving"].score == 3.0 and by["problem_solving"].citations == []  # a quote that is not there is dropped
    assert (by["domain_knowledge"].assessed, by["domain_knowledge"].score, by["collaboration"].assessed) == (False, 0.0, False)
    assert report.report_type == "screening" and report.evidence_version == 1 and report.session_id == SID
    assert report.transcript_source == "live" and report.complete is True and report.report_version == "2"


def test_a_quote_spanning_two_turns_gives_one_citation_per_fragment():
    spanning = f"{QUOTE_A} ... {QUOTE_B}"  # the Inspector verifies this against the two turns together (rule 3)
    card = _card(technical_depth=(4.0, spanning), problem_solving=(3.0, f"{QUOTE_A} ... câu nào đó không có trong lời chép"),
                 communication=3.5)
    by = {c.key: c for c in _graded_report_ctx(card).report_v2.criteria}
    cites = by["technical_depth"].citations
    assert [(c.quote, c.turn, c.start_s) for c in cites] == [(QUOTE_A, 1, 160.0), (QUOTE_B, 3, 230.0)]
    assert by["technical_depth"].score == 4.0
    assert by["problem_solving"].citations == [] and by["problem_solving"].score == 3.0  # one fragment missing: dropped


def test_report_weights_are_the_sessions_normalised_to_one():
    report = _graded_report_ctx().report_v2
    evidence = build_evidence(_graded_report_ctx(), 1)
    assert sum(c.weight for c in report.criteria) == pytest.approx(1.0, abs=1e-3)
    assert {c.key: c.weight for c in report.criteria if c.weight} == pytest.approx(evidence.weights, abs=1e-3)


def test_overall_comes_from_the_fixed_rules_and_verdict_from_the_threshold():
    all_five = _card(technical_depth=4.5, domain_knowledge=4.5, problem_solving=4.5, communication=4.5,
                     collaboration=4.5)
    done = _graded_report_ctx(all_five)
    assert done.report_v2.overall.score == 4.5 and done.report_v2.overall.max == 5
    assert (done.report_v2.verdict, done.report_v2.pass_threshold) == ("pass", 3.0)
    weak = _graded_report_ctx(_card(technical_depth=1.0, problem_solving=1.0, communication=1.0))
    assert weak.report_v2.verdict == "fail" and weak.report_v2.overall.score == 1.0
    assert "recommendation" not in ReportV2.model_fields


def _with_threshold(threshold: float, **comps: float) -> ReportV2:
    """The report of a graded session whose spec carries ``pass_threshold`` (built straight from the context)."""
    ctx = _graded_report_ctx(_card(**comps))
    ctx = ctx.model_copy(update={"spec": ctx.spec.model_copy(update={"pass_threshold": threshold})})
    return build_report_v2(_evaluation(_card(**comps)), build_evidence(ctx, 1), ctx)


def _report_under_weights(weights: dict[str, float], **comps: float) -> tuple[ReportV2, tuple[int, int]]:
    """The report (and ``column_check``) of the screening session's evidence with ``weights`` put in it."""
    ctx = _graded_report_ctx(_card(**comps))
    evidence = build_evidence(ctx, 1).model_copy(update={"weights": weights})
    evaluation = _evaluation(_card(**comps))
    return build_report_v2(evaluation, evidence, ctx), column_check(evaluation, evidence)


def test_zero_weight_columns_do_not_count_in_the_overall():
    report, (unknown, assessed) = _report_under_weights({"problem_solving": 0.5, "communication": 0.5},
                                                        problem_solving=2.0, communication=4.0, technical_depth=5.0)
    # a weight-0 column adds nothing to a weighted mean, so the overall is 3.0 with or without the filter; what pins
    # the rule is the count: technical_depth is assessed but not counted (2, not 3), and it is still shown
    assert report.overall.score == 3.0
    assert (unknown, assessed) == (0, 2)
    by = {c.key: c for c in report.criteria}
    assert by["technical_depth"].assessed and by["technical_depth"].score == 5.0 and by["technical_depth"].weight == 0


def test_only_zero_weight_columns_assessed_is_a_bad_result():
    rows = [CompetencyScore(name="problem_solving", score=0.0, weight=0.2, assessed=False),
            CompetencyScore(name="technical_depth", score=0.0, weight=0.2, assessed=False),
            CompetencyScore(name="communication", score=3.5, weight=0.2)]
    card = ScoreCard(track=Track.tech, overall_score=3, recommendation=Recommendation.hire, competencies=rows)
    ctx = _graded_report_ctx(card)
    evidence = build_evidence(ctx, 1).model_copy(update={"weights": {"problem_solving": 1.0}})
    assert column_check(_evaluation(card), evidence) == (0, 0)  # the grader refuses it: bad_result
    report = build_report_v2(_evaluation(card), evidence, ctx)
    assert report.overall.score == 0.0 and report.verdict == "fail"  # never communication's 3.5 and a pass


def test_a_weight_that_shows_as_zero_does_not_count():
    """Review M5: communication weighs 0.001 / 100.001, shown as 0.0; it must not carry the verdict alone."""
    rows = [CompetencyScore(name="technical_depth", score=0.0, weight=0.2, assessed=False),
            CompetencyScore(name="problem_solving", score=0.0, weight=0.2, assessed=False),
            CompetencyScore(name="communication", score=4.0, weight=0.2)]
    card = ScoreCard(track=Track.tech, overall_score=3, recommendation=Recommendation.hire, competencies=rows)
    ctx = _graded_report_ctx(card)
    evidence = build_evidence(ctx, 1).model_copy(update={"weights": {"technical_depth": 100.0,
                                                                     "communication": 0.001}})
    assert column_check(_evaluation(card), evidence) == (0, 0)  # the grader refuses it: bad_result
    report = build_report_v2(_evaluation(card), evidence, ctx)
    by = {c.key: c for c in report.criteria}
    assert by["communication"].weight == 0 and by["communication"].assessed
    assert report.overall.score == 0.0 and report.verdict == "fail"  # never communication's 4.0 and a pass


def test_session_without_weights_keeps_equal_weights():
    report, (unknown, assessed) = _report_under_weights({}, problem_solving=2.0, communication=4.0,
                                                        technical_depth=5.0)
    assert report.overall.score == 3.67  # the grader's equal weights (0.2 each) over the three assessed columns
    assert (unknown, assessed) == (0, 3)


def test_default_threshold_is_3():
    assert make_spec().pass_threshold == 3.0
    assert _graded_report_ctx().report_v2.pass_threshold == 3.0


def test_score_equal_to_threshold_passes():
    report = _with_threshold(3.5, technical_depth=3.5, problem_solving=3.5, communication=3.5)
    assert report.overall.score == 3.5 and report.verdict == "pass" and report.pass_threshold == 3.5


def test_score_below_threshold_fails():
    report = _with_threshold(3.5, technical_depth=3.0, problem_solving=3.0, communication=3.0)
    assert report.overall.score == 3.0 and report.verdict == "fail" and report.pass_threshold == 3.5
    assert _with_threshold(0.0, technical_depth=0.0, problem_solving=0.0, communication=0.0).verdict == "pass"


def _report_with_grader_markdown(threshold: float, markdown: dict[str, str], **comps: float) -> ReportV2:
    ctx = _graded_report_ctx(_card(**comps))
    ctx = ctx.model_copy(update={"spec": ctx.spec.model_copy(update={"pass_threshold": threshold})})
    return build_report_v2(_evaluation(_card(**comps), report_markdown=markdown), build_evidence(ctx, 1), ctx)


def test_grader_markdown_loses_its_recommendation_label_and_gets_the_verdict_line():
    comps = {"technical_depth": 3.2, "problem_solving": 3.2, "communication": 3.2}
    card = _card(**comps).model_copy(update={"candidate_name": "An", "position": "Backend"})
    own = {lang: build_markdown(card, None, lang) for lang in ("vi", "en")}
    assert "Recommendation" in own["en"] and "Khuyến nghị" in own["vi"]  # the grader's header line carries one
    report = _report_with_grader_markdown(4.0, own, **comps)
    assert report.verdict == "fail"
    for lang, label, verdict in (("vi", "Khuyến nghị", "**Kết quả:** Chưa đạt (ngưỡng 4.0)"),
                                 ("en", "Recommendation", "**Result:** Fail (threshold 4.0)")):
        text = getattr(report.markdown, lang)
        assert label not in text and verdict in text
        assert "LEAN HIRE" not in text and "Cân nhắc" not in text
        assert text.count("**") == own[lang].count("**") - 2 + 2  # one label out, one in; nothing else touched
        assert "Position" in text or "Vị trí" in text  # the rest of the header stays


def test_unrecognised_grader_markdown_gets_the_verdict_line_in_front_and_nothing_else_changes():
    own = {"vi": "# Báo cáo\n\nNội dung của bộ chấm.", "en": "# Report\n\nGrader text."}
    report = _report_with_grader_markdown(3.0, own, technical_depth=4.0, problem_solving=4.0, communication=4.0)
    assert report.markdown.vi == "**Kết quả:** Đạt (ngưỡng 3.0)\n\n" + own["vi"]
    assert report.markdown.en == "**Result:** Pass (threshold 3.0)\n\n" + own["en"]


def test_grader_header_overall_is_replaced_by_the_one_the_verdict_compares():
    comps = {"technical_depth": 2.97, "problem_solving": 2.97, "communication": 2.97}
    card = _card(**comps).model_copy(update={"overall_score": 2.97, "candidate_name": "An", "position": "Backend"})
    own = {lang: build_markdown(card, None, lang) for lang in ("vi", "en")}
    assert "3.0 / 5" in own["en"] and "3.0 / 5" in own["vi"]  # the grader's own header rounds 2.97 up to 3.0
    report = _report_with_grader_markdown(3.0, own, **comps)
    assert report.overall.score == 2.97 and report.verdict == "fail"
    for lang, label in (("vi", "Điểm tổng"), ("en", "Overall Score")):
        text = getattr(report.markdown, lang)
        assert f"**{label}:** 2.97 / 5" in text and "3.0 / 5" not in text
        assert text.count(f"**{label}:**") == 1


def test_only_the_header_is_rewritten_and_body_labels_survive():
    body = "## Bước tiếp theo\n**Khuyến nghị:** mời vòng 2\n\n**Recommendation:** invite to round 2\n"
    comps = {"technical_depth": 4.0, "problem_solving": 4.0, "communication": 4.0}
    card = _card(**comps).model_copy(update={"candidate_name": "An", "position": "Backend"})
    own = {lang: build_markdown(card, None, lang) + "\n" + body for lang in ("vi", "en")}
    report = _report_with_grader_markdown(3.0, own, **comps)
    for lang, label in (("vi", "Khuyến nghị"), ("en", "Recommendation")):
        text = getattr(report.markdown, lang)
        assert text.endswith(body) and text.count(f"**{label}:**") == 1  # the body line is untouched, the header's is gone
        head = text.split("\n## ")[0]
        assert f"**{label}:**" not in head
    assert report.markdown.vi.count("**Kết quả:**") == 1 and report.markdown.en.count("**Result:**") == 1


def test_a_header_without_the_label_gets_the_verdict_line_once_and_the_body_is_not_touched():
    # What the Inspector prints after handoff 11: no recommendation in the header, a label in free text below.
    own = {"vi": "# Báo cáo  —  An\n**Vị trí:** Backend  ·  **Điểm tổng:** 3.0 / 5\n\n## Tóm tắt\n**Khuyến nghị:** mời vòng 2",
           "en": "# Report  —  An\n**Position:** Backend  ·  **Overall Score:** 3.0 / 5\n\n## Summary\n**Recommendation:** invite"}
    report = _report_with_grader_markdown(3.0, own, technical_depth=4.0, problem_solving=4.0, communication=4.0)
    vi, en = report.markdown.vi, report.markdown.en
    assert vi.count("**Kết quả:**") == 1 and en.count("**Result:**") == 1
    assert vi.endswith("## Tóm tắt\n**Khuyến nghị:** mời vòng 2") and en.endswith("## Summary\n**Recommendation:** invite")
    assert "**Điểm tổng:** 4.0 / 5" in vi and "**Overall Score:** 4.0 / 5" in en  # the overall is the report's


def test_a_v2_header_without_the_label_gets_the_verdict_in_its_header_line_and_no_warning(caplog):
    # The normal v2 case (handoff 11): the Inspector prints no recommendation label, so the verdict joins the header line.
    own = {"vi": "# Báo cáo  —  An\n**Vị trí:** Backend  ·  **Điểm tổng:** 3.0 / 5\n\n> *x*\n\n## Tóm tắt\nNội dung",
           "en": "# Report  —  An\n**Position:** Backend  ·  **Overall Score:** 3.0 / 5\n\n> *x*\n\n## Summary\nText"}
    with caplog.at_level(logging.WARNING):
        report = _report_with_grader_markdown(3.0, own, technical_depth=4.0, problem_solving=4.0, communication=4.0)
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    vi, en = report.markdown.vi.split("\n"), report.markdown.en.split("\n")
    assert vi[0] == "# Báo cáo  —  An" and en[0] == "# Report  —  An"  # the title stays first
    assert vi[1] == "**Vị trí:** Backend  ·  **Điểm tổng:** 4.0 / 5  ·  **Kết quả:** Đạt (ngưỡng 3.0)"
    assert en[1] == "**Position:** Backend  ·  **Overall Score:** 4.0 / 5  ·  **Result:** Pass (threshold 3.0)"
    assert report.markdown.vi.endswith("## Tóm tắt\nNội dung") and report.markdown.en.endswith("## Summary\nText")


def test_a_header_line_without_overall_or_label_gets_the_verdict_at_its_end():
    own = {"vi": "# Báo cáo\n**Vị trí:** Backend  ·  **Lĩnh vực:** Kỹ thuật\n\nNội dung",
           "en": "# Report\n**Position:** Backend  ·  **Track:** Tech\n\nText"}
    report = _report_with_grader_markdown(3.0, own, technical_depth=2.0, problem_solving=2.0, communication=2.0)
    assert report.markdown.vi.split("\n")[1] == "**Vị trí:** Backend  ·  **Lĩnh vực:** Kỹ thuật  ·  **Kết quả:** Chưa đạt (ngưỡng 3.0)"
    assert report.markdown.en.split("\n")[1] == "**Position:** Backend  ·  **Track:** Tech  ·  **Result:** Fail (threshold 3.0)"


def test_threshold_and_overall_show_up_to_two_decimals_without_trailing_zeros():
    report = _with_threshold(3.25, technical_depth=2.97, problem_solving=2.97, communication=2.97)
    assert report.overall.score == 2.97 and report.verdict == "fail"
    assert "2.97/5" in report.markdown.vi and "(ngưỡng 3.25)" in report.markdown.vi
    assert "(threshold 3.25)" in report.markdown.en
    assert "(ngưỡng 3.5)" in _with_threshold(3.5, technical_depth=1.0, problem_solving=1.0, communication=1.0).markdown.vi


def test_report_markdown_shows_verdict_and_threshold():
    ok = _with_threshold(3.0, technical_depth=4.0, problem_solving=4.0, communication=4.0).markdown
    assert "**Kết quả:** Đạt (ngưỡng 3.0)" in ok.vi and "**Result:** Pass (threshold 3.0)" in ok.en
    no = _with_threshold(4.5, technical_depth=4.0, problem_solving=4.0, communication=4.0).markdown
    assert "**Kết quả:** Chưa đạt (ngưỡng 4.5)" in no.vi and "**Result:** Fail (threshold 4.5)" in no.en


def test_sections_follow_the_report_type():
    screening = _graded_report_ctx().report_v2
    assert screening.report_type == "screening" and [q["id"] for q in screening.sections["questions"]]
    assert "coding" not in screening.sections and "quiz" not in screening.sections
    oa_c = v2_apply(_oa_ended(), _judge(END + 30, 0), _judge(END + 31, 1))
    oa_c = _graded(oa_c, END + 31)
    oa = v2_apply(oa_c, _done(oa_c, END + 60)).report_v2
    assert oa.report_type == "oa" and [p["problem_id"] for p in oa.sections["coding"]] == ["p1", "p2"]
    assert oa.sections["coding"][0]["judge"]["score"] == 88 and "questions" not in oa.sections


def _oa_report(summary: str) -> ReportV2:
    """An oa report whose grader card carries ``summary`` (the Inspector's code remarks; no ``coding_eval``)."""
    ctx = v2_apply(_oa_ended(), _judge(END + 30, 0), _judge(END + 31, 1))
    card = _card(technical_depth=4.0, problem_solving=3.0, communication=3.5).model_copy(update={"summary": summary})
    return build_report_v2(_evaluation(card), build_evidence(ctx, 1), ctx)


def test_oa_report_carries_the_graders_code_remarks():
    sections = _oa_report("Code rõ ràng, thiếu xử lý trường hợp biên.").sections
    assert sections["code_review_note"] == "Code rõ ràng, thiếu xử lý trường hợp biên."
    assert "summary" not in sections and "code_review" not in sections  # no coding_eval: nothing else changes
    assert [p["problem_id"] for p in sections["coding"]] == ["p1", "p2"]


@pytest.mark.parametrize("summary", ["", "   "])
def test_oa_report_without_code_remarks_has_no_code_review_note(summary):
    assert "code_review_note" not in _oa_report(summary).sections


def _oa_report_from_sheet(sheet) -> ReportV2:
    """An oa report from the real grader contract: ``build_contract(evidence, sheet)`` -> ``build_report_v2``."""
    from app.agents.inspector.domain.session_eval import build_contract

    ctx = v2_apply(_oa_ended(), _judge(END + 30, 0), _judge(END + 31, 1))
    evidence = build_evidence(ctx, 1)
    return build_report_v2(build_contract(evidence, sheet, model="m"), evidence, ctx)


def test_oa_report_shows_the_overview_as_summary_and_the_code_remarks_as_code_review_note():
    # M-2 / M-3: the LLM `summary` (quiz + code overview) is the card headline -> sections.summary;
    # the LLM `code_review` is the card summary -> sections.code_review_note.
    from app.agents.inspector.domain.session_eval import SessionSheet

    sections = _oa_report_from_sheet(
        SessionSheet(summary="Quiz đúng 1/2; bài 1 đạt 88 điểm.", code_review="Code gọn, đặt tên tốt.")).sections
    assert sections["summary"] == "Quiz đúng 1/2; bài 1 đạt 88 điểm."
    assert sections["code_review_note"] == "Code gọn, đặt tên tốt."


def test_oa_report_from_the_contract_example_judge_shape_is_scored():
    # I-3: the fixture's judge is {"status": "ok", "groups": {}, "score": 88} (the API contract's example): it must be
    # scored, not flagged as "no tests ran", so the report has assessed columns and a non-zero overall.
    from app.agents.inspector.domain.session_eval import SessionSheet

    report = _oa_report_from_sheet(SessionSheet(summary="s", code_review="c"))
    assessed = {c.key: c for c in report.criteria if c.assessed}
    assert "problem_solving" in assessed and assessed["problem_solving"].score == pytest.approx(4.4)
    assert report.overall.score > 0


def test_quiz_only_oa_report_has_a_summary_and_no_code_review_note():
    from app.agents.inspector.domain.session_eval import SessionSheet

    sections = _oa_report_from_sheet(SessionSheet(summary="Quiz đúng 1/2.", code_review="")).sections
    assert sections["summary"] == "Quiz đúng 1/2."
    assert "code_review_note" not in sections


def test_screening_report_has_no_code_review_note():
    card = _card(technical_depth=(4.0, QUOTE_A), problem_solving=3.0, communication=3.5)
    report = _graded_report_ctx(card.model_copy(update={"summary": "Tóm tắt buổi"})).report_v2
    assert report.report_type == "screening" and "code_review_note" not in report.sections


# ----- per-question scores (screening + ai only) ----------------------------------------------------------


def _scored_report(scores: list[QuestionScore] | None, asked=(True, True), *, mode: str | None = "ai",
                   session_type: str = "screening", **over) -> ReportV2:
    """The report of a graded screening session whose evidence says which HR questions were asked (``asked``, in
    order; ``None`` for a quan_sat session) and whose grader sent ``scores``."""
    ctx = _graded_report_ctx()
    ev = build_evidence(ctx, 1)
    questions = [q.model_copy(update={"asked": a}) for q, a in zip(ev.questions, asked)]
    ev = ev.model_copy(update={"questions": questions, "mode": mode, "session_type": session_type})
    extra = {} if scores is None else {"question_scores": scores}
    return build_report_v2(_evaluation(**extra, **over), ev, ctx)


def _by_id(report: ReportV2) -> dict[str, dict]:
    return {q["id"]: q for q in report.sections["questions"]}


def test_ai_screening_report_has_per_question_scores():
    spanning = f"{QUOTE_A} ... {QUOTE_B}"
    report = _scored_report([
        QuestionScore(question_id="q1", score=4.5, rationale="trả lời chắc", evidence=QUOTE_A),
        QuestionScore(question_id="q2", score=2.0, rationale="còn thiếu ý", evidence=spanning)])
    rows = _by_id(report)
    assert (rows["q1"]["score"], rows["q1"]["rationale"]) == (4.5, "trả lời chắc")
    (cite,) = rows["q1"]["citations"]
    assert cite["turn"] == 1 and cite["quote"] == QUOTE_A and cite["start_s"] == 160.0
    assert rows["q2"]["score"] == 2.0 and [c["turn"] for c in rows["q2"]["citations"]] == [1, 3]  # one per fragment
    assert rows["q1"]["asked"] is True and rows["q1"]["competency"] == "problem_solving"  # the descriptive part stays
    plain = _scored_report(None)
    assert (report.overall, report.verdict) == (plain.overall, plain.verdict)  # the five columns decide, not these
    assert [c.model_dump() for c in report.criteria] == [c.model_dump() for c in plain.criteria]


def test_unknown_or_duplicate_question_id_is_dropped(caplog):
    caplog.set_level("INFO", logger="app.orchestrator.report_v2")
    report = _scored_report([
        QuestionScore(question_id="q1", score=4.0, rationale="đầu tiên"),
        QuestionScore(question_id="q1", score=1.0, rationale="trùng"),
        QuestionScore(question_id="q9", score=5.0, rationale="lạ"),
        QuestionScore(question_id="q2", score=3.0)])
    rows = _by_id(report)
    assert (rows["q1"]["score"], rows["q1"]["rationale"]) == (4.0, "đầu tiên")  # the first row of a duplicate stays
    assert rows["q2"]["score"] == 3.0 and "q9" not in rows and len(rows) == 2
    assert "dropped=2" in caplog.text and "lạ" not in caplog.text and "trùng" not in caplog.text  # a count, no text


def test_unasked_question_has_no_score():
    report = _scored_report([QuestionScore(question_id="q1", score=4.0, rationale="tốt"),
                             QuestionScore(question_id="q2", score=5.0, rationale="không hỏi mà có điểm")],
                            asked=(True, False))
    rows = _by_id(report)
    assert rows["q1"]["score"] == 4.0
    assert rows["q2"]["asked"] is False and not {"score", "rationale", "citations"} & set(rows["q2"])
    # an asked question the grader left out has the fields, empty
    gap = _by_id(_scored_report([QuestionScore(question_id="q1", score=4.0)]))["q2"]
    assert (gap["score"], gap["rationale"], gap["citations"]) == (None, "", [])


def test_unverified_question_quote_dropped_score_kept():
    report = _scored_report([QuestionScore(question_id="q1", score=3.5, rationale="ổn",
                                           evidence="câu này ứng viên chưa hề nói"),
                             QuestionScore(question_id="q2", score=4.0, evidence=f"{QUOTE_A} ... không có trong lời chép")])
    rows = _by_id(report)
    assert (rows["q1"]["score"], rows["q1"]["rationale"], rows["q1"]["citations"]) == (3.5, "ổn", [])
    assert (rows["q2"]["score"], rows["q2"]["citations"]) == (4.0, [])


@pytest.mark.parametrize("mode, session_type", [("quan_sat", "screening"), ("quan_sat", "human")])
@pytest.mark.parametrize("asked", [(None, None), (True, True)])
def test_non_ai_session_ignores_question_scores(mode, session_type, asked):
    # With asked=True only the mode check keeps the fields out.
    report = _scored_report([QuestionScore(question_id="q1", score=4.0, rationale="x", evidence=QUOTE_A)],
                            asked=asked, mode=mode, session_type=session_type)
    assert report.sections["questions"] and all(
        not {"score", "rationale", "citations"} & set(q) for q in report.sections["questions"])


def test_mock_inspector_scores_every_asked_question_of_an_ai_screening_only():
    ctx = _graded_report_ctx()
    ev = build_evidence(ctx, 1)
    ev = ev.model_copy(update={"questions": [ev.questions[0].model_copy(update={"asked": True}),
                                             ev.questions[1].model_copy(update={"asked": False})]})
    got = mock_ports().inspector.evaluate_session(ev)
    assert [(r.question_id, r.score) for r in got.question_scores] == [("q1", 3.0)]
    report = build_report_v2(got, ev, ctx)
    assert _by_id(report)["q1"]["score"] == 3.0 and "score" not in _by_id(report)["q2"]
    assert mock_ports().inspector.evaluate_session(ev.model_copy(update={"mode": "quan_sat"})).question_scores == []


_BAD_ROWS = [
    {"question_id": "q1", "score": 5.5, "rationale": "quá thang"},
    {"question_id": "q2", "score": -1},
    {"score": 3.0, "rationale": "thiếu id"},
    {"question_id": "q2", "score": float("nan")},
    {"question_id": 7, "score": 3.0},
    {"question_id": "q1", "score": float("inf")},
    "không phải object",
    {"question_id": "q1", "score": 4.0, "rationale": "dòng tốt", "evidence": QUOTE_A},
]


def test_a_bad_question_row_is_dropped_alone_and_the_result_still_builds(caplog):
    caplog.set_level("INFO", logger="app.contracts.evaluation")
    card = _card(technical_depth=(4.0, QUOTE_A), problem_solving=3.0, communication=3.5).model_dump(mode="json")
    evaluation = EvaluationContract.model_validate({"interview_id": SID, "scorecard": card,
                                                    "question_scores": _BAD_ROWS})
    assert [(r.question_id, r.score) for r in evaluation.question_scores] == [("q1", 4.0)]
    assert "dropped=7" in caplog.text and "thiếu id" not in caplog.text
    ctx = _graded_report_ctx()
    ev = build_evidence(ctx, 1)
    ev = ev.model_copy(update={"questions": [q.model_copy(update={"asked": True}) for q in ev.questions]})
    report = build_report_v2(evaluation, ev, ctx)
    plain = build_report_v2(_evaluation(), ev, ctx)
    rows = _by_id(report)
    assert rows["q1"]["score"] == 4.0 and rows["q2"]["score"] is None
    assert (report.overall, report.verdict) == (plain.overall, plain.verdict)


@pytest.mark.parametrize("value", [None, "q1:4", {"question_id": "q1", "score": 4}, 5])
def test_question_scores_that_is_not_a_list_gives_no_rows(value):
    card = _card(technical_depth=4.0, problem_solving=3.0, communication=3.5).model_dump(mode="json")
    got = EvaluationContract.model_validate({"interview_id": SID, "scorecard": card, "question_scores": value})
    assert got.question_scores == []


def test_a_bad_question_row_does_not_fail_the_evaluation_done_event():
    """The grader's result is parsed as ``EvaluationDone.evaluation``; a bad auxiliary row must not fail that parse."""
    card = _card(technical_depth=4.0, problem_solving=3.0, communication=3.5).model_dump(mode="json")
    event = EvaluationDone.model_validate({
        "ts": V2_T0, "job_id": "j1", "evidence_version": 1,
        "evaluation": {"interview_id": SID, "scorecard": card, "question_scores": _BAD_ROWS}})
    assert [r.question_id for r in event.evaluation.question_scores] == ["q1"]


def test_per_question_scores_with_asked_from_real_answer_records():
    ctx = _screening_ai()  # q1 asked and answered ("Toi do log truoc."), q2 never asked
    ev = build_evidence(ctx, 1)
    assert [q.asked for q in ev.questions] == [True, False]
    card = _card(technical_depth=4.0, problem_solving=3.0, communication=3.5)
    evaluation = EvaluationContract(interview_id=SID, scorecard=card, question_scores=[
        QuestionScore(question_id="q1", score=4.0, rationale="rõ", evidence="Toi do log truoc"),
        QuestionScore(question_id="q2", score=5.0)])
    rows = _by_id(build_report_v2(evaluation, ev, ctx))
    assert rows["q1"]["score"] == 4.0 and [c["quote"] for c in rows["q1"]["citations"]] == ["Toi do log truoc"]
    assert "score" not in rows["q2"]


def test_old_evaluation_without_question_scores_still_builds():
    old = EvaluationContract.model_validate({"interview_id": SID, "scorecard": _card(technical_depth=4.0,
                                             problem_solving=3.0, communication=3.0).model_dump(mode="json")})
    assert old.question_scores == []
    ctx = _graded_report_ctx()
    ev = build_evidence(ctx, 1)
    ev = ev.model_copy(update={"questions": [q.model_copy(update={"asked": True}) for q in ev.questions]})
    rows = build_report_v2(old, ev, ctx).sections["questions"]
    assert [(q["score"], q["citations"]) for q in rows] == [(None, []), (None, [])]


def test_report_markdown_both_languages():
    done = _graded_report_ctx(report_markdown={"vi": "# Báo cáo của bộ chấm", "en": "# The grader's report"})
    # the grader's own text is kept; a header without a recommendation label gets the verdict line in front
    assert done.report_v2.markdown.vi == "**Kết quả:** Đạt (ngưỡng 3.0)\n\n# Báo cáo của bộ chấm"
    assert done.report_v2.markdown.en == "**Result:** Pass (threshold 3.0)\n\n# The grader's report"
    mixed = _graded_report_ctx(report_markdown={"vi": "chỉ tiếng Việt"}).report_v2.markdown
    assert mixed.vi.endswith("chỉ tiếng Việt") and mixed.en.startswith("# Evaluation report")  # the missing one is rendered
    fixed = _graded_report_ctx().report_v2.markdown  # no text from the grader: a fixed rendering of the criteria
    assert fixed.vi.startswith("# Báo cáo đánh giá") and fixed.en.startswith("# Evaluation report")
    for text, words in ((fixed.vi, "Điểm tổng"), (fixed.en, "Overall score")):
        assert words in text and "technical_depth" in text and QUOTE_A in text and "vì technical_depth" in text
    assert "Nguyen Van A" not in fixed.vi + fixed.en  # no candidate identity in the evidence, none in the text


def test_report_carries_data_use_consent_and_grader_version():
    ctx = v2_apply(v2_ctx(), _joined(), PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True,
                                                         data_use_consent=True))
    assert ctx.data_use_consent is True
    ended = v2_apply(ctx, AgentTurn(ts=SCREENING_END, trigger="qa_start", text=None))
    graded = _graded(ended, SCREENING_END + WAIT)
    done = v2_apply(graded, _done(graded, SCREENING_END + 60,
                                  evaluation=_evaluation(model="gemma-4-31b", prompt_version="inspector-v3",
                                                         source="live-inspector")))
    report = done.report_v2
    assert report.data_use_consent is True
    assert (report.grader.model, report.grader.prompt_version, report.grader.source) == (
        "gemma-4-31b", "inspector-v3", "live-inspector")
    old = _graded_report_ctx().report_v2.grader  # an older grader that fills nothing in
    assert (old.model, old.prompt_version, old.source) == ("unknown", "unknown", "inspector-agent")


def test_data_use_consent_defaults_false_and_is_separate_from_recording_consent():
    assert PrecheckResult(ts=V2_T0, passed=True, consent=True).data_use_consent is False  # a missing field is false
    ctx = v2_apply(v2_ctx(), _joined(), PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True))
    assert ctx.consent_at == V2_T0 + 60 and ctx.data_use_consent is False  # recording yes, data use no
    ticked = v2_apply(v2_ctx(), _joined(), PrecheckResult(ts=V2_T0 + 20, passed=False, consent=False,
                                                          data_use_consent=True))
    assert ticked.consent_at is None and ticked.data_use_consent is True  # data use alone starts nothing
    assert ticked.state == S.precheck
    latest = v2_apply(ticked, PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True, data_use_consent=False))
    assert latest.data_use_consent is False  # several precheck_result events: the newest wins
    assert latest.consent_at == V2_T0 + 60
    from app.orchestrator.fsm import LIVE_FIELDS
    assert "data_use_consent" in LIVE_FIELDS  # a rescheduled attempt asks again


def test_evidence_pack_never_carries_the_consent_flag():
    ctx = v2_apply(v2_ctx(), _joined(), PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True,
                                                         data_use_consent=True))
    evidence = build_evidence(ctx, 1)
    assert "data_use_consent" not in SessionEvidence.model_fields
    assert "data_use_consent" not in evidence.model_dump_json() and "data_use_consent" not in inspector_content(evidence)


# ----- integrity: built by code, no say in a score -----------------------------------------------------------


def test_integrity_never_changes_scores():
    plain = _completed()
    marked = _completed(_mark(1), _mark(2, "gaze_away", 30.0))
    a, b = plain.report_v2, marked.report_v2
    assert (a.criteria, a.overall, a.verdict) == (b.criteria, b.overall, b.verdict)
    assert b.integrity.affects_score is False and a.integrity.affects_score is False
    decided = v2_apply(marked, ReviewSubmitted(ts=SCREENING_END + 100, actor="hr:u1", decisions=[
        {"checkpoint_id": f"{SID}:1", "decision": "confirmed"}, {"checkpoint_id": f"{SID}:2", "decision": "confirmed"}]))
    c = decided.report_v2
    assert (c.criteria, c.overall, c.verdict) == (b.criteria, b.overall, b.verdict)  # a review moves nothing
    assert c.integrity.review == "done" and c.integrity.affects_score is False
    # the grader's input has no mark either, so the marks cannot reach the score through it (rule #12)
    assert "proctor" not in str(inspector_content(build_evidence(marked, 1))).lower()
    assert "checkpoint" not in str(inspector_content(build_evidence(marked, 1))).lower()


def test_integrity_is_built_from_the_marks():
    ctx = _completed(_mark(1), _mark(2, "gaze_away", 30.0), _mark(3, "tab_switch", 50.0, superseded_by=f"{SID}:1"))
    integrity = ctx.report_v2.integrity
    assert [m.checkpoint_id for m in integrity.checkpoints] == [f"{SID}:1", f"{SID}:2"]  # a merged-away mark is not shown
    assert integrity.counts == {"tab_switch": 1, "gaze_away": 1}
    assert (integrity.review, integrity.reviewed_by, integrity.reviewed_at) == ("pending", None, None)
    assert [m.decision for m in integrity.checkpoints] == [None, None]
    first = integrity.checkpoints[0]
    assert (first.kind, first.start_s, first.end_s, first.note) == ("tab_switch", 10.0, 13.0, "ghi chú")
    assert build_integrity(_completed()).review == "done"  # no marks: done at once
    assert build_integrity(_completed()).checkpoints == [] and build_integrity(_completed()).counts == {}


# ----- review by checkpoint_id ------------------------------------------------------------------------------


def _review(ts: float, *pairs: tuple[int, str], actor: str = "hr:u1") -> ReviewSubmitted:
    return ReviewSubmitted(ts=ts, actor=actor, decisions=[{"checkpoint_id": f"{SID}:{n}", "decision": d}
                                                          for n, d in pairs])


def test_review_sets_decisions_and_is_done_when_every_mark_has_one():
    ctx = _completed(_mark(1), _mark(2, "gaze_away", 30.0))
    step = transition(ctx, _review(SCREENING_END + 100, (1, "dismissed")), RULES)
    assert step.rejected is None and [e.type for e in step.effects] == ["report_changed"]
    assert step.effects[0].cause == "review"
    part = step.ctx.report_v2.integrity
    assert part.review == "pending" and [m.decision for m in part.checkpoints] == ["dismissed", None]
    assert (part.reviewed_by, part.reviewed_at) == ("hr:u1", SCREENING_END + 100)
    done = v2_apply(step.ctx, _review(SCREENING_END + 200, (2, "confirmed"), actor="hr:u2")).report_v2.integrity
    assert done.review == "done" and [m.decision for m in done.checkpoints] == ["dismissed", "confirmed"]
    assert (done.reviewed_by, done.reviewed_at) == ("hr:u2", SCREENING_END + 200)
    changed = v2_apply(step.ctx, _review(SCREENING_END + 300, (1, "confirmed")))  # HR may change their mind
    assert changed.report_v2.integrity.checkpoints[0].decision == "confirmed"
    assert changed.state == S.completed  # the review never changes the state, a verdict or the end reason


def test_review_with_an_unknown_id_skips_it_and_applies_the_rest():
    ctx = _completed(_mark(1))
    step = transition(ctx, ReviewSubmitted(ts=SCREENING_END + 100, actor="hr:u1", decisions=[
        {"checkpoint_id": f"{SID}:1", "decision": "confirmed"}, {"checkpoint_id": "other:9", "decision": "dismissed"}]),
        RULES)
    assert step.rejected == "review_submitted: 1 checkpoint_id not in the report"  # a count, never the id
    assert step.ctx.report_v2.integrity.checkpoints[0].decision == "confirmed" and step.ctx.report_v2.integrity.review == "done"
    assert [e.cause for e in step.effects] == ["review"]
    only_unknown = transition(ctx, _review(SCREENING_END + 100, (7, "confirmed")), RULES)
    assert only_unknown.rejected == "review_submitted: 1 checkpoint_id not in the report"
    assert only_unknown.ctx.report_v2 == ctx.report_v2 and only_unknown.effects == []
    merged = _completed(_mark(1), _mark(2, "tab_switch", 50.0, superseded_by=f"{SID}:1"))
    assert transition(merged, _review(SCREENING_END + 100, (2, "confirmed")), RULES).rejected  # not shown, not reviewable


def test_review_is_refused_while_evaluating_and_in_the_v1_shape():
    evaluating = _screening_ended()
    step = transition(evaluating, _review(SCREENING_END + 5, (1, "confirmed")), RULES)
    assert step.rejected is not None and step.ctx.state == S.evaluating and step.effects == []
    done = _completed(_mark(1))
    v1 = ReviewSubmitted.model_construct(ts=SCREENING_END + 100, type="review_submitted", event_id=None,
                                         review=object(), decisions=[], actor=None)
    assert transition(done, v1, RULES).rejected == "a v2 review_submitted carries decisions by checkpoint_id"
    with pytest.raises(ValueError):
        ReviewSubmitted(ts=1, actor="hr:u1")  # neither shape
    with pytest.raises(ValueError):
        ReviewSubmitted(ts=1, actor="hr:u1", decisions=[{"checkpoint_id": "a", "decision": "maybe"}])


def test_repeating_a_decision_changes_nothing_and_tells_nobody():
    ctx = v2_apply(_completed(_mark(1)), _review(SCREENING_END + 100, (1, "confirmed")))
    step = transition(ctx, _review(SCREENING_END + 200, (1, "confirmed"), actor="hr:u9"), RULES)
    assert step.rejected is None and step.effects == []
    assert step.ctx.report_v2.integrity.reviewed_by == "hr:u1"


# ----- a mark that arrives after the report -----------------------------------------------------------------


def test_a_late_mark_puts_the_review_back_to_pending():
    ctx = v2_apply(_completed(_mark(1)), _review(SCREENING_END + 100, (1, "confirmed")))
    assert ctx.report_v2.integrity.review == "done"
    step = transition(ctx, _marks(SCREENING_END + 500, _mark(2, "gaze_away", 40.0)), RULES)
    assert [e.cause for e in step.effects] == ["checkpoint_late"]
    part = step.ctx.report_v2.integrity
    assert part.review == "pending" and part.counts == {"tab_switch": 1, "gaze_away": 1}
    assert [m.decision for m in part.checkpoints] == ["confirmed", None]  # the earlier call stands
    assert (step.ctx.report_v2.criteria, step.ctx.report_v2.overall) == (ctx.report_v2.criteria, ctx.report_v2.overall)
    same = transition(step.ctx, _marks(SCREENING_END + 600, _mark(2, "gaze_away", 40.0)), RULES)
    assert same.effects == []  # the same mark again is no news
    grown = transition(ctx, _marks(SCREENING_END + 600, _mark(1, "tab_switch", 10.0).model_copy(update={"end_s": 20.0})),
                       RULES)
    assert [e.cause for e in grown.effects] == ["checkpoint_late"]
    assert grown.ctx.report_v2.integrity.checkpoints[0].decision is None  # HR decided on a shorter mark: ask again
    assert grown.ctx.report_v2.integrity.review == "pending"


def test_a_mark_before_the_report_is_in_the_first_report_and_tells_nobody_extra():
    evaluating = _screening_ended()
    step = transition(evaluating, _marks(SCREENING_END + 2, _mark(1)), RULES)
    assert step.effects == [] and step.ctx.report_v2 is None  # no report yet: nothing to update
    graded = _graded(step.ctx, SCREENING_END + WAIT)
    done = v2_apply(graded, _done(graded, SCREENING_END + 60))
    assert [m.checkpoint_id for m in done.report_v2.integrity.checkpoints] == [f"{SID}:1"]
    assert done.report_v2.integrity.review == "pending"


# ----- the webhooks -----------------------------------------------------------------------------------------


def _run(ctx, event, start_seq=0):
    """One event through the runner and the webhook builder: ``(ctx after, hooks)``."""
    runner = Runner(mock_ports(), RULES)
    after, trace = runner.process(ctx, [event])
    return after, build_webhooks(ctx, after, trace, start_seq=start_seq, ts=event.ts)


def _types(hooks):
    return [(h["type"], h["data"].get("cause")) for h in hooks]


def test_first_report_sends_transcript_ready_then_report_ready():
    c = _graded(_ended_with_transcript(), SCREENING_END + WAIT)
    done, hooks = _run(c, _done(c, SCREENING_END + 60, evaluation=_evaluation()), start_seq=7)
    assert _types(hooks) == [("session.state_changed", None), ("session.transcript_ready", None), ("report.ready", None)]
    assert [h["seq"] for h in hooks] == [8, 9, 10] and [h["event_id"] for h in hooks][-1] == f"{SID}:10"
    state, transcript, ready = hooks
    assert state["data"]["to"] == "completed" and state["data"]["reason"] == "evaluation_done"
    assert transcript["data"]["transcript_source"] == "live"
    assert [t["turn"] for t in transcript["data"]["transcript"]] == [0, 1, 2, 3]  # the turns the report's citations point to
    assert transcript["data"]["transcript"][1]["speaker"] == "candidate"
    assert ready["data"]["evidence_version"] == 1 and ready["data"]["report"]["session_id"] == SID
    assert ready["data"]["report"] == done.report_v2.model_dump(mode="json")
    cite = ready["data"]["report"]["criteria"][0]["citations"][0]
    assert transcript["data"]["transcript"][cite["turn"]]["text"].startswith(QUOTE_A)
    assert all(h["application_id"] == "app-1" and h["session_id"] == SID for h in hooks)


def test_transcript_ready_webhook_sends_post_session_text_and_no_parts():
    live = QUOTE_A + " rồi đo lại bằng explain."
    revised = "Em dùng index cho cột email, rồi đo lại bằng EXPLAIN ANALYZE."
    c = _ended_with_transcript()
    turns = list(c.transcript.turns)
    pieces = [TurnPart(ref="p1", text=QUOTE_A), TurnPart(ref="p2", text="rồi đo lại bằng explain.")]
    turns[1] = turns[1].model_copy(update={"parts": pieces})
    c = c.model_copy(update={"transcript": c.transcript.model_copy(update={"turns": turns})})
    c = v2_apply(c, TranscriptRevised(ts=SCREENING_END + 1, ref="p1", text="Em dùng index cho cột email,"),
                 TranscriptRevised(ts=SCREENING_END + 2, ref="p2", text="rồi đo lại bằng EXPLAIN ANALYZE."))
    c = _graded(c, SCREENING_END + WAIT)
    done, hooks = _run(c, _done(c, SCREENING_END + 60, evaluation=_evaluation()))
    transcript = next(h for h in hooks if h["type"] == "session.transcript_ready")["data"]["transcript"]
    assert transcript[1]["text"] == revised  # the post-session text, not the live one
    assert done.transcript.turns[1].content == live  # the live text is still what was said
    assert all("parts" not in t for t in transcript)  # the wire shape is unchanged
    assert set(transcript[1]) == {"turn", "speaker", "name", "text", "start_s", "end_s", "section"}
    ready = next(h for h in hooks if h["type"] == "report.ready")["data"]["report"]
    assert "parts" not in str(ready) and "report_texts" not in str(ready)


def test_late_judge_regrade_sends_report_updated_judge_late():
    first = _graded(_oa_ended(), END + JUDGE_WAIT)  # graded without problem 2's judge result
    done = v2_apply(first, _done(first, END + JUDGE_WAIT + 10))
    late = v2_apply(done, _judge(END + JUDGE_WAIT + 20, 1))
    (job,) = _grading_jobs(late)
    assert job.trigger == "judge_late"
    after, hooks = _run(late, _done(late, END + JUDGE_WAIT + 40, job=job))
    assert _types(hooks) == [("report.updated", "judge_late")]  # no state change, no second transcript_ready
    assert hooks[0]["data"]["report"]["evidence_version"] == 2
    assert after.report_v2.evidence_version == 2


def test_hr_rescore_sends_report_updated_rescore_and_a_failed_one_only_a_notice():
    done = _completed()
    regrade = v2_apply(done, _rescore(SCREENING_END + 3600))
    after, hooks = _run(regrade, _done(regrade, SCREENING_END + 3700))
    assert _types(hooks) == [("report.updated", "rescore")]
    again = v2_apply(done, _rescore(SCREENING_END + 3600))
    failed, hooks = _run(again, EvaluationFailed(ts=SCREENING_END + 3700, job_id=_grading_jobs(again)[0].job_id,
                                                  evidence_version=2, error="timeout"))
    assert [(h["type"], h["data"].get("kind")) for h in hooks] == [("session.notice", "rescore_failed")]
    assert failed.report_v2 == done.report_v2  # the old report stays


def test_rescore_from_failed_sends_report_ready_because_there_was_no_report():
    c = _graded(_screening_ended(), SCREENING_END + WAIT)
    failed = v2_apply(c, EvaluationFailed(ts=SCREENING_END + 60, job_id=_grading_jobs(c)[0].job_id,
                                           evidence_version=1, error="timeout"))
    assert failed.state == S.failed and failed.report_v2 is None
    regrade = v2_apply(failed, _rescore(SCREENING_END + 3600))
    done, hooks = _run(regrade, _done(regrade, SCREENING_END + 3700))
    assert _types(hooks) == [("session.state_changed", None), ("session.transcript_ready", None), ("report.ready", None)]
    assert done.report_v2.evidence_version == 2


def test_review_and_late_checkpoint_webhooks_and_transcript_ready_only_once():
    ctx = _completed(_mark(1))
    reviewed, hooks = _run(ctx, _review(SCREENING_END + 100, (1, "dismissed")))
    assert _types(hooks) == [("report.updated", "review")]
    assert hooks[0]["data"]["report"]["integrity"]["checkpoints"][0]["decision"] == "dismissed"
    assert hooks[0]["data"]["report"]["integrity"]["review"] == "done"
    late, hooks = _run(reviewed, _marks(SCREENING_END + 500, _mark(2, "gaze_away", 40.0)), start_seq=1)
    assert _types(hooks) == [("session.checkpoint", None), ("report.updated", "checkpoint_late")]  # the mark first (F14)
    assert [h["seq"] for h in hooks] == [2, 3]
    assert hooks[1]["data"]["report"]["integrity"]["review"] == "pending"
    _, rejected = _run(late, _review(SCREENING_END + 600, (9, "confirmed")))
    assert rejected == []  # nothing applied, nothing sent


def test_a_v1_session_makes_no_report_effect():
    ctx = at_state(S.in_qa)
    assert ctx.report_v2 is None and ctx.data_use_consent is False
    step = transition(ctx, Tick(ts=ctx.deadline - 1), RULES)
    assert step.ctx.report_v2 is None and not [e for e in step.effects if e.type == "report_changed"]


# ----- fixes of the final review ----------------------------------------------------------------------------


def test_an_old_report_with_a_recommendation_and_no_verdict_still_loads():
    dump = _graded_report_ctx(_card(technical_depth=4.0, problem_solving=4.0, communication=4.0)).report_v2.model_dump()
    for key in ("verdict", "pass_threshold"):
        dump.pop(key)
    dump["recommendation"] = "hire"
    old = ReportV2.model_validate(dump)
    assert (old.verdict, old.pass_threshold) == ("pass", 3.0) and "recommendation" not in old.model_dump()
    low = {**dump, "overall": {**dump["overall"], "score": 2.9}, "recommendation": "no_hire"}
    assert ReportV2.model_validate(low).verdict == "fail"
    assert ReportV2.model_validate({**dump, "overall": {**dump["overall"], "score": 3.0}}).verdict == "pass"


def test_a_non_default_threshold_is_the_same_in_report_ready_and_in_a_later_report_updated():
    c = _screening_ended()
    c = c.model_copy(update={"spec": c.spec.model_copy(update={"pass_threshold": 3.75})})
    c = _graded(c, SCREENING_END + WAIT)
    comps = {"technical_depth": 3.5, "problem_solving": 3.5, "communication": 3.5}
    done, hooks = _run(c, _done(c, SCREENING_END + 60, evaluation=_evaluation(_card(**comps))))
    ready = hooks[-1]
    assert ready["type"] == "report.ready"
    assert (ready["data"]["report"]["pass_threshold"], ready["data"]["report"]["verdict"]) == (3.75, "fail")
    regrade = v2_apply(done, _rescore(SCREENING_END + 3600))
    better = {"technical_depth": 3.75, "problem_solving": 3.75, "communication": 3.75}
    after, hooks = _run(regrade, _done(regrade, SCREENING_END + 3700, evaluation=_evaluation(_card(**better))))
    (updated,) = hooks
    assert updated["type"] == "report.updated" and updated["data"]["cause"] == "rescore"
    assert (updated["data"]["report"]["pass_threshold"], updated["data"]["report"]["verdict"]) == (3.75, "pass")
    assert after.report_v2.pass_threshold == 3.75


def test_fallback_markdown_lists_the_asked_questions_with_scores_of_an_ai_screening():
    report = _scored_report([QuestionScore(question_id="q1", score=4.25, rationale="chắc"),
                             QuestionScore(question_id="q2", score=2.0)])
    vi = report.markdown.vi
    assert "## Câu hỏi" in vi and "q1" in vi and "4.25/5" in vi and "q2" in vi and "2.0/5" in vi
    assert "## Questions" in report.markdown.en and "4.25/5" in report.markdown.en
    gap = _scored_report([QuestionScore(question_id="q1", score=4.0)], asked=(True, False)).markdown.vi
    assert "q1" in gap and "q2" not in gap  # a question not asked is not listed


def test_fallback_markdown_shows_criterion_scores_with_two_decimals_and_no_questions_section_elsewhere():
    report = _with_threshold(3.0, technical_depth=3.25, problem_solving=3.25, communication=3.25)
    assert "3.25/5" in report.markdown.vi and "3.2/5" not in report.markdown.vi.replace("3.25/5", "")
    assert "Câu hỏi" not in _scored_report(None, mode="quan_sat", asked=(None, None)).markdown.vi


# ----- score_100: the 0-100 view for the team's BE ----------------------------------------------------------


@pytest.mark.parametrize("score, expected", [(4.2, 84), (0, 0), (0.0, 0), (5, 100), (2.5, 50), (3.0, 60), (1.0, 20)])
def test_score_100_is_the_score_on_a_hundred_scale(score, expected):
    assert score_100(score) == expected
    assert ReportCriterion(key="k", score=score, weight=0.5).score_100 == expected
    assert ReportOverall(score=score).score_100 == expected


def test_a_built_report_carries_score_100_next_to_every_0_5_score_which_stays():
    report = _graded_report_ctx(_card(technical_depth=4.2, problem_solving=2.5, communication=3.0)).report_v2
    by = {c.key: c for c in report.criteria}
    assert (by["technical_depth"].score, by["technical_depth"].score_100) == (4.2, 84)
    assert (by["problem_solving"].score, by["problem_solving"].score_100) == (2.5, 50)
    assert (by["domain_knowledge"].score, by["domain_knowledge"].score_100) == (0.0, 0)  # not assessed
    assert report.overall.score_100 == score_100(report.overall.score) and report.overall.max == 5
    dump = report.model_dump(mode="json")
    assert all("score_100" in c for c in dump["criteria"]) and dump["overall"]["score_100"] == report.overall.score_100


def test_an_old_report_without_score_100_loads_and_gains_it():
    dump = _graded_report_ctx(_card(technical_depth=4.2, problem_solving=2.5, communication=3.0)).report_v2.model_dump(mode="json")
    for c in dump["criteria"]:
        c.pop("score_100")
    dump["overall"].pop("score_100")
    old = ReportV2.model_validate(dump)
    assert {c.key: c.score_100 for c in old.criteria}["technical_depth"] == 84
    again = old.model_dump(mode="json")
    assert all("score_100" in c for c in again["criteria"]) and "score_100" in again["overall"]
    stale = {**dump, "overall": {**dump["overall"], "score_100": 7}}  # a value that disagrees is not trusted
    assert ReportV2.model_validate(stale).overall.score_100 == score_100(stale["overall"]["score"])


def test_per_question_scores_carry_score_100_and_none_stays_none():
    report = _scored_report([QuestionScore(question_id="q1", score=4.2, rationale="tốt", evidence=QUOTE_A)])
    rows = _by_id(report)
    assert (rows["q1"]["score"], rows["q1"]["score_100"]) == (4.2, 84)
    assert rows["q2"]["score"] is None and rows["q2"]["score_100"] is None  # asked, the grader sent none
    dump = report.model_dump(mode="json")
    assert [q["score_100"] for q in dump["sections"]["questions"]] == [84, None]
    old = {**dump, "sections": {"questions": [{k: v for k, v in q.items() if k != "score_100"}
                                              for q in dump["sections"]["questions"]]}}
    assert [q["score_100"] for q in ReportV2.model_validate(old).sections["questions"]] == [84, None]
    plain = _scored_report([QuestionScore(question_id="q1", score=3.0)], asked=(True, False))
    assert "score_100" not in _by_id(plain)["q2"]  # a question not asked has no score, so no score_100 either
    assert "score_100" not in _by_id(_scored_report(None, mode="quan_sat"))["q1"]


def test_the_webhook_report_json_includes_score_100():
    c = _graded(_ended_with_transcript(), SCREENING_END + WAIT)
    done, hooks = _run(c, _done(c, SCREENING_END + 60, evaluation=_evaluation()), start_seq=0)
    report = next(h for h in hooks if h["type"] == "report.ready")["data"]["report"]
    assert report["overall"]["score_100"] == score_100(report["overall"]["score"])
    assert [c["score_100"] for c in report["criteria"]] == [score_100(c["score"]) for c in report["criteria"]]
