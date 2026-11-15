"""The online assessment (OA) test run (SOW-13 B4, P3, §5.2).

An OA runs without LiveKit, the worker or the Orchestrator: a REST-driven
test page with a server deadline, autosave, submit and an auto-submit after
the deadline.

Content. The OA session's structure lists timed phases
``{id, kind: quiz|coding, minutes, refs: {problems: ["<id>@<v>", ...]}}``;
quiz items are the ``Problem(kind=quiz)`` refs of the quiz phases
(``content = {question, options, answer, explanation?, topic?}``), coding
tasks the refs of the coding phases (``content = {statement, function_name,
starter_code: {python}, test_cases: [{inputs, expected, hidden?}]}`` — the
run-code harness format; ``input`` is read as an alias of ``inputs``). A
phase whose content comes from the case (``refs.from_case = "assignment"``,
the task 3.17a split) is read too. Start freezes everything into
``session.snapshot`` (snapshot_service), so later bank edits never shift a
running test.

Run state, ``session.oa_state`` (times in epoch seconds, server clock)::

    {started_at, deadline, minutes, answers: {item_id: option_index},
     code: {task_id: source}, runs: {task_id: n}, submitted_at, auto,
     result: {quiz: {correct, total}, coding: [{task_id, title, passed, total}],
              score},
     graded: {task_id: {timed_out, exit_code, stderr, tests: [...]}}}

The answer keys and the hidden tests stay on the server: ``candidate_items``
is the only shape a candidate ever receives.
"""

import asyncio
import logging
import time
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import InterviewStatus
from app.models.interview import Interview
from app.models.session import InterviewSession
from app.services import code_runner, post_session, snapshot_service

logger = logging.getLogger(__name__)

DEFAULT_MINUTES = 45
# A call this long after the deadline auto-submits first; edits sent within
# it still count (the page submits at 0, the network may be slow).
GRACE_S = 30
QUIZ_WEIGHT = 0.4
CODING_WEIGHT = 0.6

NOT_STARTED = "not_started"
RUNNING = "running"
SUBMITTED = "submitted"
# HR closed the session: the candidate can no longer write, nothing auto-submits.
CLOSED = (InterviewStatus.CANCELED, InterviewStatus.FAILED)

_LETTERS = "ABCDEF"


def now() -> float:
    """The server clock in epoch seconds (a seam for tests)."""
    return time.time()


# ── Items ────────────────────────────────────────────────────────────────────


def total_minutes(structure: dict | None) -> int:
    """The test's duration: the sum of its phases' minutes (45 when none is set)."""
    phases = (structure or {}).get("phases") or []
    return sum(int(p.get("minutes") or 0) for p in phases if isinstance(p, dict)) or DEFAULT_MINUTES


def _answer_index(answer: object, options: list[str]) -> int | None:
    """The key as an option index: an int, a letter ("B") or the option text."""
    if isinstance(answer, bool):
        return None
    if isinstance(answer, int):
        return answer if 0 <= answer < len(options) else None
    if isinstance(answer, str):
        text = answer.strip()
        if len(text) == 1 and text.upper() in _LETTERS[: len(options)]:
            return _LETTERS.index(text.upper())
        if text in options:
            return options.index(text)
    return None


def _quiz_item(item_id: str, question: object, options: object, answer: object,
               explanation: object = None, **extra: object) -> dict | None:
    if not question or not isinstance(options, list) or not 2 <= len(options) <= len(_LETTERS):
        return None
    texts = [str(o) for o in options]
    key = _answer_index(answer, texts)
    if key is None:
        return None
    return {"id": item_id, "question": str(question), "options": texts, "answer": key,
            "explanation": explanation, **extra}


def _bank_quiz(item: dict) -> dict | None:
    content = item.get("content") or {}
    return _quiz_item(
        str(item.get("id")), content.get("question") or item.get("statement"),
        content.get("options"), content.get("answer"), content.get("explanation"),
        topic=content.get("topic"), difficulty=item.get("difficulty"),
        ref=f"{item.get('id')}@{item.get('version')}",
    )


