"""Sweeper and worker-watch part of the session store (spec 3.6, C1 / X3).

``SweepMixin`` holds what ``SessionStore`` does for sessions nobody is calling: the ``tick`` sweep of due
rows, the worker-lost check, the rewrite of rows that failed to be written, the startup ``reopen`` and the retention sweep (finished sessions
deleted after ``ORCH_RETENTION_DAYS``). It uses the store's state (``_watch``, ``_unindexed``, ``_unsynced``,
``_ungraded``, ``_indexed``, ``_sweep_failures``, ``_finished_marked``, ``registry``) and its ``send``,
``_sync_outbox``, ``_queue_grading``, ``_index`` and ``_purge``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import NamedTuple

from app.contracts import Event, InterviewContext, InterviewState as S
from app.orchestrator.actions import END_STATES
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm import ai_speaks
from app.orchestrator.fsm.common import ENDED

logger = logging.getLogger("app.orchestrator.sweeper")

RETENTION_BATCH = 100  # finished sessions looked at per query of the retention sweep
# Failed tries in a row to put one grading job in the queue before its grading fails (``enqueue_failed``, final review
# C1): about 10 s of sweeps. A queue that is down for longer fails the session; HR rescores it (Claude chọn).
ENQUEUE_MAX_FAILURES = 3

_IN_SESSION = frozenset({S.in_quiz, S.in_qa, S.in_coding, S.in_closing})
# States with a room, where a worker should be sending events (spec 3.6): the device check and the parts.
_ROOM_STATES = _IN_SESSION | {S.precheck}
_ROOM_VALUES = frozenset(state.value for state in _ROOM_STATES)


def log_failure_count(n: int) -> bool:
    """Log the 1st, 10th, 100th... consecutive failure of a session, not one line per round forever."""
    return n == 10 ** (len(str(n)) - 1)


@dataclass
class Watch:
    """The worker clock of one v2 session in a room: when its last event came, and how far the check went.

    ``stage``: 0 nothing said, 1 HR told that the worker is missing, 2 nothing more to do (the 2' step ran, or the
    session is not screening/ai). Kept in memory only (Claude chọn): an idle tick writes no checkpoint, so the
    time cannot live in the ctx, and after a restart ``reopen`` gives every room a fresh 15 s.
    """

    last_at: float
    stage: int = 0


def next_lost_stage(stage: int, silent_s: float, rules: TimingRules) -> int | None:
    """The stage a worker-lost check moves to after ``silent_s`` s without a worker event, or ``None`` (not yet).

    Stage 0 -> 1 at ``worker_lost_notice_s`` (the event tells HR, or in screening/ai past ``worker_lost_hr_s`` it
    already goes to ``awaiting_hr``); stage 1 -> 2 at ``worker_lost_hr_s`` (what that does depends on the type).
    """
    if stage == 0 and silent_s >= rules.worker_lost_notice_s:
        return 1
    if stage == 1 and silent_s >= rules.worker_lost_hr_s:
        return 2
    return None


class SweepResult(NamedTuple):
    """One sweeper round: sessions ticked, and sessions whose worker was found lost (wave 1 task 13)."""

    ticked: int
    worker_lost: int


class SweepMixin:
    """The sweeper methods of ``SessionStore``; they need its attributes and ``send``."""

    async def sweep_due(self) -> SweepResult:
        """C1 / X3: send an internal ``tick`` to every open session whose row is due (spec 3.6).

        Only the worker ticks in a room, and a candidate who closed the tab leaves no worker, so a deadline would never
        be checked. The ids come from the registry (a session need not be in memory) and each tick goes through
        ``send(caller="sweeper")``: the session's lock orders it with the worker's calls, and what it makes the FSM do
        waits in the outbox for the worker. A row whose checkpoint is gone is dropped (one log line); any other failure
        is logged with the id and the error's class only, and the round goes on with the next session.
        A failing session is logged at its 1st, 10th, 100th... consecutive failure, never dropped from the registry.
        Rows that failed to be written earlier (``_unindexed``) are written again before the round. A due session whose AI-turn
        job is lost (nobody runs it, past its timeout) gets a ``job_lost`` before its tick (``_sweep_lost_job``).
        After the ticks, ``_sweep_worker_lost`` looks at the sessions whose worker went quiet (spec 3.6).
        """
        await self._reindex_failed()
        ids = await asyncio.to_thread(self.registry.due, self._clock())
        ticked = 0
        for session_id in ids:
            try:
                if await self._sweep_lost_job(session_id):
                    view = await self.send(session_id, {"type": "tick"}, caller="sweeper")
                    ticked += 0 if view.idle else 1  # a stale row (the session was not due after all) is not a tick
                self._sweep_failures.pop(session_id, None)
            except KeyError:  # no checkpoint any more: nothing to tick, and the row would be tried every round
                self._indexed.pop(session_id, None)
                await asyncio.to_thread(self.registry.drop_open, session_id)
                logger.warning("sweep: session %s has no checkpoint, row dropped", session_id)
            except Exception as exc:  # one bad session must not stop the sweep
                failures = self._sweep_failures[session_id] = self._sweep_failures.get(session_id, 0) + 1
                if log_failure_count(failures):
                    cause = exc.__cause__ if exc.__cause__ is not None else exc
                    logger.error("sweep: session %s failed (%s), %d in a row", session_id, type(cause).__name__,
                                 failures)
        return SweepResult(ticked=ticked, worker_lost=await self._sweep_worker_lost())

    async def sweep_retention(self) -> int:
        """Delete the v2 sessions that finished ``retention_days`` ago or more (spec 1; ``completed`` / ``canceled`` /
        ``failed``); how many were deleted. Meant to run about once an hour (``serve._sweeper``), apart from ``sweep_due``.

        The ids come from the registry's finished marks (the open row of a completed or canceled session is gone). Each
        one is checked again under its lock: a session that is not finished any more (HR rescored it) only loses its
        stale mark; one with no checkpoint (a ``DELETE`` that failed half way) has its leftovers purged. A failure is
        logged with the id and the error's class, the session stays as it was, and the sweep goes on with the next one;
        it is tried again at the next sweep."""
        deleted = 0
        cutoff = self._clock() - self._retention_s
        while True:
            ids = await asyncio.to_thread(self.registry.finished_before, cutoff, RETENTION_BATCH)
            gone = 0
            for session_id in ids:
                try:
                    async with self._lock(session_id):
                        try:
                            ctx = await self._ctx(await self._open(session_id))
                        except KeyError:
                            ctx = None
                        if ctx is not None and (ctx.spec is None or ctx.state not in ENDED):
                            await asyncio.to_thread(self.registry.clear_finished, session_id)
                            self._finished_marked.discard(session_id)
                        else:
                            await self._purge(session_id)
                            deleted += 1
                    gone += 1
                except Exception as exc:  # one bad session must not stop the sweep
                    cause = exc.__cause__ if exc.__cause__ is not None else exc
                    logger.error("retention: session %s not deleted (%s)", session_id, type(cause).__name__)
            if gone < len(ids) or len(ids) < RETENTION_BATCH:  # a failure would be met again at once: next sweep
                break
        if deleted:
            logger.info("retention: %d finished session(s) deleted", deleted)
        return deleted

    async def _sweep_lost_job(self, session_id: str) -> bool:
        """Send ``job_lost`` for the session's AI-turn job when nobody in this process runs it and it is past its
        timeout (the server restarted, or the job was cancelled at shutdown); the first loss issues the turn again,
        the second is an agent failure (FSM). The store decides again under the lock, so a job that finished or
        started running meanwhile is left alone. Returns whether the sweeper may tick the session (``_sweeper_ticks``,
        decided under the same lock: a result landing after it cannot make a tick due). A failure (no checkpoint, a bad
        write) is the caller's to handle."""
        async with self._lock(session_id):
            ctx = await self._ctx(await self._open(session_id))
            now = self._clock()
            lost = self._lost_turn_jobs(session_id, ctx, now)
            ticks = self._sweeper_ticks(ctx, now)
            if not ticks and not any(j.kind == "agent_turn" for j in ctx.pending_jobs):
                self._unindexed.add(session_id)  # a stale row (its job is gone): the next round rewrites it
        for job in lost:
            view = await self.send(session_id, {"type": "job_lost", "job_id": job.job_id}, caller="sweeper")
            if not view.rejected:
                logger.warning("sweep: job %s of session %s lost (attempt %d), %s", job.job_id, session_id,
                               job.attempt, "failed" if job.attempt >= 2 else "issued again")
        return ticks

    async def _sweep_worker_lost(self) -> int:
        """Send ``worker_lost`` to each watched session whose worker has been quiet long enough; how many were applied.

        Logged like a failed tick (id and the cause's class, 1st / 10th / 100th failure), and the stage stays, so
        the next round tries again. A session with no checkpoint any more is dropped, as in ``sweep_due``.
        """
        now = self._clock()
        lost = 0
        for session_id, watch in list(self._watch.items()):
            silent_s = now - watch.last_at
            if next_lost_stage(watch.stage, silent_s, self._rules) is None:
                continue
            key = f"worker:{session_id}"  # ids have no ':', so this never meets a tick's count
            try:
                view = await self.send(session_id, {"type": "worker_lost", "silent_s": silent_s}, caller="sweeper")
                if not view.rejected:  # a no-op (the worker called first) is not a lost worker
                    lost += 1
                self._sweep_failures.pop(key, None)
            except KeyError:
                self._watch.pop(session_id, None)
                self._indexed.pop(session_id, None)
                await asyncio.to_thread(self.registry.drop_open, session_id)
                logger.warning("sweep: session %s has no checkpoint, row dropped", session_id)
            except Exception as exc:  # one bad session must not stop the round
                failures = self._sweep_failures[key] = self._sweep_failures.get(key, 0) + 1
                if log_failure_count(failures):
                    cause = exc.__cause__ if exc.__cause__ is not None else exc
                    logger.error("sweep: worker_lost of session %s failed (%s), %d in a row", session_id,
                                 type(cause).__name__, failures)
        return lost

    async def _reindex_failed(self) -> None:
        """Write again the rows ``_index`` could not write, copy again the webhooks ``_sync_outbox`` could not copy, and
        put again the grading jobs ``_queue_grading`` could not put.

        An id stays in ``_unindexed`` until its row write works, in ``_unsynced`` until its webhooks are queued and in
        ``_ungraded`` until its grading job is (separate sets: a good row write must not erase the copy repair, F2).
        The copy and the put come first, so a session that ended loses its row only when its last webhook and its
        grading job are queued. After a restart every row is in ``_unindexed``, so a job that never reached the
        grading queue is put here. A session that ended is not kept in memory (as in
        ``_view``). A failure is logged like a failed tick: the 1st, 10th, 100th... in a row, then the count starts
        again.

        A grading job that failed to be put ``ENQUEUE_MAX_FAILURES`` times in a row (evidence the queue refuses, a queue
        down that long) is answered with ``evaluation_failed`` (``enqueue_failed``), outside the lock like a grader's
        result: the session goes to ``failed`` (a regrade in ``completed`` keeps its report) and HR can rescore or
        cancel it, instead of waiting in ``evaluating`` forever."""
        for session_id in sorted(self._unindexed | self._unsynced | self._ungraded):
            key = f"reindex:{session_id}"  # ids have no ':', so this never meets a tick's count
            try:
                async with self._lock(session_id):
                    session = await self._open(session_id)
                    ctx = await self._ctx(session)
                    if ctx.state.value in END_STATES:
                        self._sessions.pop(session_id, None)
                    await self._sync_outbox(session, ctx)  # a failure stays in ``_unsynced`` and keeps the row open
                    await self._queue_grading(ctx)  # ... in ``_ungraded`` likewise
                    await self._index(ctx)
                failed = self._enqueue_failures.get(session_id)
                if failed is not None and failed[1] >= ENQUEUE_MAX_FAILURES:
                    job = failed[0]
                    logger.error("sweep: grading job %s of session %s not queued %d times in a row, grading failed "
                                 "(enqueue_failed)", job.job_id, session_id, failed[1])
                    await self.send(session_id, {"type": "evaluation_failed", "job_id": job.job_id,
                                                 "evidence_version": job.evidence_version, "error": "enqueue_failed"},
                                    caller="job")
                self._sweep_failures.pop(key, None)
            except KeyError:  # no checkpoint any more: there is no row to keep
                self._unindexed.discard(session_id)
                self._unsynced.discard(session_id)
                self._ungraded.discard(session_id)
                self._enqueue_failures.pop(session_id, None)
                self._indexed.pop(session_id, None)
                self._sweep_failures.pop(f"sync:{session_id}", None)
                self._sweep_failures.pop(key, None)
                self._sweep_failures.pop(f"index:{session_id}", None)
                self._sweep_failures.pop(f"grade:{session_id}", None)
                await asyncio.to_thread(self.registry.drop_open, session_id)
            except Exception as exc:  # still down: tried again next round
                failures = self._sweep_failures[key] = self._sweep_failures.get(key, 0) + 1
                if log_failure_count(failures):
                    logger.error("sweep: row of session %s not rewritten (%s), %d in a row", session_id,
                                 type(exc).__name__, failures)

    async def reopen(self) -> int:
        """At startup: read the open rows of the registry once; returns how many there are.

        A row needs no session in memory (``sweep_due`` opens it from its checkpoint when it is due), so nothing is
        loaded here. Every row is also put in ``_unindexed`` (and a v2 one in ``_unsynced``): a crash between an
        event and its row write leaves a stale row that nothing remembers, so the first sweep rewrites them all and
        checks the webhook queue of each v2 session against its checkpoint. A v2 row (it has a
        ``session_type``) in a room state starts its worker clock now: whatever the
        worker did before the restart is unknown, so it gets the full ``worker_lost_notice_s`` (spec 3.6)."""
        rows = await asyncio.to_thread(self.registry.open_rows)
        now = self._clock()
        self._unindexed.update(row.session_id for row in rows)  # the first sweep rewrites each row from its checkpoint
        # ... and checks the webhook queue of each v2 session against its checkpoint (a crash can leave it short)
        self._unsynced.update(row.session_id for row in rows if row.session_type is not None)
        for row in rows:
            if row.session_type is not None and row.state in _ROOM_VALUES:
                self._watch[row.session_id] = Watch(last_at=now)
        return len(rows)

    @contextlib.asynccontextmanager
    async def _worker_call_ends(self, interview_id: str, caller: str | None):
        """Around a locked ``send``: a worker call restarts its silence time when it ENDS, still under the lock.

        A call can take long (a Q&A turn waits for the LLM): measured from its start, a sweeper ``worker_lost``
        that queued on the lock would find the worker "silent" for the whole call. Only a watch that exists is
        refreshed (``_index`` makes it when the state enters a room, and drops it when the state has none).
        """
        try:
            yield
        finally:
            watch = self._watch.get(interview_id)
            if caller == "worker" and watch is not None:
                watch.last_at, watch.stage = self._clock(), 0

    def _check_worker_lost(self, interview_id: str, ctx: InterviewContext, ev: Event,
                           now: float) -> tuple[Event, int] | None:
        """Under the session's lock: the ``worker_lost`` event to apply with the silence as the store sees it now, and
        the stage to move to afterwards; ``None`` when there is nothing to say (the worker called since the sweeper
        looked, the stage went by, or the 2' step is not for this session type: that one only ends the watch)."""
        watch = self._watch.get(interview_id)
        if watch is None:
            return None
        silent_s = now - watch.last_at
        stage = next_lost_stage(watch.stage, silent_s, self._rules)
        if stage is None:
            return None
        if stage == 2 and (not ai_speaks(ctx) or ctx.state == S.precheck):
            # oa / quan_sat: HR was told at stage 1, the clocks go on. precheck: nobody is in the interview yet, so no
            # worker_lost escalation; the 15' limit ends it as precheck_failed (M2, F17)
            watch.stage = 2
            return None
        if stage == 1:  # the notice step never escalates, even for a late sweeper: HR is told first, the 2' step follows
            silent_s = min(silent_s, self._rules.worker_lost_hr_s - 1)
        return ev.model_copy(update={"silent_s": silent_s}), stage
