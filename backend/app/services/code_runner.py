"""Run candidate Python code against a problem's test cases (MVP sandbox).

Moved unchanged out of ``app/api/interviews/assignment.py`` (SOW-13 oa
slice) so the live room's run-code route and the OA test page share ONE
harness: a subprocess with a 10 s timeout, the test cases appended as a JSON
literal, results read back from a sentinel line on stdout.

A problem is ``{function_name, test_cases: [{label?, inputs, expected}]}``
(the Code Assignment Agent's ``CodingChallenge`` shape; ``mode == "project"``
is never graded).
"""

import json
import os
import subprocess
import tempfile

from app.schemas.interview import RunCodeResponse, TestResult

# Marks the harness's result line in stdout (stripped before returning).
TEST_SENTINEL = "__VOXHIRE_TEST_RESULTS__"


def gradable(problem: dict | None) -> bool:
    """A DSA problem with test cases and a safe function name can be graded."""
    if not problem or problem.get("mode") == "project":
        return False
    fn = problem.get("function_name") or ""
    return bool(problem.get("test_cases")) and fn.isidentifier()


def harness(problem: dict) -> str:
    """Python appended after the candidate's code: call ``function_name`` on
    every test case and print the results as one JSON line.

    ``function_name`` comes from the LLM, so it is only spliced in after
    ``gradable`` checked it is a bare identifier; the test data travels as a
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
print({TEST_SENTINEL!r} + _vx_json.dumps(_vx_results))
"""


def split_results(stdout: str) -> tuple[str, list[TestResult] | None]:
    """Strip the harness line from stdout and parse it (None = never printed)."""
    lines = stdout.split("\n")
    for k in range(len(lines) - 1, -1, -1):
        if lines[k].startswith(TEST_SENTINEL):
            try:
                rows = json.loads(lines[k][len(TEST_SENTINEL):])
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


def execute_python(code: str, problem: dict | None = None) -> RunCodeResponse:
    """Run candidate Python code (MVP: subprocess, 10s timeout).

    A gradable DSA problem (``test_cases`` + ``function_name``, issue #3)
    also runs every test case and returns ``test_results`` / ``tests_passed``
    / ``tests_total`` — the code_run the Orchestrator and the editor's
    "x / y passed" line read. Anything else just runs the code and returns
    stdout/stderr, as before. If the candidate's code dies before the tests
    run, every test counts as failed.
    """
    is_gradable = gradable(problem)
    source = code + (harness(problem) if is_gradable else "")
    with tempfile.NamedTemporaryFile(
        suffix=".py", mode="w", delete=False, encoding="utf-8"
    ) as f:
        f.write(source)
        tmp_path = f.name

    try:
        proc = subprocess.run(
            ["python3", tmp_path],
            check=False,  # the exit code is part of the result
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,  # a stray input() must not hang the run
        )
        stdout = proc.stdout
        results: list[TestResult] = []
        total = 0
        if is_gradable:
            total = len(problem.get("test_cases") or [])
            stdout, parsed = split_results(stdout)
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
            tests_total=len(problem.get("test_cases") or []) if is_gradable else 0,
        )
    finally:
        os.unlink(tmp_path)
