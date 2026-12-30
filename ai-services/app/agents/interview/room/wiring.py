"""Room wiring of the Orchestrator voice session: transcript, end control, proctoring, t0, flush, turn handling."""

import asyncio
import json
import logging
import time
from collections.abc import Callable
from typing import Any

import httpx
from livekit.agents import AgentSession, AutoSubscribe, JobContext, TurnHandlingOptions

from app.agents.interview.room_counter import persist_value, read_float
from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.domain.transcript_log import TranscriptLog
from app.infra.backend_client import BackendClient
from app.proctor.checkpoints import CheckpointBook
from app.agents.interview.room.publish import (
    _ui_room_publish,
    _ui_publish_to,
    _hr_identity,
    _packet_sender_identity,
    _sender_is_server,
)

logger = logging.getLogger("interview-agent")


# The candidate publishes their camera for the HR observer; the worker only
# listens (candidate mic + the HR sidecar's mic), so it never pulls video.
_AUTO_SUBSCRIBE = AutoSubscribe.AUDIO_ONLY


def _build_turn_handling(config: SessionConfig) -> TurnHandlingOptions:
    """Build turn-taking knobs from per-session config.

    The LiveKit multilingual turn detector currently reports Vietnamese as
    unsupported at runtime. For Vietnamese sessions, use VAD endpointing and a
    slightly longer silence window so the agent does not answer a partial STT
    transcript. Also disable preemptive generation; with Vietnamese STT errors,
    preemptive LLM turns caused the agent to start repeating the previous
    question and then get interrupted as the real answer arrived.
    """
    lang = str(config.language or "en").lower()
    silence_sec = max(0.3, config.silence_threshold_ms / 1000.0)
    opts: TurnHandlingOptions = TurnHandlingOptions(
        endpointing={"min_delay": silence_sec, "max_delay": max(3.0, silence_sec + 1.5)},
        interruption={
            "enabled": bool(config.barge_in),
            "mode": "vad",
            "min_duration": 0.8,
            "resume_false_interruption": False,
        },
        preemptive_generation={"enabled": False},
    )

    if config.endpointing_mode == "vad" or lang.startswith("vi"):
        opts["turn_detection"] = "vad"
        return opts

    try:
        # Imported here so that importing this module does not load the plugin. A job process has it already: the
        # main process registers its runner (``_register_turn_detector_runner``) and, on Linux (forkserver), the
        # worker preloads every registered plugin into the forkserver, so this import costs nothing there.
        from livekit.plugins.turn_detector.multilingual import MultilingualModel

        opts["turn_detection"] = MultilingualModel()
    except Exception as exc:
        logger.warning(
            "turn-detector model unavailable (%s); using VAD endpointing", exc
        )
        opts["turn_detection"] = "vad"
    return opts


# Minimum seconds between two interim ui:transcript publishes (P11): the STT
# stream re-reports the growing hypothesis many times per second; the UI only
# needs a live-caption feel, not every token.
_UI_INTERIM_MIN_INTERVAL = 0.5


