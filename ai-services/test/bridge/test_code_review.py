"""Bridge /code-review (#78): the backend's OA tasks reviewed by the Inspector's review step (fake LLM), 204 / 503 / 422,
and nothing in the reply that could carry a score."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.bridge import code_review as bridge_cr
from app.agents.bridge.code_review import CodeReviewIn, review_team_oa, tasks_from_body
from app.agents.inspector.domain.code_review import CODE_REVIEW_PROMPT_VERSION, CodeReviewSheet
from app.api import bridge_router
from app.config import settings

CODE = "def main():\n    n = int(input())\n    print(n * (n - 1) // 2)\n\nmain()\n"
URL = "/api/v1/bridge/code-review"
KEY = {"X-Service-Key": "k"}


@pytest.fixture(autouse=True)
def _real_path(monkeypatch):
    monkeypatch.setattr(bridge_cr.live_inspector, "get_agent_runner", lambda agent: None)
    monkeypatch.delenv("ORCH_CODE_REVIEW", raising=False)


class FakeLlm:
    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.calls: list[dict] = []
        self.settings = SimpleNamespace(for_agent=lambda agent: SimpleNamespace(model="m", timeout_s=150))

    def call_with_record(self, agent, messages, result_type, *, interview_id=None, timeout_s=None):
        self.calls.append({"agent": agent, "user": json.loads(messages[1]["content"]), "interview_id": interview_id,
                           "timeout_s": timeout_s})
        if self.error is not None:
            raise self.error
        return CodeReviewSheet(approach="Closed form.", quality="Tidy.", failure_cause="n - 1 should be n + 1.",
                               snippets=[{"code": "print(n * (n - 1) // 2)", "note": "off by one"},
                                         {"code": "print(n * (n + 1) // 2)", "note": "not the candidate's"}]), None


def problem(task_id="t1", **kw):
    p = {"task_id": task_id, "title": "Sum", "language": "python", "statement": "Print 1 + ... + n.", "code": CODE,
         "passed": 1, "total": 4, "ratio": 0.25, "compiled": True, "compile_error": None, "runs": 3}
    p.update(kw)
    return p


def body(*problems, **kw):
    b = {"session_id": "sess-1", "language": "en", "problems": list(problems)}
    b.update(kw)
    return b


def test_each_task_with_code_gets_a_grounded_review():
    llm = FakeLlm()
    out = review_team_oa(CodeReviewIn(**body(problem("t1"), problem("t2", code="  "))), llm=llm)
    assert out["prompt_version"] == CODE_REVIEW_PROMPT_VERSION
    assert [r["task_id"] for r in out["reviews"]] == ["t1"] and len(llm.calls) == 1
    review = out["reviews"][0]
    assert set(review) == {"task_id", "approach", "quality", "failure_cause", "snippets"}  # no score of any kind
    assert review["snippets"] == [{"code": "print(n * (n - 1) // 2)", "note": "off by one"}]
    sent = llm.calls[0]["user"]
    assert sent["judge"] == {"status": "ok", "score": 25, "passed": 1, "total": 4, "compiled": True,
                             "compile_error": None}
    assert sent["problem"]["statement"] == "Print 1 + ... + n." and llm.calls[0]["interview_id"] == "sess-1"


def test_the_runner_state_becomes_the_judge_the_reviewer_reads():
    tasks = tasks_from_body(CodeReviewIn(**body(problem("a", pending=True), problem("b", error="language_unavailable"),
                                               problem("c", compiled=False, compile_error="SyntaxError"))))
    assert tasks[0].judge is None
    assert tasks[1].judge == {"status": "judge_error"}
    assert tasks[2].judge["compiled"] is False and tasks[2].judge["compile_error"] == "SyntaxError"


def test_nothing_to_review_is_none_and_no_client():
    assert review_team_oa(CodeReviewIn(**body(problem(code=""))), llm=FakeLlm()) is None
    assert review_team_oa(CodeReviewIn(**body()), llm=FakeLlm()) is None


def test_the_switch_off_is_none(monkeypatch):
    monkeypatch.setenv("ORCH_CODE_REVIEW", "off")
    llm = FakeLlm()
    assert review_team_oa(CodeReviewIn(**body(problem())), llm=llm) is None and llm.calls == []


def test_the_mock_provider_is_none(monkeypatch):
    monkeypatch.setattr(bridge_cr.live_inspector, "get_agent_runner", lambda agent: object())
    assert review_team_oa(CodeReviewIn(**body(problem())), llm=FakeLlm()) is None


def test_a_failed_call_is_an_empty_list_not_an_error():
    out = review_team_oa(CodeReviewIn(**body(problem())), llm=FakeLlm(error=RuntimeError("boom")))
    assert out["reviews"] == []


def test_calls_end_by_the_deadline_counted_from_the_submit():
    llm = FakeLlm()
    review_team_oa(CodeReviewIn(**body(problem())), llm=llm, submitted_at=time.monotonic() - 70)
    assert llm.calls[0]["timeout_s"] <= bridge_cr.REVIEW_DEADLINE_S - 70 + 1


# --- route ------------------------------------------------------------------------------------------------------


@pytest.fixture
def http(monkeypatch):
    app = FastAPI()
    app.include_router(bridge_router.router)
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    return TestClient(app, raise_server_exceptions=False)


def test_route_key(http):
    assert http.post(URL, json=body(problem())).status_code == 401


def test_route_returns_the_reviews(http, monkeypatch):
    from app.agents.bridge import evaluate as bridge_evaluate

    llm = FakeLlm()
    monkeypatch.setattr(bridge_evaluate, "_client", lambda: llm)
    res = http.post(URL, json=body(problem()), headers=KEY)
    assert res.status_code == 200 and [r["task_id"] for r in res.json()["reviews"]] == ["t1"]


def test_route_204_when_nothing_to_review(http, monkeypatch):
    from app.agents.bridge import evaluate as bridge_evaluate

    monkeypatch.setattr(bridge_evaluate, "_client", lambda: pytest.fail("the LLM client was built"))
    res = http.post(URL, json=body(problem(code="")), headers=KEY)
    assert res.status_code == 204 and res.content == b""


def test_route_bad_switch_is_503_without_code(http, monkeypatch):
    monkeypatch.setenv("ORCH_CODE_REVIEW", "maybe")
    res = http.post(URL, json=body(problem()), headers=KEY)
    assert res.status_code == 503 and "print" not in res.text


def test_route_timeout_is_503(http, monkeypatch):
    monkeypatch.setattr(bridge_router, "CODE_REVIEW_TIMEOUT_S", 0.05)
    monkeypatch.setattr(bridge_router, "review_team_oa", lambda b, **_: time.sleep(0.4))
    assert http.post(URL, json=body(problem()), headers=KEY).status_code == 503


def test_route_runs_on_its_own_pool(http, monkeypatch):
    import threading

    seen = []
    monkeypatch.setattr(bridge_router, "review_team_oa", lambda b, **_: seen.append(threading.current_thread().name))
    assert http.post(URL, json=body(problem()), headers=KEY).status_code == 204
    assert seen[0].startswith("bridge-code-review")


@pytest.mark.parametrize("bad", [body(problem(task_id="")), body(problem(code="x" * 100001)),
                                 body(*[problem(f"t{i}") for i in range(21)]), [1, 2]])
def test_route_refuses_a_bad_body(http, bad):
    assert http.post(URL, json=bad, headers=KEY).status_code == 422