def _case_quiz(assignment: dict, phase_id: str) -> list[dict]:
    """The case's cognitive test (old flow): MCQ keys are letters."""
    questions = (assignment.get("cognitive") or {}).get("questions") or []
    items = []
    for n, q in enumerate(questions, 1):
        if isinstance(q, dict):
            items.append(_quiz_item(f"{phase_id}-q{n}", q.get("prompt") or q.get("question"),
                                    q.get("options"), q.get("answer"), q.get("explanation")))
    return [i for i in items if i]


def _tests(cases: object) -> list[dict]:
    """Test cases in the harness format; hidden ones get a neutral label."""
    out: list[dict] = []
    shown = hidden = 0
    for case in cases if isinstance(cases, list) else []:
        if not isinstance(case, dict):
            continue
        inputs = case["inputs"] if "inputs" in case else case.get("input", [])
        expected = case["expected"] if "expected" in case else case.get("output")
        is_hidden = bool(case.get("hidden"))
        if is_hidden:
            hidden += 1
            label = f"Hidden test {hidden}"
        else:
            shown += 1
            label = str(case.get("label") or f"Example {shown}")
        out.append({"label": label, "inputs": inputs if isinstance(inputs, list) else [inputs],
                    "expected": expected, "hidden": is_hidden})
    return out


def _task(task_id: str, title: object, statement: object, function_name: object,
          starter: object, cases: object, **extra: object) -> dict | None:
    if not isinstance(function_name, str) or not function_name.isidentifier():
        return None  # nothing to call: the harness could not grade it
    if isinstance(starter, dict):
        starter = starter.get("python")
    return {
        "id": task_id, "title": str(title or function_name), "statement": str(statement or ""),
        "function_name": function_name,
        "starter_code": starter or f"def {function_name}(*args):\n    pass\n",
        "tests": _tests(cases), **extra,
    }


def _bank_task(item: dict) -> dict | None:
    content = item.get("content") or {}
    return _task(
        str(item.get("id")), item.get("title"), content.get("statement") or item.get("statement"),
        content.get("function_name"), content.get("starter_code") or item.get("starter_code"),
        content.get("test_cases"), difficulty=item.get("difficulty"),
        ref=f"{item.get('id')}@{item.get('version')}",
    )


def _case_task(assignment: dict, phase_id: str, index: int) -> dict | None:
    """One problem of the case's coding test (old flow; project mode is not an OA task)."""
    problems = assignment.get("problems") or (
        [assignment["coding"]] if isinstance(assignment.get("coding"), dict) else []
    )
    if not 0 <= index < len(problems) or not isinstance(problems[index], dict):
        return None
    problem = problems[index]
    if problem.get("mode") == "project":
        return None
    return _task(f"{phase_id}-task", problem.get("title"), problem.get("statement"),
                 problem.get("function_name"), problem.get("starter_code"),
                 problem.get("test_cases"), difficulty=problem.get("difficulty"))


