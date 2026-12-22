"""Async session registry around the Orchestrator FSM, for the HTTP server.

One ``Session`` (graph + checkpoints) per interview, one ``asyncio.Lock`` per interview, so
events of one session run one at a time and different sessions run in parallel. The FSM is
synchronous: every call into it goes through ``asyncio.to_thread``. Time comes from the
server clock only (the body's ``ts`` is overwritten), so a replayed or forged ``ts`` cannot
move a deadline. After a restart a session is re-opened from its checkpoints (R17).

v2 (plan đợt 3): an AI turn is a job. The step only records it; ``JobRunner`` runs it in its own thread pool once
the lock is free, and its result comes back through ``send(caller="job")``. A worker call whose step started one
waits for it outside the lock, so the lock is never held while the LLM runs. ``get`` takes no lock: it serves the
view the last call built. A grading job (``kind="evaluation"``) goes to the durable grading queue instead, with its
evidence packed; ``GraderLoop`` grades it and answers through ``send(caller="job")`` too.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from pydantic import BaseModel, Field, ValidationError

from app import tracing
from app.asr_fix.vocab import build_vocabulary
from app.contracts import (
    ASR_MAX_SEGMENTS,
    EVENT_ADAPTER,
    EXTERNAL_EVENTS,
    JOB_EVENTS,
    STORE_EVENTS,
    AsrLogEntry,
    Event,
    InterviewContext,
    InterviewRequest,
    InterviewState as S,
    PlanContract,
    ReportV2,
    SessionCreate,
    SessionEvidence,
    SlowJob,
    TranscriptTurn,
    TurnPart,
    Variant,
    clean_asr,
    session_body_hash,
)
from app.contracts.events import SPEECH_S_MAX
from app.orchestrator.actions import END_STATES, actions_from_trace, v2_actions
from app.orchestrator.api.auth import allowed_for_session
from app.orchestrator.config import JobSettings, TimingRules
from app.orchestrator.api.errors import BadRequest, Conflict, NotReady, UnsafeId, safe_errors
from app.orchestrator.evidence_pack import build_evidence
from app.orchestrator.fsm import (
    ai_speaks, evidence_due, grading_job, hr_reminder_due, mic_line_due, observe_marks, silent)
from app.orchestrator.fsm.common import ENDED
from app.orchestrator.store.graph import Session, WebhookHistoryGap
from app.orchestrator.store.jobs import JobRunner
from app.orchestrator.hr_decision import hr_decision_of
from app.orchestrator.background.grading import GradingQueue, MemoryGradingQueue
from app.orchestrator.background.outbox import MemoryOutbox, Outbox
from app.orchestrator.ports import Ports
from app.orchestrator.progress import hr_questions_of, progress_of, progress_v2
from app.orchestrator.store.registry import MemoryRegistry, Registry
from app.orchestrator.background.sweeper import (  # noqa: F401  (SweepResult: re-exported, tests import it from here)
    _IN_SESSION, _ROOM_STATES, SweepMixin, SweepResult, Watch, log_failure_count)
from app.orchestrator.store.v2_build import context_from_spec

logger = logging.getLogger("app.orchestrator.sessions")

# The Planning Agent's CV analysis: called as ``(interview_id, request)`` in a worker thread, ``None`` when it has no plan.
CvAnalyzer = Callable[[str, InterviewRequest], PlanContract | None]

PortsFactory = Callable[[], Ports]
# Glue hooks (K3, K4); both run in the event loop, so they must not block.
EventHook = Callable[[InterviewContext, dict], list[dict]]  # ctx after the event, the event -> next events
ActionFilter = Callable[[InterviewContext, list[dict]], list[dict]]  # final ctx, all actions -> kept actions

_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")  # the id names a report file (Claude chọn)
_REPORT_STATES = frozenset({S.completed.value, S.awaiting_review.value})
_HOLD_STATES = frozenset({S.in_qa.value, S.in_coding.value, S.disconnected.value})
_HELD_EPS_S = 0.001  # a held line due at a deadline is stamped this much before it (Claude chọn)
_GRADED_STATES = frozenset({S.evaluating, S.completed})  # a pending grading job elsewhere (failed, canceled) is left
# Events the backend sends (the worker never does): the backend cannot speak, so what they make the
# FSM do waits in the outbox until the worker's next call. Top-level type only: a follow-up event
# the glue adds inside a worker's call stays worker-delivered.
BACKEND_EVENTS = frozenset({"precheck_result", "quiz_answered", "part_submitted", "code_snapshot",
                            "code_run", "signal_received", "hr_decision", "review_submitted",
                            "hr_question_added", "candidate_rejoin_started", "judge_result", "end_requested",
                            "section_switched",
                            "recording_ready"})


class SessionView(BaseModel):
    """What the server returns after each call: state plus what the worker must do."""

    interview_id: str
    state: str
    created: bool = False
    actions: list[dict] = Field(default_factory=list)
    rejected: list[str] = Field(default_factory=list)
    queued: int = 0  # actions just put in the outbox; non-zero only for a backend event
    retracted: int = 0  # S4: agent lines a merged candidate turn took back (the worker drops that many)
    progress: dict | None = None  # parts + question number, no question text (broadcast to the room)
    hr_questions: list[dict] = Field(default_factory=list)  # the HR observer's live questions (HR only)
    # v2 only (spec 4.2); a v1 view leaves them at their defaults and the v1 route serves ``V1_VIEW_FIELDS``
    session_type: str | None = None
    mode: str | None = None
    duplicate: bool = False
    last_seq: int = 0  # seq of the newest webhook BUILT (0 = none yet, F19); the BE may see it ahead of delivery
    hr_decision: dict | None = None  # {"reason", "since", "options"} while the session waits for HR
    idle: bool = Field(default=False, exclude=True)  # a tick that changed nothing; never on the wire (sweep count)


# What a v1 caller has always got from a view: the v1 route returns only these.
V1_VIEW_FIELDS = frozenset({"interview_id", "state", "created", "actions", "rejected", "queued", "retracted",
                            "progress", "hr_questions"})


class SessionVocabulary(BaseModel):
    """``GET /sessions/{id}/vocabulary``: the session's technical terms (JD, CV, plan, assignment); no candidate text."""

    interview_id: str
    phase: Literal["qa", "coding"]
    terms: list[str]


def next_due(ctx: InterviewContext, rules: TimingRules) -> float | None:
    """Earliest moment a tick can change anything; ``None`` when no tick can (R16).

    Mirrors what a tick does in the FSM: fire the deadline, send a silence nudge (``silence_due``),
    show the 2' warning, send the quan_sat cap warnings (``observe_marks``), say the "mic is off" line (S2), remind HR of a session that waits for them (v2, 24 / 48 / 72 h)
    and open coding once the last Q&A answer is heard (``qa_end_due``, R5); v2 ``evaluating``: issue the grading job
    once the evidence is due (``evidence_due``). The warning and the nudge stop in a review window (``post_problem_open``) and after
    the Q&A ran out (``qa_time_up``); the nudge also while the candidate's mic is muted.
    """
    due: list[float] = []
    if ctx.deadline is not None:
        due.append(ctx.deadline)
    quiet = ctx.post_problem_open or ctx.qa_time_up
    # S2: no silence nudge while the candidate's mic is muted. Not in the closing part: there the silence
    # ends the interview and is never frozen; the "mic is off" line (M1) restarts its window instead
    frozen = ctx.mic_muted_at is not None and ctx.state != S.in_closing
    if ctx.silence_due is not None and ctx.state in (S.in_qa, S.in_coding, S.in_closing) and not quiet \
            and not frozen:
        due.append(ctx.silence_due)
    if ctx.qa_end_due is not None and ctx.state == S.in_qa:
        due.append(ctx.qa_end_due)  # R5: the tick that opens coding once the last answer is heard
    mic_line = mic_line_due(ctx, rules)
    if mic_line is not None:
        due.append(mic_line)
    reminder = hr_reminder_due(ctx, rules)
    if reminder is not None:
        due.append(reminder)  # v2 awaiting_hr: the next 24 / 48 / 72 h reminder
    evidence = evidence_due(ctx, rules)
    if evidence is not None:
        due.append(evidence)  # v2 evaluating: pack the evidence and issue the grading job
    if (ctx.deadline is not None and ctx.state in _IN_SESSION and not ctx.warned and not quiet):
        due.append(ctx.deadline - rules.warn_before_s)
    due += [at for _, at in observe_marks(ctx, rules)]  # v2 quan_sat: the 15' / 5' before the cap
    return min(due) if due else None


