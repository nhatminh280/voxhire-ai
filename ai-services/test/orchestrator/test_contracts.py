"""Contract rules that later code relies on."""

import pytest
from pydantic import ValidationError

from app.contracts import (
    EVENT_ADAPTER,
    AssignmentDirective,
    AsrReplacement,
    AsrSegment,
    CodeRun,
    CodeSnapshot,
    CodingMode,
    Competency,
    CompetencyScore,
    Difficulty,
    InterviewContext,
    InterviewState,
    JdSkill,
    PlanContract,
    ProblemSpec,
    Recommendation,
    ScoreCard,
    ScoreColumn,
    SeniorityLevel,
    Track,
    flatten_files,
)


def _plan(**kw):
    base = dict(
        seniority_level=SeniorityLevel.intern,
        competencies=[
            Competency(name=ScoreColumn.technical_depth, weight=50),
            Competency(name=ScoreColumn.problem_solving, weight=30),
            Competency(name=ScoreColumn.communication, weight=20),
        ],
        jd_skills=[JdSkill(name="sql", column=ScoreColumn.technical_depth)],
    )
    base.update(kw)
    return PlanContract(**base)


def test_sixteen_states():
    # in_closing: the candidate's questions after coding (structure v2, 2026-11-08)
    assert {s.value for s in InterviewState} == {
        "created", "planned", "assigned", "scheduled", "precheck", "in_quiz", "in_qa",
        "in_coding", "in_closing", "disconnected", "awaiting_hr", "evaluating", "awaiting_review",
        "completed", "failed", "canceled",
    }


def test_intern_level_exists():
    assert SeniorityLevel("intern") is SeniorityLevel.intern


def test_directive_project_has_at_most_two_items():
    with pytest.raises(ValidationError):
        AssignmentDirective(
            coding_mode=CodingMode.project, ai_assistant_enabled=True, quiz_count=10,
            quiz_minutes=10, qa_minutes=8,
            problems=[ProblemSpec(difficulty=Difficulty.medium, minutes=20)] * 3,
        )


def test_directive_ai_assistant_follows_mode():
    with pytest.raises(ValidationError):
        AssignmentDirective(
            coding_mode=CodingMode.dsa, ai_assistant_enabled=True, quiz_count=8,
            quiz_minutes=8, qa_minutes=5,
            problems=[ProblemSpec(difficulty=Difficulty.easy, minutes=7)],
        )


def test_plan_rejects_duplicate_column():
    with pytest.raises(ValidationError):
        _plan(competencies=[
            Competency(name=ScoreColumn.technical_depth, weight=50),
            Competency(name=ScoreColumn.technical_depth, weight=30),
            Competency(name=ScoreColumn.communication, weight=20),
        ])


def test_plan_rejects_skill_on_unweighted_column():
    with pytest.raises(ValidationError):
        _plan(jd_skills=[JdSkill(name="teamwork", column=ScoreColumn.collaboration)])


def test_scorecard_only_accepts_the_five_columns():
    good = [CompetencyScore(name=c, score=3) for c in ("technical_depth", "problem_solving", "communication")]
    ScoreCard(track=Track.tech, overall_score=3, recommendation=Recommendation.hire, competencies=good)
    bad = good[:2] + [CompetencyScore(name="leadership", score=3)]
    with pytest.raises(ValidationError):
        ScoreCard(track=Track.tech, overall_score=3, recommendation=Recommendation.hire, competencies=bad)


def test_event_adapter_parses_a_scenario_line():
    ev = EVENT_ADAPTER.validate_python({"type": "candidate_joined", "ts": 5})
    assert ev.type == "candidate_joined" and ev.ts == 5


def test_code_run_passed_cannot_exceed_total():
    with pytest.raises(ValidationError):
        CodeRun(ts=1, passed=3, total=2)


def test_results_cannot_claim_more_than_the_total():
    from app.contracts import QuizResult, RunResult
    with pytest.raises(ValidationError):
        QuizResult(correct=12, total=10, submitted_at=0.0, early=False)
    with pytest.raises(ValidationError):
        RunResult(passed=6, total=5, ts=0.0)


