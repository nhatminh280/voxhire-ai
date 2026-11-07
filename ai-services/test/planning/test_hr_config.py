"""HR interview checklist (issue 4A): ``InterviewConfig`` enforced in code.

The planning agent only gets the checklist as guidance; ``hr_config`` is what
makes the create-form choices binding on the returned plan, so these tests pin
every guarantee: sections, Q&A size, must-ask placement, idempotence, the brief
checklist, and the focus-area competencies the Inspector scores against.
"""

import pytest
from pydantic import ValidationError

from app.agents.interview.domain.plan_models import (
    InterviewPlan as DomainInterviewPlan,
)
from app.agents.interview.domain.plan_renderer import render_plan_to_prompt
from app.agents.planning import agent as planning_agent
from app.agents.planning.hr_config import (
    apply_config,
    config_block,
    enforce_phases,
    with_checklist,
)
from app.schemas.plan import (
    InterviewConfig,
    InterviewPlan,
    PlanPhase,
    PlanQuestion,
    PlanRefineRequest,
)


def _phase(kind: str, *texts: str, title: str | None = None) -> PlanPhase:
    return PlanPhase(
        id="?",
        kind=kind,
        title=title or kind.title(),
        questions=[PlanQuestion(id="?", text=t) for t in texts],
    )


def _phases() -> list[PlanPhase]:
    return [
        _phase("intro", "Tell me about your payments project."),
        _phase("qa", "Q1", "Q2", "Q3", "Q4"),
        _phase("coding", "How would you approach the task?"),
        _phase("wrapup", "Any questions for us?"),
    ]


def _plan(phases: list[PlanPhase] | None = None) -> InterviewPlan:
    return InterviewPlan(
        interview_brief="# Interview Brief\nProbe Kafka.",
        evaluation_brief="# Evaluation Brief\nScore depth.",
        assignment_brief="ASSIGNMENT DIRECTIVE → type: coding · mode: dsa",
        phases=_phases() if phases is None else phases,
        duration_minutes=50,
    )


def _texts(phases: list[PlanPhase]) -> list[tuple[str, str]]:
    return [(p.kind, q.text) for p in phases for q in p.questions]


# ── the config model ────────────────────────────────────────────────────────


def test_config_drops_blank_and_duplicate_list_entries():
    config = InterviewConfig(
        focus_areas=[" System design ", "", "system design", "Kafka"],
        must_ask=["  Why us?  ", "   ", "why us?"],
    )

    assert config.focus_areas == ["System design", "Kafka"]
    assert config.must_ask == ["Why us?"]


@pytest.mark.parametrize(
    "bad",
    [
        {"qa_questions": 0},
        {"qa_questions": 7},
        {"duration_minutes": 10},
        {"must_ask": [f"Question {i}?" for i in range(6)]},
        {"focus_areas": ["x" * 81]},
    ],
)
def test_config_rejects_out_of_range_values(bad):
    with pytest.raises(ValidationError):
        InterviewConfig(**bad)


def test_default_config_adds_no_llm_context():
    assert config_block(None) == ""
    assert config_block(InterviewConfig()) == ""


def test_config_block_lists_every_choice():
    block = config_block(
        InterviewConfig(
            include_intro=False,
            qa_questions=3,
            duration_minutes=30,
            focus_areas=["System design"],
            must_ask=["Why do you want to leave?"],
        )
    )

    assert "30 minutes" in block
    assert '"intro"' in block
    assert "exactly 3 questions" in block
    assert "System design" in block
    assert "1. Why do you want to leave?" in block


# ── question set enforcement ────────────────────────────────────────────────


def test_no_config_leaves_the_plan_untouched():
    plan = _plan()

    assert apply_config(plan, None) is plan
    assert enforce_phases(plan.phases, None) is plan.phases


def test_empty_config_keeps_phases_and_briefs():
    plan = _plan()

    result = apply_config(plan, InterviewConfig())

    assert _texts(result.phases) == _texts(plan.phases)
    assert result.interview_brief == plan.interview_brief
    assert result.evaluation_brief == plan.evaluation_brief
    assert result.duration_minutes == 50


