"""v2 silent proctoring (plan 2b, task 4; spec 6.3, 5.2): stable mark ids, ``superseded_by`` on merges, the backend's
server time, marks sent ONLY to the Orchestrator (``proctor_checkpoints``), ``worker_closed`` when the job is done.

Twins of v1 (F13: the duplication is accepted, v1 stays frozen): ``StableCheckpointBook`` is ``CheckpointBook``
(``app/proctor/checkpoints.py``), ``DebouncedPusher`` is ``_push_loop`` / ``_final_push`` of ``_wire_proctoring``
(``room/wiring.py``) and ``wire_proctoring_v2`` is ``_wire_proctoring``. v1 pushes to the backend
(``BackendClient.upsert_proctor_checkpoints``); this module never does.

Product rule: marks are silent. Nothing here speaks to the candidate, mutes, or ends anything; only HR sees marks.
Logs carry counts, types and ids only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable

from app.agents.interview.orchestrator_path import _EVENT_ID_JOB_MAX, _EVENT_ID_UNSAFE
from app.agents.interview.room_counter import read_float
from app.agents.interview.v2.room_v2 import is_hr, publish_to_hr
from app.contracts import ProctorCheckpoint, ProctorSignal, Severity, SignalRecord
from app.proctor.checkpoints import MAX_TS, note_for
from app.proctor.episodes import EPISODE_GAP_S, merge_signals

logger = logging.getLogger("interview-agent")

PUSH_DEBOUNCE_S = 1.0  # as v1: at most one request per second while signals keep coming
# F18: the final push waits for the driver's send lock (a candidate turn can hold it for a long time) as well as for
# the send itself, so it gets more than v1's 3 s. ``worker_closed`` has its own bound and is sent even if the push timed out.
# Fitted to livekit-agents (task 6): the shutdown callbacks must end within ``shutdown_process_timeout`` (10 s) when the
# worker process closes gracefully, so the two bounds add up to 9 s.
FINAL_PUSH_TIMEOUT_S = 5.0
WORKER_CLOSED_TIMEOUT_S = 4.0
MAX_MARKS_PER_EVENT = 100  # ``ProctorCheckpoints.checkpoints`` max_length on the server

SendEvent = Callable[[dict], Awaitable[bool]]


def _valid_ts(value: object) -> float | None:
    """A real epoch time (int or float, finite, in (0, MAX_TS)); None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    ts = float(value)
    return ts if math.isfinite(ts) and 0 < ts < MAX_TS else None