def _wire_transcript(
    session: AgentSession,
    backend: BackendClient | None,
    interview_id: str,
    transcript: TranscriptLog,
    room: Any = None,
    *,
    record_candidate: bool = True,
) -> Callable[..., None]:
    """Record each finalized turn, flush it to the backend, and hint the UI.

    Returns ``record(role, text)`` for turns the session does not
    report itself: the Orchestrator path (no LLM in the session) records
    candidate turns by hand with ``record_candidate=False`` (the Orchestrator
    owns timing).

    Every finalized turn is persisted via the backend flush (unchanged) and
    published to the room as ``ui:transcript`` (``final: true``). Interim STT
    hypotheses are published throttled (≥``_UI_INTERIM_MIN_INTERVAL``) as
    ``ui:transcript`` with ``final: false`` from ``user_input_transcribed``.

    ``backend=None`` (v2): turns are recorded and shown but never flushed; the Orchestrator keeps the transcript.
    """
    flush_lock = asyncio.Lock()
    # Strong refs for fire-and-forget tasks (same reason as the driver's
    # _bg set: create_task results must not be GC'd mid-flight).
    bg: set[asyncio.Task] = set()
    last_interim_at = 0.0

    def _publish_ui(payload: dict) -> None:
        if room is None:
            return
        task = asyncio.create_task(_ui_room_publish(room, json.dumps(payload)))
        bg.add(task)
        task.add_done_callback(bg.discard)

    def record(role: str, content: str) -> None:
        """Append one final turn, publish it as ``ui:transcript``, flush it."""
        ts = time.time()
        transcript.append(role, content, ts=ts)
        payload = {
            "type": "ui:transcript",
            "role": role,
            "text": content,
            "ts": ts,
            "final": True,
        }
        _publish_ui(payload)
        if backend is None:
            return
        task = asyncio.create_task(
            _flush(backend, interview_id, transcript, flush_lock)
        )
        bg.add(task)
        task.add_done_callback(bg.discard)

    @session.on("conversation_item_added")
    def _on_item(ev) -> None:  # noqa: ANN001 (livekit event type)
        # The event also fires for non-message items (e.g. AgentHandoff), which
        # have no role/text — skip anything that isn't a chat message turn.
        item_role = getattr(ev.item, "role", None)
        if item_role not in ("user", "assistant"):
            return
        role = "candidate" if item_role == "user" else "agent"
        content = getattr(ev.item, "text_content", None) or ""
        if role == "candidate" and not record_candidate:
            # The Orchestrator path records candidate turns itself (record()).
            return
        record(role, content)

    @session.on("user_input_transcribed")
    def _on_interim(ev) -> None:  # noqa: ANN001 (livekit event type)
        # Finals arrive via conversation_item_added (persisted); this
        # path only streams the growing candidate hypothesis to the UI.
        if getattr(ev, "is_final", False):
            return
        text = (getattr(ev, "transcript", "") or "").strip()
        if not text:
            return
        nonlocal last_interim_at
        now = time.monotonic()
        if now - last_interim_at < _UI_INTERIM_MIN_INTERVAL:
            return
        last_interim_at = now
        _publish_ui(
            {
                "type": "ui:transcript",
                "role": "candidate",
                "text": text,
                "ts": time.time(),
                "final": False,
            }
        )

    return record


def _wire_end_control(
    ctx: JobContext,
    closed: asyncio.Event,
    on_end: Callable[[], None] | None = None,
) -> None:
    """Leave the meeting when the backend broadcasts ``control:end``.

    The agent ends the interview by calling the ``end_interview`` MCP tool, which
    hits the backend ``/end`` endpoint; the backend then broadcasts ``control:end``
    to the room. Setting ``closed`` stops the pacing loop, the entrypoint returns,
    and the worker disconnects — i.e. the agent leaves the meeting.

    Only the backend's server-SDK relay is honored (P12): a room participant
    publishing a ``control:end`` (a candidate token can publish data) would
    otherwise unilaterally kill the session — dropped as a spoof.
    """

    @ctx.room.on("data_received")
    def _on_control(packet) -> None:  # noqa: ANN001 (livekit DataPacket)
        try:
            msg = json.loads(bytes(packet.data).decode())
        except Exception:  # noqa: BLE001 - ignore non-JSON / unrelated packets
            return
        if msg.get("type") == "control:end":
            if not _sender_is_server(packet):
                logger.info(
                    "control:end from %s dropped (untrusted sender)",
                    _packet_sender_identity(packet) or "?",
                )
                return
            logger.info("control:end received — leaving the meeting")
            if on_end is not None:  # R14: VoxHire ended it; the Orchestrator path stops sending
                on_end()
            closed.set()


def _room_metadata(ctx: JobContext) -> str | None:
    """The room metadata: the live room's once connected, else the job's snapshot (R7).

    The Orchestrator path wires proctoring BEFORE ``ctx.connect()``, when the live room is still
    empty; the job carries the room as it was when the job was assigned (after a reload: with the
    count the previous job saved). Tolerant of partial contexts (tests build them by hand).
    """
    live = getattr(ctx.room, "metadata", None)
    if live:
        return live
    job_room = getattr(getattr(ctx, "job", None), "room", None)
    return getattr(job_room, "metadata", None) or None


# Silent proctoring: a burst of re-reported signals becomes at most two pushes, and the close push is bounded.
PUSH_DEBOUNCE_S = 1.0  # wait this long before pushing signals that came in during a push
FINAL_PUSH_TIMEOUT_S = 3.0  # the push on close never holds the job longer than this
PROCTOR_T0_KEY = "proctor_t0"  # room metadata: when the interview began (wall-clock s), shared by every job of the room


