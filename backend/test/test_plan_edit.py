"""HR hand edit of a draft's question set (issue 4B) — the pure merge.

No database: the route round trip lives in tests/integration/test_plan_edit.
"""

import pytest
from pydantic import ValidationError

from app.schemas.interview import PlanEditRequest
from app.schemas.plan import InterviewPlan
from app.services.plan_edit import PlanEditError, apply_question_edits


def _plan(phases=None) -> InterviewPlan:
    return InterviewPlan.model_validate(
        {
            "interview_brief": "i",
            "evaluation_brief": "e",
            "assignment_brief": "a",
            "duration_minutes": 40,
            "phases": phases
            if phases is not None
            else [
                {
                    "id": "phase-1",
                    "kind": "intro",
                    "title": "Warm-up",
                    "questions": [{"id": "intro-1", "text": "Tell me about you."}],
                },
                {
                    "id": "phase-2",
                    "kind": "qa",
                    "title": "Core",
                    "questions": [
                        {"id": "qa-1", "text": "Why us?", "required": True},
                        {
                            "id": "qa-2",
                            "text": "Explain CAP.",
                            "competency": "Distributed systems",
                            "probe": "Trade-offs",
                        },
                    ],
                },
            ],
        }
    )


def _edit(*phases) -> PlanEditRequest:
    return PlanEditRequest.model_validate(
        {
            "phases": [
                {"id": pid, "questions": [{"text": t} for t in texts]}
                for pid, texts in phases
            ]
        }
    )


def _texts(plan: InterviewPlan) -> list[list[str]]:
    return [[q.text for q in p.questions] for p in plan.phases]


def test_edits_replace_the_questions_and_keep_must_ask_on_top():
    edited = apply_question_edits(
        _plan(),
        _edit(
            ("phase-1", ["What drew you to backend work?"]),
            ("phase-2", ["Design a URL shortener.", "Explain CAP."]),
        ),
    )

    assert _texts(edited) == [
        ["What drew you to backend work?"],
        ["Why us?", "Design a URL shortener.", "Explain CAP."],
    ]
    qa = edited.phases[1].questions
    assert [q.id for q in qa] == ["qa-1", "qa-2", "qa-3"]
    assert [q.required for q in qa] == [True, False, False]


def test_kept_competency_and_probe_ride_along():
    req = PlanEditRequest.model_validate(
        {
            "phases": [
                {"id": "phase-1", "questions": [{"text": "Hi?"}]},
                {
                    "id": "phase-2",
                    "questions": [
                        {
                            "text": " Explain CAP. ",
                            "competency": "Distributed systems",
                            "probe": "",
                        }
                    ],
                },
            ]
        }
    )

    q = apply_question_edits(_plan(), req).phases[1].questions[1]

    assert (q.text, q.competency, q.probe) == (
        "Explain CAP.",
        "Distributed systems",
        None,
    )


def test_briefs_duration_and_source_are_untouched():
    plan = _plan()

    edited = apply_question_edits(
        plan, _edit(("phase-1", ["Hi?"]), ("phase-2", []))
    )

    assert edited.interview_brief == plan.interview_brief
    assert edited.duration_minutes == 40
    assert edited.source == plan.source
    # The must-ask question alone keeps the qa phase alive.
    assert _texts(edited)[1] == ["Why us?"]
    # The stored plan is not mutated.
    assert _texts(plan)[1] == ["Why us?", "Explain CAP."]


def test_a_client_cannot_forge_a_must_ask_question():
    req = PlanEditRequest.model_validate(
        {
            "phases": [
                {"id": "phase-1", "questions": [{"text": "Hi?", "required": True}]},
                {"id": "phase-2", "questions": []},
            ]
        }
    )

    assert apply_question_edits(_plan(), req).phases[0].questions[0].required is False


@pytest.mark.parametrize(
    "edit, message",
    [
        (_edit(("phase-2", ["x?"]), ("phase-1", ["y?"])), "in order"),
        (_edit(("phase-1", ["x?"])), "in order"),
        (_edit(("phase-1", []), ("phase-2", ["x?"])), '"Warm-up" needs'),
        (_edit(("phase-1", ["x?"]), ("phase-2", ["X ?", "x?"])), "Duplicate"),
        (_edit(("phase-1", ["why  US?"]), ("phase-2", [])), "Duplicate"),
    ],
)
def test_edits_that_do_not_fit_the_plan_are_rejected(edit, message):
    with pytest.raises(PlanEditError, match=message):
        apply_question_edits(_plan(), edit)


def test_a_plan_without_a_question_set_cannot_be_edited():
    with pytest.raises(PlanEditError, match="no question set"):
        apply_question_edits(_plan(phases=[]), _edit(("phase-1", ["x?"])))


@pytest.mark.parametrize(
    "body",
    [
        {"phases": []},
        {"phases": [{"id": "phase-1", "questions": [{"text": "   "}]}]},
        {"phases": [{"id": "phase-1", "questions": [{"text": "x" * 501}]}]},
        {
            "phases": [
                {
                    "id": "phase-1",
                    "questions": [{"text": f"Q{i}?"} for i in range(11)],
                }
            ]
        },
    ],
)
def test_the_request_body_is_bounded(body):
    with pytest.raises(ValidationError):
        PlanEditRequest.model_validate(body)
