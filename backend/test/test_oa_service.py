"""OA test logic (SOW-13 §5.2) without a database: items from a snapshot,
what each audience sees, grading through the shared harness, the score."""

import json

import pytest

from app.services import oa_service

QUIZ = {
    "id": "q-1", "version": 2, "title": "Identity", "kind": "quiz", "difficulty": "easy",
    "statement": "Which checks identity?",
    "content": {"question": "Which checks identity?", "options": ["==", "is", "eq", "id"],
                "answer": 1, "explanation": "`is` compares identity.", "topic": "python"},
}
TASK = {
    "id": "t-1", "version": 1, "title": "Add", "kind": "dsa", "difficulty": "easy",
    "statement": "Add two numbers.", "starter_code": {"python": "def add(a, b):\n    pass\n"},
    "content": {
        "statement": "Return `a + b`.", "function_name": "add",
        "starter_code": {"python": "def add(a, b):\n    pass\n"},
        "test_cases": [
            {"inputs": [1, 2], "expected": 3},
            {"input": [2, 2], "expected": 4},  # the SOW's "input" spelling is read too
            {"inputs": [40, 2], "expected": 42, "hidden": True},
            {"inputs": [-5, 5], "expected": 0, "hidden": True},
        ],
    },
}
SOLVED = "def add(a, b):\n    return a + b\n"


def _snapshot(*phases: dict) -> dict:
    return {"version": 1, "legacy": False, "phases": list(phases)}


def _phase(kind: str, *items: dict, **extra: object) -> dict:
    return {"id": kind, "kind": kind, "minutes": 10, "resolved": {"problems": list(items)}, **extra}


def test_items_come_from_the_quiz_and_coding_phases_of_the_snapshot():
    items = oa_service.build_items(_snapshot(_phase("quiz", QUIZ), _phase("coding", TASK)))

    [question] = items["quiz"]
    [task] = items["tasks"]
    assert (question["id"], question["answer"], question["ref"]) == ("q-1", 1, "q-1@2")
    assert task["function_name"] == "add" and task["statement"] == "Return `a + b`."
    assert [t["hidden"] for t in task["tests"]] == [False, False, True, True]
    assert task["tests"][1]["inputs"] == [2, 2]
    assert [t["label"] for t in task["tests"]] == [
        "Example 1", "Example 2", "Hidden test 1", "Hidden test 2"]


def test_items_that_cannot_be_graded_or_repeat_are_left_out():
    no_key = {**QUIZ, "id": "q-2", "content": {**QUIZ["content"], "answer": 7}}
    no_fn = {**TASK, "id": "t-2", "content": {**TASK["content"], "function_name": "x; import os"}}
    wrong_phase = {**TASK, "id": "t-3"}  # a coding problem listed in the quiz phase
    items = oa_service.build_items(_snapshot(
        _phase("quiz", QUIZ, QUIZ, no_key, wrong_phase, None), _phase("coding", TASK, no_fn),
    ))
    assert [q["id"] for q in items["quiz"]] == ["q-1"]
    assert [t["id"] for t in items["tasks"]] == ["t-1"]


def test_the_old_flow_reads_the_cases_own_test():
    """Task 3.17a OA sessions point at the case's assignment (from_case)."""
    cognitive = {"type": "cognitive", "cognitive": {"questions": [
        {"prompt": "2 + 2?", "options": ["3", "4", "5", "6"], "answer": "B"},
        {"prompt": "Broken", "options": ["a", "b"], "answer": "Z"},
    ]}}
    coding = {"type": "coding", "problems": [
        {"mode": "dsa", "title": "Add", "statement": "s", "function_name": "add",
         "starter_code": "def add(a, b):\n    pass\n",
         "test_cases": [{"label": "Basic", "inputs": [1, 2], "expected": 3}]},
        {"mode": "dsa", "title": "Second", "statement": "s", "function_name": "second",
         "starter_code": "", "test_cases": []},
    ]}
    snapshot = _snapshot(
        {"id": "test", "kind": "quiz", "refs": {"from_case": "assignment"},
         "resolved": {"assignment": cognitive}},
        {"id": "test-2", "kind": "coding", "refs": {"from_case": "assignment", "problem_index": 1},
         "resolved": {"assignment": coding}},
        {"id": "proj", "kind": "coding", "refs": {"from_case": "assignment"},
         "resolved": {"assignment": {"coding": {"mode": "project", "function_name": "app"}}}},
    )
    items = oa_service.build_items(snapshot)
    assert [(q["id"], q["answer"]) for q in items["quiz"]] == [("test-q1", 1)]
    [task] = items["tasks"]
    assert (task["id"], task["function_name"]) == ("test-2-task", "second")
    assert task["starter_code"].startswith("def second(")


