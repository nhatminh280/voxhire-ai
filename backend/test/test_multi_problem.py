"""Multi-problem coding part: grading harness, problem state, event forwarding.

Pure / no network (issues #2, #3, #4). Route-level behavior is covered by
tests/integration/test_multi_problem_flow.py.
"""

import asyncio
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api.interviews import assignment as assignment_routes
from app.config import settings
from app.models.interview import Interview
from app.services import orchestrator_client, problem_service

TWO_SUM = {
    "mode": "dsa",
    "title": "Two Sum",
    "statement": "...",
    "function_name": "two_sum",
    "starter_code": "def two_sum(nums, target):\n    pass\n",
    "test_cases": [
        {"label": "Basic", "inputs": [[2, 7, 11, 15], 9], "expected": [0, 1]},
        {"label": "Middle", "inputs": [[3, 2, 4], 6], "expected": [1, 2]},
    ],
    "ai_assistant_enabled": False,
}
PROJECT = {
    "mode": "project",
    "title": "Todo app",
    "statement": "...",
    "starter_files": {"App.js": "export default () => null"},
    "test_cases": [],
    "ai_assistant_enabled": True,
}
SOLVED = (
    "def two_sum(nums, target):\n"
    "    seen = {}\n"
    "    for i, n in enumerate(nums):\n"
    "        if target - n in seen:\n"
    "            return [seen[target - n], i]\n"
    "        seen[n] = i\n"
)


def _iv(problems=None, **over) -> Interview:
    base = dict(
        id=uuid4(),
        language="vi",
        assignment={"type": "coding", "coding": (problems or [TWO_SUM])[0],
                    "problems": problems or []},
        assignment_result=None,
        assignment_finished=False,
        current_problem_index=None,
        problem_deadline=None,
        current_code=None,
        sandbox_files=None,
        last_run_result=None,
        assistant_enabled=True,
        coding_assistant_enabled=False,
    )
    base.update(over)
    return Interview(**base)


# ── grading harness (run-code, issue #3) ────────────────────────────────────


def test_execute_grades_a_dsa_problem():
    res = assignment_routes._execute_python(SOLVED + "print('hi')\n", TWO_SUM)
    assert res.tests_total == 2
    assert res.tests_passed == 2
    assert [r.label for r in res.test_results] == ["Basic", "Middle"]
    # The harness line is stripped; the candidate's own output stays.
    assert res.stdout.strip() == "hi"
    assert "__VOXHIRE" not in res.stdout


def test_execute_reports_failures_with_input_expected_got():
    wrong = "def two_sum(nums, target):\n    return [0, 0]\n"
    res = assignment_routes._execute_python(wrong, TWO_SUM)
    assert res.tests_passed == 0
    first = res.test_results[0]
    assert first.passed is False
    assert first.expected == "[0, 1]"
    assert first.got == "[0, 0]"
    assert first.input == "[[2, 7, 11, 15], 9]"


def test_execute_counts_tests_failed_when_code_dies_first():
    res = assignment_routes._execute_python("raise SystemExit(3)\n", TWO_SUM)
    assert res.exit_code == 3
    assert res.tests_total == 2
    assert res.tests_passed == 0
    assert res.test_results == []


def test_execute_without_a_gradable_problem_just_runs():
    res = assignment_routes._execute_python("print(1 + 1)\n", None)
    assert res.stdout.strip() == "2"
    assert res.tests_total == 0
    # Project problems are never graded here.
    assert assignment_routes._execute_python("print(1)\n", PROJECT).tests_total == 0


def test_unsafe_function_name_is_never_spliced_into_code():
    evil = {**TWO_SUM, "function_name": "two_sum(); import os; os.system('x')"}
    assert assignment_routes._gradable(evil) is False
    res = assignment_routes._execute_python("print('ok')\n", evil)
    assert res.tests_total == 0
    assert res.stdout.strip() == "ok"


def test_stray_input_does_not_hang():
    res = assignment_routes._execute_python("x = input()\n", None)
    assert res.timed_out is False
    assert "EOFError" in res.stderr


# ── problem_service (B3b–B3d) ───────────────────────────────────────────────


def test_legacy_session_ignores_problem_index():
    iv = _iv()
    assert problem_service.resolve_index(iv, 5) is None
    assert problem_service.current_problem(iv)["title"] == "Two Sum"


def test_resolve_index_rejects_a_stale_problem():
    iv = _iv([TWO_SUM, TWO_SUM], current_problem_index=1)
    assert problem_service.resolve_index(iv, None) == 1
    assert problem_service.resolve_index(iv, 1) == 1
    with pytest.raises(HTTPException) as exc:
        problem_service.resolve_index(iv, 0)
    assert exc.value.status_code == 409


