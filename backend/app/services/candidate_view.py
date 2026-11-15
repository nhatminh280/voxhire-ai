"""Build the candidate-facing view of an interview (redacted detail).

The candidate room used to read the full HR detail (plan, report, CV, the
MCQ answer key …) from an unauthenticated route. This module is the single
place that decides what a candidate may see.
"""

import copy

from app.models.interview import Interview
from app.schemas.interview import CandidateInterviewView, CandidatePhaseOutline

# MCQ fields that reveal the answer — withheld until the test is submitted.
_ANSWER_FIELDS = ("answer", "explanation")


def plan_outline(plan: dict | None) -> list[CandidatePhaseOutline]:
    """Phase titles + question ids only (the progress rail's skeleton)."""
    outline = []
    for phase in (plan or {}).get("phases") or []:
        if not isinstance(phase, dict):
            continue
        outline.append(
            CandidatePhaseOutline(
                id=str(phase.get("id") or ""),
                kind=str(phase.get("kind") or ""),
                title=str(phase.get("title") or ""),
                question_ids=[
                    str(q.get("id"))
                    for q in phase.get("questions") or []
                    if isinstance(q, dict) and q.get("id")
                ],
            )
        )
    return outline


def redact_assignment(assignment: dict | None, finished: bool) -> dict | None:
    """The assignment without the MCQ answer key while the test is open."""
    if not assignment or finished:
        return assignment
    cognitive = assignment.get("cognitive")
    if not isinstance(cognitive, dict):
        return assignment
    redacted = copy.deepcopy(assignment)
    for question in redacted["cognitive"].get("questions") or []:
        if isinstance(question, dict):
            for field in _ANSWER_FIELDS:
                question.pop(field, None)
    return redacted


def answer_key(assignment: dict | None) -> list[dict]:
    """Per-question answer + explanation, returned once the test is submitted."""
    questions = ((assignment or {}).get("cognitive") or {}).get("questions") or []
    return [
        {"answer": q.get("answer"), "explanation": q.get("explanation")}
        for q in questions
        if isinstance(q, dict)
    ]


def build(interview: Interview) -> CandidateInterviewView:
    finished = bool(interview.assignment_finished)
    return CandidateInterviewView(
        id=interview.id,
        status=interview.status,
        candidate_name=interview.candidate_name,
        position=interview.position,
        language=interview.language or "en",
        scheduled_at=interview.scheduled_at,
        plan_outline=plan_outline(interview.plan),
        assignment=redact_assignment(interview.assignment, finished),
        assignment_result=interview.assignment_result,
        current_code=interview.current_code,
        sandbox_files=interview.sandbox_files,
        cognitive_answers=interview.cognitive_answers,
        assignment_finished=finished,
        coding_assistant_enabled=bool(interview.coding_assistant_enabled),
        assistant_enabled=(
            interview.assistant_enabled
            if interview.assistant_enabled is not None
            else True
        ),
        current_problem_index=interview.current_problem_index,
        problem_deadline=interview.problem_deadline,
        session_type=interview.active_session.type,
        session_mode=interview.active_session.mode,
    )
