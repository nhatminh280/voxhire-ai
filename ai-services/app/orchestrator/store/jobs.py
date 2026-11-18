"""Run the v2 AI-turn jobs outside the session lock (plan đợt 3, Task 2).

A v2 step records an AI turn as a ``SlowJob`` and returns at once. ``SessionStore.send`` hands the job to
``JobRunner.start`` before it lets the lock go; the job runs ``Runner.run_job`` in this runner's own thread pool
(``ORCH_LLM_WORKERS``, apart from the default pool the checkpoint reads and writes use), then applies its result
with ``SessionStore.send(caller="job")``, under the lock like any other event. The FSM refuses a result whose job
is no longer pending ("stale job"), so nothing here checks staleness.

Everything but ``run_job`` runs in the event loop. A failed job is logged (ids and the error's class only) and
left pending in ``ctx``, where the lost-job sweep finds it (Task 3).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from app.contracts import InterviewContext, SlowJob
from app.orchestrator.store.runner import Runner

logger = logging.getLogger("app.orchestrator.jobs")

SendJobResult = Callable[..., Awaitable[Any]]  # ``SessionStore.send``


class JobRunner:
    """Start AI-turn jobs, know which ones run, and stop them at shutdown; one per ``SessionStore``."""

    def __init__(self, runner_of: Callable[[str], Runner], send: SendJobResult, workers: int) -> None:
        self.workers = workers
        self._runner_of = runner_of  # the session's Runner (its ports), looked up when a job starts
        self._send = send
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="orch-llm")  # threads made on demand
        # Per session: job_id -> (pool future, task that applies the result). An entry leaves when its task is done.
        self._running: dict[str, dict[str, tuple[Future, asyncio.Task[None]]]] = {}
        self._closed = False

    def start(self, interview_id: str, job: SlowJob, ctx: InterviewContext) -> asyncio.Future[None]:
        """Run ``job`` against ``ctx`` in the pool, then apply its result; the future is done once the result is in
        (or the job failed or was cancelled, never with an exception).

        Called in the event loop, under the session's lock, right after the step that issued the job. A job that
        already runs is not started twice. An older AI turn of the session still waiting for a thread is cancelled:
        the new job replaced it, so its result would be refused as stale anyway. Only ``agent_turn`` jobs run here.
        """
        if job.kind != "agent_turn":
            raise ValueError(f"JobRunner does not run {job.kind!r} jobs")
        running = self._running.setdefault(interview_id, {})
        if job.job_id in running:
            return running[job.job_id][1]
        if self._closed:  # shutting down: the job stays pending in ctx
            logger.warning("job %s of session %s not started: the server is stopping", job.job_id, interview_id)
            done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            done.set_result(None)
            return done
        for pool_future, _ in running.values():
            pool_future.cancel()  # only works while it waits for a thread; a running call finishes (stale)
        pool_future = self._pool.submit(self._runner_of(interview_id).run_job, ctx, job)
        task = asyncio.get_running_loop().create_task(self._finish(interview_id, job, pool_future))
        running[job.job_id] = (pool_future, task)
        task.add_done_callback(lambda _t: self._forget(interview_id, job.job_id))
        return task

    def running(self, interview_id: str) -> set[asyncio.Task[None]]:
        """The tasks of the session's jobs that are not done yet."""
        return {task for _, task in self._running.get(interview_id, {}).values() if not task.done()}

    def task(self, interview_id: str, job_id: str) -> asyncio.Task[None] | None:
        """The task of job ``job_id`` while it is not done, else ``None``."""
        entry = self._running.get(interview_id, {}).get(job_id)
        return entry[1] if entry is not None and not entry[1].done() else None

    def is_running(self, interview_id: str, job_id: str) -> bool:
        return self.task(interview_id, job_id) is not None

    def cancel(self, interview_id: str) -> int:
        """Cancel every job of the session (it is being deleted); how many were running. A job still waiting for a
        thread never starts; a call already inside the LLM ends on its own and its result is dropped, never applied.
        Called in the event loop."""
        jobs = self._running.pop(interview_id, {})
        for pool_future, task in jobs.values():
            pool_future.cancel()
            task.cancel()
        return len(jobs)

    async def settle(self, interview_id: str) -> None:
        """Wait until the session has no job running, a job's follow-up job included (tests, shutdown)."""
        while tasks := self.running(interview_id):
            await asyncio.wait(tasks)

    async def close(self) -> None:
        """At shutdown: start nothing more, cancel every job and stop the pool. A call already inside the LLM cannot
        be stopped; its thread ends on its own and its result is dropped. Cancelled jobs stay pending in their
        session's ctx (the lost-job sweep, Task 3)."""
        self._closed = True
        tasks = [task for jobs in self._running.values() for _, task in jobs.values()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)
        self._pool.shutdown(wait=False, cancel_futures=True)

    async def _finish(self, interview_id: str, job: SlowJob, pool_future: Future) -> None:
        try:
            events = await asyncio.wrap_future(pool_future)
        except asyncio.CancelledError:
            raise  # superseded while it waited for a thread, or shutdown
        except Exception as exc:  # run_job turns port failures into AgentFailed: this is a bug, never candidate text
            logger.error("job %s of session %s failed (%s)", job.job_id, interview_id, type(exc).__name__)
            return
        for event in events:
            try:
                await self._send(interview_id, event.model_dump(mode="json"), caller="job")
            except Exception as exc:
                cause = exc.__cause__ if exc.__cause__ is not None else exc
                logger.error("job %s of session %s: result not applied (%s)", job.job_id, interview_id,
                             type(cause).__name__)
                return

    def _forget(self, interview_id: str, job_id: str) -> None:
        jobs = self._running.get(interview_id)
        if jobs is not None:
            jobs.pop(job_id, None)
            if not jobs:
                del self._running[interview_id]
