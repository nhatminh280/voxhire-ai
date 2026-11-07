"""HR hand edit of a draft's question set (issue 4B) — no LLM call.

HR rewrites, adds, removes and reorders the questions inside the plan's
existing phases from the plan review page. The structure stays the
planner's: phases cannot be added, removed or reordered here (a coding phase
exists only for a coding assignment, a quiz phase only for a cognitive one).

Must-ask questions (``required=True``, placed by the planning service from
HR's create-form checklist) are kept from the STORED plan, at the front of
their phase and in their order — the client cannot drop, rewrite or forge
one. Ids are renumbered like the planner's repair step (``{kind}-{m}``).
"""

from app.schemas.interview import PlanEditRequest
from app.schemas.plan import InterviewPlan, PlanQuestion


class PlanEditError(ValueError):
    """An edit that does not fit the current plan (the route answers 422)."""


def _key(text: str) -> str:
    return " ".join(text.lower().split())


def apply_question_edits(
    plan: InterviewPlan, edit: PlanEditRequest
) -> InterviewPlan:
    """``plan`` with each phase's editable questions replaced by ``edit``'s.

    Raises ``PlanEditError`` when the plan has no question set, the phases
    do not match the current plan, a phase would be left empty, or a
    question appears twice (case- and whitespace-insensitive)."""
    phases = plan.phases or []
    if not phases:
        raise PlanEditError(
            "This plan has no question set to edit — use refine instead"
        )
    if [p.id for p in edit.phases] != [p.id for p in phases]:
        raise PlanEditError(
            "Send every phase of the current plan, in order — phases cannot "
            "be added, removed or reordered here"
        )

    seen: set[str] = set()
    edited_phases = []
    for phase, change in zip(phases, edit.phases):
        questions = [q.model_copy() for q in phase.questions if q.required]
        questions += [
            PlanQuestion(
                id="?",
                text=q.text,
                competency=q.competency or None,
                probe=q.probe or None,
            )
            for q in change.questions
        ]
        if not questions:
            raise PlanEditError(
                f'Phase "{phase.title}" needs at least one question'
            )
        for m, question in enumerate(questions, 1):
            key = _key(question.text)
            if key in seen:
                raise PlanEditError(
                    f'Duplicate question: "{question.text[:80]}"'
                )
            seen.add(key)
            question.id = f"{phase.kind}-{m}"
        edited_phases.append(phase.model_copy(update={"questions": questions}))
    return plan.model_copy(update={"phases": edited_phases})
