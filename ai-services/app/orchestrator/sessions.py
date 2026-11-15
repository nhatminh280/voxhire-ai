"""Async session registry around the Orchestrator FSM, for the HTTP server.

One ``Session`` (graph + checkpoints) per interview, one ``asyncio.Lock`` per interview, so
events of one session run one at a time and different sessions run in parallel. The FSM is
synchronous: every call into it goes through ``asyncio.to_thread``. Time comes from the
server clock only (the body's ``ts`` is overwritten), so a replayed or forged ``ts`` cannot
move a deadline. After a restart a session is re-opened from its checkpoints (R17).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, NamedTuple

from langgraph.checkpoint.base import BaseCheckpointSaver
from pydantic import BaseModel, Field, ValidationError

from app.asr_fix.vocab import build_vocabulary
from app.contracts import (
    ASR_MAX_SEGMENTS,
    EVENT_ADAPTER,
    EXTERNAL_EVENTS,
    AsrLogEntry,
    Event,
    InterviewContext,
    InterviewRequest,
    InterviewState as S,
    SessionCreate,
    TranscriptTurn,
    Variant,
    clean_asr,
    session_body_hash,
)
from app.orchestrator.actions import END_STATES, actions_from_trace, v2_actions
from app.orchestrator.auth import allowed_for_session
from app.orchestrator.config import TimingRules
from app.orchestrator.errors import BadRequest, Conflict, safe_errors
from app.orchestrator.fsm import mic_line_due, silent
from app.orchestrator.graph import Session
from app.orchestrator.ports import Ports
from app.orchestrator.progress import hr_questions_of, progress_of, progress_v2
from app.orchestrator.registry import MemoryRegistry, Registry
from app.orchestrator.v2_build import context_from_spec

logger = logging.getLogger(__name__)

PortsFactory = Callable[[], Ports]
# Glue hooks (K3, K4); both run in the event loop, so they must not block.
EventHook = Callable[[InterviewContext, dict], list[dict]]  # ctx after the event, the event -> next events
ActionFilter = Callable[[InterviewContext, list[dict]], list[dict]]  # final ctx, all actions -> kept actions

_IN_SESSION = frozenset({S.in_quiz, S.in_qa, S.in_coding, S.in_closing})
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")  # the id names a report file (Claude chọn)
_REPORT_STATES = frozenset({S.completed.value, S.awaiting_review.value})
_HOLD_STATES = frozenset({S.in_qa.value, S.in_coding.value, S.disconnected.value})


def _log_failure_count(n: int) -> bool:
    """Log the 1st, 10th, 100th... consecutive failure of a session, not one line per round forever."""
    return n == 10 ** (len(str(n)) - 1)


_HELD_EPS_S = 0.001  # a held line due at a deadline is stamped this much before it (Claude chọn)
# Events the backend sends (the worker never does): the backend cannot speak, so what they make the
# FSM do waits in the outbox until the worker's next call. Top-level type only: a follow-up event
# the glue adds inside a worker's call stays worker-delivered.
BACKEND_EVENTS = frozenset({"precheck_result", "quiz_answered", "part_submitted", "code_snapshot",
                            "code_run", "signal_received", "hr_decision", "review_submitted",
                            "hr_question_added"})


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
    last_seq: int = 0  # wave 1: no webhook yet
    hr_decision: dict | None = None  # {"reason", "since", "options"} while the session waits for HR


# What a v1 caller has always got from a view: the v1 route returns only these.
V1_VIEW_FIELDS = frozenset({"interview_id", "state", "created", "actions", "rejected", "queued", "retracted",
                            "progress", "hr_questions"})
# What HR can choose at ``awaiting_hr``, per reason (spec 5.1), limited to what wave 1 accepts: a candidate who
# never started has nothing to score; reschedule and continue come in wave 2. ``cancel`` is always accepted.
_HR_OPTIONS_V2: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "no_show": ("cancel",),
    "precheck_failed": ("cancel",),
    "candidate_left": ("score_partial", "cancel"),
    "worker_lost": ("score_partial", "cancel"),
})


class SessionVocabulary(BaseModel):
    """``GET /sessions/{id}/vocabulary``: the session's technical terms (JD, CV, plan, assignment); no candidate text."""

    interview_id: str
    phase: Literal["qa", "coding"]
    terms: list[str]


