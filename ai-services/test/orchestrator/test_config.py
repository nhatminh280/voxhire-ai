"""Variant presets, per-level defaults and timing rules match the decisions."""

import pytest

from app.contracts import CodingMode, Difficulty, HrOverrides, ProblemSpec, SeniorityLevel, Variant
from app.orchestrator.config import TimingRules, coding_plan, cv_analysis_enabled, directive_for, switches_for

L = SeniorityLevel


def test_variant_presets():
    v1, v2, v3 = (switches_for(v) for v in Variant)
    assert not any(v1.model_dump().values())                       # fixed protocol
    assert (v2.followups, v2.code_aware, v2.guard) == (True, True, False)
    assert all(v3.model_dump().values())


def test_intern_gets_two_item_coding_interview_without_ai():
    d = directive_for(SeniorityLevel.intern)
    assert d.coding_mode == CodingMode.dsa and not d.ai_assistant_enabled
    assert [(p.difficulty.value, p.minutes) for p in d.problems] == [("easy", 15), ("easy", 15)]
    assert (d.quiz_count, d.quiz_minutes, d.qa_minutes) == (8, 8, 10)


def test_level_defaults_match_decision_i31():
    # ~1 hour excluding the precheck: intern/junior 2 x 15', mid/senior one 30' item
    want = {
        SeniorityLevel.intern: (CodingMode.dsa, 8, 8, 10, [("easy", 15), ("easy", 15)]),
        SeniorityLevel.junior: (CodingMode.dsa, 10, 10, 12, [("easy", 15), ("medium", 15)]),
        SeniorityLevel.mid: (CodingMode.dsa, 10, 10, 15, [("medium", 30)]),      # no position: DSA
        SeniorityLevel.senior: (CodingMode.dsa, 8, 8, 18, [("hard", 30)]),
    }
    for level, (mode, quiz_count, quiz_minutes, qa_minutes, problems) in want.items():
        d = directive_for(level)
        assert (d.coding_mode, d.quiz_count, d.quiz_minutes, d.qa_minutes) == (mode, quiz_count, quiz_minutes, qa_minutes)
        assert [(p.difficulty.value, p.minutes) for p in d.problems] == problems


def test_mid_gets_one_project_with_ai():
    d = directive_for(SeniorityLevel.mid, None, "React Developer")
    assert d.coding_mode == CodingMode.project and d.ai_assistant_enabled and len(d.problems) == 1


@pytest.mark.parametrize("level,position,mode,diffs,minutes", [
    (L.intern, "Backend Intern", CodingMode.dsa, ["easy", "easy"], [15, 15]),
    (L.junior, "Frontend Developer", CodingMode.dsa, ["easy", "medium"], [15, 15]),  # intern/junior luôn DSA
    (L.mid, "Backend Engineer", CodingMode.dsa, ["medium"], [30]),
    (L.mid, "Senior React Developer", CodingMode.project, ["medium"], [30]),
    (L.senior, "Full-Stack Engineer", CodingMode.project, ["hard"], [30]),
    (L.senior, "Data Engineer", CodingMode.dsa, ["hard"], [30]),
])
def test_coding_plan_by_level_and_position(level, position, mode, diffs, minutes):
    plan = coding_plan(level, position)
    assert plan.mode == mode
    assert [p.difficulty.value for p in plan.problems] == diffs
    assert [p.minutes for p in plan.problems] == minutes


def test_coding_plan_edge_positions():
    assert coding_plan(L.mid, "").mode == CodingMode.dsa
    assert coding_plan(L.mid, "FRONT-END lead").mode == CodingMode.project
    assert coding_plan(L.mid, "Reactive systems").mode == CodingMode.project  # chứa "react": chấp nhận (Claude chọn)


def test_hr_mode_override_wins():
    assert coding_plan(L.mid, "Frontend", CodingMode.dsa).mode == CodingMode.dsa
    assert coding_plan(L.mid, "Backend", CodingMode.project).mode == CodingMode.project


def test_project_override_keeps_directive_valid():
    d = directive_for(L.intern, HrOverrides(coding_mode=CodingMode.project), "Backend Intern")
    assert d.coding_mode == CodingMode.project and d.ai_assistant_enabled
    assert len(d.problems) <= 2


def test_directive_assistant_only_in_project():
    assert not directive_for(L.senior, None, "Backend").ai_assistant_enabled
    assert directive_for(L.senior, None, "Frontend").ai_assistant_enabled


def test_directive_for_default_position_keeps_old_signature():
    assert directive_for(L.junior).problems == coding_plan(L.junior).problems


def test_hr_override_replaces_problem_mix():
    mix = [ProblemSpec(difficulty=Difficulty.easy, minutes=7)] + [ProblemSpec(difficulty=Difficulty.medium, minutes=12)] * 2
    d = directive_for(SeniorityLevel.intern, HrOverrides(problems=mix, qa_minutes=6))
    assert [p.difficulty for p in d.problems] == [Difficulty.easy, Difficulty.medium, Difficulty.medium]
    assert d.qa_minutes == 6 and d.quiz_count == 8                  # untouched fields keep defaults


def test_hr_cannot_give_three_projects():
    three = [ProblemSpec(difficulty=Difficulty.medium, minutes=20)] * 3
    with pytest.raises(ValueError):
        directive_for(SeniorityLevel.mid, HrOverrides(problems=three), "React Developer")  # project: max 2


def test_manager_has_no_defaults():
    with pytest.raises(ValueError, match="intern"):
        directive_for(SeniorityLevel.manager)


def test_timing_defaults_match_decisions():
    r = TimingRules()
    assert (r.early_join_s, r.late_window_s, r.precheck_limit_s, r.rejoin_window_s) == (600, 300, 900, 300)
    assert (r.hr_timeout_s, r.warn_before_s, r.episode_gap_s) == (86_400, 120, 10.0)


def test_returned_settings_are_copies_not_the_shared_defaults():
    # Each call gets its own objects, so editing one session's settings cannot leak into the next.
    assert switches_for(Variant.V3) is not switches_for(Variant.V3)
    assert directive_for(SeniorityLevel.intern).problems[0] is not directive_for(SeniorityLevel.intern).problems[0]


def test_interview_rules_defaults():
    from app.orchestrator.config import InterviewRules

    r = InterviewRules()
    assert (r.followups_per_main, r.hints_per_problem, r.think_aloud_per_problem) == (2, 2, 2)
    assert (r.coding_nudges_per_problem, r.coding_min_gap_s, r.consecutive_failures_to_fail) == (1, 120, 3)
    assert (r.context_word_cap, r.prompt_version, r.guard_prompt_version) == (1100, "v5", "v1")
    assert r.generation_agents == ("interview", "interview", "interview_fallback")
    assert (r.max_generation_calls, r.max_guard_calls, r.turn_deadline_s) == (3, 2, 15.0)
    assert r.guard_agent == "guard"


def test_timing_silence_defaults():
    t = TimingRules()
    assert (t.qa_silence_s, t.coding_silence_s) == (20, 60)


@pytest.mark.parametrize("raw, want", [("", True), ("  ", True), ("1", True), ("true", True), ("ON", True),
                                       ("0", False), ("off", False), ("FALSE", False), (" Off ", False)])
def test_cv_analysis_enabled_values(raw, want):
    assert cv_analysis_enabled({"ORCH_CV_ANALYSIS": raw}) is want
    assert cv_analysis_enabled({}) is True


def test_cv_analysis_enabled_rejects_other_values():
    with pytest.raises(ValueError, match="ORCH_CV_ANALYSIS"):
        cv_analysis_enabled({"ORCH_CV_ANALYSIS": "maybe"})