def test_the_candidate_never_receives_a_key_or_a_hidden_test():
    items = oa_service.build_items(_snapshot(_phase("quiz", QUIZ), _phase("coding", TASK)))
    shown = oa_service.candidate_items(items)

    [question] = shown["quiz"]
    [task] = shown["tasks"]
    assert set(question) == {"id", "question", "options"}
    assert "tests" not in task and task["hidden_tests"] == 2
    assert task["visible_tests"] == [
        {"label": "Example 1", "call": "add(1, 2)", "expected": "3"},
        {"label": "Example 2", "call": "add(2, 2)", "expected": "4"},
    ]
    text = json.dumps(shown)
    assert "40" not in text and "-5" not in text and "explanation" not in text


def test_hr_sees_the_keys_and_every_test():
    items = oa_service.build_items(_snapshot(_phase("quiz", QUIZ), _phase("coding", TASK)))
    shown = oa_service.staff_items(items)
    assert shown["quiz"][0]["answer"] == 1 and shown["quiz"][0]["explanation"]
    assert [t["hidden"] for t in shown["tasks"][0]["tests"]] == [False, False, True, True]


@pytest.mark.parametrize("structure,minutes", [
    (None, 45),
    ({"phases": []}, 45),
    ({"phases": [{"id": "a", "kind": "quiz"}]}, 45),
    ({"phases": [{"id": "a", "kind": "quiz", "minutes": 15},
                 {"id": "b", "kind": "coding", "minutes": 30}]}, 45),
    ({"phases": [{"id": "a", "kind": "quiz", "minutes": 20}, {"id": "b", "kind": "coding"}]}, 20),
])
def test_the_duration_is_the_sum_of_the_phase_minutes(structure, minutes):
    assert oa_service.total_minutes(structure) == minutes


def test_the_score_weighs_quiz_40_and_coding_60_and_renormalises():
    quiz = {"correct": 3, "total": 4}
    coding = [{"passed": 0, "total": 4}, {"passed": 1, "total": 2}]  # each task weighs the same
    assert oa_service.score(quiz, coding) == 45.0  # 100 * (0.4 * 0.75 + 0.6 * 0.25)
    assert oa_service.score(quiz, []) == 75.0
    assert oa_service.score({"correct": 0, "total": 0}, coding) == 25.0
    assert oa_service.score({"correct": 0, "total": 0}, [{"passed": 0, "total": 0}]) == 0.0
    assert oa_service.score({"correct": 4, "total": 4}, [{"passed": 0, "total": 5}]) == 40.0


def test_the_quiz_is_graded_from_the_keys():
    items = oa_service.build_items(_snapshot(_phase("quiz", QUIZ)))
    assert oa_service.grade_quiz(items["quiz"], {"q-1": 1}) == {"correct": 1, "total": 1}
    assert oa_service.grade_quiz(items["quiz"], {"q-1": 0}) == {"correct": 0, "total": 1}
    assert oa_service.grade_quiz(items["quiz"], {}) == {"correct": 0, "total": 1}


async def test_coding_is_graded_on_every_test_through_the_harness():
    items = oa_service.build_items(_snapshot(_phase("coding", TASK)))
    rows, graded = await oa_service.grade_tasks(items["tasks"], {"t-1": SOLVED})
    assert rows == [{"task_id": "t-1", "title": "Add", "passed": 4, "total": 4}]
    assert [t["hidden"] for t in graded["t-1"]["tests"]] == [False, False, True, True]

    wrong = "def add(a, b):\n    return 3\n"
    rows, _ = await oa_service.grade_tasks(items["tasks"], {"t-1": wrong})
    assert rows[0]["passed"] == 1

    rows, graded = await oa_service.grade_tasks(items["tasks"], {})
    assert rows[0]["passed"] == 0 and graded["t-1"]["ran"] is False


async def test_a_run_uses_the_visible_tests_only():
    items = oa_service.build_items(_snapshot(_phase("coding", TASK)))
    run = await oa_service.run_visible(items["tasks"][0], SOLVED)
    assert run["tests_total"] == 2 and run["tests_passed"] == 2
    assert all(not r["label"].startswith("Hidden") for r in run["test_results"])


def test_the_state_and_the_deadline():
    assert oa_service.state_of(None) == oa_service.NOT_STARTED
    running = {"started_at": 100.0, "deadline": 200.0, "submitted_at": None}
    assert oa_service.state_of(running) == oa_service.RUNNING
    assert oa_service.state_of({**running, "submitted_at": 150.0}) == oa_service.SUBMITTED
    assert not oa_service.overdue(running, 200.0 + oa_service.GRACE_S)
    assert oa_service.overdue(running, 200.0 + oa_service.GRACE_S + 0.1)
    assert not oa_service.overdue({**running, "submitted_at": 150.0}, 10_000.0)