class StableCheckpointBook:
    """v2 twin of ``CheckpointBook``: the high signals of one session as marks that keep their ids.

    The signal time is the backend's ``server_ts`` (when it received the browser's report); the browser's own
    ``browser_ts`` only orders signals that share a server time. A mark's id is fixed when its episode first
    opens (``f"{sid}:{kind}:{start_ts:.3f}"``) and never changes: the episode may start earlier later (a late
    signal) without a new id. When one episode swallows several marks, the mark opened FIRST is kept (F16: the
    oldest row the backend already has) and the others stay in the book with ``superseded_by = <kept id>``.
    """

    def __init__(self, session_id: str, t0: float, gap_s: float = EPISODE_GAP_S) -> None:
        self._sid = session_id
        self._t0 = t0
        self._gap_s = gap_s
        # (server ts, browser ts, record, level): ``level`` only matters for ``other_voice`` (its note says how sure)
        self._records: list[tuple[float, float, SignalRecord, str | None]] = []
        self._marks: dict[str, ProctorCheckpoint] = {}  # id -> last state; insertion order = opening order
        self._dirty: set[str] = set()

    def add(
        self, kind: str, severity: str, server_ts: float | None, browser_ts: float | None, now: float,
        level: str | None = None,
    ) -> ProctorCheckpoint | None:
        """Record a signal; the mark it opened or extended, None if it is not high.

        ``level`` ("cao" / "vua") is the worker's confidence for an ``other_voice`` signal; other kinds ignore it.
        """
        if severity != Severity.high.value:
            return None
        ts = _valid_ts(server_ts)
        if ts is None:  # missing / NaN / absurd: use when it arrived
            ts = now
        order = _valid_ts(browser_ts)
        self._records.append((ts, ts if order is None else order, SignalRecord(
            signal=ProctorSignal(kind=kind, severity=Severity.high, ts=ts)), level))
        self._records.sort(key=lambda r: (r[0], r[1]))  # stable: equal pairs keep arrival order
        self._rebuild()
        return next(
            c for c in self._marks.values()
            if c.superseded_by is None and c.kind == kind and c.start_ts <= ts <= c.end_ts
        )

    def _rebuild(self) -> None:
        for ep in merge_signals([r[2] for r in self._records], self._gap_s):
            inside = [
                c for c in self._marks.values()
                if c.kind == ep.kind and ep.start_ts <= c.start_ts <= ep.end_ts
            ]  # every older mark's start_ts is a signal time that is still in exactly one episode of its kind
            keeper_id = inside[0].checkpoint_id if inside else f"{self._sid}:{ep.kind}:{ep.start_ts:.3f}"
            self._put(self._build(ep.kind, keeper_id, ep.start_ts, ep.end_ts, ep.n_signals))
            for other in inside[1:]:
                if other.superseded_by != keeper_id:  # a mark already merged away is frozen, only re-pointed
                    self._put(other.model_copy(update={"superseded_by": keeper_id}))

    def _put(self, cp: ProctorCheckpoint) -> None:
        old = self._marks.get(cp.checkpoint_id)
        if old != cp:
            self._marks[cp.checkpoint_id] = cp  # an existing key keeps its place: the opening order
            self._dirty.add(cp.checkpoint_id)

    def _build(self, kind: str, checkpoint_id: str, start_ts: float, end_ts: float, n: int) -> ProctorCheckpoint:
        note = note_for(kind, n, end_ts - start_ts)
        if kind == "other_voice":
            high = any(
                r[3] == "cao" for r in self._records if r[2].signal.kind == kind and start_ts <= r[0] <= end_ts)
            note += ", độ chắc cao" if high else ", độ chắc vừa"
        return ProctorCheckpoint(
            checkpoint_id=checkpoint_id,
            session_id=self._sid,
            kind=kind,
            start_ts=start_ts,
            end_ts=end_ts,
            start_s=max(0.0, round(start_ts - self._t0, 1)),
            end_s=max(0.0, round(end_ts - self._t0, 1)),
            n_signals=n,
            note=note,
        )

    def all(self) -> list[ProctorCheckpoint]:
        """Every mark in opening order, the superseded ones included (they keep their slot on the server)."""
        return list(self._marks.values())

    def count(self) -> int:
        """Marks that count for HR: the superseded ones do not (F16)."""
        return sum(1 for c in self._marks.values() if c.superseded_by is None)

    def take_dirty(self) -> list[ProctorCheckpoint]:
        """Marks changed since the last take (latest state, opening order), then clear."""
        out = [c for cid, c in self._marks.items() if cid in self._dirty]
        self._dirty = set()
        return out

    def put_back(self, cps: list[ProctorCheckpoint]) -> None:
        """Mark marks dirty again (their push failed); ``take_dirty`` sends the latest state anyway."""
        self._dirty.update(c.checkpoint_id for c in cps if c.checkpoint_id in self._marks)