def test_question_log_keeps_every_draft_field():
    from app.contracts import GuardResult, QuestionDraft, QuestionLog, QuestionSource, SessionPhase, Variant

    d = QuestionDraft(
        source=QuestionSource.fixed, move="clarify", guard=GuardResult.regenerated,
        main_index=3, draft_text="nháp", guard_reasons=["a", "b"], guard_error="lỗi",
        final_source="llm_regenerated", prompt_version="v5", model="m", gen_latency_s=1.5,
        guard_latency_s=0.5, llm_error="e", note="n", context_text="ctx", llm_call_ids=["c1", "c2"],
    )
    log = QuestionLog(
        interview_id="i", variant=Variant.V3, phase=SessionPhase.qa, ts=1.0, trigger="t",
        turn_index=None, text="", **d.model_dump(),
    )
    for key, value in d.model_dump().items():
        assert getattr(log, key) == value, key
    assert set(QuestionDraft.model_fields) <= set(QuestionLog.model_fields)
    for key in QuestionDraft.model_fields:  # same defaults too
        assert QuestionDraft.model_fields[key].default == QuestionLog.model_fields[key].default or key in (
            "source", "guard", "move")


def test_turn_index_still_rejects_negative():
    from app.contracts import GuardResult, QuestionLog, QuestionSource, SessionPhase, Variant

    with pytest.raises(ValidationError):
        QuestionLog(
            interview_id="i", variant=Variant.V3, phase=SessionPhase.qa, ts=1.0, trigger="t",
            turn_index=-1, text="x", source=QuestionSource.prewritten, guard=GuardResult.off,
        )


def test_code_run_accepts_failures():
    from app.contracts import RunResult
    from app.contracts import TestFailure as Failure

    f = Failure(input="1 2", expected="3", got="4")
    run = CodeRun(ts=1.0, passed=0, total=1, failures=[f])
    assert run.failures == [f] and CodeRun(ts=1.0, passed=0, total=1).failures == []
    assert RunResult(passed=0, total=1, ts=1.0, failures=[f]).failures == [f]


def test_final_report_agent_notes_default_empty():
    from app.contracts import FinalReport, RiskLevel, RiskScore, SessionValidity

    card = ScoreCard(track=Track.tech, overall_score=3, recommendation=Recommendation.hire, competencies=[
        CompetencyScore(name="technical_depth", score=3, weight=0.5),
        CompetencyScore(name="problem_solving", score=3, weight=0.3),
        CompetencyScore(name="communication", score=3, weight=0.2),
    ])
    risk = RiskScore(score=0.0, level=RiskLevel.clean)
    r = FinalReport(interview_id="i", scorecard=card, risk=risk, validity=SessionValidity.valid)
    assert r.agent_notes == []


def test_code_snapshot_needs_exactly_one_of_code_or_files():
    CodeSnapshot(ts=0, code="")  # xoá hết code vẫn hợp lệ
    CodeSnapshot(ts=0, files={"/App.js": "x"})
    with pytest.raises(ValidationError):
        CodeSnapshot(ts=0)
    with pytest.raises(ValidationError):
        CodeSnapshot(ts=0, code="a", files={"/A.js": "b"})


def test_code_snapshot_with_only_code_parses_as_before():
    e = EVENT_ADAPTER.validate_python({"type": "code_snapshot", "ts": 1, "code": "x"})
    assert (e.code, e.files) == ("x", None)


def test_flatten_files_is_sorted_and_labelled():
    assert flatten_files({"/b.js": "B", "/a.js": "A"}) == "// file: /a.js\nA\n\n// file: /b.js\nB"


# --- ASR log (the fixer's raw text and replacements, per candidate turn) ---