def _wire_proctoring(
    ctx: JobContext,
    closed: asyncio.Event,
    backend: BackendClient,
    interview_id: str,
) -> None:
    """Record anti-cheat signals the candidate's browser broadcasts as HR checkpoints. Silent.

    The backend forwards each proctoring signal into the room as a ``{"type": "proctor:violation", ...}``
    message (the browser re-reports a behaviour that persists). Nothing is said to the candidate, the mic is
    never touched and the interview is never ended because of a signal: each accepted high-severity signal is
    added to a ``CheckpointBook`` (episodes of the same kind, gap ``EPISODE_GAP_S``), the HR observer is told
    (``ui:proctor_count``, and ``ui:proctor_checkpoint`` when a checkpoint opens; targeted at HR only), and the
    checkpoints are pushed to the backend (``BackendClient.upsert_proctor_checkpoints``).

    Push loop: one task at a time, at most one request per ``PUSH_DEBOUNCE_S``. The first signal pushes at once;
    signals that follow wait for the debounce and go in one request, so a short burst is at most two requests and
    signals that keep coming (a phone held in view, re-reported every 0.25 s) cost about one request per second. A
    push takes the checkpoints changed since the last one; a failed push puts them back (a later signal or
    the close push carries them). When the session closes (``closed``, or the job shuts down, whichever the worker
    reaches first) the push loop stops and ONE last push sends every checkpoint, bounded by
    ``FINAL_PUSH_TIMEOUT_S``; nothing is pushed after it.

    ``t0`` (the zero of ``start_s`` / ``end_s``) is saved in the room metadata (``proctor_t0``) by the first
    job; a reload starts a new job for the same room that reads it, so its checkpoint ids and times match the
    first job's and the backend merges them. The browser time is wall-clock, so ``t0`` and ``now`` are too.
    Logs carry counts and kinds only.
    """
    hr_identity = _hr_identity(interview_id)
    saved_t0 = read_float(_room_metadata(ctx), PROCTOR_T0_KEY)
    t0 = saved_t0 if saved_t0 is not None else time.time()
    book = CheckpointBook(interview_id, t0)
    last_kind: str | None = None
    last_sent: tuple | None = None  # the last count message (an identical one is not sent twice)
    finished = False  # the final push started: no signal and no push after it
    push_task: asyncio.Task | None = None
    final_task: asyncio.Task | None = None
    rerun = False  # a signal came in while a push ran or waited
    last_push_end = float("-inf")  # loop time when the last push request ended
    bg: set[asyncio.Task] = set()  # strong refs for fire-and-forget tasks (GC safety)

    def _spawn(coro) -> asyncio.Task:  # noqa: ANN001 (coroutine)
        task = asyncio.create_task(coro)
        bg.add(task)
        task.add_done_callback(bg.discard)
        return task

    if saved_t0 is None:
        _save_t0(ctx, t0, _spawn)

    def _to_hr(payload: dict) -> None:
        _spawn(_ui_publish_to(ctx.room, json.dumps(payload), [hr_identity]))

    def _publish_count(*, force: bool = False) -> None:
        nonlocal last_sent
        key = (book.count(), last_kind)
        if key == last_sent and not force:
            return
        last_sent = key
        _to_hr({"type": "ui:proctor_count", "count": key[0], "kind": key[1]})

    async def _push_loop() -> None:
        nonlocal rerun, last_push_end
        loop = asyncio.get_running_loop()
        while not finished:
            # at most one request per PUSH_DEBOUNCE_S: a browser re-reporting every 0.25 s is a burst, not a stream
            wait = last_push_end + PUSH_DEBOUNCE_S - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
                if finished:
                    return
            rerun = False
            batch = book.take_dirty()
            if not batch:
                return
            try:
                ok = await backend.upsert_proctor_checkpoints(interview_id, batch)
            except Exception as exc:  # noqa: BLE001 - the client never raises; a stub or a bug must not kill the loop
                logger.debug("proctoring checkpoints push error (%s)", type(exc).__name__)
                ok = False
            last_push_end = loop.time()
            if finished:
                return  # the final push sends everything
            if ok:
                logger.info("proctoring checkpoints pushed: %d", len(batch))
            else:
                book.put_back(batch)
                logger.warning("proctoring checkpoints push failed: %d", len(batch))
            if not rerun:
                return

    def _schedule_push() -> None:
        nonlocal push_task, rerun
        if finished:
            return
        if push_task is not None and not push_task.done():
            rerun = True
            return
        push_task = _spawn(_push_loop())

    async def _final_push() -> None:
        nonlocal finished
        finished = True
        if push_task is not None and not push_task.done():
            push_task.cancel()
            await asyncio.gather(push_task, return_exceptions=True)
        cps = book.all()
        if not cps:
            return
        try:
            ok = await asyncio.wait_for(
                backend.upsert_proctor_checkpoints(interview_id, cps), FINAL_PUSH_TIMEOUT_S
            )
        except Exception as exc:  # noqa: BLE001 - timeout or backend trouble: the close goes on
            logger.debug("proctoring checkpoints push error (%s)", type(exc).__name__)
            ok = False
        if ok:
            logger.info("proctoring checkpoints pushed: %d", len(cps))
        else:
            logger.warning("proctoring checkpoints push failed: %d", len(cps))

    def _ensure_final() -> asyncio.Task:
        nonlocal final_task
        if final_task is None:
            final_task = _spawn(_final_push())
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
        if str(getattr(participant, "identity", "") or "") != hr_identity or not book.count():
            return
        _to_hr({
            "type": "ui:proctor_checkpoints",
            "checkpoints": [cp.model_dump(mode="json") for cp in book.all()],
        })
        _publish_count(force=True)

    @ctx.room.on("data_received")
    def _on_data(packet) -> None:  # noqa: ANN001 (livekit DataPacket)
        nonlocal last_kind
        try:
            msg = json.loads(bytes(packet.data).decode())
        except Exception:  # noqa: BLE001 - ignore non-JSON / unrelated packets
            return
        if not isinstance(msg, dict) or msg.get("type") != "proctor:violation":
            return
        # Server-relayed only (P12): proctor events arrive via the backend. A participant publishing
        # one is spoofing HR's checkpoints: dropped.
        if not _sender_is_server(packet):
            logger.info(
                "proctor:violation from %s dropped (non-server sender)",
                _packet_sender_identity(packet) or "?",
            )
            return
        kind, severity = msg.get("kind"), msg.get("severity")
        if not isinstance(kind, str) or not kind:
            return
        logger.info("proctoring violation: %s (%s)", kind[:40], str(severity)[:12])
        if closed.is_set() or finished:
            return
        ts = msg.get("ts")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            ts = None
        cp = book.add(kind, str(severity), ts, time.time())
        if cp is None:
            return  # info / low: not a checkpoint
        last_kind = kind
        _publish_count()
        if cp.n_signals == 1:
            _to_hr({"type": "ui:proctor_checkpoint", "checkpoint": cp.model_dump(mode="json")})
        _schedule_push()