class DebouncedPusher:
    """v2 twin of v1's ``_push_loop`` / ``_final_push``: one task at a time, at most one request per ``debounce_s``.

    The first signal pushes at once; signals that follow wait for the debounce and go in one request. A push takes
    the marks changed since the last one; a failed push puts them back (a later signal or the final push carries
    them). ``final`` stops the loop and sends EVERY mark once; nothing is pushed after it. More than 100 marks are
    sent in several requests (the server's limit per event).
    """

    def __init__(self, push: Callable[[list[ProctorCheckpoint]], Awaitable[bool]], book: StableCheckpointBook,
                 debounce_s: float = PUSH_DEBOUNCE_S) -> None:
        self._push = push
        self._book = book
        self._debounce_s = debounce_s
        self.finished = False  # ``final`` started: no signal and no push after it
        self._task: asyncio.Task | None = None
        self._rerun = False  # a signal came in while a push ran or waited
        self._last_end = float("-inf")  # loop time when the last request ended

    def schedule(self) -> None:
        """A signal changed the book: push it (now, after the debounce, or in the running loop's next round)."""
        if self.finished:
            return
        if self._task is not None and not self._task.done():
            self._rerun = True
            return
        self._task = asyncio.create_task(self._loop())

    async def _send_chunks(self, cps: list[ProctorCheckpoint]) -> list[ProctorCheckpoint]:
        """Send in requests of at most 100; the marks that did not go (the failed request and the rest)."""
        for i in range(0, len(cps), MAX_MARKS_PER_EVENT):
            chunk = cps[i:i + MAX_MARKS_PER_EVENT]
            try:
                ok = await self._push(chunk)
            except Exception as exc:  # noqa: BLE001 - the push callback is meant not to raise; a bug must not kill the loop
                logger.debug("proctoring checkpoints push error (%s)", type(exc).__name__)
                ok = False
            if not ok:
                return cps[i:]
        return []

    async def _loop(self) -> None:
        loop = asyncio.get_running_loop()
        while not self.finished:
            wait = self._last_end + self._debounce_s - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
                if self.finished:
                    return
            self._rerun = False
            batch = self._book.take_dirty()
            if not batch:
                return
            unsent = await self._send_chunks(batch)
            self._last_end = loop.time()
            if self.finished:
                return  # the final push sends everything
            if unsent:
                self._book.put_back(unsent)
                logger.warning("proctoring checkpoints push failed: %d", len(unsent))
            else:
                logger.info("proctoring checkpoints pushed: %d", len(batch))
            if not self._rerun:
                return

    async def final(self, timeout_s: float) -> None:
        """Stop the loop and send every mark once, within ``timeout_s`` (lock wait and send). Never raises."""
        self.finished = True
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        cps = self._book.all()
        if not cps:
            return
        try:
            unsent = await asyncio.wait_for(self._send_chunks(cps), timeout_s)
        except Exception as exc:  # noqa: BLE001 - a timeout or trouble: the close goes on
            logger.debug("proctoring checkpoints push error (%s)", type(exc).__name__)
            unsent = cps
        if unsent:
            logger.warning("proctoring checkpoints push failed: %d", len(unsent))
        else:
            logger.info("proctoring checkpoints pushed: %d", len(cps))


class LocalProctorFeed:
    """Signals that start inside the worker (not relayed by the backend), e.g. ``other_voice`` from the voice sensor.

    The voice path may emit before ``wire_proctoring_v2`` attaches its handler: up to ``MAX_BUFFERED`` signals wait
    and are delivered on ``attach``. After ``close`` everything is dropped. A handler error never reaches the emitter.

    Event-loop only: not thread-safe. Call ``emit`` from the event loop thread (never from an executor function).
    """

    MAX_BUFFERED = 50

    def __init__(self) -> None:
        self._handler: Callable[[str, float, str | None], None] | None = None
        self._buffer: list[tuple[str, float, str | None]] = []
        self._dropped = 0  # signals emitted before ``attach`` that did not fit the buffer
        self._closed = False

    def emit(self, kind: str, ts: float, level: str | None = None) -> None:
        """Hand a signal to the handler (or keep it until one is attached); dropped after ``close``."""
        if self._closed:
            return
        if self._handler is None:
            if len(self._buffer) < self.MAX_BUFFERED:
                self._buffer.append((kind, ts, level))
            else:
                self._dropped += 1
            return
        self._deliver(self._handler, kind, ts, level)

    def attach(self, handler: Callable[[str, float, str | None], None]) -> None:
        """Set the handler and deliver what was buffered (nothing after ``close``)."""
        if self._closed:
            return
        self._handler = handler
        self._log_dropped()
        pending, self._buffer = self._buffer, []
        for kind, ts, level in pending:
            self._deliver(handler, kind, ts, level)

    def close(self) -> None:
        """Drop the buffer and the handler; later signals are ignored."""
        self._log_dropped()
        self._closed = True
        self._handler = None
        self._buffer = []

    def _log_dropped(self) -> None:
        if self._dropped:
            logger.warning("proctoring local feed: %d signals dropped before a handler was attached", self._dropped)
            self._dropped = 0

    @staticmethod
    def _deliver(handler: Callable[[str, float, str | None], None], kind: str, ts: float, level: str | None) -> None:
        try:
            handler(kind, ts, level)
        except Exception as exc:  # noqa: BLE001 - the voice path must not feel a proctoring bug
            logger.warning("proctoring local signal handler failed (%s)", type(exc).__name__)


