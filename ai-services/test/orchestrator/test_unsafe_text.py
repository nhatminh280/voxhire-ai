"""Text Postgres ``jsonb`` refuses (final review C1): a NUL character or a lone UTF-16 surrogate in a JD, HR notes,
code or a webhook body must not stop a session, and a grading job that cannot be queued must not keep a session in
``evaluating`` forever.

The ``backends`` fixture runs each store-level test on memory and, with ``-m postgres``, on a real Postgres
(``ORCHESTRATOR_TEST_DSN``). A fake clock and the mock grader: no LLM, no real sleeps.
"""

from __future__ import annotations

import hashlib

from app.contracts.session_v2 import JobInfo
from app.orchestrator.store.jsonb import jsonb_dumps, jsonb_safe
from test.orchestrator.factories import make_spec
from test.orchestrator.test_delete_v2 import _grade, _hook, _store, backends  # noqa: F401  (fixture)
from test.orchestrator.test_grading_queue import (
    JUDGE_WAIT, _FailingQueue, ctx_of, grading_job, state_of)

NUL, LONE = "\x00", "\ud800"
CODE = f"def solution(a, b):{NUL}\n    return a + b\n"


def _judge(index: int, problem_id: str) -> dict:
    return {"type": "judge_result", "problem_index": index, "problem_id": problem_id, "version": 1,
            "language": "python", "trigger": "submit", "status": "ok", "code": CODE,
            "code_sha256": hashlib.sha256(CODE.encode("utf-8")).hexdigest(),
            "groups": {"sample": {"passed": 2, "total": 2}}, "score": 90, "judge_version": "1.0.0"}


def test_jsonb_safe_drops_nul_and_lone_surrogates_only():
    value = {f"k{NUL}": [f"a{NUL}b", f"c{LONE}d", "e😀f", "Tiếng Việt 😀", 3, None, True]}
    assert jsonb_safe(value) == {"k": ["ab", "cd", "e😀f", "Tiếng Việt 😀", 3, None, True]}
    assert "\\u0000" not in jsonb_dumps(value) and "\\ud800" not in jsonb_dumps(value)
    clean = {"a": ["b", 1]}
    assert jsonb_safe(clean) == clean


async def test_nul_in_jd_notes_and_code_reaches_the_report(backends, tmp_path):  # noqa: F811
    """A NUL passes the contracts (a lone surrogate does not: pydantic refuses it as ``string_unicode``)."""
    b = backends
    sid = b.prefix + "s-nul"
    store = _store(b, tmp_path)
    spec = make_spec("oa", session_id=sid, hr_notes=f"ghi chu{NUL} cua HR",
                     job=JobInfo(position="Backend", level="junior", jd_text=f"Python{NUL}, SQL"))
    await store.create_v2(spec)
    for event in ({"type": "candidate_joined"}, {"type": "precheck_result", "passed": True, "consent": True},
                  {"type": "part_submitted", "part": "quiz"},
                  {"type": "part_submitted", "part": "coding", "problem_index": 0},
                  {"type": "part_submitted", "part": "coding", "problem_index": 1},
                  _judge(0, "p1"), _judge(1, "p2")):
        await store.send(sid, event, caller="backend")
    b.clock.advance(JUDGE_WAIT)
    await store.sweep_due()
    assert await state_of(store, sid) == "evaluating"
    assert sid not in store._ungraded and sid not in store._unsynced  # queued, webhooks copied
    await _grade(store, b.clock)
    assert await state_of(store, sid) == "completed"
    assert sid not in store._unsynced
    ctx = await ctx_of(store, sid)
    assert b.outbox.high_water(sid) == ctx.webhook_seq  # report.ready is in the queue too


def test_outbox_and_registry_store_unsafe_text(backends):  # noqa: F811
    b, p = backends, backends.prefix
    hook = _hook(p + "a", 1)
    hook["data"] = {"text": f"cau tra loi{NUL}{LONE}"}
    assert b.outbox.enqueue([hook], now=0) == 1
    (row,) = [r for r in b.outbox.due(10) if r.session_id == p + "a"]
    assert row.body["data"]["text"] == "cau tra loi"
    b.registry.save_reply(p + "a", "e-1", {"actions": [{"say": f"xin chao{NUL}"}]})
    assert b.registry.get_reply(p + "a", "e-1") == {"actions": [{"say": "xin chao"}]}


async def test_a_job_that_never_reaches_the_queue_fails_the_grading(tmp_path):
    """The grading job of an ``evaluating`` session cannot be put in the queue (``ENQUEUE_MAX_FAILURES`` times in a
    row): the session fails with ``enqueue_failed`` so HR can rescore or cancel, instead of waiting forever."""
    from test.orchestrator.test_delete_v2 import _memory, _evaluating
    from app.orchestrator.background.sweeper import ENQUEUE_MAX_FAILURES

    b = _memory()
    store = _store(b._replace(queue=_FailingQueue()), tmp_path)
    sid = "s-stuck"
    await _evaluating(store, b.clock, sid)  # the first try to queue the job fails
    job = grading_job(await ctx_of(store, sid))
    for _ in range(ENQUEUE_MAX_FAILURES - 2):
        await store.sweep_due()
        assert await state_of(store, sid) == "evaluating"
    await store.sweep_due()  # the last failed try
    view = await store.get(sid)
    assert view.state == "failed" and view.hr_decision["options"] == ["rescore", "cancel"]
    ctx = await ctx_of(store, sid)
    assert ctx.end_reason.value == "evaluation_failed" and job not in ctx.pending_jobs
    assert sid not in store._ungraded
    hooks = [r.body for r in store.webhook_outbox._rows.values() if r.type == "session.state_changed"]
    assert hooks[-1]["data"]["to"] == "failed"
    # HR rescores once the queue works again
    store.grading = b.queue
    await store.send(sid, {"type": "hr_decision", "choice": "rescore", "actor": "hr:u1"}, caller="backend")
    assert await state_of(store, sid) == "evaluating" and len(b.queue.rows()) == 1