def _save_t0(ctx: JobContext, t0: float, spawn: Callable) -> None:
    """Save ``proctor_t0`` in the room metadata in the background (a failure is only logged)."""
    try:
        api_client = ctx.api
        room_name = getattr(ctx.room, "name", "") or ctx.job.room.name
    except Exception as exc:  # noqa: BLE001 - no API / room name (console mode): memory only
        logger.info("proctoring t0 not saved (%s)", type(exc).__name__)
        return
    # metadata read at write time (the freshest view of the other keys)
    spawn(persist_value(api_client, room_name, _room_metadata(ctx), PROCTOR_T0_KEY, t0))


async def _flush(
    backend: BackendClient,
    interview_id: str,
    transcript: TranscriptLog,
    flush_lock: asyncio.Lock,
) -> None:
    async with flush_lock:
        pending = transcript.pending()
        flushed = 0
        for turn in pending:
            try:
                ok = await backend.append_transcript_turn(
                    interview_id,
                    turn.role,
                    turn.content,
                    turn.ts,
                    phase_id=turn.phase_id,
                    question_id=turn.question_id,
                    kind=turn.kind,
                    by=turn.by,
                )
            except httpx.HTTPStatusError as exc:
                # 401/422 = the backend deterministically rejects this turn
                # (validation, or the P14 hr-role service handshake). Retrying
                # can never succeed, and leaving it at the head of pending()
                # would starve every later candidate/agent turn — drop it.
                if exc.response.status_code in (401, 422):
                    logger.warning(
                        "transcript turn rejected (%s, role=%r); dropping it",
                        exc.response.status_code,
                        turn.role,
                    )
                    flushed += 1
                    continue
                raise
            if not ok:
                break
            flushed += 1
        transcript.mark_flushed(flushed)
