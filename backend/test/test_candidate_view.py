"""candidate_view: what the candidate room may see (no DB needed)."""

from app.services import candidate_view

_MCQ = {
    "type": "cognitive",
    "cognitive": {
        "topic": "Reasoning",
        "questions": [
            {"prompt": "2+2?", "options": ["1", "2", "3", "4"], "answer": "D",
             "explanation": "Four."},
        ],
    },
}


def test_open_mcq_hides_the_answer_key():
    redacted = candidate_view.redact_assignment(_MCQ, finished=False)
    question = redacted["cognitive"]["questions"][0]
    assert "answer" not in question and "explanation" not in question
    assert question["prompt"] == "2+2?"
    # The stored assignment is untouched (deep copy).
    assert _MCQ["cognitive"]["questions"][0]["answer"] == "D"


def test_submitted_mcq_shows_the_answer_key():
    shown = candidate_view.redact_assignment(_MCQ, finished=True)
    assert shown["cognitive"]["questions"][0]["answer"] == "D"


def test_coding_assignment_passes_through():
    coding = {"type": "coding", "coding": {"function_name": "f"}}
    assert candidate_view.redact_assignment(coding, finished=False) == coding


def test_answer_key_lists_answer_and_explanation():
    assert candidate_view.answer_key(_MCQ) == [{"answer": "D", "explanation": "Four."}]


def test_plan_outline_keeps_ids_and_titles_not_question_text():
    plan = {
        "interview_brief": "secret brief",
        "phases": [
            {"id": "p1", "kind": "qa", "title": "Backend",
             "questions": [{"id": "q1", "text": "Explain the GIL"},
                           {"id": "q2", "text": "Design a cache"}]},
        ],
    }
    outline = candidate_view.plan_outline(plan)
    assert [o.model_dump() for o in outline] == [
        {"id": "p1", "kind": "qa", "title": "Backend", "question_ids": ["q1", "q2"]}
    ]
    assert "Explain" not in str(outline)


def test_plan_outline_of_no_plan_is_empty():
    assert candidate_view.plan_outline(None) == []