def test_candidate_spoke_without_asr_is_unchanged():
    from test.orchestrator.factories import RULES, T0, at_state
    from app.orchestrator.fsm import transition
    ev = EVENT_ADAPTER.validate_python({"type": "candidate_spoke", "text": "a", "ts": 1})
    assert ev.asr is None and ev.merge is False
    # an event with no asr and one with an explicit null give the same applied state and effects
    ctx = at_state(InterviewState.in_qa)
    body = {"type": "candidate_spoke", "text": "em dùng index", "ts": T0 + 140}
    plain = transition(ctx, EVENT_ADAPTER.validate_python(body), RULES)
    null = transition(ctx, EVENT_ADAPTER.validate_python({**body, "asr": None}), RULES)
    assert plain.ctx.model_dump(mode="json") == null.ctx.model_dump(mode="json")
    assert [e.model_dump(mode="json") for e in plain.effects] == [e.model_dump(mode="json") for e in null.effects]
    assert plain.ctx.asr_log == [] and plain.rejected is None


def test_old_checkpoint_without_asr_log_loads():
    from test.orchestrator.factories import at_state
    raw = at_state(InterviewState.in_qa).model_dump(mode="json")
    raw.pop("asr_log")
    raw["history"] = [{"ended_at": 1.0, "transcript": {"interview_id": raw["interview_id"], "turns": []}}]  # no asr_log
    ctx = InterviewContext.model_validate(raw)
    assert ctx.asr_log == [] and ctx.history[0].asr_log == []


def test_oversize_asr_is_trimmed_never_refused(caplog):
    long_term = "x" * 81
    segs = [{"raw": f"s{i}"} for i in range(33)]
    segs[0] = {"raw": "y" * 4001, "replacements": [
        {"original": f"o{i}", "replacement": f"r{i}", "layer": "match"} for i in range(22)]
        + [{"original": long_term, "replacement": "ok", "layer": "llm"}]}
    segs[1] = {"raw": "z", "replacements": [{"original": "a", "replacement": long_term, "layer": "match"},
                                            {"original": "b", "replacement": "c", "layer": "match"}]}
    with caplog.at_level("INFO"):
        ev = EVENT_ADAPTER.validate_python({"type": "candidate_spoke", "text": "a", "ts": 1, "asr": segs})
    assert len(ev.asr) == 30 and len(ev.asr[0].raw) == 4000
    assert len(ev.asr[0].replacements) == 20 and [r.original for r in ev.asr[0].replacements][:2] == ["o0", "o1"]
    assert [r.original for r in ev.asr[1].replacements] == ["b"]  # the 81-char replacement is dropped
    line = [r.getMessage() for r in caplog.records if "asr trimmed" in r.getMessage()]
    assert line == ["asr trimmed: 3 segments, 4 replacements dropped, 1 raw cut"]  # counts only, no text
    assert "yyyy" not in caplog.text and "zz" not in caplog.text
    EVENT_ADAPTER.validate_python({"type": "candidate_spoke", "text": "a", "ts": 1, "asr": segs[2:32]})  # in caps: no log
    # the models themselves stay strict
    with pytest.raises(ValueError):
        AsrReplacement(original="a" * 81, replacement="b", layer="match")
    with pytest.raises(ValueError):
        AsrReplacement(original="a", replacement="b", layer="other")
    # the turn's own fields keep their validation
    with pytest.raises(ValueError):
        EVENT_ADAPTER.validate_python({"type": "candidate_spoke", "ts": 1, "asr": segs})


@pytest.mark.parametrize("bad", ["x", 5, {"raw": "a"}, [{"no_raw": 1}], [{"raw": 3}], ["x"], [{"raw": "a", "replacements": "z"}],
                                 [{"raw": "a", "replacements": [{"original": "o"}]}],
                                 [{"raw": "a", "replacements": [{"original": "o", "replacement": "r", "layer": "zzz"}]}]])
def test_malformed_asr_is_dropped_never_refused(bad, caplog):
    with caplog.at_level("INFO"):
        ev = EVENT_ADAPTER.validate_python({"type": "candidate_spoke", "text": "a", "ts": 1, "asr": bad})
    assert ev.asr is None and ev.text == "a"
    assert [r.getMessage() for r in caplog.records if "asr dropped" in r.getMessage()] == ["asr dropped: malformed"]
