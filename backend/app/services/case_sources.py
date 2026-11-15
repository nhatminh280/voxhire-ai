"""Phase content taken from the case itself instead of a bank (task 3.17a).

A case approved without a session structure is split into sessions whose
phases point at the case's own reviewed design (``refs.from_case``):

- ``{"from_case": "plan_questions", "plan_phase": "<plan phase id>"}`` — the
  questions of one phase of ``interview.plan`` (HR reviewed them on the plan
  page), resolved as a ``question_set``;
- ``{"from_case": "assignment"}`` — the case's test (``interview.assignment``).

Like bank refs they are read at session start and frozen into the snapshot,
so plan edits made before the start still count and later ones do not.
"""

from app.models.interview import Interview

PLAN_QUESTIONS = "plan_questions"
ASSIGNMENT = "assignment"


def source_of(phase: dict) -> str | None:
    return (phase.get("refs") or {}).get("from_case")


def plan_questions(interview: Interview, plan_phase: str | None) -> list[dict]:
    """The questions of one plan phase, as question-set items (in plan order)."""
    for p in (interview.plan or {}).get("phases") or []:
        if p.get("id") == plan_phase:
            return [
                {"text": q["text"].strip(), "must_ask": bool(q.get("required")),
                 "skippable": False, "plan_question_id": q.get("id")}
                for q in p.get("questions") or []
                if (q.get("text") or "").strip()
            ]
    return []


def resolve(interview: Interview, phase: dict) -> dict:
    """``resolved`` entries of a phase whose content comes from the case ({} otherwise)."""
    source = source_of(phase)
    if source == PLAN_QUESTIONS:
        refs = phase.get("refs") or {}
        return {"question_set": {"name": "plan", "source": PLAN_QUESTIONS,
                                 "questions": plan_questions(interview, refs.get("plan_phase"))}}
    if source == ASSIGNMENT:
        return {"assignment": interview.assignment}
    return {}
