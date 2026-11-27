"""Interview structure v2: the question set built part by part, in code."""

from app.agents.planning.hr_config import apply_config, config_block
from app.agents.planning.sections import BANK, enforce_sections
from app.schemas.plan import InterviewConfig, InterviewPlan, InterviewSections, PlanPhase, PlanQuestion


def _q(text: str) -> PlanQuestion:
    return PlanQuestion(id="?", text=text)


LLM_PHASES = [
    PlanPhase(id="p1", kind="intro", title="Opening", questions=[_q("Tell me about you."), _q("Why us?")]),
    PlanPhase(id="p2", kind="qa", title="Core", section="technical",
              questions=[_q("Explain indexes."), _q("CAP theorem?"), _q("Design a cache.")]),
    PlanPhase(id="p3", kind="qa", title="Behavioural questions",
              questions=[_q("A conflict you solved?"), _q("A mistake you made?")]),
    PlanPhase(id="p4", kind="coding", title="Code", questions=[_q("Your approach?")]),
]


def _sections(**parts) -> InterviewSections:
    return InterviewSections.model_validate(parts)


def test_run_order_hr_questions_first_and_exact_ai_counts():
    sections = _sections(
        intro={"ai_questions": 1},
        technical={"questions": ["Why Postgres over Mongo here?"], "ai_questions": 2},
        behavioral={"ai_questions": 1},
        candidate_questions={"facts": ["Hybrid, 3 days in office."]},
    )
    phases = enforce_sections(LLM_PHASES, sections, assignment_type="coding")
    assert [(p.kind, p.section) for p in phases] == [
        ("intro", None), ("qa", "technical"), ("qa", "behavioral"), ("coding", None), ("wrapup", None)]
    tech = phases[1].questions
    assert [q.text for q in tech] == ["Why Postgres over Mongo here?", "Explain indexes.", "CAP theorem?"]
    assert [q.required for q in tech] == [True, False, False]
    assert [q.text for q in phases[0].questions] == ["Tell me about you."]
    assert [q.text for q in phases[2].questions] == ["A conflict you solved?"]  # title fallback: behavioural
    assert phases[4].questions[0].text == BANK["en"]["candidate_questions"]
    assert [p.id for p in phases] == ["phase-1", "phase-2", "phase-3", "phase-4", "phase-5"]
    assert phases[1].questions[0].id == "qa-1"


def test_parts_switched_off_have_no_phase_and_zero_means_hr_only():
    sections = _sections(
        intro={"enabled": False},
        technical={"questions": ["Q1?"], "ai_questions": 0},
        behavioral={"enabled": False},
        candidate_questions={"enabled": False},
        assignment={"enabled": False},
    )
    phases = enforce_sections(LLM_PHASES, sections, assignment_type="coding")
    assert len(phases) == 1 and [q.text for q in phases[0].questions] == ["Q1?"]


def test_short_llm_output_is_topped_up_from_the_bank_in_the_session_language():
    sections = _sections(intro={"ai_questions": 2}, behavioral={"ai_questions": 3},
                         candidate_questions={"enabled": False})
    phases = enforce_sections([], sections, vietnamese=True, assignment_type="cognitive")
    kinds = [p.kind for p in phases]
    assert kinds == ["intro", "qa", "qa"]  # cognitive quiz is on screen: no spoken phase
    assert phases[0].title == "Giao lưu" and phases[2].title == "Hành vi"
    assert [q.text for q in phases[2].questions] == BANK["vi"]["behavioral"][:3]


def test_llm_copies_of_hr_questions_are_not_asked_twice():
    phases = [PlanPhase(id="p", kind="qa", title="Core", section="technical",
                        questions=[_q("why  POSTGRES over mongo here?"), _q("Explain indexes.")])]
    sections = _sections(technical={"questions": ["Why Postgres over Mongo here?"], "ai_questions": 1},
                         intro={"enabled": False}, behavioral={"enabled": False},
                         candidate_questions={"enabled": False})
    out = enforce_sections(phases, sections)
    assert [q.text for q in out[0].questions] == ["Why Postgres over Mongo here?", "Explain indexes."]


def test_apply_config_v2_briefs_duration_and_assignment_type_from_the_directive():
    plan = InterviewPlan(
        interview_brief="Interview.", evaluation_brief="Evaluate.",
        assignment_brief="ASSIGNMENT DIRECTIVE → type: coding · mode: dsa · ai_assistant: disabled\n\nBody",
        phases=LLM_PHASES,
    )
    config = InterviewConfig.model_validate({"sections": {
        "intro": {"minutes": 5}, "technical": {"minutes": 15}, "behavioral": {"minutes": 10},
        "candidate_questions": {"minutes": 5, "facts": ["Salary is discussed with HR."]},
        "assignment": {"minutes": 30},
    }})
    out = apply_config(plan, config)
    assert out.duration_minutes == 65
    assert any(p.kind == "coding" for p in out.phases)
    assert "Answer ONLY from these facts" in out.interview_brief
    assert "Salary is discussed with HR." in out.interview_brief
    assert "never invent" in out.interview_brief
    assert "behavioural answers" in out.evaluation_brief
    again = apply_config(out, config)  # idempotent: the checklist section is replaced, not stacked
    assert again.interview_brief.count("## HR checklist") == 1


def test_config_block_v2_tells_the_llm_the_structure():
    config = InterviewConfig.model_validate({"sections": {
        "technical": {"questions": ["Why Rust?"], "ai_questions": 3},
        "intro": {"enabled": False},
    }})
    block = config_block(config, vietnamese=True)
    assert '"section": "technical": 3 technical' in block
    assert 'kind "intro"' not in block
    assert "(technical) Why Rust?" in block and "Vietnamese" in block


def test_v1_configs_keep_their_old_behaviour():
    plan = InterviewPlan(interview_brief="i", evaluation_brief="e", assignment_brief="a", phases=LLM_PHASES)
    out = apply_config(plan, InterviewConfig(must_ask=["Must?"]))
    assert out.phases[1].questions[0].text == "Must?" and out.phases[1].questions[0].required
