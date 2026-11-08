"""Coding-assignment routes: run candidate code, the in-editor coding
assistant, assignment generation, and submission."""

import asyncio
import json
import os
import subprocess
import tempfile
import time
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CANDIDATE_OR_STAFF, STAFF_ONLY
from app.api.interviews._shared import (
    _ch_system_event,
    _ch_testcase,
    _get_or_404,
)
from app.common.enums import InterviewStatus
from app.databases.session import get_session
from app.schemas.assignment import (
    Assignment,
    AssignmentType,
    CodingAssistantRequest,
    GenerateAssignmentRequest,
    SubmitAssignmentRequest,
)
from app.schemas.interview import (
    CodeAssistRequest,
    CodeAssistResponse,
    RunCodeRequest,
    RunCodeResponse,
    SetAssistantRequest,
    TestResult,
)
from app.services import (
    activity_log_service,
    assignment_agent,
    candidate_view,
    clickhouse_log_service,
    coding_assistant_service,
    conversation_log_service,
    livekit_service,
    orchestrator_client,
    problem_service,
)

router = APIRouter(prefix="/interviews", tags=["interviews"])


@router.post(
    "/{interview_id}/run-code",
    dependencies=[CANDIDATE_OR_STAFF],
    response_model=RunCodeResponse,
    summary="Execute candidate Python code (MVP: subprocess with 10s timeout)",
)
async def run_code(
    request: Request,
    interview_id: UUID,
    req: RunCodeRequest,
    session: AsyncSession = Depends(get_session),
) -> RunCodeResponse:
    interview = await _get_or_404(session, interview_id)

    if req.language != "python":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only Python is supported in MVP",
        )

    # Multi-problem mode: 409 for a stale / already-submitted problem (B3b).
    index = problem_service.resolve_index(interview, req.problem_index)
    problem = problem_service.current_problem(interview)

    loop = asyncio.get_event_loop()
    started = time.perf_counter()
    result = await loop.run_in_executor(None, _execute_python, req.code, problem)
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    # ClickHouse: total code-run runtime + per-test-case results (non-fatal).
    submission_id = uuid4()

    def _log_run_to_clickhouse() -> None:
        clickhouse_log_service.log_system_event(
            "code_run",
            f"Code executed in {elapsed_ms}ms",
            interview_id=interview_id,
            duration_ms=elapsed_ms,
            event_data={
                "language": req.language,
                "tests_passed": result.tests_passed,
                "tests_total": result.tests_total,
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
            },
        )
        for tr in result.test_results:
            clickhouse_log_service.log_testcase_execution(
                interview_id,
                submission_id,
                testcase_id=tr.label,
                language=req.language,
                input="",
                expected_output=tr.expected,
                actual_output=tr.got,
                status="passed" if tr.passed else "failed",
                execution_time_ms=0,
                error_message="" if tr.passed else tr.got,
            )

    await loop.run_in_executor(None, _log_run_to_clickhouse)

    # Persist run result so agent MCP tools can read it.
    interview.last_run_result = {
        "stdout": result.stdout,
        "stderr": result.stderr,
        "exit_code": result.exit_code,
        "timed_out": result.timed_out,
        "tests_passed": result.tests_passed,
        "tests_total": result.tests_total,
        "test_results": [r.model_dump() for r in result.test_results],
    }

    await activity_log_service.log(
        session,
        "code_executed",
        interview_id=interview_id,
        actor_type="candidate",
        event_data={
            "language": req.language,
            "code_length": len(req.code),
            "exit_code": result.exit_code,
            "timed_out": result.timed_out,
            "tests_passed": result.tests_passed,
            "tests_total": result.tests_total,
        },
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()

    # Per-test-case results into ClickHouse (interview_id stands in as the
    # submission id until a CodingSubmission record is persisted).
    for r in result.test_results:
        _ch_testcase(
            interview_id=interview_id,
            submission_id=interview_id,
            testcase_id=r.label,
            language=req.language,
            input="",
            expected_output=r.expected,
            actual_output=r.got,
            status="passed" if r.passed else "failed",
        )

    # B2: tell the Orchestrator how the run went (background, never blocks).
    orchestrator_client.forward_event(
        interview, orchestrator_client.code_run_event(result.model_dump(), index)
    )
    return result


# Marks the harness's result line in stdout (stripped before returning).
_TEST_SENTINEL = "__VOXHIRE_TEST_RESULTS__"


def _gradable(problem: dict | None) -> bool:
    """A DSA problem with test cases and a safe function name can be graded."""
    if not problem or problem.get("mode") == "project":
        return False
    fn = problem.get("function_name") or ""
    return bool(problem.get("test_cases")) and fn.isidentifier()


def _harness(problem: dict) -> str:
    """Python appended after the candidate's code: call ``function_name`` on
    every test case and print the results as one JSON line.

    ``function_name`` comes from the LLM, so it is only spliced in after
    ``_gradable`` checked it is a bare identifier; the test data travels as a
    JSON string literal, never as code.
    """
    cases = json.dumps(
        [
            [str(tc.get("label", f"Test {n + 1}")), tc.get("inputs", []), tc.get("expected")]
            for n, tc in enumerate(problem.get("test_cases") or [])
        ]
    )
    fn = problem["function_name"]
    return f"""

import json as _vx_json
_vx_results = []
for _vx_label, _vx_inputs, _vx_expected in _vx_json.loads({cases!r}):
    try:
        _vx_got = {fn}(*_vx_inputs)
        _vx_ok = _vx_got == _vx_expected or (
            isinstance(_vx_got, tuple) and list(_vx_got) == _vx_expected
        )
        _vx_results.append([_vx_label, bool(_vx_ok), repr(_vx_expected), repr(_vx_got), repr(_vx_inputs)])
    except Exception as _vx_e:
        _vx_results.append([_vx_label, False, repr(_vx_expected), type(_vx_e).__name__ + ": " + str(_vx_e), repr(_vx_inputs)])
print()
print({_TEST_SENTINEL!r} + _vx_json.dumps(_vx_results))
"""


def _split_results(stdout: str) -> tuple[str, list[TestResult] | None]:
    """Strip the harness line from stdout and parse it (None = never printed)."""
    lines = stdout.split("\n")
    for k in range(len(lines) - 1, -1, -1):
        if lines[k].startswith(_TEST_SENTINEL):
            try:
                rows = json.loads(lines[k][len(_TEST_SENTINEL):])
            except ValueError:
                return stdout, None
            kept = lines[:k]
            if kept and kept[-1] == "":
                kept = kept[:-1]  # the blank line the harness printed first
            results = [
                TestResult(label=r[0], passed=r[1], expected=r[2], got=r[3], input=r[4])
                for r in rows
            ]
            return "\n".join(kept + lines[k + 1:]), results
    return stdout, None


def _execute_python(code: str, problem: dict | None = None) -> RunCodeResponse:
    """Run candidate Python code (MVP: subprocess, 10s timeout).

    A gradable DSA problem (``test_cases`` + ``function_name``, issue #3)
    also runs every test case and returns ``test_results`` / ``tests_passed``
    / ``tests_total`` — the code_run the Orchestrator and the editor's
    "x / y passed" line read. Anything else just runs the code and returns
    stdout/stderr, as before. If the candidate's code dies before the tests
    run, every test counts as failed.
    """
    gradable = _gradable(problem)
    source = code + (_harness(problem) if gradable else "")
    with tempfile.NamedTemporaryFile(
        suffix=".py", mode="w", delete=False, encoding="utf-8"
    ) as f:
        f.write(source)
        tmp_path = f.name

    try:
        proc = subprocess.run(
            ["python3", tmp_path],
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,  # a stray input() must not hang the run
        )
        stdout = proc.stdout
        results: list[TestResult] = []
        total = 0
        if gradable:
            total = len(problem.get("test_cases") or [])
            stdout, parsed = _split_results(stdout)
            results = parsed or []
        return RunCodeResponse(
            stdout=stdout[:10_000],
            stderr=proc.stderr[:10_000],
            exit_code=proc.returncode,
            test_results=results,
            tests_passed=sum(1 for r in results if r.passed),
            tests_total=total,
        )
    except subprocess.TimeoutExpired:
        return RunCodeResponse(
            stdout="",
            stderr="Execution timed out (10s limit).",
            exit_code=1,
            timed_out=True,
            tests_total=len(problem.get("test_cases") or []) if gradable else 0,
        )
    finally:
        os.unlink(tmp_path)


@router.post(
    "/{interview_id}/code-assist",
    dependencies=[CANDIDATE_OR_STAFF],
    response_model=CodeAssistResponse,
    summary="Ask the in-editor coding assistant (candidate-facing AI chat)",
)
async def code_assist(
    request: Request,
    interview_id: UUID,
    req: CodeAssistRequest,
    session: AsyncSession = Depends(get_session),
) -> CodeAssistResponse:
    interview = await _get_or_404(session, interview_id)
    if not interview.assistant_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The coding assistant is disabled for this interview.",
        )

    started = time.perf_counter()
    try:
        data = await coding_assistant_service.get_assistant_reply(
            interview, req.messages, req.code, req.language
        )
    except Exception as exc:  # noqa: BLE001 - any failure surfaces as 502
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Coding assistant unavailable: {exc}",
        ) from exc
    latency_ms = int((time.perf_counter() - started) * 1000)

    reply = data.get("reply", "")
    # Log the exchange (question + reply + prompt + tokens) to Postgres so HR
    # can review how the candidate used the chatbot.
    last_question = next(
        (m.content for m in reversed(req.messages) if m.role == "user"), ""
    )
    await conversation_log_service.log_assistant_exchange(
        session,
        interview_id,
        question=last_question,
        reply=reply,
        ai_prompt=data.get("prompt"),
        model=data.get("model"),
        tokens_input=int(data.get("tokens_input", 0) or 0),
        tokens_output=int(data.get("tokens_output", 0) or 0),
        latency_ms=latency_ms,
    )

    await activity_log_service.log(
        session,
        "code_assist_requested",
        interview_id=interview_id,
        actor_type="candidate",
        event_data={
            "message_count": len(req.messages),
            "tokens_input": int(data.get("tokens_input", 0) or 0),
            "tokens_output": int(data.get("tokens_output", 0) or 0),
        },
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()
    return CodeAssistResponse(reply=reply)


@router.post(
    "/{interview_id}/set-assistant",
    dependencies=[STAFF_ONLY],
    summary="Enable/disable the candidate's coding assistant (called by the agent)",
)
async def set_assistant(
    interview_id: UUID,
    req: SetAssistantRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    interview.assistant_enabled = req.enabled
    await session.commit()

    # Push the new state to the candidate's browser in real time.
    if interview.room_name:
        try:
            await livekit_service.send_room_data(
                interview.room_name,
                {"type": "ui:assistant_toggle", "enabled": req.enabled},
            )
        except Exception:
            pass  # LiveKit unavailable — frontend reconciles on next load

    return {"ok": True, "assistant_enabled": req.enabled}


@router.post(
    "/{interview_id}/generate-assignment",
    dependencies=[STAFF_ONLY],
    response_model=Assignment,
    summary="Generate a coding/cognitive assignment (Code Assignment Agent)",
)
async def generate_assignment(
    request: Request,
    interview_id: UUID,
    req: GenerateAssignmentRequest | None = None,
    session: AsyncSession = Depends(get_session),
) -> Assignment:
    interview = await _get_or_404(session, interview_id)
    if interview.status != InterviewStatus.DRAFT:
        # The test HR approved is the one the candidate gets: once approved,
        # no regenerate (by anyone, mid-session included) may replace it.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The assignment is locked once the interview is approved",
        )
    if not assignment_agent.test_enabled(interview):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This interview has no test (switched off on the create form)",
        )
    overrides = req or GenerateAssignmentRequest()

    assignment = await assignment_agent.generate_assignment(
        interview,
        track=overrides.track,
        coding_mode=overrides.coding_mode,
        level=overrides.level,
    )

    interview.assignment = assignment.model_dump(mode="json")
    # A freshly generated assignment starts clean: drop any prior in-progress
    # work / result and unlock the editor.
    interview.current_code = None
    interview.sandbox_files = None
    interview.cognitive_answers = None
    interview.assignment_result = None
    interview.assignment_finished = False
    # ...and no problem is open until the Orchestrator sends ui:problem.
    interview.current_problem_index = None
    interview.problem_deadline = None
    if assignment.type == AssignmentType.coding and assignment.coding:
        interview.coding_assistant_enabled = assignment.coding.ai_assistant_enabled

    coding_mode = assignment.coding.mode.value if assignment.coding else None
    await activity_log_service.log(
        session,
        "assignment_generated",
        interview_id=interview.id,
        actor_type="system",
        event_data={
            "type": assignment.type.value,
            "source": assignment.source,
            "coding_mode": coding_mode,
        },
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()

    _ch_system_event(
        event_type="assignment_generated",
        message=f"Assignment generated ({assignment.type.value})",
        interview_id=interview.id,
        event_data={"type": assignment.type.value, "coding_mode": coding_mode},
    )

    # Push to the candidate's room so the UI switches to the assignment view.
    if interview.room_name:
        try:
            await livekit_service.send_room_data(
                interview.room_name,
                {
                    "type": "ui:switch_mode",
                    "mode": "code",
                    "finished": False,
                    "assignment": assignment.model_dump(mode="json"),
                },
            )
        except Exception:
            pass  # LiveKit unavailable — frontend stays in current mode

    return assignment


@router.get(
    "/{interview_id}/coding-assistant",
    dependencies=[CANDIDATE_OR_STAFF],
    summary="Get whether the AI coding assistant is enabled for this interview",
)
async def get_coding_assistant(
    interview_id: UUID, session: AsyncSession = Depends(get_session)
) -> dict:
    interview = await _get_or_404(session, interview_id)
    return {
        "interview_id": str(interview_id),
        "enabled": bool(interview.coding_assistant_enabled),
    }


@router.post(
    "/{interview_id}/coding-assistant",
    dependencies=[STAFF_ONLY],
    summary="Enable/disable the in-machine AI coding assistant (MCP tool target)",
)
async def set_coding_assistant(
    request: Request,
    interview_id: UUID,
    req: CodingAssistantRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    interview.coding_assistant_enabled = req.enabled

    await activity_log_service.log(
        session,
        "coding_assistant_toggled",
        interview_id=interview.id,
        actor_type="agent",
        event_data={"enabled": req.enabled},
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()

    _ch_system_event(
        event_type="coding_assistant_toggled",
        message=f"Coding assistant {'enabled' if req.enabled else 'disabled'}",
        interview_id=interview.id,
        event_data={"enabled": req.enabled},
    )

    if interview.room_name:
        try:
            await livekit_service.send_room_data(
                interview.room_name,
                {"type": "ui:coding_assistant", "enabled": req.enabled},
            )
        except Exception:
            pass

    return {"interview_id": str(interview_id), "enabled": req.enabled, "applied": True}


@router.post(
    "/{interview_id}/submit-assignment",
    dependencies=[CANDIDATE_OR_STAFF],
    summary="Submit the candidate's assignment answers (coding code or cognitive answers)",
)
async def submit_assignment(
    request: Request,
    interview_id: UUID,
    req: SubmitAssignmentRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)

    if req.type != "cognitive" and problem_service.is_multi(interview):
        return await _submit_problem(request, interview, req, session)

    if req.type == "cognitive":
        questions = (
            ((interview.assignment or {}).get("cognitive") or {}).get("questions") or []
        )
        answers = req.answers or []
        correct = sum(
            1
            for i, q in enumerate(questions)
            if i < len(answers) and answers[i] == q.get("answer")
        )
        total = len(questions)
        result = {
            "type": "cognitive",
            "answers": answers,
            "correct": correct,
            "total": total,
            "score": round(correct / total, 4) if total else 0.0,
        }
    elif req.type == "sandbox":
        result = {
            "type": "sandbox",
            "files": req.files or interview.sandbox_files or {},
        }
    else:
        result = {
            "type": "coding",
            "code": req.code,
            "language": req.language,
            "last_run_result": interview.last_run_result,
        }

    interview.assignment_result = result
    # Lock the assignment: the editor becomes read-only and the agent must not
    # reopen it for editing once the candidate has submitted.
    interview.assignment_finished = True

    await activity_log_service.log(
        session,
        "assignment_submitted",
        interview_id=interview.id,
        actor_type="candidate",
        event_data={"type": req.type, "score": result.get("score")},
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()

    _ch_system_event(
        event_type="assignment_submitted",
        message=f"Assignment submitted ({req.type})",
        interview_id=interview.id,
        event_data={"type": req.type, "score": result.get("score")},
    )

    # B2: the candidate submitted the part they were on (quiz or code).
    orchestrator_client.forward_event(interview, {"type": "part_submitted"})
    response = {"ok": True, **result}
    if req.type == "cognitive":
        # The candidate view withholds the MCQ key until now; hand it back
        # with the submission so the review screen can mark each answer.
        response["answer_key"] = candidate_view.answer_key(interview.assignment)
    return response


async def _submit_problem(
    request: Request,
    interview,
    req: SubmitAssignmentRequest,
    session: AsyncSession,
) -> dict:
    """"Nộp bài này" in multi-problem mode (B3c, issue #2).

    Locks only THIS problem (later problems stay editable); the whole
    assignment locks after the last one. The next problem starts when the
    Orchestrator sends ui:problem — not here (after a submit the agent first
    asks one question about the solution).
    """
    index = problem_service.resolve_index(interview, req.problem_index)
    if req.type == "sandbox":
        files = req.files or interview.sandbox_files or {}
        result = problem_service.record_submission(
            interview, index, kind="sandbox", files=files, language=req.language
        )
    else:
        code = req.code if req.code is not None else interview.current_code
        result = problem_service.record_submission(
            interview, index, kind="coding", code=code, language=req.language
        )

    await activity_log_service.log(
        session,
        "assignment_submitted",
        interview_id=interview.id,
        actor_type="candidate",
        event_data={"type": req.type, "problem_index": index},
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()

    _ch_system_event(
        event_type="assignment_submitted",
        message=f"Problem {index + 1} submitted ({req.type})",
        interview_id=interview.id,
        event_data={"type": req.type, "problem_index": index},
    )

    orchestrator_client.forward_event(
        interview, orchestrator_client.with_index({"type": "part_submitted"}, index)
    )
    return {
        "ok": True,
        "problem_index": index,
        "finished": bool(interview.assignment_finished),
        **result,
    }
