"""Multi-problem assignment state (D2: B3b–B3d, B5 — issue #2).

An intern/junior session works through ``assignment.problems[]`` one problem
at a time; the Orchestrator decides when each one starts and the voice
worker relays that as ``ui-command ui:problem`` — the single source of truth
for ``current_problem_index`` (hop-dong-api.md §5).

Two modes, decided by ``current_problem_index``:

* ``None`` — legacy single-problem session (every English session, or a vi
  session before its first ``ui:problem``): ``problem_index`` on the code
  APIs is ignored and nothing here changes their behavior.
* an ``int`` — multi-problem mode: a code API call must target the current
  problem (409 otherwise) and a submitted problem is read-only (409).

Pure functions over the ORM row. JSONB columns are not mutation-tracked, so
every update REASSIGNS a fresh dict/list instead of mutating in place.
"""

from datetime import datetime, timezone

from fastapi import HTTPException, status

from app.models.interview import Interview


def problems_of(interview: Interview) -> list[dict]:
    """The persisted problem list (empty for single-problem / cognitive)."""
    return list(((interview.assignment or {}).get("problems")) or [])


def is_multi(interview: Interview) -> bool:
    return interview.current_problem_index is not None


def _results(interview: Interview) -> list[dict | None]:
    """Per-problem results, padded to the problem count (None = not yet submitted)."""
    stored = list(((interview.assignment_result or {}).get("problems")) or [])
    want = max(len(problems_of(interview)), len(stored))
    return stored + [None] * (want - len(stored))


def resolve_index(interview: Interview, requested: int | None) -> int | None:
    """The problem a code API call targets, or None in legacy mode.

    Multi-problem mode: a missing ``problem_index`` means the current problem;
    a different one is a 409 (the frontend is on a stale problem), and so is
    the current problem once it has been submitted (locked, B3c).
    """
    if not is_multi(interview):
        return None
    current = interview.current_problem_index
    if requested is not None and requested != current:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"problem_index {requested} is not the current problem ({current})",
        )
    results = _results(interview)
    if current < len(results) and results[current] is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"problem {current} is already submitted (read-only)",
        )
    return current


def current_problem(interview: Interview) -> dict | None:
    """The problem being worked on: problems[current] in multi mode, else
    assignment.coding (legacy)."""
    asg = interview.assignment or {}
    if is_multi(interview):
        problems = problems_of(interview)
        idx = interview.current_problem_index
        return problems[idx] if 0 <= idx < len(problems) else None
    return asg.get("coding")


def _entry(interview: Interview, *, code: str | None, files: dict | None,
           language: str, auto: bool) -> dict:
    entry: dict = {
        "language": language,
        "last_run_result": interview.last_run_result,
        "submitted_at": datetime.now(timezone.utc).timestamp(),
        "auto_submitted": auto,
    }
    if files is not None:
        entry["files"] = files
    else:
        entry["code"] = code
    return entry


def record_submission(
    interview: Interview,
    index: int,
    *,
    kind: str,
    code: str | None = None,
    files: dict | None = None,
    language: str = "python",
    auto: bool = False,
) -> dict:
    """Store problem ``index``'s result and return the new assignment_result.

    The top-level ``code`` / ``files`` / ``language`` / ``last_run_result``
    mirror the LATEST submission, so single-problem readers (the Inspector's
    candidate-code section) keep working; ``problems`` carries every one.
    The whole assignment locks only after the LAST problem (B3c).
    """
    results = _results(interview)
    entry = _entry(interview, code=code, files=files, language=language, auto=auto)
    if index >= len(results):
        results += [None] * (index + 1 - len(results))
    results[index] = entry
    result = {"type": kind, "problems": results, **{
        k: v for k, v in entry.items() if k in ("code", "files", "language", "last_run_result")
    }}
    interview.assignment_result = result
    if index >= len(problems_of(interview)) - 1:
        interview.assignment_finished = True
    return result


def apply_ui_problem(interview: Interview, index: int, deadline: float | None) -> None:
    """Move to problem ``index`` (ui-command ui:problem, B3b/B3d).

    * Leaving an unsubmitted problem records it as auto-submitted with the
      last synced code/files (the FSM auto-submits on its deadline from the
      latest code_snapshot; this keeps the backend's copy in step).
    * A NEW problem starts from a clean draft; the same index again (rejoin
      mid-problem) keeps the candidate's work.
    * The assistant flag follows the problem (PROJECT → on, DSA → off).
    """
    problems = problems_of(interview)
    prev = interview.current_problem_index
    if prev is not None and prev != index:
        results = _results(interview)
        if prev < len(results) and results[prev] is None:
            prev_problem = problems[prev] if prev < len(problems) else {}
            is_project = (prev_problem or {}).get("mode") == "project"
            record_submission(
                interview,
                prev,
                kind="sandbox" if is_project else "coding",
                code=None if is_project else interview.current_code,
                files=(interview.sandbox_files or {}) if is_project else None,
                auto=True,
            )
            # Not the last problem → recording it must not lock the set.
            interview.assignment_finished = prev >= len(problems) - 1
    if prev != index:
        interview.current_code = None
        interview.sandbox_files = None
        interview.last_run_result = None
    interview.current_problem_index = index
    interview.problem_deadline = deadline
    if 0 <= index < len(problems):
        enabled = bool(problems[index].get("ai_assistant_enabled", False))
        interview.assistant_enabled = enabled
        interview.coding_assistant_enabled = enabled