def build_items(snapshot: dict | None) -> dict:
    """``{quiz: [...], tasks: [...]}`` of a snapshot, keys and hidden tests included.

    Items in phase order; a bank item listed twice counts once; an item that
    cannot be graded (no valid key, no callable function) is left out.
    """
    quiz: list[dict] = []
    tasks: list[dict] = []
    seen: set[str] = set()

    def add(target: list[dict], item: dict | None, phase_id: str) -> None:
        if item is None:
            logger.warning("OA phase %s: an item without a gradable key was left out", phase_id)
        elif item["id"] not in seen:
            seen.add(item["id"])
            target.append(item)

    for phase in (snapshot or {}).get("phases") or []:
        kind = phase.get("kind")
        phase_id = str(phase.get("id") or kind)
        resolved = phase.get("resolved") or {}
        problems = [p for p in resolved.get("problems") or [] if isinstance(p, dict)]
        assignment = resolved.get("assignment")
        assignment = assignment if isinstance(assignment, dict) else None
        if kind == "quiz":
            for item in problems:
                add(quiz, _bank_quiz(item), phase_id)
            for item in _case_quiz(assignment, phase_id) if assignment else []:
                add(quiz, item, phase_id)
        elif kind == "coding":
            for item in problems:
                add(tasks, _bank_task(item), phase_id)
            if assignment:
                index = int((phase.get("refs") or {}).get("problem_index") or 0)
                add(tasks, _case_task(assignment, phase_id, index), phase_id)
    return {"quiz": quiz, "tasks": tasks}


def _call(function_name: str, inputs: list) -> str:
    return f"{function_name}({', '.join(repr(a) for a in inputs)})"


def candidate_items(items: dict) -> dict:
    """What the candidate sees: no answer key, no hidden test (only their number)."""
    return {
        "quiz": [{"id": q["id"], "question": q["question"], "options": q["options"]}
                 for q in items["quiz"]],
        "tasks": [{
            "id": t["id"], "title": t["title"], "statement": t["statement"],
            "difficulty": t.get("difficulty"), "function_name": t["function_name"],
            "starter_code": t["starter_code"],
            "visible_tests": [
                {"label": c["label"], "call": _call(t["function_name"], c["inputs"]),
                 "expected": repr(c["expected"])}
                for c in t["tests"] if not c["hidden"]
            ],
            "hidden_tests": sum(1 for c in t["tests"] if c["hidden"]),
        } for t in items["tasks"]],
    }


def staff_items(items: dict) -> dict:
    """HR's view of the items: the keys, explanations and every test."""
    out = candidate_items(items)
    for shown, full in zip(out["quiz"], items["quiz"], strict=True):
        shown.update(answer=full["answer"], explanation=full.get("explanation"),
                     topic=full.get("topic"), ref=full.get("ref"))
    for shown, full in zip(out["tasks"], items["tasks"], strict=True):
        shown["ref"] = full.get("ref")
        shown["tests"] = [
            {"label": c["label"], "call": _call(full["function_name"], c["inputs"]),
             "expected": repr(c["expected"]), "hidden": c["hidden"]}
            for c in full["tests"]
        ]
    return out


# ── Grading ──────────────────────────────────────────────────────────────────


def grade_quiz(quiz: list[dict], answers: dict) -> dict:
    """``{correct, total}`` from the answer keys."""
    return {"correct": sum(1 for q in quiz if answers.get(q["id"]) == q["answer"]),
            "total": len(quiz)}


def _problem(task: dict, *, visible_only: bool) -> dict:
    """A task in the harness's problem shape (all tests, or the visible ones)."""
    return {
        "function_name": task["function_name"],
        "test_cases": [
            {"label": c["label"], "inputs": c["inputs"], "expected": c["expected"]}
            for c in task["tests"] if not (visible_only and c["hidden"])
        ],
    }


async def _execute(code: str, problem: dict):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, code_runner.execute_python, code, problem)


async def grade_tasks(tasks: list[dict], code: dict) -> tuple[list[dict], dict]:
    """Run every test (hidden ones too) on each task's saved code, in parallel.

    Returns the result rows ``[{task_id, title, passed, total}]`` and HR's
    per-test details by task id. A task left untouched passes nothing.
    """

    async def one(task: dict) -> tuple[dict, dict]:
        total = len(task["tests"])
        row = {"task_id": task["id"], "title": task["title"], "passed": 0, "total": total}
        source = code.get(task["id"])
        if not total or not isinstance(source, str) or not source.strip():
            return row, {"ran": False, "tests": []}
        run = await _execute(source, _problem(task, visible_only=False))
        hidden = {c["label"] for c in task["tests"] if c["hidden"]}
        row["passed"] = run.tests_passed
        return row, {
            "ran": True, "timed_out": run.timed_out, "exit_code": run.exit_code,
            "stderr": run.stderr[:2000],
            "tests": [{**r.model_dump(), "hidden": r.label in hidden} for r in run.test_results],
        }

    pairs = await asyncio.gather(*(one(t) for t in tasks))
    return [row for row, _ in pairs], {t["id"]: d for t, (_, d) in zip(tasks, pairs, strict=True)}


