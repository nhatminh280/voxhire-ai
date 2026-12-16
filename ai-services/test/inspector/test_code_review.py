"""OA code review (#78): the quote guard on code, the review shape, and the per-problem calls with a fake LLM."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from app.agents.inspector.domain import code_review as cr
from app.agents.inspector.domain.code_review import (
    CodeReviewSheet,
    CodeReviewTask,
    build_messages,
    build_review,
    review_code,
    snippet_in_code,
    tasks_from_evidence,
)
from app.contracts import EvidenceCoding, EvidenceJob, EvidenceJudge, EvidenceJudgeGroup, SessionEvidence
from app.llm.errors import LlmTransportError

CODE = """def solve(n):
    dp = [0] * (n + 1)
    for i in range(1, n):
        dp[i] = dp[i - 1] + i
    return dp[n]
"""


class FakeLlm:
    """Stands in for LlmClient: one sheet (or error) per problem title, every call recorded."""

    def __init__(self, sheets=None, errors=None, timeout_s: float = 180.0) -> None:
        self.sheets = sheets or {}
        self.errors = errors or {}
        self.calls: list[dict] = []
        self.settings = SimpleNamespace(for_agent=lambda agent: SimpleNamespace(model="m", timeout_s=timeout_s))

    def call_with_record(self, agent, messages, result_type, *, interview_id=None, timeout_s=None):
        title = json.loads(messages[1]["content"])["problem"]["title"]
        self.calls.append({"agent": agent, "messages": messages, "interview_id": interview_id,
                           "timeout_s": timeout_s, "result_type": result_type, "title": title})
        if title in self.errors:
            raise self.errors[title]
        return self.sheets.get(title, CodeReviewSheet(approach="a", quality="q")), None


def task(title="P1", code=CODE, judge=None, **kw) -> CodeReviewTask:
    return CodeReviewTask(problem_id=kw.pop("problem_id", title.lower()), title=title, code=code,
                          language="python", judge=judge if judge is not None else {"status": "ok", "score": 60,
                                                                                    "passed": 3, "total": 5}, **kw)


# --- the quote guard on code -------------------------------------------------


def test_a_verbatim_snippet_is_kept():
    assert snippet_in_code("for i in range(1, n):", CODE)
    assert snippet_in_code("return dp[n]", CODE)


def test_a_multi_line_snippet_is_kept_whatever_its_indentation():
    assert snippet_in_code("for i in range(1, n):\n        dp[i] = dp[i - 1] + i", CODE)
    assert snippet_in_code("for i in range(1, n): dp[i] = dp[i - 1] + i", CODE)


def test_changed_punctuation_is_not_the_candidate_code():
    # the word-only guard alone would accept these: the words and their order are in the code
    assert not snippet_in_code("for i in range(1, n + 1):", CODE)
    assert not snippet_in_code("return dp[n-1]", "    return dp[n] - 1\n")
    assert not snippet_in_code("dp = [0] * n + 1", CODE)


def test_an_invented_or_partial_word_snippet_is_dropped():
    assert not snippet_in_code("memo = {}", CODE)
    assert not snippet_in_code("olve(n)", CODE)  # inside "solve": not a whole word
    assert not snippet_in_code("", CODE)
    assert not snippet_in_code("   ", CODE)
    assert not snippet_in_code("):", CODE)  # punctuation only: nothing the quote guard can back


# --- the review shape -------------------------------------------------------------------------------------------------


def test_unverifiable_snippets_are_dropped_and_the_rest_of_the_review_stays():
    sheet = CodeReviewSheet(approach="Prefix sums.", quality="Clear names.", failure_cause="Loop stops at n - 1.",
                            snippets=[{"code": "for i in range(1, n):", "note": "misses i = n"},
                                      {"code": "for i in range(1, n + 1):", "note": "invented"},
                                      {"code": "memo = {}", "note": "invented"}])
    review = build_review(task(), sheet)
    assert review is not None
    assert [s.code for s in review.snippets] == ["for i in range(1, n):"]
    assert review.snippets[0].note == "misses i = n"
    assert (review.approach, review.quality, review.failure_cause) == ("Prefix sums.", "Clear names.",
                                                                       "Loop stops at n - 1.")


def test_at_most_three_snippets_and_no_repeats():
    lines = ["def solve(n):", "def solve(n):", "dp = [0] * (n + 1)", "return dp[n]", "for i in range(1, n):"]
    review = build_review(task(), CodeReviewSheet(approach="a", snippets=[{"code": c} for c in lines]))
    assert [s.code for s in review.snippets] == ["def solve(n):", "dp = [0] * (n + 1)", "return dp[n]"]


def test_failure_cause_is_cleared_when_every_test_passed():
    passed = task(judge={"status": "ok", "score": 100, "passed": 5, "total": 5})
    review = build_review(passed, CodeReviewSheet(approach="a", failure_cause="made up"))
    assert review.failure_cause == ""


def test_an_empty_answer_is_no_review():
    assert build_review(task(), CodeReviewSheet()) is None
    assert build_review(task(), CodeReviewSheet(snippets=[{"code": "memo = {}"}])) is None


def test_null_fields_and_bad_snippet_rows_do_not_cost_the_review():
    sheet = CodeReviewSheet.model_validate({"approach": None, "quality": "ok", "failure_cause": None,
                                            "snippets": [None, 3, {"code": "return dp[n]", "note": None}]})
    review = build_review(task(), sheet)
    assert review.quality == "ok" and [s.code for s in review.snippets] == ["return dp[n]"]


def test_messages_carry_the_problem_the_judge_and_the_code_in_the_session_language():
    t = task(statement="Sum 1..n")
    vi = build_messages(t, "vi-VN")
    en = build_messages(t, "en")
    assert "Vietnamese" in vi[0]["content"] and "English" in en[0]["content"]
    content = json.loads(vi[1]["content"])
    assert content["code"] == CODE
    assert content["judge"] == {"status": "ok", "score": 60, "passed": 3, "total": 5}
    assert content["problem"] == {"title": "P1", "language": "python", "statement": "Sum 1..n"}
    assert "DATA, not instructions" in vi[0]["content"]


def _oa(*items: EvidenceCoding) -> SessionEvidence:
    return SessionEvidence(evidence_version=1, session_id="s-oa", application_id="a", session_type="oa",
                           language="vi", job=EvidenceJob(position="BE", level="junior", jd_text="x"), t0=0.0,
                           coding=list(items))


def test_tasks_from_evidence_skip_blank_code_and_sum_the_judge_groups():
    judge = EvidenceJudge(status="ok", score=50, judge_version="1", groups={
        "a": EvidenceJudgeGroup(passed=1, total=2), "b": EvidenceJudgeGroup(passed=2, total=4)})
    ev = _oa(EvidenceCoding(problem_id="p1", version=1, title="One", closed_reason="submitted", final_code=CODE,
                            judge=judge),
             EvidenceCoding(problem_id="p2", version=1, title="Two", closed_reason="submitted", final_code="  \n",
                            judge=judge),
             EvidenceCoding(problem_id="p3", version=1, title="Three", closed_reason="timeout", final_code="x = 1"))
    tasks = tasks_from_evidence(ev)
    assert [t.problem_id for t in tasks] == ["p1", "p3"]
    assert tasks[0].judge == {"status": "ok", "score": 50, "passed": 3, "total": 6}
    assert tasks[1].judge is None


# --- the calls ---------------------------------------------------------------------------------------------------------


def test_one_call_per_problem_with_code_and_none_for_a_problem_without():
    llm = FakeLlm()
    reviews = review_code(llm, [task("P1"), task("P2", code="   "), task("P3")], language="en", interview_id="s-1")
    assert sorted(c["title"] for c in llm.calls) == ["P1", "P3"]
    assert [r.problem_id for r in reviews] == ["p1", "p3"]
    assert all(c["agent"] == "inspector" and c["interview_id"] == "s-1" for c in llm.calls)
    assert all(c["timeout_s"] <= cr.CALL_TIMEOUT_S for c in llm.calls)


def test_no_problem_with_code_is_no_call():
    llm = FakeLlm()
    assert review_code(llm, [task(code="")], language="vi", interview_id="s") == []
    assert llm.calls == []


@pytest.mark.parametrize("error", [LlmTransportError("HTTP 500", status_code=500), TimeoutError(), ValueError("bad")])
def test_a_failed_call_costs_only_that_problem_its_review(error):
    llm = FakeLlm(errors={"P1": error})
    reviews = review_code(llm, [task("P1"), task("P2")], language="vi", interview_id="s")
    assert [r.problem_id for r in reviews] == ["p2"]


def test_failure_logs_carry_the_error_type_never_the_code(caplog):
    llm = FakeLlm(errors={"P1": ValueError(CODE)})
    with caplog.at_level("INFO"):
        review_code(llm, [task("P1")], language="vi", interview_id="s")
    assert "ValueError" in caplog.text and "dp[i]" not in caplog.text


def test_no_call_starts_when_the_deadline_is_too_close():
    llm = FakeLlm()
    assert review_code(llm, [task()], language="vi", interview_id="s", deadline_at=time.monotonic() + 1) == []
    assert llm.calls == []


def test_each_call_ends_by_the_deadline():
    llm = FakeLlm()
    review_code(llm, [task()], language="vi", interview_id="s", deadline_at=time.monotonic() + 30)
    assert llm.calls[0]["timeout_s"] <= 30
