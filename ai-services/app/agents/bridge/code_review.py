"""The team backend's OA code review (#78), from the Inspector.

The backend scores an online assessment itself (its code runner's weighted tests) and keeps that score. After the OA
report is written it sends each coding task's final code with its test result here; the Inspector's review step
(``domain.code_review``, the same one the Orchestrator's grader runs) writes one short, grounded review per task with
code. Nothing comes back that could change a score: only ``reviews`` (approach, quality, likely failure cause and
snippets checked against that task's code).

``None`` (the route answers 204) means there is nothing to review: no task with code, ``ORCH_CODE_REVIEW`` off, or the
mock LLM provider. A task whose review failed is left out; logs carry counts and error types only, never code.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any

from pydantic import BaseModel, Field

from app.agents.inspector.domain.code_review import CODE_REVIEW_PROMPT_VERSION, CodeReviewTask, review_code
from app.orchestrator.adapters.live import inspector as live_inspector
from app.orchestrator.config import code_review_enabled

logger = logging.getLogger(__name__)

_SESSION_ID = "bridge-code-review"  # the call-log interview id when the body carries no ``session_id``
# Every review call ends this long after the route submitted the job (queue time included), below the route's own
# timeout (``CODE_REVIEW_TIMEOUT_S`` in the router, 110 s) and the backend's (120 s).
REVIEW_DEADLINE_S = 100.0


class CodeReviewProblem(BaseModel):
    """One OA coding task as the backend graded it (``oa_state.result.coding[]`` plus the statement)."""

    task_id: str = Field(min_length=1, max_length=200)
    title: str = Field("", max_length=300)
    language: str | None = Field(None, max_length=40)
    statement: str = Field("", max_length=20000)
    code: str = Field("", max_length=100000)
    passed: int | None = Field(None, ge=0)
    total: int | None = Field(None, ge=0)
    ratio: float | None = Field(None, ge=0, le=1)
    compiled: bool | None = None
    compile_error: str | None = Field(None, max_length=4000)
    pending: bool = False  # the runner has not graded it yet: no result
    error: str | None = Field(None, max_length=500)  # the runner refused it (language unavailable...)


class CodeReviewIn(BaseModel):
    session_id: str | None = Field(None, max_length=100)
    language: str = Field("vi", max_length=20)
    problems: list[CodeReviewProblem] = Field(default_factory=list, max_length=20)


def _judge(p: CodeReviewProblem) -> dict[str, Any] | None:
    """The test result the reviewer reads: None when the runner has not graded the task."""
    if p.pending:
        return None
    if p.error:
        return {"status": "judge_error"}
    return {"status": "ok", "score": None if p.ratio is None else round(100 * p.ratio), "passed": p.passed,
            "total": p.total, "compiled": p.compiled, "compile_error": (p.compile_error or None)}


def tasks_from_body(body: CodeReviewIn) -> list[CodeReviewTask]:
    """One review task per problem with non-blank code, in the backend's order."""
    return [CodeReviewTask(problem_id=p.task_id, title=p.title, code=p.code, language=p.language,
                           statement=p.statement, judge=_judge(p))
            for p in body.problems if p.code.strip()]


def review_team_oa(body: CodeReviewIn, *, llm: Any = None, submitted_at: float | None = None) -> dict[str, Any] | None:
    """``{"prompt_version", "reviews": [{"task_id", "approach", "quality", "failure_cause", "snippets"}]}`` for the
    tasks of ``body`` that have code, or None (see the module docstring). Blocking: the route runs it in a worker
    thread. ``submitted_at`` is the route's ``time.monotonic()`` at submit; ``llm`` is for tests. A bad
    ``ORCH_CODE_REVIEW`` value raises (the route answers 503)."""
    if not code_review_enabled(os.environ):
        return None
    tasks = tasks_from_body(body)
    if not tasks:
        return None
    if live_inspector.get_agent_runner("inspector") is not None:
        return None  # LLM_PROVIDER=mock: no paid call from a mock stack, as /evaluate
    if llm is None:
        from app.agents.bridge.evaluate import _client  # the inspector client with its capped call limit

        llm = _client()
    start = submitted_at if submitted_at is not None else time.monotonic()
    reviews = review_code(llm, tasks, language=body.language, interview_id=body.session_id or _SESSION_ID,
                          deadline_at=start + REVIEW_DEADLINE_S)
    return {"prompt_version": CODE_REVIEW_PROMPT_VERSION,
            "reviews": [{"task_id": r.problem_id, **r.model_dump(mode="json", exclude={"problem_id"})}
                        for r in reviews]}
