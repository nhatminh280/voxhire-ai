"""HR hand edit of a draft's test (coding problems or cognitive quiz).

The Assignment Agent drafts the test; HR reads every problem / question in
full on the plan-review page and may rewrite any field before approving.
Nothing the candidate is given leaves the draft unreviewed:

* the type stays (coding <-> cognitive is a regenerate, not an edit);
* coding: 1-5 problems, all in the draft's mode (DSA or project), each with a
  title and a statement; a DSA problem needs a valid function name and at
  least one test case (the run-code grader uses them); the in-editor AI
  assistant stays on exactly in project mode (I8); ``coding`` mirrors
  ``problems[0]`` (B3a);
* cognitive: 1-30 questions, each a prompt, four non-empty options and the
  correct letter A-D.

An edit that breaks a rule raises ``AssignmentEditError`` (the route's 422)
and nothing is saved.
"""

import re

from app.schemas.assignment import Assignment, AssignmentType, CodingMode

MAX_PROBLEMS = 5
MAX_COGNITIVE_QUESTIONS = 30
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class AssignmentEditError(ValueError):
    """The edited test does not fit the rules above (HTTP 422)."""


def _stored_mode(stored: dict) -> CodingMode | None:
    problems = stored.get("problems") or ([stored["coding"]] if stored.get("coding") else [])
    try:
        return CodingMode(problems[0]["mode"]) if problems else None
    except (KeyError, ValueError, TypeError):
        return None


def _clean(text: str | None) -> str:
    return (text or "").strip()


def apply_assignment_edit(stored: dict, edit: Assignment) -> Assignment:
    """Validate HR's edited test against the stored draft; return what to save."""
    stored_type = stored.get("type")
    if edit.type.value != stored_type:
        raise AssignmentEditError(
            "The test type cannot change by hand — regenerate the assignment instead"
        )
    summary = _clean(edit.summary)
    if not summary:
        raise AssignmentEditError("The summary must not be empty")

    if edit.type == AssignmentType.coding:
        problems = list(edit.problems) or ([edit.coding] if edit.coding else [])
        if not 1 <= len(problems) <= MAX_PROBLEMS:
            raise AssignmentEditError(f"Keep between 1 and {MAX_PROBLEMS} problems")
        mode = _stored_mode(stored) or problems[0].mode
        cleaned = []
        for i, p in enumerate(problems, start=1):
            if p.mode != mode:
                raise AssignmentEditError(
                    f"Problem {i}: every problem stays {mode.value.upper()} "
                    "(regenerate to change the task type)"
                )
            title, statement = _clean(p.title), _clean(p.statement)
            if not title or not statement:
                raise AssignmentEditError(f"Problem {i} needs a title and a statement")
            function_name = _clean(p.function_name) or "solution"
            if mode == CodingMode.dsa:
                if not _IDENT.fullmatch(function_name):
                    raise AssignmentEditError(
                        f"Problem {i}: '{function_name}' is not a valid function name"
                    )
                if not p.test_cases:
                    raise AssignmentEditError(f"Problem {i} needs at least one test case")
            for j, case in enumerate(p.test_cases, start=1):
                if not _clean(case.label):
                    raise AssignmentEditError(f"Problem {i}, test {j} needs a label")
            cleaned.append(p.model_copy(update={
                "title": title,
                "statement": statement,
                "function_name": function_name,
                "difficulty": _clean(p.difficulty) or "medium",
                "ai_assistant_enabled": mode == CodingMode.project,
            }))
        return edit.model_copy(update={
            "summary": summary,
            "coding": cleaned[0],
            "problems": cleaned,
            "cognitive": None,
            "source": "hr-edited",
        })

    cognitive = edit.cognitive
    if cognitive is None or not _clean(cognitive.topic):
        raise AssignmentEditError("The quiz needs a topic")
    if not 1 <= len(cognitive.questions) <= MAX_COGNITIVE_QUESTIONS:
        raise AssignmentEditError(f"Keep between 1 and {MAX_COGNITIVE_QUESTIONS} questions")
    questions = []
    for i, q in enumerate(cognitive.questions, start=1):
        options = [_clean(o) for o in q.options]
        if not _clean(q.prompt) or not all(options):
            raise AssignmentEditError(f"Question {i} needs a prompt and four non-empty options")
        answer = _clean(q.answer).upper()
        if answer not in ("A", "B", "C", "D"):
            raise AssignmentEditError(f"Question {i}: the answer must be A, B, C or D")
        questions.append(q.model_copy(update={
            "prompt": _clean(q.prompt), "options": options, "answer": answer,
        }))
    return edit.model_copy(update={
        "summary": summary,
        "coding": None,
        "problems": [],
        "cognitive": cognitive.model_copy(update={
            "topic": _clean(cognitive.topic), "questions": questions,
        }),
        "source": "hr-edited",
    })
