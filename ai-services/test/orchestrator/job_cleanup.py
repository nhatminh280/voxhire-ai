"""Test hygiene for the v2 AI-turn jobs (``JobRunner``), used as an autouse fixture by the conftest files of the
test folders that build a ``SessionStore``.

A test that ends while a job is still applying its result would leave its task pending when the test's loop
closes: it is then destroyed later and logs into another test. And every store has its own thread pool, whose idle
threads live until the store is garbage collected; under the suite's ``ulimit -v`` each idle thread pins a malloc
arena (64 MB of address space), so the pools of finished tests are stopped at once. The same goes for every
``GraderLoop`` (Task 6): its job tasks are cancelled and its thread pool stopped (``close``).
"""

import asyncio

import pytest

from app.orchestrator.background import grading
from app.orchestrator.store import jobs

SETTLE_S = 5.0


@pytest.fixture(autouse=True)
async def settle_orchestrator_jobs(monkeypatch):
    runners: list[jobs.JobRunner] = []
    real_init = jobs.JobRunner.__init__

    def init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        runners.append(self)

    monkeypatch.setattr(jobs.JobRunner, "__init__", init)
    graders: list[grading.GraderLoop] = []
    real_grader_init = grading.GraderLoop.__init__

    def grader_init(self, *args, **kwargs):
        real_grader_init(self, *args, **kwargs)
        graders.append(self)

    monkeypatch.setattr(grading.GraderLoop, "__init__", grader_init)
    yield
    tasks = [t for r in runners for entries in r._running.values() for _, t in entries.values() if not t.done()]
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    tasks = [t for t in tasks if t.get_loop() is loop]  # a TestClient's jobs ran (and closed) in its own loop
    if tasks:
        _, pending = await asyncio.wait(tasks, timeout=SETTLE_S)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.wait(pending)
    for runner in runners:
        runner._pool.shutdown(wait=False, cancel_futures=True)
    for grader in graders:
        if loop is not None and all(t.get_loop() is loop for t in grader._tasks.values()):
            await asyncio.wait_for(grader.close(), SETTLE_S)  # cancels its tasks, stops its pool
        else:
            grader._pool.shutdown(wait=False, cancel_futures=True)