def test_sections_can_be_switched_off():
    phases = enforce_phases(
        _phases(), InterviewConfig(include_intro=False, include_wrapup=False)
    )

    assert [p.kind for p in phases] == ["qa", "coding"]
    assert [p.id for p in phases] == ["phase-1", "phase-2"]


def test_qa_is_trimmed_to_the_requested_count():
    phases = enforce_phases(_phases(), InterviewConfig(qa_questions=2))

    qa = next(p for p in phases if p.kind == "qa")
    assert [q.text for q in qa.questions] == ["Q1", "Q2"]


def test_qa_count_spans_several_qa_phases():
    phases = enforce_phases(
        [_phase("qa", "A1", "A2"), _phase("qa", "B1", "B2")],
        InterviewConfig(qa_questions=3),
    )

    assert _texts(phases) == [("qa", "A1"), ("qa", "A2"), ("qa", "B1")]


def test_refine_does_not_retrim_the_qa_count():
    phases = enforce_phases(
        _phases(), InterviewConfig(qa_questions=2), trim_qa=False
    )

    qa = next(p for p in phases if p.kind == "qa")
    assert len(qa.questions) == 4


def test_must_ask_leads_the_first_qa_phase_flagged_and_verbatim():
    config = InterviewConfig(
        qa_questions=2, must_ask=["Why are you leaving?", "Notice period?"]
    )

    phases = enforce_phases(_phases(), config)

    qa = next(p for p in phases if p.kind == "qa")
    assert [(q.text, q.required) for q in qa.questions] == [
        ("Why are you leaving?", True),
        ("Notice period?", True),
        ("Q1", False),
        ("Q2", False),
    ]
    assert [q.id for q in qa.questions] == ["qa-1", "qa-2", "qa-3", "qa-4"]


def test_must_ask_gets_its_own_phase_after_the_intro_when_there_is_no_qa():
    phases = enforce_phases(
        [_phase("intro", "Hi"), _phase("wrapup", "Bye")],
        InterviewConfig(must_ask=["Why us?"]),
    )

    assert [(p.kind, p.title) for p in phases] == [
        ("intro", "Intro"),
        ("qa", "HR questions"),
        ("wrapup", "Wrapup"),
    ]
    assert phases[1].questions[0].required


def test_applying_twice_never_duplicates_must_ask_questions():
    config = InterviewConfig(qa_questions=2, must_ask=["Why us?"])

    once = enforce_phases(_phases(), config)
    twice = enforce_phases(once, config)

    assert _texts(twice) == _texts(once)


def test_a_planner_copy_of_a_must_ask_question_is_removed():
    phases = enforce_phases(
        [_phase("qa", "why  US?", "Q1")], InterviewConfig(must_ask=["Why us?"])
    )

    assert _texts(phases) == [("qa", "Why us?"), ("qa", "Q1")]


def test_stale_must_ask_questions_from_an_older_config_are_dropped():
    old = enforce_phases(_phases(), InterviewConfig(must_ask=["Old question?"]))

    new = enforce_phases(old, InterviewConfig(must_ask=["New question?"]))

    texts = [t for _, t in _texts(new)]
    assert "Old question?" not in texts
    assert "New question?" in texts


def test_a_plan_without_a_question_set_stays_without_one():
    plan = _plan(phases=[])
    plan.phases = None

    result = apply_config(plan, InterviewConfig(must_ask=["Why us?"]))

    assert result.phases is None
    assert "1. Why us?" in result.interview_brief


def test_nothing_left_means_no_question_set():
    phases = enforce_phases(
        [_phase("intro", "Hi"), _phase("wrapup", "Bye")],
        InterviewConfig(include_intro=False, include_wrapup=False),
    )

    assert phases is None


# ── briefs + duration ───────────────────────────────────────────────────────