def score(quiz: dict, coding: list[dict]) -> float:
    """0-100: quiz 40 % + coding 60 % (the mean pass ratio of the tasks with
    tests), renormalised when one part is empty; 0 when both are."""
    parts = []
    if quiz["total"]:
        parts.append((QUIZ_WEIGHT, quiz["correct"] / quiz["total"]))
    ratios = [c["passed"] / c["total"] for c in coding if c["total"]]
    if ratios:
        parts.append((CODING_WEIGHT, sum(ratios) / len(ratios)))
    if not parts:
        return 0.0
    weight = sum(w for w, _ in parts)
    return round(100 * sum(w * r for w, r in parts) / weight, 1)


# ── Run state ────────────────────────────────────────────────────────────────


def state_of(oa: dict | None) -> str:
    """not_started | running | submitted."""
    if not oa or not oa.get("started_at"):
        return NOT_STARTED
    return SUBMITTED if oa.get("submitted_at") else RUNNING


def overdue(oa: dict | None, at: float) -> bool:
    """A running test past its deadline and the grace period."""
    return state_of(oa) == RUNNING and at > float(oa["deadline"]) + GRACE_S


def require_oa(interview: Interview) -> InterviewSession:
    """The bound session, which must be an OA (409 otherwise)."""
    target = interview.active_session
    if target.type != "oa":
        raise HTTPException(status.HTTP_409_CONFLICT, detail={
            "code": "not_an_oa", "message": "This session is not an online assessment."})
    return target


def _require_running(oa: dict | None) -> None:
    state = state_of(oa)
    if state == NOT_STARTED:
        raise HTTPException(status.HTTP_409_CONFLICT, detail={
            "code": "oa_not_started", "message": "The test has not started yet."})
    if state == SUBMITTED:
        raise HTTPException(status.HTTP_409_CONFLICT, detail={
            "code": "oa_submitted", "message": "The test has already been submitted."})


async def _lock(db: AsyncSession, target: InterviewSession) -> InterviewSession:
    """Re-read the session row FOR UPDATE (a no-op on SQLite) so an autosave
    and a submit of one test never interleave; held until the caller commits."""
    stmt = (select(InterviewSession).where(InterviewSession.id == target.id)
            .with_for_update().execution_options(populate_existing=True))
    return (await db.execute(stmt)).scalar_one()


def _quiz_choices(items: dict, answers: dict) -> dict:
    """Validated quiz answers (422 on an unknown item or option)."""
    quiz = {q["id"]: q for q in items["quiz"]}
    out: dict = {}
    for item_id, choice in answers.items():
        question = quiz.get(item_id)
        if question is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"unknown quiz item {item_id}")
        if choice is not None and not 0 <= choice < len(question["options"]):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                f"option {choice} does not exist for {item_id}")
        out[item_id] = choice
    return out


def _task_ids(items: dict, code: dict) -> None:
    known = {t["id"] for t in items["tasks"]}
    unknown = [task_id for task_id in code if task_id not in known]
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"unknown task {unknown[0]}")


def _merged(oa: dict, answers: dict | None = None, code: dict | None = None) -> dict:
    """A NEW oa_state dict with the edits applied (JSONB is replaced, never mutated)."""
    merged_answers = dict(oa.get("answers") or {})
    for item_id, choice in (answers or {}).items():
        if choice is None:
            merged_answers.pop(item_id, None)
        else:
            merged_answers[item_id] = choice
    return {**oa, "answers": merged_answers, "code": {**(oa.get("code") or {}), **(code or {})}}