def safe_job_id(job_id: str) -> str:
    """``job_id`` as ``WorkerClosed`` accepts it (``^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$``): the event-id sanitiser
    of ``EventIds`` plus a letter or digit first; ``"job"`` when nothing is left."""
    cleaned = _EVENT_ID_UNSAFE.sub("", job_id or "")[:_EVENT_ID_JOB_MAX].lstrip("_.-")
    return cleaned or "job"


def wire_proctoring_v2(
    ctx,  # noqa: ANN001 (livekit JobContext)
    closed: asyncio.Event,
    sid: str,
    send_event: SendEvent,
    job_id: str,
    local: LocalProctorFeed | None = None,
) -> Callable[[], float]:
    """v2 twin of ``_wire_proctoring``: record the anti-cheat signals the backend relays into the room. Silent.

    Only ``proctor:violation`` messages relayed by the backend (server SDK send, no participant: P12) count; they
    carry the backend's ``server_ts`` (the signal time) and the browser's ``ts``. Each accepted high-severity signal
    goes to a ``StableCheckpointBook``; HR sees it live (``ui:proctor_count``; ``ui:proctor_checkpoint`` when a mark
    opens; ``ui:proctor_checkpoints`` with every mark, superseded ones and their pointer included, when a merge changed
    the marks and when an HR tab joins), through
    ``publish_to_hr`` only. The marks go to the Orchestrator with ``send_event({"type": "proctor_checkpoints", ...})``
    (the driver's send, behind its send lock); a rejection in a 200 reply (cap of 1000 marks per session) is logged
    as a count and not retried (F15). When the session closes (``closed`` or the job shutting down) ONE last push
    sends every mark, then ``worker_closed`` (also after a push that timed out: F18).

    ``local`` (optional) carries signals that start in this worker (``other_voice``); they are recorded exactly like a
    relayed high signal (the book, HR, the push), with a confidence level for the note, and dropped once closing starts.

    ``t0`` is ``proctor_t0`` of the room metadata, saved by the first job (as v1). Returns a function that reads it
    (the driver sends it in ``candidate_joined``). F17: after a reschedule a surviving room keeps its old ``t0``.
    """
    # lazy: room/wiring.py is the heavy module of the worker; the voice path imports this module
    from app.agents.interview.room.publish import _packet_sender_identity, _sender_is_server
    from app.agents.interview.room.wiring import PROCTOR_T0_KEY, _room_metadata, _save_t0

    saved_t0 = read_float(_room_metadata(ctx), PROCTOR_T0_KEY)
    t0 = saved_t0 if saved_t0 is not None else time.time()
    book = StableCheckpointBook(sid, t0)
    last_kind: str | None = None
    last_sent: tuple | None = None  # the last count message (an identical one is not sent twice)
    closing = False
    final_task: asyncio.Task | None = None
    bg: set[asyncio.Task] = set()  # strong refs for fire-and-forget tasks (GC safety)

    def _spawn(coro) -> asyncio.Task:  # noqa: ANN001 (coroutine)
        task = asyncio.create_task(coro)
        bg.add(task)
        task.add_done_callback(bg.discard)
        return task

    if saved_t0 is None:
        _save_t0(ctx, t0, _spawn)

    def _to_hr(payload: dict) -> None:
        _spawn(publish_to_hr(ctx.room, sid, json.dumps(payload)))

    def _publish_count(*, force: bool = False) -> None:
        nonlocal last_sent
        key = (book.count(), last_kind)
        if key == last_sent and not force:
            return
        last_sent = key
        _to_hr({"type": "ui:proctor_count", "count": key[0], "kind": key[1]})

    def _publish_marks() -> None:
        _to_hr({
            "type": "ui:proctor_checkpoints",
            # superseded marks too, with their pointer: the HR page merges by id and only learns a mark is gone from it
            "checkpoints": [c.model_dump(mode="json") for c in book.all()],
        })

    async def _push(cps: list[ProctorCheckpoint]) -> bool:
        reply = await send_event(
            {"type": "proctor_checkpoints", "checkpoints": [c.model_dump(mode="json") for c in cps]})
        if isinstance(reply, dict):  # the server's reply: a refusal comes in a 200 (F15), no retry
            if reply.get("rejected"):
                logger.warning("proctoring checkpoints rejected by the orchestrator: %d", len(cps))
            return True
        return bool(reply)

    pusher = DebouncedPusher(_push, book)

    async def _final() -> None:
        nonlocal closing
        closing = True
        if local is not None:
            local.close()
        await pusher.final(FINAL_PUSH_TIMEOUT_S)
        try:
            sent = await asyncio.wait_for(
                send_event({"type": "worker_closed", "job_id": safe_job_id(job_id)}), WORKER_CLOSED_TIMEOUT_S)
            if sent:
                logger.info("worker_closed sent")
        except Exception as exc:  # noqa: BLE001 - the close goes on; wave 3 falls back to a timeout
            logger.warning("worker_closed not sent (%s)", type(exc).__name__)

    def _ensure_final() -> asyncio.Task:
        nonlocal final_task
        if final_task is None:
            final_task = _spawn(_final())
        return final_task

    async def _on_closed() -> None:
        await closed.wait()
        await asyncio.shield(_ensure_final())

    watcher = _spawn(_on_closed())

    async def _on_job_shutdown() -> None:
        # the job is going away: the push must finish first (the closed-watcher may not have run yet)
        if not closed.is_set():
            watcher.cancel()  # `closed` never came: the watcher must not stay pending
        await asyncio.shield(_ensure_final())

    add_callback = getattr(ctx, "add_shutdown_callback", None)
    if callable(add_callback):
        try:
            add_callback(_on_job_shutdown)
        except Exception as exc:  # noqa: BLE001 - the closed-watcher still pushes
            logger.info("proctoring shutdown hook not added (%s)", type(exc).__name__)

    @ctx.room.on("participant_connected")
    def _on_joined(participant) -> None:  # noqa: ANN001 (livekit Participant)
        # A late or reloaded HR page gets everything again (the book lives in this worker, not in the browser).
        if not is_hr(str(getattr(participant, "identity", "") or ""), sid) or not book.count():
            return
        _publish_marks()
        _publish_count(force=True)

    def _record(
        kind: str, severity: str, server_ts: float | None, browser_ts: float | None, level: str | None
    ) -> None:
        # shared by relayed packets and worker-local signals: the book, HR live messages and the push
        nonlocal last_kind
        if closed.is_set() or closing or pusher.finished:
            return
        marks_before = len(book.all())
        merged_before = marks_before - book.count()
        cp = book.add(kind, severity, server_ts, browser_ts, time.time(), level)
        if cp is None:
            return  # info / low: not a mark
        last_kind = kind
        _publish_count()
        if len(book.all()) > marks_before:
            _to_hr({"type": "ui:proctor_checkpoint", "checkpoint": cp.model_dump(mode="json")})
        elif len(book.all()) - book.count() > merged_before:
            _publish_marks()  # a merge: HR's list loses a mark, show the new state
        pusher.schedule()

    @ctx.room.on("data_received")
    def _on_data(packet) -> None:  # noqa: ANN001 (livekit DataPacket)
        try:
            msg = json.loads(bytes(packet.data).decode())
        except Exception:  # noqa: BLE001 - ignore non-JSON / unrelated packets
            return
        if not isinstance(msg, dict) or msg.get("type") != "proctor:violation":
            return
        # Server-relayed only (P12): proctor events arrive via the backend. A participant publishing
        # one is spoofing HR's marks: dropped.
        if not _sender_is_server(packet):
            logger.info(
                "proctor:violation from %s dropped (non-server sender)", _packet_sender_identity(packet) or "?")
            return
        kind, severity = msg.get("kind"), msg.get("severity")
        if not isinstance(kind, str) or not kind:
            return
        logger.info("proctoring violation: %s (%s)", kind[:40], str(severity)[:12])
        _record(kind, str(severity), msg.get("server_ts"), msg.get("ts"), None)

    if local is not None:
        def _on_local(kind: str, ts: float, level: str | None) -> None:
            logger.info("proctoring local signal: %s (%s)", str(kind)[:40], str(level)[:12])
            _record(kind, Severity.high.value, ts, None, level)

        local.attach(_on_local)

    return lambda: t0