def test_duration_and_brief_checklists():
    config = InterviewConfig(
        duration_minutes=30,
        include_wrapup=False,
        focus_areas=["System design"],
        must_ask=["Why us?"],
    )

    result = apply_config(_plan(), config)

    assert result.duration_minutes == 30
    assert result.interview_brief.startswith("# Interview Brief\nProbe Kafka.")
    assert "## HR checklist" in result.interview_brief
    assert "about 30 minutes" in result.interview_brief
    assert "No wrap-up phase" in result.interview_brief
    assert "1. Why us?" in result.interview_brief
    assert "score each one explicitly" in result.evaluation_brief
    assert "1. Why us?" in result.evaluation_brief
    assert result.assignment_brief == _plan().assignment_brief


def test_brief_checklist_is_replaced_not_stacked():
    first = apply_config(_plan(), InterviewConfig(must_ask=["Why us?"]))
    second = apply_config(first, InterviewConfig(must_ask=["Salary?"]))

    assert second.interview_brief.count("## HR checklist") == 1
    assert "Why us?" not in second.interview_brief
    assert "1. Salary?" in second.interview_brief


def test_an_llm_heading_of_the_same_name_is_never_cut():
    brief = "# Brief\n## HR checklist\nThe model's own notes."

    result = with_checklist(brief, ["- Time budget: about 30 minutes in total."])

    assert result.startswith(brief)


def test_the_live_interviewer_sees_must_ask_questions_marked():
    plan = apply_config(_plan(), InterviewConfig(must_ask=["Why us?"]))

    prompt = render_plan_to_prompt(
        DomainInterviewPlan.model_validate(plan.model_dump())
    )

    assert "Why us? **[MUST ASK — verbatim, never skip]**" in prompt
    assert "Q1 **[MUST ASK" not in prompt


def test_refine_context_hides_must_ask_questions_it_will_reinsert():
    plan = apply_config(_plan(), InterviewConfig(must_ask=["Why us?"]))
    req = PlanRefineRequest(
        message="Harder questions.",
        plan=plan,
        jd_text="JD",
        cv_markdown="CV",
        config=InterviewConfig(must_ask=["Why us?"]),
    )

    context = planning_agent._refine_context(req)

    current = context.split("=== CURRENT QUESTION SET")[1].split("Competencies")[0]
    assert "Why us?" not in current
    assert "Q1" in current
    assert "1. Why us?" in context  # still told, via the checklist block


# ── focus areas → competencies ──────────────────────────────────────────────


def _comps() -> list[dict]:
    return [
        {"name": "Kafka streaming", "weight": 40},
        {"name": "Python", "weight": 35},
        {"name": "Google Cloud", "weight": 25},
    ]


def test_focus_area_boosts_a_matching_competency_to_the_front():
    out = planning_agent._apply_focus(_comps(), ["kafka"])

    assert out[0]["name"] == "Kafka streaming"
    assert sum(c["weight"] for c in out) == 100
    assert len(out) == 3


def test_unmatched_focus_area_becomes_a_competency():
    out = planning_agent._apply_focus(_comps(), ["System design"])

    assert out[0] == {"name": "System design", "weight": out[0]["weight"]}
    assert out[0]["weight"] >= max(c["weight"] for c in out[1:])
    assert sum(c["weight"] for c in out) == 100


def test_short_focus_area_never_matches_by_substring():
    out = planning_agent._apply_focus(_comps(), ["Go"])

    assert [c["name"] for c in out][:2] == ["Go", "Kafka streaming"]


def test_focus_set_is_capped_without_cutting_a_focus_area():
    comps = [{"name": f"Skill {i}", "weight": 10} for i in range(6)]
    focus = ["Area A", "Area B", "Area C", "Area D"]

    out = planning_agent._apply_focus(comps, focus)

    assert len(out) == 8
    assert [c["name"] for c in out[:4]] == focus


def test_no_focus_areas_keeps_competencies_as_is():
    comps = _comps()

    assert planning_agent._apply_focus(comps, []) is comps


def test_refine_context_carries_the_session_language():
    base = {
        "message": "Harder.",
        "plan": _plan(),
        "jd_text": "JD",
        "cv_markdown": "CV",
    }

    vi = planning_agent._refine_context(PlanRefineRequest(**base, language="vi"))
    en = planning_agent._refine_context(PlanRefineRequest(**base))

    assert vi.endswith(planning_agent._VI_QUESTION_SET)
    assert "SESSION LANGUAGE" not in en
