"""HR hand edit of a draft's test: the rules of app/services/assignment_edit.py."""

import pytest

from app.schemas.assignment import Assignment
from app.services.assignment_edit import AssignmentEditError, apply_assignment_edit

COGNITIVE = {"type": "cognitive", "summary": "Logic quiz",
             "cognitive": {"topic": "Logic", "questions": [
                 {"prompt": "2+2?", "options": ["3", "4", "5", "6"], "answer": "B"}]}}
PROJECT = {"type": "coding", "summary": "Build a form", "problems": [{
    "mode": "project", "title": "Form", "statement": "Build a login form.",
    "starter_files": {"App.js": "export default () => null"}, "ai_assistant_enabled": False}]}


def _edit(stored: dict, body: dict) -> Assignment:
    return apply_assignment_edit(stored, Assignment.model_validate(body))


def test_cognitive_quiz_is_cleaned_and_answers_normalized():
    body = {**COGNITIVE, "cognitive": {"topic": " Logic ", "questions": [
        {"prompt": " 2+2? ", "options": [" 3", "4 ", "5", "6"], "answer": " b "}]}}
    out = _edit(COGNITIVE, body)
    q = out.cognitive.questions[0]
    assert (q.prompt, q.options, q.answer) == ("2+2?", ["3", "4", "5", "6"], "B")
    assert out.cognitive.topic == "Logic" and out.source == "hr-edited" and out.problems == []


@pytest.mark.parametrize(("question", "message"), [
    ({"prompt": "", "options": ["a", "b", "c", "d"], "answer": "A"}, "needs a prompt"),
    ({"prompt": "p", "options": ["a", "", "c", "d"], "answer": "A"}, "four non-empty options"),
    ({"prompt": "p", "options": ["a", "b", "c", "d"], "answer": "E"}, "must be A, B, C or D"),
])
def test_a_broken_quiz_question_is_refused(question, message):
    body = {**COGNITIVE, "cognitive": {"topic": "Logic", "questions": [question]}}
    with pytest.raises(AssignmentEditError, match=message):
        _edit(COGNITIVE, body)


def test_project_problem_keeps_the_assistant_on_and_needs_no_tests():
    out = _edit(PROJECT, PROJECT)
    assert out.coding.ai_assistant_enabled is True and out.problems[0].test_cases == []


def test_problem_count_is_bounded():
    with pytest.raises(AssignmentEditError, match="between 1 and 5"):
        _edit(PROJECT, {**PROJECT, "problems": PROJECT["problems"] * 6})