def test_submitted_problem_is_read_only_and_set_locks_after_the_last():
    iv = _iv([TWO_SUM, PROJECT], current_problem_index=0)
    problem_service.record_submission(iv, 0, kind="coding", code=SOLVED)
    assert iv.assignment_finished is False  # problem 1 still to do
    with pytest.raises(HTTPException) as exc:
        problem_service.resolve_index(iv, 0)
    assert exc.value.status_code == 409

    problem_service.apply_ui_problem(iv, 1, 1793000000.0)
    problem_service.record_submission(iv, 1, kind="sandbox", files={"App.js": "x"})
    assert iv.assignment_finished is True
    res = iv.assignment_result
    assert [p["auto_submitted"] for p in res["problems"]] == [False, False]
    assert res["problems"][0]["code"] == SOLVED
    # Top level mirrors the latest submission for single-problem readers.
    assert res["files"] == {"App.js": "x"}


def test_ui_problem_moves_on_and_auto_submits_the_unsubmitted_one():
    iv = _iv([TWO_SUM, PROJECT])
    problem_service.apply_ui_problem(iv, 0, 1.0)
    assert iv.current_problem_index == 0
    assert iv.assistant_enabled is False  # DSA → assistant off (B3d)
    iv.current_code = "draft for problem 0"

    problem_service.apply_ui_problem(iv, 1, 2.0)
    assert iv.current_problem_index == 1
    assert iv.problem_deadline == 2.0
    assert iv.assistant_enabled is True  # PROJECT → on
    assert iv.coding_assistant_enabled is True
    assert iv.current_code is None  # a new problem starts clean
    first = iv.assignment_result["problems"][0]
    assert first["auto_submitted"] is True
    assert first["code"] == "draft for problem 0"
    assert iv.assignment_finished is False


def test_ui_problem_same_index_keeps_the_work():
    """A rejoin mid-problem re-sends the same index — nothing is reset."""
    iv = _iv([TWO_SUM, TWO_SUM])
    problem_service.apply_ui_problem(iv, 0, 1.0)
    iv.current_code = "work"
    problem_service.apply_ui_problem(iv, 0, 1.0)
    assert iv.current_code == "work"
    assert iv.assignment_result is None


# ── orchestrator_client (B2) ────────────────────────────────────────────────


def test_forwarding_is_off_without_url_or_for_other_languages(monkeypatch):
    monkeypatch.setattr(settings, "orchestrator_url", "")
    assert orchestrator_client.enabled_for(_iv()) is False
    monkeypatch.setattr(settings, "orchestrator_url", "http://orchestrator:8002")
    monkeypatch.setattr(settings, "orchestrator_languages", ["vi"])
    assert orchestrator_client.enabled_for(_iv(language="vi")) is True
    assert orchestrator_client.enabled_for(_iv(language="vi-VN")) is True
    assert orchestrator_client.enabled_for(_iv(language="en")) is False


def test_code_run_event_keeps_three_failures():
    run = {
        "tests_passed": 1,
        "tests_total": 5,
        "test_results": [
            {"label": "a", "passed": True, "expected": "1", "got": "1", "input": "x"},
            *[
                {"label": f"f{k}", "passed": False, "expected": "e", "got": "g", "input": f"i{k}"}
                for k in range(4)
            ],
        ],
    }
    ev = orchestrator_client.code_run_event(run, 1)
    assert ev["type"] == "code_run"
    assert (ev["passed"], ev["total"], ev["problem_index"]) == (1, 5, 1)
    assert ev["failures"] == [
        {"input": f"i{k}", "expected": "e", "got": "g"} for k in range(3)
    ]


@pytest.mark.asyncio
async def test_events_of_one_interview_arrive_in_order_and_errors_are_swallowed(monkeypatch):
    monkeypatch.setattr(settings, "orchestrator_url", "http://orchestrator:8002")
    monkeypatch.setattr(settings, "orchestrator_languages", ["vi"])
    sent: list[tuple[str, str]] = []

    class _Client:
        def __init__(self, *, timeout):
            assert timeout == settings.orchestrator_event_timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json):
            # The first (snapshot) is the slowest — it must still land first.
            await asyncio.sleep(0.05 if json["type"] == "code_snapshot" else 0)
            sent.append((url, json["type"]))
            if json["type"] == "code_run":
                raise RuntimeError("orchestrator down")  # swallowed, logged

            class _R:
                def raise_for_status(self):
                    return None

            return _R()

    monkeypatch.setattr(orchestrator_client.httpx, "AsyncClient", _Client)
    iv = _iv()
    orchestrator_client.forward_event(iv, {"type": "code_snapshot", "code": "x"})
    orchestrator_client.forward_event(iv, {"type": "code_run", "passed": 0, "total": 0, "failures": []})
    orchestrator_client.forward_event(iv, {"type": "part_submitted"})
    await asyncio.gather(*list(orchestrator_client._tasks))

    assert [t for _, t in sent] == ["code_snapshot", "code_run", "part_submitted"]
    assert sent[0][0] == f"http://orchestrator:8002/sessions/{iv.id}/events"
    assert orchestrator_client._last == {}