def job_lost_at(ctx: InterviewContext, job_timeout_s: float) -> float | None:
    """v2: when the earliest pending AI-turn job of a session still open is taken for lost if nobody runs it (it was
    issued ``job_timeout_s`` before), or ``None`` (no such job). Whether one runs is the store's to know, not the ctx's."""
    if ctx.state.value in END_STATES:
        return None
    return min((j.issued_at + job_timeout_s for j in ctx.pending_jobs if j.kind == "agent_turn"), default=None)


def sweep_due_at(ctx: InterviewContext, rules: TimingRules, job_timeout_s: float | None = None) -> float | None:
    """When the sweeper must look at this session although no worker may be around, or ``None``: the next tick
    (``tick_due_at``) or, with ``job_timeout_s``, the moment its pending AI-turn job is taken for lost (``job_lost_at``).
    A job that is due does not mean a tick is: the sweeper sends ``job_lost`` and ticks only what a tick is due for."""
    due = [at for at in (tick_due_at(ctx, rules),
                         None if job_timeout_s is None else job_lost_at(ctx, job_timeout_s)) if at is not None]
    return min(due) if due else None


def tick_due_at(ctx: InterviewContext, rules: TimingRules) -> float | None:
    """When the sweeper must tick this session although no worker may be around, or ``None`` (C1, spec 3.6).

    A v2 session being evaluated is due when its evidence is (``evidence_due``, every type: nobody else ticks it then),
    and not after its grading job is issued; a v1 one never. A v2 session that waits
    for HR is due at its next 24 / 48 / 72 h reminder and never scores by itself. A v1 session is swept only while ``disconnected``: its rejoin window must run out
    even when the candidate closed the tab, and in-session states have a worker ticking them. A v2 ``screening``/``ai``
    session is swept at ``scheduled``, ``precheck`` and ``disconnected`` (in a part the worker ticks; a sweeper tick
    would ignore its "do not talk over the candidate" rule, but the AI says nothing in ``precheck``, so a candidate
    who left there still reaches the 15' ``precheck_failed``, M2). An ``oa`` or ``quan_sat`` session has no AI voice
    and its clocks are the server's: every ``next_due`` moment counts.
    """
    if ctx.state == S.awaiting_hr and ctx.spec is not None:
        return hr_reminder_due(ctx, rules)
    if ctx.state == S.evaluating:
        return evidence_due(ctx, rules)
    if ctx.state.value in END_STATES:
        return None
    if ctx.spec is None:
        return ctx.deadline if ctx.state == S.disconnected else None
    if silent(ctx):
        return next_due(ctx, rules)
    if ctx.state in (S.scheduled, S.precheck, S.disconnected):
        return next_due(ctx, rules)
    return None