def next_due(ctx: InterviewContext, rules: TimingRules) -> float | None:
    """Earliest moment a tick can change anything; ``None`` when no tick can (R16).

    Mirrors what a tick does in the FSM: fire the deadline, send a silence nudge (``silence_due``),
    show the 2' warning, say the "mic is off" line (S2) and open coding once the last Q&A answer is heard
    (``qa_end_due``, R5). The warning and the nudge stop in a review window (``post_problem_open``) and after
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
    if (ctx.deadline is not None and ctx.state in _IN_SESSION and not ctx.warned and not quiet):
        due.append(ctx.deadline - rules.warn_before_s)
    return min(due) if due else None


def sweep_due_at(ctx: InterviewContext, rules: TimingRules) -> float | None:
    """When the sweeper must tick this session although no worker may be around, or ``None`` (C1, spec 3.6).

    A session that waits for HR or is being evaluated has no due time here (waves 2 and 3 add the HR reminders and
    the evidence deadline). A v1 session is swept only while ``disconnected``: its rejoin window must run out
    even when the candidate closed the tab, and in-session states have a worker ticking them. A v2 ``screening``/``ai``
    session is swept only at ``scheduled`` and ``disconnected`` (in the room the worker ticks; a sweeper tick would
    ignore the worker's "do not talk over the candidate" rule). An ``oa`` or ``quan_sat`` session has no AI voice
    and its clocks are the server's: every ``next_due`` moment counts.
    """
    if ctx.state.value in END_STATES:
        return None
    if ctx.spec is None:
        return ctx.deadline if ctx.state == S.disconnected else None
    if silent(ctx):
        return next_due(ctx, rules)
    if ctx.state in (S.scheduled, S.disconnected):
        return next_due(ctx, rules)
    return None


class SweepResult(NamedTuple):
    """One sweeper round: sessions ticked, and sessions whose worker was found lost (wave 1 task 13)."""

    ticked: int
    worker_lost: int


class SessionStore:
    """Create, drive and re-open interview sessions; safe to call from many coroutines."""

    def __init__(self, ports_factory: PortsFactory, checkpointer: BaseCheckpointSaver,
                 clock: Callable[[], float] = time.time, rules: TimingRules | None = None,
                 report_dir: Path | None = Path("logs/orchestrator-reports"),
                 skip_idle_ticks: bool = True, registry: Registry | None = None) -> None:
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
        # C1: ids whose ``open_sessions`` row could not be written (the registry was down); ``sweep_due`` writes
        # them again first, so one failed write cannot strand a session. In memory: a restart reads the registry.
        self._unindexed: set[str] = set()
        self._sweep_failures: dict[str, int] = {}  # consecutive failed sweeps per id (log rate only)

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
        """Start a v2 session at ``scheduled``: no port is called (no plan, no link, no LLM).

        Under the session's lock. One that exists with the same body hash is returned as it is now
        (``created=False``); a different body, or a v1 session, is a ``Conflict``.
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
            return await self._view(session, created=True, index=True)

    async def send(self, interview_id: str, event: dict, *, follow_up: EventHook | None = None,
                   action_filter: ActionFilter | None = None,
                   caller: Literal["backend", "worker", "sweeper"] | None = None) -> SessionView:
        """Apply one external event (stamped with the server clock) and return the actions.

        ``caller`` says who sends. ``None`` is the v1 rule: a backend event (``BACKEND_EVENTS``) by its type.
        ``"backend"`` and ``"sweeper"`` (v2) always put the actions in the outbox (``actions == []`` and ``queued``);
        ``"worker"`` always takes the outbox first, then its own actions, and empties it. ``send`` trusts
        ``caller``: who may send which event type and ``actor`` is checked by the HTTP layer (``auth``).
        An event with an ``event_id`` already seen (reply stored, or id in the checkpoint after a crash) is
        answered with ``duplicate=True`` and never applied twice, also after a 500 or a crash between the two
        checkpoint writes of one event (the actions of that first attempt are then lost: ``actions == []``); an event the session type does not accept
        is a ``BadRequest`` and is not applied. Replies are saved in ``self.registry`` (F17: not in the checkpoint).
        I1: in Q&A or the review window, a ``candidate_spoke`` that arrives while the outbox holds a
        ``say`` only gets the outbox; its text is held and becomes the start of the next
        ``candidate_spoke``, so it never answers a question not yet heard. A held line is applied on
        its own before any event that finds the deadline due (stamped just before the deadline) and
        before a ``candidate_left``. With an item open, the line is applied at once, after the outbox.

        ``KeyError`` (no such session) and ``ValueError`` (bad id or event; ``BadRequest`` for an event) come
        from the checks before the event is applied. Anything that fails after that is a ``RuntimeError``: the
        event is already in the checkpoint, so it is a server fault, not a bad request.
        """
        self._check_id(interview_id)
        ev = self._parse(self._stamp(event))  # validate before waiting for the lock
        async with self._lock(interview_id):
            # Stamp again: events queued on the lock must not carry a time older than the
            # follow-ups of the call ahead of them (ts must never go backwards).
            now = self._clock()
            ev = ev.model_copy(update={"ts": now})
            session = await self._open(interview_id)
            ctx = await self._ctx(session)
            if ev.event_id is not None:
                seen = await self._seen(interview_id, ev.event_id, session, ctx)
                if seen is not None:
                    return seen
            if ctx.spec is not None and not allowed_for_session(ev.type, ctx.spec):
                raise BadRequest([{"loc": ["type"], "type": "not_for_session_type"}],
                                 f"event {ev.type!r} is not for this session type")
            backend = ev.type in BACKEND_EVENTS if caller is None else caller in ("backend", "sweeper")
            first: Event | None = None  # held lines applied on their own before this event
            if interview_id in self._held or ev.type == "candidate_spoke":
                due = ctx.deadline is not None and now >= ctx.deadline
                if interview_id in self._held and (due or ev.type == "candidate_left"):
                    # before the deadline fires (it may end the session) or the candidate leaves
                    at = min(now, ctx.deadline - _HELD_EPS_S) if due else now
                    text, held_asr = self._take_held(interview_id)
                    body = {"type": "candidate_spoke", "text": text,
                            "ts": max(at, self._held_at.pop(interview_id, at))}
                    first = self._parse(body)  # without asr: a held line is never lost over audit data
                    if held_asr:
                        first = first.model_copy(update={"asr": clean_asr(held_asr)})
                elif ev.type == "candidate_spoke" and not due and self._say_queued(interview_id) \
                        and (ctx.state == S.in_qa or (ctx.state == S.in_coding and ctx.post_problem_open)):
                    # I1: hand over the queued question first; this line waits (not applied, not lost)
                    self._held.setdefault(interview_id, []).append(ev.text)
                    if ev.asr:
                        held = self._held_asr.setdefault(interview_id, [])
                        held.extend(x.model_dump(mode="json") for x in ev.asr)
                        del held[ASR_MAX_SEGMENTS:]  # bounded: the first segments are kept (Claude chọn)
                    self._held_at[interview_id] = now
                    return await self._reply(interview_id, await self._view(session, index=True), backend=False,
                                             event_id=ev.event_id)
                elif ev.type == "candidate_spoke" and interview_id in self._held:
                    self._held_at.pop(interview_id, None)
                    text, held_asr = self._take_held(interview_id, ev.text)
                    update: dict[str, Any] = {"text": text}
                    asr = clean_asr(held_asr + [x.model_dump(mode="json") for x in ev.asr or []])
                    if asr:  # held segments first, then this event's own, trimmed to the cap
                        update["asr"] = asr
                    ev = ev.model_copy(update=update)
                    event = {**event, "text": ev.text}
                    if asr:
                        event["asr"] = [x.model_dump(mode="json") for x in asr]
            if ev.type == "tick" and self._skip_idle_ticks and first is None:  # a due deadline is never idle
                ctx, pending = await asyncio.to_thread(self._snapshot, session)
                if not pending and self._is_idle(ctx, now):
                    # same result as the FSM, minus a checkpoint; the outbox is still handed over
                    return await self._reply(interview_id, await self._view(session, index=True), backend=False,
                                             event_id=ev.event_id)
            try:
                trace = await asyncio.to_thread(session.send, first) if first is not None else []
                trace += await asyncio.to_thread(session.send, ev)
                if follow_up is not None:
                    # Called once with the ctx after the event; its events do not call it again [R3#10].
                    # All are validated before the first is sent, so a bad one applies none.
                    extras = [self._parse(self._stamp(x))
                              for x in follow_up(await self._ctx(session), {**event, "ts": now})]
                    for extra in extras:
                        extra = extra.model_copy(update={"ts": self._clock()})
                        trace += await asyncio.to_thread(session.send, extra)
                view = await self._view(session, trace=trace, action_filter=action_filter, index=True)
                return await self._reply(interview_id, view, backend=backend, event_id=ev.event_id)
            except Exception as exc:
                raise RuntimeError(f"session {interview_id!r}: event {ev.type!r} was applied but "
                                   f"the call failed: {type(exc).__name__}: {exc}") from exc

    async def get(self, interview_id: str) -> SessionView:
        self._check_id(interview_id)
        async with self._lock(interview_id):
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

    async def sweep_due(self) -> SweepResult:
        """C1 / X3: send an internal ``tick`` to every open session whose row is due (spec 3.6).

        Only the worker ticks in a room, and a candidate who closed the tab leaves no worker, so a deadline would never
        be checked. The ids come from the registry (a session need not be in memory) and each tick goes through
        ``send(caller="sweeper")``: the session's lock orders it with the worker's calls, and what it makes the FSM do
        waits in the outbox for the worker. A row whose checkpoint is gone is dropped (one log line); any other failure
        is logged with the id and the error's class only, and the round goes on with the next session.
        A failing session is logged at its 1st, 10th, 100th... consecutive failure, never dropped from the registry.
        Rows that failed to be written earlier (``_unindexed``) are written again before the round.
        """
        await self._reindex_failed()
        ids = await asyncio.to_thread(self.registry.due, self._clock())
        ticked = 0
        for session_id in ids:
            try:
                await self.send(session_id, {"type": "tick"}, caller="sweeper")
                ticked += 1
                self._sweep_failures.pop(session_id, None)
            except KeyError:  # no checkpoint any more: nothing to tick, and the row would be tried every round
                await asyncio.to_thread(self.registry.drop_open, session_id)
                logger.warning("sweep: session %s has no checkpoint, row dropped", session_id)
            except Exception as exc:  # one bad session must not stop the sweep
                failures = self._sweep_failures[session_id] = self._sweep_failures.get(session_id, 0) + 1
                if _log_failure_count(failures):
                    cause = exc.__cause__ if exc.__cause__ is not None else exc
                    logger.error("sweep: session %s failed (%s), %d in a row", session_id, type(cause).__name__,
                                 failures)
        return SweepResult(ticked=ticked, worker_lost=0)

    async def _reindex_failed(self) -> None:
        """Write again the rows ``_index`` could not write; an id stays in ``_unindexed`` until its write works."""
        for session_id in list(self._unindexed):
            try:
                async with self._lock(session_id):
                    session = await self._open(session_id)
                    await self._index(await self._ctx(session))
            except KeyError:  # no checkpoint any more: there is no row to keep
                self._unindexed.discard(session_id)
                await asyncio.to_thread(self.registry.drop_open, session_id)
            except Exception as exc:  # still down: tried again next round
                logger.error("sweep: row of session %s not rewritten (%s)", session_id, type(exc).__name__)

    async def reopen(self) -> int:
        """At startup: read the open rows of the registry once; returns how many there are.

        A row needs no session in memory (``sweep_due`` opens it from its checkpoint when it is due), so nothing is
        loaded here; wave 1 task 13 uses these rows to start the worker clocks."""
        return len(await asyncio.to_thread(self.registry.open_rows))

    # ----- internals -------------------------------------------------------------------

    def _lock(self, interview_id: str) -> asyncio.Lock:
        return self._locks.setdefault(interview_id, asyncio.Lock())

    @staticmethod
    def _check_id(interview_id: str) -> None:
        """Ids name report files and lock entries: refuse odd ones before they reach either."""
        if not _SAFE_ID.fullmatch(interview_id):
            raise ValueError(f"unsafe interview id: {interview_id!r}")

    def _stamp(self, event: dict) -> dict:
        """Copy of ``event`` with ``ts`` = server clock, whatever the body said."""
        if not isinstance(event, dict):
            raise BadRequest([{"loc": [], "type": "dict_type"}], "bad event: not an object")
        return {**event, "ts": self._clock()}

    @staticmethod
    def _parse(event: dict) -> Event:
        try:
            ev = EVENT_ADAPTER.validate_python(event)
        except ValidationError as exc:  # a ValueError too; ``str(exc)`` would repeat the input, so it is not used
            raise BadRequest(safe_errors(exc), "bad event") from exc
        if ev.type not in EXTERNAL_EVENTS:
            raise BadRequest([{"loc": ["type"], "type": "value_error"}],
                             f"{ev.type!r} is produced by the runner, not sent from outside")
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
                await asyncio.to_thread(session.finish_pending)
            except Exception as exc:
                raise RuntimeError(f"session {interview_id!r}: event {event_id!r} is waiting in a step that "
                                   f"failed again: {type(exc).__name__}: {exc}") from exc
            return (await self._view(session, index=True)).model_copy(update={"duplicate": True})
        if event_id in ctx.applied_event_ids:
            return (await self._view(session, index=True)).model_copy(update={"duplicate": True})
        return None

    async def _reply(self, interview_id: str, view: SessionView, *, backend: bool,
                     event_id: str | None) -> SessionView:
        """``_deliver``, then save the reply under ``event_id``; a failed save only logs (the id is in the checkpoint)."""
        view = self._deliver(interview_id, view, backend=backend)
        if event_id is not None:
            try:  # plain JSON, so every registry stores the same thing
                await asyncio.to_thread(self.registry.save_reply, interview_id, event_id, view.model_dump(mode="json"))
            except Exception as exc:
                logger.warning("session %s: reply of event %s not saved (%s)", interview_id, event_id,
                               type(exc).__name__)
        return view

    def _deliver(self, interview_id: str, view: SessionView, *, backend: bool) -> SessionView:
        """Outbox step of ``send``, under the interview's lock: queue (backend) or drain (worker)."""
        if view.state not in _HOLD_STATES:  # N3: nothing to apply a held line to any more
            self._held.pop(interview_id, None)
            self._held_at.pop(interview_id, None)
            self._held_asr.pop(interview_id, None)
        if backend:
            if view.actions:
                self._outbox.setdefault(interview_id, []).extend(view.actions)  # no empty entries
            return view.model_copy(update={"actions": [], "queued": len(view.actions)})
        queued = self._outbox.pop(interview_id, [])
        return view.model_copy(update={"actions": queued + view.actions}) if queued else view

    def _say_queued(self, interview_id: str) -> bool:
        return any("say" in a for a in self._outbox.get(interview_id, []))

    def _take_held(self, interview_id: str, text: str | None = None) -> tuple[str, list[dict]]:
        """Held lines (arrival order) plus ``text``, as one utterance, with the held ASR segments; the held
        entries are removed."""
        line = " ".join(self._held.pop(interview_id) + ([text] if text is not None else []))
        return line, self._held_asr.pop(interview_id, [])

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
        actions = actions_from_trace(trace, problem)
        if action_filter is not None:
            actions = action_filter(ctx, actions)
        extra: dict[str, Any] = {}
        progress = progress_of(ctx)
        if ctx.spec is not None:  # v2: its own progress, no voice or screen actions, its type and HR options
            actions = v2_actions(ctx.spec, actions)
            progress = progress_v2(ctx)
            extra = {"session_type": ctx.spec.session_type.value,
                     "mode": ctx.spec.mode.value if ctx.spec.mode is not None else None}
            if ctx.state == S.awaiting_hr:
                extra["hr_decision"] = {"reason": ctx.hr_reason, "since": ctx.awaiting_hr_since,
                                        "options": list(_HR_OPTIONS_V2.get(ctx.hr_reason, ("cancel",)))}
        state = ctx.state.value
        if index:  # before the report: a failing report write must not skip the row (C1)
            await self._index(ctx)
        if state in _REPORT_STATES:
            await asyncio.to_thread(self._write_report, ctx)
        if state in END_STATES:
            self._sessions.pop(session.interview_id, None)  # next call attaches again
        return SessionView(interview_id=session.interview_id, state=state, created=created, actions=actions,
                           rejected=[t["rejected"] for t in trace if t["rejected"] is not None],
                           retracted=sum(fx["lines"] for t in trace for fx in t["effects"]
                                         if fx.get("type") == "reply_retracted"),
                           progress=progress, hr_questions=hr_questions_of(ctx), **extra)

    async def _index(self, ctx: InterviewContext) -> None:
        """Keep the ``open_sessions`` row of this session in step with its ctx (spec 3.6).

        A failing registry does not fail the call (the event is already in the checkpoint): the id goes into
        ``_unindexed`` and is logged at ERROR (class name only); the next sweep round writes the row again."""
        sid = ctx.interview_id
        try:
            if ctx.state in (S.completed, S.canceled):
                await asyncio.to_thread(self.registry.drop_open, sid)
            else:
                session_type = ctx.spec.session_type.value if ctx.spec is not None else None
                await asyncio.to_thread(self.registry.upsert_open, sid, ctx.state.value,
                                        sweep_due_at(ctx, self._rules), session_type)
            self._unindexed.discard(sid)
        except Exception as exc:
            self._unindexed.add(sid)
            logger.error("session %s: open_sessions row not updated (%s)", sid, type(exc).__name__)

    def _write_report(self, ctx: InterviewContext) -> None:
        """Save the report for HR once; rewritten only if it changed (e.g. after the human review)."""
        document = ctx.report or ctx.evaluation
        if self._report_dir is None or document is None:
            return
        path = self._report_dir / f"{ctx.interview_id}.json"
        text = document.model_dump_json(indent=2)
        if path.exists() and path.read_text(encoding="utf-8") == text:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
