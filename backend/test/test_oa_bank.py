"""The OA bank seed data (data/bank/*.json, SOW-13 oa) without a database.

Checks the shapes the seed writes and the OA reads, the coverage the brief
asks for, and that every coding problem's reference solution passes all of
its tests through the run-code harness the OA grades with.
"""

import importlib.util
import json
import uuid
from collections import Counter
from pathlib import Path

import pytest

from app.schemas.bank import ProblemIn, QuestionSetIn
from app.services import code_runner, oa_service

REPO_ROOT = Path(__file__).resolve().parents[2]
BANK = REPO_ROOT / "data" / "bank"
TOPICS = {"python", "dsa", "sql", "http", "concurrency", "oop", "git", "testing"}


def _items(name: str) -> list[dict]:
    return json.loads((BANK / name).read_text(encoding="utf-8"))["items"]


def _seed_module():
    spec = importlib.util.spec_from_file_location("seed_db", REPO_ROOT / "scripts" / "seed_db.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


QUIZ = _items("quiz.json")
CODING = _items("coding.json")
SCREENING = _items("screening.json")


def test_ids_are_fixed_unique_uuids():
    ids = [item["id"] for item in QUIZ + CODING + SCREENING]
    assert len(ids) == len(set(ids))
    for raw in ids:
        assert str(uuid.UUID(raw)) == raw


def test_the_quiz_covers_every_area_in_english_plus_vietnamese_items():
    languages = Counter(item["language"] for item in QUIZ)
    assert languages["en"] >= 24 and languages["vi"] >= 6 and set(languages) == {"en", "vi"}
    assert {item["topic"] for item in QUIZ if item["language"] == "en"} == TOPICS
    assert {item["topic"] for item in QUIZ} <= TOPICS
    # the key is not always the same letter
    assert len({item["answer"] for item in QUIZ}) == 4


@pytest.mark.parametrize("item", QUIZ, ids=lambda i: i["title"])
def test_a_quiz_item_is_a_four_option_question_with_a_key(item):
    assert item["difficulty"] in ("easy", "medium", "hard")
    assert item["question"].strip() and item["explanation"].strip() and item["title"].strip()
    assert len(item["options"]) == 4 and len(set(item["options"])) == 4
    assert isinstance(item["answer"], int) and 0 <= item["answer"] <= 3


@pytest.mark.parametrize("item", CODING, ids=lambda i: i["function_name"])
def test_a_coding_problem_has_visible_and_hidden_tests(item):
    tests = item["test_cases"]
    hidden = [t for t in tests if t.get("hidden")]
    assert item["function_name"].isidentifier()
    assert f"def {item['function_name']}(" in item["starter_code"]["python"]
    compile(item["starter_code"]["python"], "starter", "exec")
    assert len(tests) >= 6 and len(hidden) >= 2 and len(tests) - len(hidden) >= 2
    assert all(isinstance(t["inputs"], list) and "expected" in t for t in tests)
    assert item["difficulty"] in ("easy", "medium")


@pytest.mark.parametrize("item", CODING, ids=lambda i: i["function_name"])
def test_the_reference_solution_passes_every_test_through_the_harness(item):
    problem = {"function_name": item["function_name"], "test_cases": item["test_cases"]}
    solved = code_runner.execute_python(item["solution"], problem)
    assert solved.tests_passed == solved.tests_total == len(item["test_cases"]), solved.stderr
    starter = code_runner.execute_python(item["starter_code"]["python"], problem)
    assert starter.tests_passed < starter.tests_total


def test_there_are_eight_coding_problems_and_three_screening_sets():
    assert len(CODING) >= 8
    assert len(SCREENING) == 3
    assert sorted(s["language"] for s in SCREENING) == ["en", "en", "vi"]
    for qset in SCREENING:
        QuestionSetIn.model_validate(qset)  # HR can edit it through the bank API
        assert qset["type"] == "qa" and len(qset["questions"]) >= 5
        assert any(q["must_ask"] for q in qset["questions"])


def test_seeded_problems_fit_the_bank_api_and_become_oa_items():
    """What the seed writes is a valid ProblemIn, and the OA reads all of it."""
    seed = _seed_module()
    quiz = [{"id": q["id"], "version": 1, **seed.quiz_fields(q)} for q in QUIZ]
    coding = [{"id": c["id"], "version": 1, **seed.coding_fields(c)} for c in CODING]
    for row in quiz + coding:
        ProblemIn.model_validate({k: v for k, v in row.items() if k not in ("id", "version")})
    for row, item in zip(coding, CODING, strict=True):  # the reference solution stays in the repo
        assert "solution" not in row["content"] and item["solution"] not in json.dumps(row)

    snapshot = {"phases": [
        {"id": "quiz", "kind": "quiz", "resolved": {"problems": quiz}},
        {"id": "coding", "kind": "coding", "resolved": {"problems": coding}},
    ]}
    items = oa_service.build_items(snapshot)
    assert [q["id"] for q in items["quiz"]] == [q["id"] for q in QUIZ]
    assert [t["id"] for t in items["tasks"]] == [c["id"] for c in CODING]
    assert [q["answer"] for q in items["quiz"]] == [q["answer"] for q in QUIZ]


def test_the_seed_covers_every_bank_file_once():
    seed = _seed_module()
    rows = seed.bank_items()
    ids = [item_id for _, item_id, _ in rows]
    assert len(ids) == len(set(ids)) == 3 + len(QUIZ) + len(CODING) + len(SCREENING)
    for model, _, fields in rows:
        assert set(fields) == set(model.CONTENT)  # compared field by field on re-seed