class SessionStore(SweepMixin):
    """Create, drive and re-open interview sessions; safe to call from many coroutines."""

    def __init__(self, ports_factory: PortsFactory, checkpointer: BaseCheckpointSaver,
                 clock: Callable[[], float] = time.time, rules: TimingRules | None = None,
                 report_dir: Path | None = Path("logs/orchestrator-reports"),
                 skip_idle_ticks: bool = True, registry: Registry | None = None,
                 outbox: Outbox | None = None, jobs: JobSettings | None = None,
                 grading: GradingQueue | None = None, retention_days: int = 30,
                 cv_analyzer: CvAnalyzer | None = None) -> None:
        self.ports_factory = ports_factory  # glue takes ports from here, then wraps the assignment
        self._checkpointer = checkpointer
        self._clock = clock
        self._rules = rules or TimingRules()
        self._report_dir = report_dir
        self._skip_idle_ticks = skip_idle_ticks
        self.registry: Registry = registry if registry is not None else MemoryRegistry()  # replies by event_id (F17)
        self._sessions: dict[str, Session] = {}  # open sessions; ended ones are dropped (R17)
        # Locks are made inside coroutines, never here, so they bind to the running loop.
        # One small lock per id ever seen (Claude chọn: no eviction, the server checks ids first).
        self._locks: dict[str, asyncio.Lock] = {}
        # Actions caused by backend events, per interview, read and written under that interview's
        # lock. In memory: lost on restart (Claude chọn). An entry goes only when a worker call drains it,
        # so an ended session keeps its queued ``end`` for the worker still attached.
        self._outbox: dict[str, list[dict]] = {}
        # I1: candidate lines that reached the server while a queued agent question (a ``say`` in the
        # outbox, in Q&A or the review window) was not yet delivered, per interview, under the same
        # lock. Applying such a line would answer a question the candidate has not heard (e.g. the
        # review question after a backend submit), so it waits and becomes the start of the next line.
        # Never lost: it is applied on its own just before the current deadline fires, or before a
        # candidate_left. ``_held_at``: arrival time of the newest held line.
        self._held: dict[str, list[str]] = {}
        self._held_at: dict[str, float] = {}
        # ASR segments (dicts) of the held lines, flat in arrival order; present only when a held line had any.
        self._held_asr: dict[str, list[dict]] = {}
        # Pieces (``TurnPart``) of the held lines, flat in arrival order: a line sent without pieces is one piece with no ref.
        self._held_parts: dict[str, list[TurnPart]] = {}
        # When the first held line began speaking (``ts - speech_s`` of the worker's own duration); present only when one
        # of the held lines carried it. The merged turn starts there, not at its last line.
        self._held_start: dict[str, float] = {}
        # C1: ids whose ``open_sessions`` row could not be written (the registry was down); ``sweep_due`` writes
        # them again first, so one failed write cannot strand a session. In memory: a restart reads the registry.
        self._unindexed: set[str] = set()
        # v2 retention (Task 9): a finished session is deleted ``retention_days`` after it finished (``sweep_retention``).
        # ``_finished_marked``: ids whose ``finished_sessions`` mark this process wrote, so it clears it when the state
        # leaves (a failed session rescored); a mark it forgot (restart) is checked by the sweep itself.
        self._retention_s = retention_days * 86_400.0
        self._finished_marked: set[str] = set()
        self._sweep_failures: dict[str, int] = {}  # consecutive failed sweeps per id (log rate only)
        # Spec 3.6: v2 sessions in a room, with the time of their worker's last event. Only the worker's own
        # calls move ``last_at``; read and written in the event loop, the checks that act on it under the session lock.
        self._watch: dict[str, Watch] = {}
        # Webhook queue (spec 5.3; not ``_outbox``, the worker's mailbox). The graph step builds each step's
        # webhooks into the checkpoint; ``_sync_outbox`` copies them here after the step (F19). ``_webhook_hw``: the
        # highest seq known to be in the queue per session, read lazily from it. ``_unsynced``: ids whose copy
        # failed (or that a restart has not checked yet); its own set, because a good row write clears
        # ``_unindexed`` and would erase the repair hook (F2). ``webhook_wake``: set by the copy, awaited by the
        # delivery loop; made inside the running loop (``None`` until then).
        self.webhook_outbox: Outbox = outbox if outbox is not None else MemoryOutbox()
        self._webhook_hw: dict[str, int] = {}
        self._unsynced: set[str] = set()
        self.webhook_wake: asyncio.Event | None = None
        # What ``_index`` wrote last per id, so an unchanged row is not written again (F28): ``None`` = dropped.
        self._indexed: dict[str, tuple[str, float | None, str | None] | None] = {}
        # v2 AI-turn jobs: run outside the lock in their own pool (``ORCH_LLM_WORKERS``); the pool's threads are made
        # on first use. ``serve`` closes it at shutdown.
        self._job_settings = jobs or JobSettings()
        self.jobs = JobRunner(lambda sid: self._sessions[sid].runner, self.send, self._job_settings.llm_workers)
        # Worker calls waiting outside the lock for the AI turn their step started, per id (event loop only). Such a
        # worker is alive (no ``worker_lost``), and the turn's line is its reply, not a mailbox line (I1).
        self._waiting: dict[str, int] = {}
        # The session's current AI-turn job (the one pending in its ctx), as of the last view, under the lock: a waiting
        # worker call waits for this one only, never for a job that was dropped or replaced (its result is refused).
        # ``_turn_moved`` wakes the waiters when it changes (made on first wait, inside the running loop).
        self._turn_jobs: dict[str, str] = {}
        self._turn_moved: dict[str, asyncio.Event] = {}
        # How many times each id was deleted (``_purge``), in the event loop: a worker call that waited outside the lock
        # compares it with the count when its wait began, so it learns of a DELETE without reading the checkpoint (M1).
        # Per id ever deleted, like ``_locks``.
        self._purges: dict[str, int] = {}
        # What ``get`` serves without the lock: the view as of the last call that built one (written by ``_view``,
        # under the lock), with no actions. Dropped when a call fails after its event was applied, so the next
        # ``get`` reads the checkpoint again. Per id ever seen, like ``_locks``.
        self._views: dict[str, SessionView] = {}
        # v2 grading jobs (plan đợt 3, Task 6): ``_queue_grading`` puts the pending one of a session in ``grading`` with
        # its evidence, under the lock; ``GraderLoop`` takes it from there. ``_queued``: the job last put (or found
        # there) per id, so a call does not write it again. ``_ungraded``: ids whose job could not be put (the queue
        # was down; or a restart has not checked yet): like ``_unsynced``, it keeps the row open and the sweep tries
        # again. ``grading_wake``: set after a put, awaited by the grading loop (made by it, inside the running loop).
        self.grading: GradingQueue = grading if grading is not None else MemoryGradingQueue(clock=clock)
        self._queued: dict[str, str] = {}
        self._ungraded: set[str] = set()
        # The job ``_queue_grading`` failed to put, per id, with its failed tries in a row: the sweep fails the grading
        # once they reach ``ENQUEUE_MAX_FAILURES`` (final review C1), so a job that can never be queued ends.
        self._enqueue_failures: dict[str, tuple[SlowJob, int]] = {}
        self.grading_wake: asyncio.Event | None = None
        # v2 CV analysis (spec 4.2): ``create_v2`` starts it in the background for a screening / ai session with a CV; the
        # plan comes back through ``send(caller="sweeper")`` as ``cv_plan_ready``. ``_cv_tasks`` keeps a strong
        # reference to each task (the loop holds only a weak one) and each drops itself when done. The analyzer runs in
        # its own small pool (``orch-cv``), not the default one: a burst of slow model calls must not hold the threads
        # that every session's FSM step and checkpoint I/O use (same reason as ``JobRunner`` and ``GraderLoop``).
        self._cv_analyzer = cv_analyzer
        self._cv_tasks: set[asyncio.Task[None]] = set()
        self._cv_pool: ThreadPoolExecutor | None = (
            ThreadPoolExecutor(max_workers=2, thread_name_prefix="orch-cv") if cv_analyzer is not None else None)

    # ----- public API ------------------------------------------------------------------

    async def create(self, interview_id: str, request: InterviewRequest,
                     ports: Ports | None = None) -> SessionView:
        """Start a session; one that already exists (here or in the checkpoints) is left alone."""
        self._check_id(interview_id)
        async with self._lock(interview_id):
            if interview_id in self._sessions or await self._has_checkpoint(interview_id):
                session = await self._open(interview_id)
                return await self._view(session, created=False, index=True)
            request = request.model_copy(update={"scheduled_at": self._clock()})  # server time (#19)

            def make() -> tuple[Session, list[dict[str, Any]]]:  # one thread: factory, FSM, trace read
                session = Session.create(interview_id, request, Variant.V3, ports or self.ports_factory(),
                                         self._rules, self._checkpointer)
                return session, session.last_trace

            session, trace = await asyncio.to_thread(make)
            self._sessions[interview_id] = session
            return await self._view(session, created=True, trace=trace, index=True)

    async def create_v2(self, spec: SessionCreate) -> SessionView:
        """Start a v2 session at ``scheduled``: no port is called (no link, no Planning, no Assignment). The only LLM
        work is the CV analysis, started in the background when it is enabled (below).

        Under the session's lock. One that exists with the same body hash is returned as it is now
        (``created=False``); a different body, or a v1 session, is a ``Conflict``.

        A new screening / ai session with a CV also starts the CV analysis in the background (``_analyze_cv``) once it
        is stored; the reply does not wait for it, and an existing session never starts a second one.
        """
        session_id = spec.session_id
        self._check_id(session_id)
        body_hash = session_body_hash(spec)
        async with self._lock(session_id):
            if session_id in self._sessions or await self._has_checkpoint(session_id):
                session = await self._open(session_id)
                if (await self._ctx(session)).create_hash != body_hash:
                    raise Conflict(f"session {session_id!r} exists with a different body")
                return await self._view(session, created=False, index=True)
            ctx = context_from_spec(spec, body_hash, self._rules)  # the body's scheduled_at stays (not the server's)

            def make() -> Session:  # one thread: factory and graph
                return Session.create_from_context(session_id, ctx, self.ports_factory(), self._rules,
                                                   self._checkpointer)

            session = await asyncio.to_thread(make)
            self._sessions[session_id] = session
            view = await self._view(session, created=True, index=True)
            if self._cv_analyzer is not None and ai_speaks(ctx) and ctx.request.cv.strip():
                task = asyncio.get_running_loop().create_task(
                    self._analyze_cv(session_id, ctx.request, self._purges.get(session_id, 0), body_hash))
                self._cv_tasks.add(task)  # a strong reference: the loop keeps only a weak one
                task.add_done_callback(self._cv_tasks.discard)
            return view

    async def _analyze_cv(self, session_id: str, request: InterviewRequest, purges: int, body_hash: str) -> None:
        """Background task of ``create_v2`` (spec 4.2): run the CV analysis in the ``orch-cv`` pool, outside every lock,
        and attach the plan with ``send(caller="sweeper")`` (``cv_plan_ready``; the FSM ignores it when the session
        ended or already has a plan, or its body hash is not ``body_hash``, the body this analysis read).
        ``create_v2`` does not wait for it. ``purges`` is the count of deletes of this id when the session was created:
        if it changed, the id was deleted (and maybe made again) meanwhile, so the plan is dropped (``stale``) rather
        than put on another session. It never raises but for its own cancellation (``close_cv``): a failed analysis, a
        session deleted meanwhile (``KeyError``) or any other error leaves the session as it is. Logs: id, outcome,
        seconds only, never the CV or the JD; ``attached`` and ``no_plan`` at INFO, the rest at WARNING.
        """
        analyzer, pool = self._cv_analyzer, self._cv_pool
        assert analyzer is not None and pool is not None  # only started when there is one
        start, outcome = time.monotonic(), "no_plan"
        try:
            plan = await asyncio.get_running_loop().run_in_executor(pool, analyzer, session_id, request)
            if plan is not None:
                if self._purges.get(session_id, 0) != purges:
                    outcome = "stale"
                else:
                    await self.send(session_id, {"type": "cv_plan_ready", "plan": plan.model_dump(mode="json"),
                                          "body_hash": body_hash}, caller="sweeper")
                    outcome = "attached"
        except asyncio.CancelledError:
            logger.warning("session %s cv analysis: cancelled, %.1fs", session_id, time.monotonic() - start)
            raise
        except Exception as exc:  # noqa: BLE001 - a background task must never break the session
            outcome = f"failed:{type(exc).__name__}"
        level = logging.INFO if outcome in ("attached", "no_plan") else logging.WARNING
        logger.log(level, "session %s cv analysis: %s, %.1fs", session_id, outcome, time.monotonic() - start)

    async def close_cv(self) -> None:
        """At shutdown: cancel the CV analyses not done and stop their pool. A call already inside the LLM cannot be
        stopped; its thread ends on its own and its plan is dropped. The sessions are untouched (no plan)."""
        tasks = list(self._cv_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._cv_pool is not None:
            self._cv_pool.shutdown(wait=False, cancel_futures=True)

    async def send(self, interview_id: str, event: dict, *, follow_up: EventHook | None = None,
                   action_filter: ActionFilter | None = None,
                   caller: Literal["backend", "worker", "sweeper", "job"] | None = None) -> SessionView:
        """`_send` plus one tracing span per event (``app/tracing.py``; a no-op unless TRACING_ENABLED)."""
        started = time.time()
        try:
            view = await self._send(interview_id, event, follow_up=follow_up, action_filter=action_filter, caller=caller)
        except BaseException as exc:
            tracing.record_event(interview_id, event, caller, started, time.time(), error=type(exc).__name__)
            raise
        tracing.record_event(interview_id, event, caller, started, time.time(), view=view)
        return view

    async def _send(self, interview_id: str, event: dict, *, follow_up: EventHook | None = None,
                    action_filter: ActionFilter | None = None,
                    caller: Literal["backend", "worker", "sweeper", "job"] | None = None) -> SessionView:
        """Apply one external event (stamped with the server clock) and return the actions.

        ``caller`` says who sends. ``None`` is the v1 rule: a backend event (``BACKEND_EVENTS``) by its type.
        ``"backend"`` and ``"sweeper"`` (v2) always put the actions in the outbox (``actions == []`` and ``queued``);
        ``"worker"`` always takes the outbox first, then its own actions, and empties it. ``send`` trusts
        ``caller``: who may send which event type and ``actor`` is checked by the HTTP layer (``auth``).
        ``"job"`` is in-process only (``JobRunner``; HTTP never passes it): the result of a slow job (``JOB_EVENTS``,
        with its ``job_id``), applied under the lock, its actions put in the outbox as for ``"backend"``. No other
        caller may send a job result with a ``job_id``.
        An event with an ``event_id`` already seen (reply stored, or id in the checkpoint after a crash) is
        answered with ``duplicate=True`` and never applied twice, also after a 500 or a crash between the two
        checkpoint writes of one event (the actions of that first attempt are then lost: ``actions == []``); an event the session type does not accept
        is a ``BadRequest`` and is not applied. Replies are saved in ``self.registry`` (F17: not in the checkpoint).
        I1: in Q&A or the review window, a ``candidate_spoke`` that arrives while the outbox holds a
        ``say`` only gets the outbox; its text is held and becomes the start of the next
        ``candidate_spoke``, so it never answers a question not yet heard. A pending AI turn that runs with no
        worker call waiting for it counts as such a ``say``: its line will reach the worker through the outbox.
        A held line is applied on its own before any event that finds the deadline due (stamped just before the
        deadline) and before a ``candidate_left``. With an item open, the line is applied at once, after the outbox.

        v2 AI turns: the steps of the call record them as jobs, and ``JobRunner`` starts them before the lock is let go.
        A call that is not ``"backend"``/``"sweeper"``/``"job"`` and started one waits for it outside the lock, at most
        ``ORCH_REPLY_WAIT_S`` (a job's follow-up job too), then takes what reached the outbox meanwhile after its own
        actions: the worker gets the line in the same reply as before. Past the wait it gets what there is, and the
        line comes with its next call. The saved reply (``event_id``) is the one after the wait.

        v2 worker clock (spec 3.6): every call with ``caller="worker"`` restarts the session's silence time when it
        starts and again when it ends (an idle tick too); ``worker_lost`` (``STORE_EVENTS``) is accepted from ``caller="sweeper"`` only, and is applied
        only if, under the session's lock, the silence is still long enough (the worker may have called first) and no
        worker call is waiting for its AI turn. An event not applied for that reason comes back with ``rejected`` set.

        ``KeyError`` (no such session) and ``ValueError`` (bad id or event; ``BadRequest`` for an event) come
        from the checks before the event is applied. Anything that fails after that is a ``RuntimeError``: the
        event is already in the checkpoint, so it is a server fault, not a bad request.
        """
        self._check_id(interview_id)
        # validate before waiting for the lock
        ev = self._parse(self._stamp(event), store_ok=caller == "sweeper", job=caller == "job")
        async with self._lock(interview_id), self._worker_call_ends(interview_id, caller):
            # Stamp again: events queued on the lock must not carry a time older than the
            # follow-ups of the call ahead of them (ts must never go backwards). A job's result counts from now too.
            now = self._clock()
            ev = ev.model_copy(update={"ts": now})
            session = await self._open(interview_id)
            ctx = await self._ctx(session)
            if caller == "worker" and ctx.spec is not None and (ctx.state in _ROOM_STATES or interview_id in self._watch):
                self._watch[interview_id] = Watch(last_at=now)  # alive (a call that fails early still shows it)
            if ev.event_id is not None:
                seen = await self._seen(interview_id, ev.event_id, session, ctx)
                if seen is not None:
                    return seen
            if ctx.spec is not None and not allowed_for_session(ev.type, ctx.spec):
                raise BadRequest([{"loc": ["type"], "type": "not_for_session_type"}],
                                 f"event {ev.type!r} is not for this session type")
            backend = ev.type in BACKEND_EVENTS if caller is None else caller in ("backend", "sweeper", "job")
            lost_stage: int | None = None
            if ev.type == "worker_lost":
                # a worker call waiting for its AI turn is a live worker
                checked = None if self._waiting.get(interview_id) else self._check_worker_lost(interview_id, ctx, ev, now)
                if checked is None:  # the worker called first, or there is nothing more to say
                    view = await self._view(session, index=True)
                    return view.model_copy(update={"rejected": ["worker_lost: not due"]})
                ev, lost_stage = checked
            if ev.type == "job_lost" and all(j.job_id != ev.job_id for j in self._lost_turn_jobs(interview_id, ctx, now)):
                view = await self._view(session, index=True)  # it ran on, or its result came first
                return view.model_copy(update={"rejected": ["job_lost: not due"]})
            first: Event | None = None  # held lines applied on their own before this event
            if interview_id in self._held or ev.type == "candidate_spoke":
                due = ctx.deadline is not None and now >= ctx.deadline
                if interview_id in self._held and (due or ev.type == "candidate_left"):
                    # before the deadline fires (it may end the session) or the candidate leaves
                    at = min(now, ctx.deadline - _HELD_EPS_S) if due else now
                    text, held_asr = self._take_held(interview_id)
                    held_parts = self._take_held_parts(interview_id)
                    body = {"type": "candidate_spoke", "text": text,
                            "ts": max(at, self._held_at.pop(interview_id, at))}
                    started = self._held_start.pop(interview_id, None)
                    if started is not None:
                        body["speech_s"] = round(body["ts"] - started, 3)
                    first = self._parse(body)  # without asr: a held line is never lost over audit data
                    if held_asr:
                        first = first.model_copy(update={"asr": clean_asr(held_asr)})
                    if held_parts is not None:
                        first = first.model_copy(update={"parts": held_parts})
                elif ev.type == "candidate_spoke" and not due and self._line_pending(interview_id, ctx) \
                        and (ctx.state == S.in_qa or (ctx.state == S.in_coding and ctx.post_problem_open)):
                    # I1: hand over the queued question first; this line waits (not applied, not lost)
                    self._held.setdefault(interview_id, []).append(ev.text)
                    self._held_parts.setdefault(interview_id, []).extend(ev.parts or [TurnPart(ref=None, text=ev.text)])
                    if ev.asr:
                        held = self._held_asr.setdefault(interview_id, [])
                        held.extend(x.model_dump(mode="json") for x in ev.asr)
                        del held[ASR_MAX_SEGMENTS:]  # bounded: the first segments are kept (Claude chọn)
                    self._held_at[interview_id] = now
                    if ev.speech_s is not None:  # the earliest start of the held lines stays
                        started = ev.ts - ev.speech_s
                        self._held_start[interview_id] = min(started, self._held_start.get(interview_id, started))
                    return await self._reply(interview_id, await self._view(session, index=True), backend=False,
                                             event_id=ev.event_id)
                elif ev.type == "candidate_spoke" and interview_id in self._held:
                    self._held_at.pop(interview_id, None)
                    text, held_asr = self._take_held(interview_id, ev.text)
                    held_parts = self._take_held_parts(interview_id, ev.parts or [TurnPart(ref=None, text=ev.text)])
                    update: dict[str, Any] = {"text": text, "parts": held_parts}  # held pieces, then this event's own
                    own = None if ev.speech_s is None else ev.ts - ev.speech_s
                    known = [x for x in (self._held_start.pop(interview_id, None), own) if x is not None]
                    # the merged turn began with its first line; one too far back to believe leaves the closing line's own
                    for start in (min(known) if known else None, own):
                        if start is not None and 0 <= ev.ts - start <= SPEECH_S_MAX:
                            update["speech_s"] = ev.ts - start
                            event = {**event, "speech_s": update["speech_s"]}
                            break
                    asr = clean_asr(held_asr + [x.model_dump(mode="json") for x in ev.asr or []])
                    if asr:  # held segments first, then this event's own, trimmed to the cap
                        update["asr"] = asr
                    ev = ev.model_copy(update=update)
                    event = {**event, "text": ev.text}
                    event.pop("parts", None)
                    if held_parts is not None:
                        event["parts"] = [x.model_dump(mode="json") for x in held_parts]
                    if asr:
                        event["asr"] = [x.model_dump(mode="json") for x in asr]
            if ev.type == "tick" and self._skip_idle_ticks and first is None:  # a due deadline is never idle
                ctx, pending = await asyncio.to_thread(self._snapshot, session)
                if not pending and self._is_idle(ctx, now):
                    # same result as the FSM, minus a checkpoint; a worker's tick still takes the outbox, while a
                    # sweeper's or the backend's leaves it for the worker (I1)
                    idle = await self._reply(interview_id, await self._view(session, index=True), backend=backend,
                                             event_id=ev.event_id)
                    return idle.model_copy(update={"idle": True})
            try:
                trace = await asyncio.to_thread(session.send, first) if first is not None else []
                trace += await asyncio.to_thread(session.send, ev)
                if lost_stage is not None and interview_id in self._watch:
                    self._watch[interview_id].stage = lost_stage  # after the event is in: a failed one is tried again
                if follow_up is not None:
                    # Called once with the ctx after the event; its events do not call it again [R3#10].
                    # All are validated before the first is sent, so a bad one applies none.
                    extras = [self._parse(self._stamp(x))
                              for x in follow_up(await self._ctx(session), {**event, "ts": now})]
                    for extra in extras:
                        extra = extra.model_copy(update={"ts": self._clock()})
                        trace += await asyncio.to_thread(session.send, extra)
                started = await self._start_jobs(interview_id, session, trace)
                view = await self._view(session, trace=trace, action_filter=action_filter, index=True)
                if ev.type == "transcript_revised":  # the outcome only (stored, or why not) and the size, never the words
                    logger.info("session %s transcript revised: %s, %d chars", interview_id,
                                view.rejected[0] if view.rejected else "stored", len(ev.text))
                if not started or backend:
                    return await self._reply(interview_id, view, backend=backend, event_id=ev.event_id)
                taken = self._deliver(interview_id, view, backend=False)
                self._waiting[interview_id] = self._waiting.get(interview_id, 0) + 1  # until the wait ends
                purges = self._purges.get(interview_id, 0)
            except Exception as exc:
                self._views.pop(interview_id, None)  # the next ``get`` reads the checkpoint, not a stale view
                self._unindexed.add(interview_id)  # the event may be in the checkpoint: the sweep rewrites the row
                self._unsynced.add(interview_id)  # ... and copies its webhooks
                raise RuntimeError(f"session {interview_id!r}: event {ev.type!r} was applied but "
                                   f"the call failed: {type(exc).__name__}: {exc}") from exc
        return await self._reply_after_turn(interview_id, taken, caller=caller, event_id=ev.event_id, purges=purges)

    async def get(self, interview_id: str, *, caller: str | None = None) -> SessionView:
        """The session view, without the lock: the one the last call built (``_views``), so a ``get`` never waits for
        a step. A session no call has built a view of since the start (a restart) is read once from its checkpoint,
        under the lock. ``caller="worker"`` (the worker-key GET over HTTP) is a sighting of the worker: it restarts
        the worker-lost watch like the end of a worker call (spec 3.6, the keepalive of a worker that is waiting on a
        long turn). Nothing else changes: no event, no FSM step, no checkpoint, no webhook."""
        self._check_id(interview_id)
        watch = self._watch.get(interview_id)
        if caller == "worker" and watch is not None:
            watch.last_at, watch.stage = self._clock(), 0
        view = self._views.get(interview_id)
        if view is not None:
            return view
        async with self._lock(interview_id), self._worker_call_ends(interview_id, caller):
            return await self._view(await self._open(interview_id))

    async def vocabulary(self, interview_id: str) -> SessionVocabulary:
        """Technical terms for the worker's ASR correction; read-only.

        Takes the interview's lock only to open the session and read its ctx (like ``get``); the terms are built
        after it is released. Never touches the outbox or the held lines, and returns no candidate text.
        ``KeyError`` / ``ValueError`` as for ``get``.
        """
        self._check_id(interview_id)
        async with self._lock(interview_id):
            session = await self._open(interview_id)
            ctx = await self._ctx(session)
            if ctx.state.value in END_STATES:
                self._sessions.pop(interview_id, None)  # as _view: an ended session is not kept open
        phase = "coding" if ctx.state == S.in_coding else "qa"
        terms = await asyncio.to_thread(build_vocabulary, jd=ctx.request.jd, cv=ctx.request.cv, plan=ctx.plan,
                                        assignment=ctx.assignment, phase=phase)
        return SessionVocabulary(interview_id=interview_id, phase=phase, terms=terms)

    async def _v2_ctx(self, interview_id: str) -> InterviewContext:
        """The ctx of a v2 session, read under its lock like ``vocabulary``; an ended session is not kept open.
        ``KeyError`` for an unknown id or a v1 session (it has no v2 documents)."""
        self._check_id(interview_id)
        async with self._lock(interview_id):
            session = await self._open(interview_id)
            ctx = await self._ctx(session)
            if ctx.state.value in END_STATES:
                self._sessions.pop(interview_id, None)
        if ctx.spec is None:
            raise KeyError(interview_id)
        return ctx

    async def report(self, interview_id: str) -> ReportV2:
        """The newest v2 report (``GET /sessions/{id}/report``); read-only. Before the first one: ``NotReady`` with the
        grading's state for HR: ``failed`` once the session failed, ``queued`` while it is ``evaluating`` (waiting for
        its evidence or for a grader; the queue does not tell a claimed job from a waiting one on this path, so
        ``running`` is not reported), ``None`` when no grading is on the way."""
        ctx = await self._v2_ctx(interview_id)
        if ctx.report_v2 is None:
            raise NotReady("report_not_ready", "failed" if ctx.state == S.failed
                           else "queued" if ctx.state == S.evaluating else None)
        return ctx.report_v2

    async def evidence(self, interview_id: str) -> SessionEvidence:
        """The newest evidence pack (``GET /sessions/{id}/evidence``), packed from the ctx as it is now at
        ``ctx.evidence_version``; ``NotReady`` before the first packing."""
        ctx = await self._v2_ctx(interview_id)
        if ctx.evidence_version < 1:
            raise NotReady("evidence_not_ready")
        return await asyncio.to_thread(build_evidence, ctx, ctx.evidence_version)

    async def asr_log(self, interview_id: str) -> dict[str, Any]:
        """Raw STT segments and fixer replacements of the session, for the dev-only route; read-only.

        ``current`` is this attempt, ``history`` one list per archived attempt; each entry carries ``text``, the
        turn's (fixed) content. Holds candidate text: never logged, never meant for the backend. Like ``get``,
        takes the lock only to open the session and read its ctx. ``KeyError`` / ``ValueError`` as for ``get``.
        """
        self._check_id(interview_id)
        async with self._lock(interview_id):
            session = await self._open(interview_id)
            ctx = await self._ctx(session)
            if ctx.state.value in END_STATES:
                self._sessions.pop(interview_id, None)  # as _view: an ended session is not kept open

        def dump(entries: list[AsrLogEntry], turns: list[TranscriptTurn]) -> list[dict[str, Any]]:
            return [{**x.model_dump(mode="json"),
                     "text": turns[x.turn_index].content if x.turn_index < len(turns) else ""} for x in entries]

        return {"interview_id": interview_id,
                "current": dump(ctx.asr_log, ctx.transcript.turns if ctx.transcript else []),
                "history": [dump(a.asr_log, a.transcript.turns) for a in ctx.history]}

    async def delete(self, interview_id: str) -> dict[str, int]:
        """Delete a finished v2 session and everything stored for it (``DELETE /sessions/{id}``, spec 1); afterwards
        every call with this id is a ``KeyError`` (404). ``KeyError`` for an unknown id or a v1 session; ``Conflict``
        (409) while the session is not ``completed`` / ``canceled`` / ``failed``. Returns the rows removed per store."""
        self._check_id(interview_id)
        async with self._lock(interview_id):
            ctx = await self._ctx(await self._open(interview_id))
            if ctx.spec is None:
                raise KeyError(interview_id)  # v1 has no such route
            if ctx.state not in ENDED:
                raise Conflict(f"session is {ctx.state.value}: only a finished session can be deleted")
            return await self._purge(interview_id)

    async def _purge(self, interview_id: str) -> dict[str, int]:
        """Remove every trace of the session; under its lock. Everything that can be rebuilt goes first (the caches of
        the session and its view, the AI-turn jobs), then the stores, and the checkpoint last: a failure half way leaves
        the session whole enough for a second ``DELETE`` (or the retention sweep, which keeps its finished mark until
        the very last step) to finish the job. Each step is safe to repeat. Logs: ids and row counts only."""
        sid = interview_id
        self._sessions.pop(sid, None)
        self._views.pop(sid, None)
        self.jobs.cancel(sid)
        counts = {"grading": await asyncio.to_thread(self.grading.purge, sid),
                  "webhooks": await asyncio.to_thread(self.webhook_outbox.purge, sid)}
        counts["report_file"] = await asyncio.to_thread(self._remove_report, sid)
        await asyncio.to_thread(self._checkpointer.delete_thread, sid)
        self._purges[sid] = self._purges.get(sid, 0) + 1  # the session is gone: a worker call still waiting saves nothing
        counts["registry"] = await asyncio.to_thread(self.registry.purge, sid)
        self._forget(sid)
        logger.info("session %s deleted: %d grading, %d webhook, %d registry, %d report file row(s)", sid,
                    counts["grading"], counts["webhooks"], counts["registry"], counts["report_file"])
        return counts

    def _forget(self, sid: str) -> None:
        """Drop the memory the store keeps for ``sid`` (not its lock: a call queued on it must meet the same lock as a
        later ``create_v2``; nor ``_waiting``, which the waiting call itself counts down). A worker call still waiting for
        its turn is woken: it finds no checkpoint, saves no reply and ends with ``KeyError``."""
        for per_id in (self._outbox, self._held, self._held_at, self._held_asr, self._held_parts, self._held_start, self._webhook_hw, self._indexed,
                       self._watch, self._turn_jobs, self._views, self._queued, self._enqueue_failures):
            per_id.pop(sid, None)
        for ids in (self._unindexed, self._unsynced, self._ungraded, self._finished_marked):
            ids.discard(sid)
        for key in (sid, f"sync:{sid}", f"grade:{sid}", f"index:{sid}", f"reindex:{sid}", f"worker:{sid}"):
            self._sweep_failures.pop(key, None)
        moved = self._turn_moved.pop(sid, None)
        if moved is not None:
            moved.set()

    def _remove_report(self, interview_id: str) -> int:
        """Delete the v1 report file ``_write_report`` wrote for this id, if there is one (a v2 session finished
        before final review M4 may have one); how many files went."""
        if self._report_dir is None:
            return 0
        path = self._report_dir / f"{interview_id}.json"
        try:
            path.unlink()
        except FileNotFoundError:
            return 0
        return 1

    # ----- internals -------------------------------------------------------------------

    def _lock(self, interview_id: str) -> asyncio.Lock:
        return self._locks.setdefault(interview_id, asyncio.Lock())

    @staticmethod
    def _check_id(interview_id: str) -> None:
        """Ids name report files and lock entries: refuse odd ones before they reach either."""
        if not _SAFE_ID.fullmatch(interview_id):
            raise UnsafeId(f"unsafe interview id: {interview_id!r}")

    def _stamp(self, event: dict) -> dict:
        """Copy of ``event`` with ``ts`` = server clock, whatever the body said."""
        if not isinstance(event, dict):
            raise BadRequest([{"loc": [], "type": "dict_type"}], "bad event: not an object")
        return {**event, "ts": self._clock()}

    @staticmethod
    def _parse(event: dict, store_ok: bool = False, job: bool = False) -> Event:
        """Validate ``event``; ``store_ok`` also lets through the events only the store makes (``STORE_EVENTS``).

        ``job``: only a job's result (``JOB_EVENTS``), and it must carry its ``job_id``. Without ``job`` a result
        type with a ``job_id`` is refused, so no outside caller can answer a pending job (``worker_closed.job_id``
        is the worker's LiveKit job, another thing)."""
        try:
            ev = EVENT_ADAPTER.validate_python(event)
        except ValidationError as exc:  # a ValueError too; ``str(exc)`` would repeat the input, so it is not used
            raise BadRequest(safe_errors(exc, Event), "bad event") from exc
        allowed = JOB_EVENTS if job else EXTERNAL_EVENTS | STORE_EVENTS if store_ok else EXTERNAL_EVENTS
        if ev.type not in allowed:
            raise BadRequest([{"loc": ["type"], "type": "value_error"}],
                             f"{ev.type!r} is produced by the runner, not sent from outside")
        if ev.type in JOB_EVENTS and job != (getattr(ev, "job_id", None) is not None):
            raise BadRequest([{"loc": ["job_id"], "type": "value_error"}],
                             "a job's result carries its job_id, and only a job's result does")
        return ev

    async def _seen(self, interview_id: str, event_id: str, session: Session,
                    ctx: InterviewContext) -> SessionView | None:
        """The answer to a resent ``event_id``, or ``None`` when it is new (under the interview's lock).

        The stored reply first: exactly what the first call returned, ``actions`` included. Else the id is in the
        checkpoint (the reply write was lost) or in a half-done step (the step failed with a 500 or the process
        died before it ran): that step is finished first, then the current view with no actions. None of these
        touches the outbox or the held lines.
        """
        stored = await asyncio.to_thread(self.registry.get_reply, interview_id, event_id)
        if stored is not None:
            return SessionView.model_validate({**stored, "duplicate": True})
        if event_id in await asyncio.to_thread(session.pending_event_ids):
            # The event reached the checkpoint but its step failed or the process died before it ran: finish
            # that step once (as ``Session.send`` does), so the event is applied once and the view is current.
            try:
                trace = await asyncio.to_thread(session.finish_pending)
            except Exception as exc:
                raise RuntimeError(f"session {interview_id!r}: event {event_id!r} is waiting in a step that "
                                   f"failed again: {type(exc).__name__}: {exc}") from exc
            await self._start_jobs(interview_id, session, trace)  # the AI turn that step asked for (no one waits)
            return (await self._view(session, index=True)).model_copy(update={"duplicate": True})
        if event_id in ctx.applied_event_ids:
            return (await self._view(session, index=True)).model_copy(update={"duplicate": True})
        return None

    async def _reply(self, interview_id: str, view: SessionView, *, backend: bool,
                     event_id: str | None) -> SessionView:
        """``_deliver``, then save the reply under ``event_id``."""
        return await self._save_reply(interview_id, self._deliver(interview_id, view, backend=backend), event_id)

    async def _save_reply(self, interview_id: str, view: SessionView, event_id: str | None) -> SessionView:
        """Save ``view`` as the reply to ``event_id``; a failed save only logs (the id is in the checkpoint)."""
        if event_id is not None:
            try:  # plain JSON, so every registry stores the same thing
                await asyncio.to_thread(self.registry.save_reply, interview_id, event_id, view.model_dump(mode="json"))
            except Exception as exc:
                logger.warning("session %s: reply of event %s not saved (%s)", interview_id, event_id,
                               type(exc).__name__)
        return view

    async def _start_jobs(self, interview_id: str, session: Session, trace: list[dict[str, Any]]) -> bool:
        """Under the lock, after the steps of a call: start the AI-turn jobs they issued (trace ``job_started``) that
        are still pending (a later step of the call may have replaced one). ``True`` if one was started."""
        issued = {t["job_started"] for t in trace if t.get("job_started") is not None}
        if not issued:
            return False
        ctx = await self._ctx(session)
        jobs = [j for j in ctx.pending_jobs if j.kind == "agent_turn" and j.job_id in issued]
        for job in jobs:
            self.jobs.start(interview_id, job, ctx)
        return bool(jobs)

    async def _reply_after_turn(self, interview_id: str, taken: SessionView, *, caller: str | None,
                                event_id: str | None, purges: int) -> SessionView:
        """The end of a call whose step started an AI turn: ``taken`` is its reply so far (outbox, then its own
        actions), already out of the outbox. Wait outside the lock until the session has no job running, at most
        ``ORCH_REPLY_WAIT_S``; then, under the lock, add what reached the outbox meanwhile (the turn's line) after
        ``taken``'s actions, take the newest view for the rest, and save that as the reply.

        ``purges``: the session's delete count when the wait began; a ``DELETE`` meanwhile (``_purge``) ends the call
        with ``KeyError`` and saves nothing. Cancelled or failed before the reply is saved (the request went away,
        shutdown, a bug): the actions it holds go back to the front of the outbox, so the worker's next call still gets
        them, in order. The job itself goes on."""
        loop = asyncio.get_running_loop()
        end = loop.time() + self._job_settings.reply_wait_s
        holding = taken.actions  # out of the outbox, not handed to anyone yet
        try:
            while (left := end - loop.time()) > 0:
                job_id = self._turn_jobs.get(interview_id)
                task = self.jobs.task(interview_id, job_id) if job_id is not None else None
                if task is None:
                    break  # no current turn job running (done, dropped or replaced): nothing more to wait for
                moved = asyncio.ensure_future(self._turn_moved.setdefault(interview_id, asyncio.Event()).wait())
                try:  # the job ends, or the current turn job changes (applied, dropped, replaced, a follow-up)
                    await asyncio.wait({task, moved}, timeout=left, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    moved.cancel()  # never the job itself
            async with self._lock(interview_id), self._worker_call_ends(interview_id, caller):
                if self._purges.get(interview_id, 0) != purges:  # deleted while this call waited: save nothing
                    holding = []
                    raise KeyError(interview_id)
                holding = taken.actions + self._outbox.pop(interview_id, [])
                newest = self._views.get(interview_id, taken)
                view = newest.model_copy(update={"actions": holding, "rejected": taken.rejected,
                                                 "retracted": taken.retracted})
                holding = []  # from here the saved reply has them: a resend gets them, the outbox must not
                return await self._save_reply(interview_id, view, event_id)
        except BaseException:
            if holding:
                self._outbox[interview_id] = holding + self._outbox.get(interview_id, [])
            raise
        finally:
            self._waiting[interview_id] -= 1
            if not self._waiting[interview_id]:
                del self._waiting[interview_id]

    def _deliver(self, interview_id: str, view: SessionView, *, backend: bool) -> SessionView:
        """Outbox step of ``send``, under the interview's lock: queue (backend) or drain (worker)."""
        if view.state not in _HOLD_STATES:  # N3: nothing to apply a held line to any more
            self._held.pop(interview_id, None)
            self._held_at.pop(interview_id, None)
            self._held_asr.pop(interview_id, None)
            self._held_parts.pop(interview_id, None)
            self._held_start.pop(interview_id, None)
        if backend:
            if view.actions:
                self._outbox.setdefault(interview_id, []).extend(view.actions)  # no empty entries
            return view.model_copy(update={"actions": [], "queued": len(view.actions)})
        queued = self._outbox.pop(interview_id, [])
        return view.model_copy(update={"actions": queued + view.actions}) if queued else view

    def _say_queued(self, interview_id: str) -> bool:
        return any("say" in a for a in self._outbox.get(interview_id, []))

    def _lost_turn_jobs(self, interview_id: str, ctx: InterviewContext, now: float) -> list[SlowJob]:
        """The AI-turn jobs of ``ctx`` taken for lost: pending, past ``ORCH_AGENT_JOB_TIMEOUT_S`` and run by no one in
        this process (a restart, a cancelled job). A job still running is never lost, however late: the LLM client's
        own timeouts bound it. Under the session's lock when the answer is acted on."""
        timeout = self._job_settings.agent_job_timeout_s
        return [j for j in ctx.pending_jobs if j.kind == "agent_turn" and now >= j.issued_at + timeout
                and not self.jobs.is_running(interview_id, j.job_id)]

    def _sweeper_ticks(self, ctx: InterviewContext, now: float) -> bool:
        """Whether the sweeper may tick this session now: a tick is due (``tick_due_at``). A screening/ai session inside a
        part has none, because a tick would ignore the "do not talk over the candidate" rule (nudges, warnings); its row
        is due for a lost AI-turn job only, or is stale. Read under the lock, in ``_sweep_lost_job``."""
        if not ai_speaks(ctx):
            return True  # everything else keeps the old rule: the row said a tick is due, the FSM checks
        due = tick_due_at(ctx, self._rules)
        return due is not None and now >= due

    def _track_turn_job(self, ctx: InterviewContext) -> None:
        """Under the lock, from the ctx a view is built of: remember the session's pending AI-turn job, and wake the
        waiting worker calls when it changed."""
        sid = ctx.interview_id
        turn = next((j.job_id for j in ctx.pending_jobs if j.kind == "agent_turn"), None)
        if turn == self._turn_jobs.get(sid):
            return
        if turn is None:
            del self._turn_jobs[sid]
        else:
            self._turn_jobs[sid] = turn
        moved = self._turn_moved.pop(sid, None)
        if moved is not None:
            moved.set()

    def _line_pending(self, interview_id: str, ctx: InterviewContext) -> bool:
        """I1: an agent line the worker has not been handed yet will reach it through the outbox: a ``say`` waits
        there, or the pending AI turn is running and no worker call is waiting for it (its line goes to the outbox)."""
        if self._say_queued(interview_id):
            return True
        return not self._waiting.get(interview_id) and any(
            self.jobs.is_running(interview_id, j.job_id) for j in ctx.pending_jobs if j.kind == "agent_turn")

    def _take_held(self, interview_id: str, text: str | None = None) -> tuple[str, list[dict]]:
        """Held lines (arrival order) plus ``text``, as one utterance, with the held ASR segments; the held
        entries are removed."""
        line = " ".join(self._held.pop(interview_id) + ([text] if text is not None else []))
        return line, self._held_asr.pop(interview_id, [])

    def _take_held_parts(self, interview_id: str, last: list[TurnPart] | None = None) -> list[TurnPart] | None:
        """Pieces of the held lines plus ``last`` (the closing event's), removed from the hold. ``None`` when no piece has
        a ref: nobody can revise the turn, so it stays a legacy one (empty ``parts``)."""
        parts = self._held_parts.pop(interview_id, []) + (last or [])
        return parts if any(p.ref is not None for p in parts) else None

    def _is_idle(self, ctx: InterviewContext, now: float) -> bool:
        due = next_due(ctx, self._rules)
        return due is None or now < due

    async def _has_checkpoint(self, interview_id: str) -> bool:
        """The one place that asks the checkpointer whether a session exists."""
        config = {"configurable": {"thread_id": interview_id}}
        return await asyncio.to_thread(self._checkpointer.get_tuple, config) is not None

    async def _open(self, interview_id: str) -> Session:
        """The cached session, else re-opened from its checkpoints, else ``KeyError``."""
        session = self._sessions.get(interview_id)
        if session is not None:
            return session
        if not await self._has_checkpoint(interview_id):
            raise KeyError(interview_id)

        def attach() -> Session:  # factory and attach in one thread (a live factory builds a client)
            ports = self.ports_factory()
            try:
                return Session.attach(interview_id, ports, self._checkpointer, self._rules)
            except ValueError as exc:  # checkpoints exist but hold no session state
                raise KeyError(interview_id) from exc

        session = await asyncio.to_thread(attach)
        self._sessions[interview_id] = session
        return session

    @staticmethod
    async def _ctx(session: Session) -> InterviewContext:
        return await asyncio.to_thread(lambda: session.ctx)

    @staticmethod
    def _snapshot(session: Session) -> tuple[InterviewContext, bool]:
        """ctx plus whether a crash left a step half done (Session.send finishes it first, #30).

        Reads the graph through Session's private fields: Session has no accessor and graph.py
        is not ours to change (Claude chọn).
        """
        pending = session._graph.get_state(session._config).next == ("step",)
        return session.ctx, pending

    async def _view(self, session: Session, *, created: bool = False, trace: list[dict[str, Any]] | None = None,
                    action_filter: ActionFilter | None = None, index: bool = False) -> SessionView:
        """Build the view from the final ctx, then write the report / drop an ended session.

        ``index=True`` (calls that may change the state) also brings the session's row in the registry up to date:
        dropped when the session is ``completed`` or ``canceled``, else its state and next sweep time."""
        ctx = await self._ctx(session)
        trace = trace or []
        problem = None  # the item on screen, for ui:problem (only while an item is open)
        if ctx.state == S.in_coding and not ctx.post_problem_open:
            problem = {"index": ctx.problem_index, "total": len(ctx.directive.problems),
                       "deadline": ctx.deadline}
        language = ctx.spec.language if ctx.spec is not None else "vi"  # a v1 session is Vietnamese
        actions = actions_from_trace(trace, problem, language)
        if action_filter is not None:
            actions = action_filter(ctx, actions)
        extra: dict[str, Any] = {}
        progress = progress_of(ctx)
        if ctx.spec is not None:  # v2: its own progress, no voice or screen actions, its type and HR options
            actions = v2_actions(ctx.spec, actions)
            progress = progress_v2(ctx)
            extra = {"session_type": ctx.spec.session_type.value,
                     "mode": ctx.spec.mode.value if ctx.spec.mode is not None else None,
                     "hr_decision": hr_decision_of(ctx)}
        state = ctx.state.value
        if index:  # before the report: a failing report write must not skip the row (C1)
            await self._sync_outbox(session, ctx)  # first: a row is dropped only once its webhooks are queued
            await self._queue_grading(ctx)  # ... and its grading job is in the queue
            await self._index(ctx)
        if state in _REPORT_STATES and ctx.spec is None:  # v1 only: a v2 report lives in the ctx (M4)
            await asyncio.to_thread(self._write_report, ctx)
        if state in END_STATES:
            self._sessions.pop(session.interview_id, None)  # next call attaches again
        view = SessionView(interview_id=session.interview_id, state=state, created=created, actions=actions,
                           rejected=[t["rejected"] for t in trace if t["rejected"] is not None],
                           retracted=sum(fx["lines"] for t in trace for fx in t["effects"]
                                         if fx.get("type") == "reply_retracted"),
                           progress=progress, hr_questions=hr_questions_of(ctx), last_seq=ctx.webhook_seq, **extra)
        self._track_turn_job(ctx)
        # what ``get`` serves until the next view: the state now, nothing to do (actions are a call's own)
        self._views[session.interview_id] = view.model_copy(update={"created": False, "actions": [], "rejected": [],
                                                                    "retracted": 0})
        return view

    async def _sync_outbox(self, session: Session, ctx: InterviewContext) -> bool:
        """Copy the webhooks the checkpoint holds and the queue does not into ``webhook_outbox``; ``False`` on failure.

        Everything above the queue's high-water mark is copied: the last step's list (``last_webhooks``) when it starts
        exactly at ``hw + 1`` and ends at ``ctx.webhook_seq``, else the history walk ``webhooks_since(hw)`` (a call can
        run several steps, and a crash can leave a gap). ``enqueue`` skips what is already there, so a copy is safe to
        repeat. A failure never fails the call (the event is in the checkpoint): the id goes into ``_unsynced``, which
        keeps its row open and makes the next sweep copy again; logged at ERROR with the class name only, throttled.
        A v1 session has no webhooks.
        """
        if ctx.spec is None:
            return True
        sid = ctx.interview_id
        try:
            hw = self._webhook_hw.get(sid)
            if hw is None:
                hw = await asyncio.to_thread(self.webhook_outbox.high_water, sid)
            if ctx.webhook_seq > hw:
                now = self._clock()

                def copy_hooks() -> bool:  # one thread: the checkpoint read and the write; True = history had a gap
                    gap = False
                    hooks = session.last_webhooks
                    if not (hooks and hooks[0]["seq"] == hw + 1 and hooks[-1]["seq"] == ctx.webhook_seq):
                        try:
                            hooks = session.webhooks_since(hw)
                        except WebhookHistoryGap as lost:  # the saver dropped history: queue what is left (T10)
                            hooks, gap = lost.found, True
                    self.webhook_outbox.enqueue(hooks, now)
                    return gap

                if await asyncio.to_thread(copy_hooks):
                    # a seq hole the BE already handles (it reads the state by GET, spec 5.3); retrying would stall the
                    # session's stream for good, so the mark moves on and the id leaves ``_unsynced``
                    logger.error("session %s: webhook history has a gap (WebhookHistoryGap), stream skips ahead", sid)
                hw = ctx.webhook_seq
                if self.webhook_wake is not None:
                    self.webhook_wake.set()
            self._webhook_hw[sid] = max(hw, self._webhook_hw.get(sid, 0))
            self._unsynced.discard(sid)
            self._sweep_failures.pop(f"sync:{sid}", None)
            return True
        except Exception as exc:
            self._unsynced.add(sid)
            failures = self._sweep_failures[f"sync:{sid}"] = self._sweep_failures.get(f"sync:{sid}", 0) + 1
            if log_failure_count(failures):
                logger.error("session %s: webhooks not copied to the outbox (%s), %d in a row", sid,
                             type(exc).__name__, failures)
            return False

    async def _queue_grading(self, ctx: InterviewContext) -> bool:
        """Put the session's pending grading job in the grading queue with its evidence (``build_evidence`` at the job's
        version), at priority 0 for the first report and 1 for a regrade; ``False`` on failure. Under the lock, after the
        steps of a call (every call that may change the state builds its view with ``index=True``), and in the sweep's
        repair round. Only in ``evaluating`` / ``completed``: a job left behind in a session that failed or was
        canceled meanwhile is never graded. ``enqueue`` is idempotent per evidence version, so putting it again after a
        restart is safe. A failure never fails the call (the job is in the checkpoint): the id goes into ``_ungraded``,
        which keeps its row open so the next sweep tries again; logged at ERROR with the class name only, throttled.
        The failed tries of the same job are counted (``_enqueue_failures``): at ``ENQUEUE_MAX_FAILURES`` in a row the
        sweep fails the grading (``_reindex_failed``)."""
        sid = ctx.interview_id
        job = grading_job(ctx) if ctx.state in _GRADED_STATES else None
        if job is None:
            self._queued.pop(sid, None)
            self._ungraded.discard(sid)
            self._enqueue_failures.pop(sid, None)
            return True
        if self._queued.get(sid) == job.job_id:
            return True
        priority = 0 if job.trigger == "first" else 1
        try:
            await asyncio.to_thread(lambda: self.grading.enqueue(job, build_evidence(ctx, job.evidence_version),
                                                                 priority))
        except Exception as exc:
            self._ungraded.add(sid)
            last = self._enqueue_failures.get(sid)
            self._enqueue_failures[sid] = (job, last[1] + 1 if last is not None and last[0].job_id == job.job_id else 1)
            failures = self._sweep_failures[f"grade:{sid}"] = self._sweep_failures.get(f"grade:{sid}", 0) + 1
            if log_failure_count(failures):
                logger.error("session %s: grading job %s not queued (%s), %d in a row", sid, job.job_id,
                             type(exc).__name__, failures)
            return False
        self._queued[sid] = job.job_id
        self._ungraded.discard(sid)
        self._enqueue_failures.pop(sid, None)
        self._sweep_failures.pop(f"grade:{sid}", None)
        if self.grading_wake is not None:
            self.grading_wake.set()
        return True

    async def _index(self, ctx: InterviewContext) -> None:
        """Keep the ``open_sessions`` row of this session in step with its ctx (spec 3.6).

        A failing registry does not fail the call (the event is already in the checkpoint): the id goes into
        ``_unindexed`` and is logged at ERROR (class name only, throttled); the next sweep round writes the row again.
        A session whose webhooks are not all queued yet (``_unsynced``), or whose grading job is not in the grading
        queue yet (``_ungraded``), keeps its row, written as an open one, so a restart or the next sweep can still find
        it. A row equal to the last one written is not written again; the
        remembered write is updated only after the registry took it, and ``_watch`` is kept up to date regardless."""
        sid = ctx.interview_id
        if ctx.spec is not None and ctx.state in _ROOM_STATES:
            watch = self._watch.setdefault(sid, Watch(last_at=self._clock()))  # entered the room: 15 s to show
            if watch.stage == 2 and ctx.state in _IN_SESSION and ai_speaks(ctx):
                # precheck already spent the 2' step without escalating (F17); in a part nothing else ticks a
                # screening/ai session, so the watch starts over at the notice stage and escalates from ``last_at``
                watch.stage = 1
        else:
            self._watch.pop(sid, None)
        drop = ctx.state in (S.completed, S.canceled) and sid not in self._unsynced and sid not in self._ungraded
        if drop:
            wanted = None
        else:
            wanted = (ctx.state.value, sweep_due_at(ctx, self._rules, self._job_settings.agent_job_timeout_s),
                      ctx.spec.session_type.value if ctx.spec is not None else None)
        if sid in self._indexed and self._indexed[sid] == wanted and sid not in self._unindexed:
            return
        try:
            if ctx.spec is not None and ctx.state in ENDED:  # first: the row dropped below stays findable for retention
                await asyncio.to_thread(self.registry.mark_finished, sid, ctx.state.value, self._clock())
                self._finished_marked.add(sid)
            elif sid in self._finished_marked:  # a failed session HR rescored: it is working again
                await asyncio.to_thread(self.registry.clear_finished, sid)
                self._finished_marked.discard(sid)
            if wanted is None:
                await asyncio.to_thread(self.registry.drop_open, sid)
            else:
                await asyncio.to_thread(self.registry.upsert_open, sid, *wanted)
            self._indexed[sid] = wanted
            self._unindexed.discard(sid)
            self._sweep_failures.pop(f"index:{sid}", None)
        except Exception as exc:
            self._unindexed.add(sid)
            failures = self._sweep_failures[f"index:{sid}"] = self._sweep_failures.get(f"index:{sid}", 0) + 1
            if log_failure_count(failures):  # the 1st, 10th, 100th... in a row: a sweep round tries again every 5 s
                logger.error("session %s: open_sessions row not updated (%s), %d in a row", sid,
                             type(exc).__name__, failures)

    def _write_report(self, ctx: InterviewContext) -> None:
        """Save the v1 report for HR once; rewritten only if it changed (e.g. after the human review). A v2 session
        never writes one: its report is served from the ctx, and the file would keep grader rationales and candidate
        quotes nothing reads."""
        document = ctx.report or ctx.evaluation
        if self._report_dir is None or document is None:
            return
        path = self._report_dir / f"{ctx.interview_id}.json"
        text = document.model_dump_json(indent=2)
        if path.exists() and path.read_text(encoding="utf-8") == text:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