async def preview_items(db: AsyncSession, interview: Interview) -> dict:
    """The items a test would freeze if it started now (nothing is saved)."""
    target = interview.active_session
    snapshot = target.snapshot
    if snapshot is None:
        snapshot = await snapshot_service.build_snapshot(db, interview)
    return build_items(snapshot)


async def start(db: AsyncSession, interview: Interview) -> bool:
    """Freeze the content and start the clock; idempotent (False when the test
    had already started). 409 ``oa_empty`` when there is nothing to answer.
    The caller gates the candidate first and commits."""
    target = await _lock(db, interview.active_session)
    if state_of(target.oa_state) != NOT_STARTED:
        return False
    snapshot = target.snapshot
    if snapshot is None:
        snapshot = await snapshot_service.build_snapshot(db, interview)
    items = build_items(snapshot)
    if not items["quiz"] and not items["tasks"]:
        raise HTTPException(status.HTTP_409_CONFLICT, detail={
            "code": "oa_empty", "message": "This test has no questions yet. Please contact HR."})
    target.snapshot = snapshot
    at = now()
    minutes = total_minutes(target.structure)
    target.oa_state = {
        "started_at": at, "deadline": at + minutes * 60, "minutes": minutes,
        "answers": {}, "code": {}, "runs": {}, "submitted_at": None, "auto": False,
        "result": None, "graded": None,
    }
    target.status = InterviewStatus.IN_PROGRESS
    return True


async def save_answers(db: AsyncSession, interview: Interview, answers: dict) -> dict:
    """Merge quiz answers into the running test; returns every saved answer."""
    target = await _lock(db, interview.active_session)
    _require_running(target.oa_state)
    choices = _quiz_choices(build_items(target.snapshot), answers)
    target.oa_state = _merged(target.oa_state, answers=choices)
    return target.oa_state["answers"]


async def save_code(db: AsyncSession, interview: Interview, task_id: str, code: str,
                    *, count_run: bool = False) -> dict:
    """Save one task's source (autosave, or before a run); returns the task."""
    target = await _lock(db, interview.active_session)
    _require_running(target.oa_state)
    items = build_items(target.snapshot)
    _task_ids(items, {task_id: code})
    state = _merged(target.oa_state, code={task_id: code})
    if count_run:
        runs = dict(state.get("runs") or {})
        runs[task_id] = int(runs.get(task_id) or 0) + 1
        state["runs"] = runs
    target.oa_state = state
    return next(t for t in items["tasks"] if t["id"] == task_id)


async def run_visible(task: dict, code: str) -> dict:
    """The task's VISIBLE tests on ``code`` through the shared harness."""
    run = await _execute(code, _problem(task, visible_only=True))
    return run.model_dump()


async def submit(db: AsyncSession, interview: Interview, *, auto: bool,
                 answers: dict | None = None, code: dict | None = None) -> bool:
    """Grade on the server and lock the test; idempotent (False when it was
    already submitted). Late edits are merged first unless the test is past
    its grace period. Status → EVALUATING; the caller commits and then runs
    the post-session job (``finish_later``)."""
    target = await _lock(db, interview.active_session)
    oa = target.oa_state
    state = state_of(oa)
    if state == SUBMITTED:
        return False
    if state == NOT_STARTED:
        _require_running(oa)
    at = now()
    late = overdue(oa, at)
    if not late and (answers or code):
        items = build_items(target.snapshot)
        if code:
            _task_ids(items, code)
        oa = _merged(oa, answers=_quiz_choices(items, answers or {}), code=code)
    items = build_items(target.snapshot)
    quiz = grade_quiz(items["quiz"], oa.get("answers") or {})
    coding, graded = await grade_tasks(items["tasks"], oa.get("code") or {})
    target.oa_state = {
        **oa, "submitted_at": at, "auto": bool(auto or late), "graded": graded,
        "result": {"quiz": quiz, "coding": coding, "score": score(quiz, coding)},
    }
    target.status = InterviewStatus.EVALUATING
    return True


