"""Inspector coding context for a multi-problem assignment (D2, issue #2).

The backend mirrors only the LATEST submission at the top level of
assignment_result; every problem's work lives in ``problems``. The
get_coding_context tool must show all of it, and stay byte-identical for a
single-problem session.
"""

import asyncio

from app.agents.inspector.agent import _summarize_integrity
from app.agents.inspector.domain.tools import make_inspector_tools
from app.schemas.evaluation import EvaluationRequest


def _coding_context(req: EvaluationRequest) -> str:
    tools, _ = make_inspector_tools(req, _summarize_integrity([]), None)
    tool = [t for t in tools if t.name == "get_coding_context"][0]
    return asyncio.run(tool.invoke(skip_parsing=True))


def _p(title, mode="dsa"):
    return {"mode": mode, "title": title, "difficulty": "easy", "statement": f"Do {title}."}


def test_every_problem_and_every_submission_is_shown():
    req = EvaluationRequest(
        interview_id="iv-1",
        candidate_name="Nguyen Test",
        position="Backend Intern",
        assignment={"type": "coding", "summary": "2 problems",
                    "coding": _p("Two Sum"), "problems": [_p("Two Sum"), _p("Parens")]},
        assignment_result={
            "type": "coding",
            "code": "def is_valid(s): ...",
            "problems": [
                {"code": "def two_sum(n, t): ...", "auto_submitted": True,
                 "last_run_result": {"tests_passed": 1, "tests_total": 3, "exit_code": 0}},
                {"code": "def is_valid(s): ...", "auto_submitted": False},
            ],
        },
    )
    out = _coding_context(req)
    assert "PROBLEM 1/2: Two Sum" in out
    assert "PROBLEM 2/2: Parens" in out
    assert "CANDIDATE WORK — PROBLEM 1/2 (auto-submitted when its time ran out)" in out
    assert "def two_sum(n, t): ..." in out
    assert "PROBLEM 1 LAST RUN: tests 1/3" in out
    assert "CANDIDATE WORK — PROBLEM 2/2:" in out
    # The top-level mirror is not printed a second time.
    assert "CANDIDATE CODE:" not in out


def test_unsubmitted_problem_and_project_files():
    req = EvaluationRequest(
        interview_id="iv-1",
        candidate_name="Nguyen Test",
        position="Frontend Intern",
        assignment={"type": "coding", "summary": "s",
                    "problems": [_p("Todo", "project"), _p("Clock", "project")]},
        assignment_result={
            "type": "sandbox",
            "problems": [{"files": {"App.js": "export default 1", "a.css": "x{}"}}, None],
        },
    )
    out = _coding_context(req)
    assert "// file: App.js\nexport default 1" in out
    assert out.index("// file: App.js") < out.index("// file: a.css")
    assert "CANDIDATE WORK — PROBLEM 2/2: not submitted" in out


def test_single_problem_output_is_unchanged():
    req = EvaluationRequest(
        interview_id="iv-1",
        candidate_name="Nguyen Test",
        position="Backend Engineer",
        assignment={"type": "coding", "summary": "s", "coding": _p("Two Sum")},
        assignment_result={"type": "coding", "code": "print(1)"},
    )
    out = _coding_context(req)
    assert "PROBLEM: Two Sum" in out
    assert "CANDIDATE CODE:\nprint(1)" in out
    assert "CANDIDATE WORK" not in out