async def enforce_deadline(db: AsyncSession, interview: Interview) -> bool:
    """Auto-submit a test past its deadline + grace (True when it just did).
    Called first by every OA route; the caller commits when True. A session
    HR closed (canceled / failed) is left as HR left it."""
    target = interview.active_session
    if target.status in CLOSED or not overdue(target.oa_state, now()):
        return False
    return await submit(db, interview, auto=True)


# ── Views ────────────────────────────────────────────────────────────────────


def _review(items: dict, oa: dict) -> dict:
    """HR's per-question / per-task detail of an attempt."""
    answers = oa.get("answers") or {}
    graded = oa.get("graded") or {}
    code = oa.get("code") or {}
    runs = oa.get("runs") or {}
    return {
        "quiz": [{"id": q["id"], "chosen": answers.get(q["id"]), "answer": q["answer"],
                  "correct": answers.get(q["id"]) == q["answer"]} for q in items["quiz"]],
        "tasks": [{"id": t["id"], "title": t["title"], "code": code.get(t["id"]),
                   "runs": int(runs.get(t["id"]) or 0), **(graded.get(t["id"]) or {})}
                  for t in items["tasks"]],
    }


async def view(db: AsyncSession, interview: Interview, *, staff: bool) -> dict:
    """GET /sessions/{sid}/oa (§5.2). A candidate sees the items only once the
    test has started, never a key or a hidden test; HR sees everything plus
    a ``review`` of the attempt."""
    target = interview.active_session
    oa = target.oa_state or {}
    state = state_of(oa)
    if state == NOT_STARTED:
        items = await preview_items(db, interview)
    else:
        items = build_items(target.snapshot)
    if staff:
        shown = staff_items(items)
    elif state == NOT_STARTED:
        shown = {"quiz": [], "tasks": []}
    else:
        shown = candidate_items(items)
    out = {
        "session_id": str(target.id),
        "state": state,
        "status": target.status,
        "server_now": now(),
        "minutes": oa.get("minutes") or total_minutes(target.structure),
        "started_at": oa.get("started_at"),
        "deadline": oa.get("deadline"),
        "submitted_at": oa.get("submitted_at"),
        "auto": bool(oa.get("auto")),
        "grace_s": GRACE_S,
        "candidate_name": interview.candidate_name,
        "position": interview.position,
        "scheduled_at": target.scheduled_at.isoformat() if target.scheduled_at else None,
        "counts": {"quiz": len(items["quiz"]), "tasks": len(items["tasks"])},
        "items": shown,
        "answers": oa.get("answers") or {},
        "code": oa.get("code") or {},
    }
    if state == SUBMITTED:
        out["result"] = oa.get("result")
    if staff:
        out["review"] = _review(items, oa)
    return out


# ── After the submit ─────────────────────────────────────────────────────────

# Strong references to the post-session jobs in flight (the loop keeps only
# weak ones; same pattern as the interviews package's _evaluate_tasks).
_finish_tasks: set[asyncio.Task] = set()


async def _finish(session_id: uuid.UUID) -> None:
    try:
        await post_session.run(session_id)
    except Exception:
        logger.exception("post-session job failed for OA session %s", session_id)


def finish_later(session_id: uuid.UUID) -> None:
    """Run ``post_session.run`` (AI report v2 → COMPLETED) in the background.
    Independent of the HTTP response, so a route that answers with an error
    after an auto-submit still finishes the session."""
    task = asyncio.create_task(_finish(session_id))
    _finish_tasks.add(task)
    task.add_done_callback(_finish_tasks.discard)
