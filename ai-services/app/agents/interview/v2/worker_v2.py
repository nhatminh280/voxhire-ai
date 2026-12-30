"""v2 worker session (plan 2b, task 6; spec 6.1, 3.5, 3.6, 5.2): builds the job by session type / mode.

``entrypoint`` (agent.py) hands every dispatch that carries ``session_id`` to ``run_v2_session`` when the worker runs the
v2 contract (``ORCHESTRATOR_CONTRACT=v2``); without that contract such a job only ends (F9: never the mock console path in
a real room). The worker reads the session type / mode from ``GET /sessions/{id}`` and then:

- ``screening``/``ai``: the voice path of v1 (``_run_orchestrator_session``), told it is v2: no backend, one driver and one
  ``EventIds`` per job (F2), the v2 proctoring / presence / HR mirror wired there.
- ``oa`` and ``quan_sat`` (silent modes): no ``AgentSession``. ``oa`` hears nothing; ``quan_sat`` runs one STT stream per
  speaker (``SpeakerTranscriber``); the candidate's own stream also feeds the other-voice sensor (``VoiceTap``, with
  ``PROCTOR_VOICE_CHECK`` and a model; never the interviewers', never in ``oa``). The worker ticks whatever anyone does
  and the job lives until the Orchestrator says the session is over (F5): a candidate who leaves is told to the
  server (``candidate_left``), not to a window timer.

Every mode waits until the candidate is in the room before it bootstraps (F4). ``candidate_left`` is sent only when the
candidate leaves, never because the worker itself was kicked or its room closed (F6). Logs carry ids, counts and
exception class names only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from livekit.agents import AutoSubscribe
from livekit.agents.stt import StreamAdapter
from livekit.plugins import silero

from app.agents.interview.orchestrator_path import (
    EventIds,
    OrchestratorClient,
    OrchestratorDriver,
    OrchestratorUnavailable,
    _why,
)
from app.agents.interview.stt_probe import ProbedSTT
from app.agents.interview.v2.proctor_v2 import wire_proctoring_v2
from app.agents.interview.v2.room_v2 import (
    _SESSION_ID,
    HrMirrorV2,
    WorkerMode,
    candidate_identity,
    mode_of,
)
from app.agents.interview.v2.speakers_v2 import DegradedReporter, SpeakerTranscriber, wire_interviewer_presence
from app.config import settings
from app.infra.stt import build_stt
from app.orchestrator.actions import END_STATES
from app.orchestrator.utterance import is_hallucination

logger = logging.getLogger("interview-agent")

WAIT_POLL_S = 5.0  # waiting for the candidate: how often the session is read (also a sign of life, spec 3.6: 15 s)
TICK_S = 1.0  # silent modes: pause between two ticks
FETCH_RETRY_S = 1.0  # the first ``GET /sessions/{id}``: pause before the second attempt
# Close path of a v2 job, fitted to livekit-agents' budget: after a shutdown starts the entrypoint has 15 s to return and the
# shutdown callbacks (the proctoring final push, 5 s, then ``worker_closed``, 4 s: proctor_v2.py) must end within
# ``shutdown_process_timeout`` (10 s) when the worker process is closed gracefully. The leave sequence of the entrypoint is
# the room disconnect (5 s, voice/session.py) + ``candidate_left`` (this bound): 9 s, inside the 15 s.
CLOSE_TIMEOUT_S = 4.0
# I1: a job that waits for the candidate in a part (the states below) and still sees nobody after this long tells the server
# once (``candidate_left``); the server's rejoin window then decides (-> awaiting_hr) instead of the part running on for ever
ABSENT_GRACE_S = 30.0
_PART_STATES = frozenset({"in_quiz", "in_qa", "in_coding", "in_closing"})
_BACKGROUND_WAIT_S = 3.0  # bound for in-flight drop / rejoin calls at cleanup
_JOB_ID_FALLBACK = "job"
# quan_sat VAD (silero defaults: 0.05 s speech, 0.55 s silence): a segment needs 0.25 s of speech (no "à" / cough) and
# is cut only after 1.2 s of silence, since nobody waits for an AI reply
_VAD_MIN_SPEECH_S = 0.25
_VAD_MIN_SILENCE_S = 1.2


@dataclass(frozen=True)
class V2Start:
    """What ``run_v2_session`` hands to ``_run_orchestrator_session`` for a screening/ai job (F2): the first view, the one
    v2 client and the one ``EventIds`` of the job, and the job id (``worker_closed``)."""

    view: dict
    client: Any
    event_ids: EventIds
    job_id: str


def candidate_present(room: Any, sid: str) -> bool:
    """True when the candidate (``candidate-<sid>``) is in the room."""
    return candidate_identity(sid) in room.remote_participants


def _end_job(ctx: Any, why: str) -> None:
    """End a job that never ran (or is over): nothing is said, the room (if joined) is left by the framework."""
    try:
        ctx.shutdown(why)
    except Exception as exc:  # noqa: BLE001 - leaving anyway
        logger.warning("v2 job shutdown failed: %s", type(exc).__name__)


def reject_v2_job(ctx: Any, metadata: dict) -> None:
    """F9: a dispatch with ``session_id`` reached a worker that does not run the v2 contract: end the job, say nothing."""
    logger.error(
        "dispatch carries session_id %s but ORCHESTRATOR_CONTRACT is not v2: ending the job", str(metadata.get("session_id"))[:64]
    )
    _end_job(ctx, "v2 dispatch without the v2 contract")


def reject_job_without_session(ctx: Any) -> None:
    """A dispatch without ``session_id`` (the v1 ``interview_id`` path or a console run): end the job, say nothing."""
    logger.error("dispatch carries no session_id: only the v2 contract is supported, ending the job")
    _end_job(ctx, "dispatch without session_id")


async def _first_view(client: Any, sid: str) -> dict:
    """``GET /sessions/{id}``: two attempts, then ``OrchestratorUnavailable`` (class and status only in the message)."""
    last: Exception | None = None
    for attempt in range(2):
        try:
            view = await client.get_session(sid)
            if not isinstance(view, dict):
                raise TypeError("session view is not an object")
            return view
        except Exception as exc:  # noqa: BLE001 - any failure counts as "unreachable"
            last = exc
            logger.warning("v2 job %s: get_session attempt %d failed: %s", sid, attempt + 1, _why(exc))
            if attempt == 0:
                await asyncio.sleep(FETCH_RETRY_S)
    raise OrchestratorUnavailable(_why(last)) from None


async def wait_for_candidate(
    room: Any,
    sid: str,
    poll: Callable[[], Awaitable[dict]],
    every_s: float,
    on_absent: Callable[[], Awaitable[bool]] | None = None,
    grace_s: float | None = None,
) -> bool:
    """Wait until ``candidate-<sid>`` is in the room (True). Every ``every_s`` the session is read with ``poll``; a view in
    an end state means nobody is coming (False). A failed poll is logged and tried again. Cancelling stops the wait.

    I1: with ``on_absent``, once ``grace_s`` (default ``ABSENT_GRACE_S``) passed without the candidate and the polled view
    is in a part (``in_*``), ``on_absent`` runs (returns True when done; a False is tried again at the next poll) and the
    wait goes on: the server's rejoin window ends the session, the poll then sees it. Before the grace the wait is
    shortened so the first poll lands at its end; after it, polls are always ``every_s`` apart."""
    identity = candidate_identity(sid)
    arrived = asyncio.Event()
    loop = asyncio.get_running_loop()
    absent_at = loop.time() + (ABSENT_GRACE_S if grace_s is None else grace_s)
    told = on_absent is None

    def _check(*_: Any) -> None:
        if identity in room.remote_participants:
            arrived.set()

    room.on("participant_connected")(_check)
    try:
        _check()
        while not arrived.is_set():
            wait_s = every_s if told or loop.time() >= absent_at else min(every_s, absent_at - loop.time())
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(arrived.wait(), wait_s)
            if arrived.is_set():
                break
            try:
                view = await poll()
            except Exception as exc:  # noqa: BLE001 - a missed poll is harmless; the next comes soon
                logger.warning("v2 job %s: waiting for the candidate, poll failed: %s", sid, _why(exc))
                continue
            if view.get("state") in END_STATES:
                return False
            if not told and loop.time() >= absent_at and view.get("state") in _PART_STATES and not arrived.is_set():
                told = bool(await on_absent())
                logger.info("v2 job %s: candidate absent in %s: candidate_left %s", sid, view.get("state"),
                            "sent" if told else "failed")
        return True
    finally:
        off = getattr(room, "off", None)
        if callable(off):
            with suppress(Exception):
                off("participant_connected", _check)


async def await_candidate_view(
    room: Any,
    sid: str,
    view: dict,
    fetch: Callable[[], Awaitable[dict]],
    closed: asyncio.Event,
    on_absent: Callable[[], Awaitable[bool]] | None = None,
) -> dict | None:
    """``wait_for_candidate`` that also stops when ``closed`` is set; returns the freshest view for the bootstrap (read once
    more after the wait: the state may have moved while the candidate was coming), or None when the session ended / the job
    closed meanwhile. ``on_absent``: see ``wait_for_candidate`` (I1)."""
    latest = {"view": view}

    async def poll() -> dict:
        latest["view"] = await fetch()
        return latest["view"]

    waiter = asyncio.create_task(wait_for_candidate(room, sid, poll, WAIT_POLL_S, on_absent))
    gate = asyncio.create_task(closed.wait())
    try:
        await asyncio.wait({waiter, gate}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (waiter, gate):
            if not task.done():
                task.cancel()
        await asyncio.gather(waiter, gate, return_exceptions=True)
    if waiter.cancelled() or waiter.exception() is not None or waiter.result() is not True or closed.is_set():
        return None
    try:
        latest["view"] = await fetch()
    except Exception as exc:  # noqa: BLE001 - the view we have is good enough to start from
        logger.warning("v2 job %s: refreshing the view failed: %s", sid, _why(exc))
    return latest["view"]


def wire_voice_reports(session: Any, driver: OrchestratorDriver, closed: asyncio.Event) -> None:
    """screening/ai: report a failing ``say`` and the session's STT / TTS errors as ``worker_degraded`` (throttled by
    ``DegradedReporter``; nothing while the job is closing)."""
    reporter = DegradedReporter(driver.send_event)

    def _say_failed() -> None:
        if not closed.is_set() and not driver.ended:
            reporter.report("tts", "say_failed")

    driver.on_say_failed = _say_failed

    @session.on("error")
    def _on_error(ev: Any) -> None:
        kind = str(getattr(getattr(ev, "error", None), "type", "") or "")
        if closed.is_set() or driver.ended:
            return
        if kind == "tts_error":
            reporter.report("tts", "tts_error")
        elif kind == "stt_error":
            reporter.report("stt", "stt_error")


def _language_of(metadata: dict) -> str:
    """``vi`` or ``en`` from the dispatch config (missing → ``vi``), the same two values ``SessionConfig`` keeps."""
    config = metadata.get("config")
    raw = config.get("language") if isinstance(config, dict) else None
    return "en" if raw and not str(raw).strip().lower().startswith("vi") else "vi"


async def run_v2_session(ctx: Any, metadata: dict) -> None:
    """One v2 job: first view → end / silent mode / voice path. Never raises for a bad session; ends the job instead."""
    sid = metadata.get("session_id")
    if not isinstance(sid, str) or not _SESSION_ID.fullmatch(sid):
        logger.error("v2 job: invalid session_id (%s): ending the job", str(sid)[:64])
        _end_job(ctx, "invalid session id")
        return
    job_id = str(getattr(getattr(ctx, "job", None), "id", "") or _JOB_ID_FALLBACK)
    language = _language_of(metadata)
    try:
        client = OrchestratorClient(settings.orchestrator_url, contract="v2", service_key=settings.orch_key_worker)
    except ValueError as exc:  # no ORCH_KEY_WORKER
        logger.error("v2 job %s: orchestrator client not built: %s", sid, type(exc).__name__)
        _end_job(ctx, "no worker key")
        return
    try:
        view = await _first_view(client, sid)
    except OrchestratorUnavailable as exc:
        logger.error("v2 job %s: orchestrator unreachable (%s): ending the job", sid, exc)
        _end_job(ctx, "orchestrator unreachable")
        return
    try:
        mode = mode_of(view)
    except ValueError as exc:  # F20: a combination the spec does not have
        logger.error("v2 job %s: session type / mode not supported (%s): ending the job", sid, type(exc).__name__)
        _end_job(ctx, "unsupported session")
        return
    if view.get("state") in END_STATES:
        logger.info("v2 job %s: session already over (%s): ending the job", sid, view.get("state"))
        _end_job(ctx, "session over")
        return
    event_ids = EventIds(job_id)  # one per job, shared by every sender (F2)
    logger.info("v2 job %s: mode %s, state %s", sid, mode.value, view.get("state"))
    try:
        if mode is WorkerMode.screening_ai:
            from app.agents.interview.voice import session as voice_session  # lazy: voice/session.py imports this module

            await voice_session._run_orchestrator_session(
                ctx,
                {"interview_id": sid, "config": {"language": language}},  # F8: the id the voice path reads
                None,
                v2=V2Start(view=view, client=client, event_ids=event_ids, job_id=job_id),
            )
        else:
            await _run_silent(ctx, sid, mode, view, client, event_ids, language, job_id)
    except Exception as exc:  # noqa: BLE001 - a crashed job must not linger in the room
        logger.error("v2 job %s failed: %s", sid, type(exc).__name__)
        _end_job(ctx, "job failed")


async def _run_silent(
    ctx: Any,
    sid: str,
    mode: WorkerMode,
    view: dict,
    client: Any,
    event_ids: EventIds,
    language: str,
    job_id: str,
) -> None:
    """``oa`` / ``quan_sat``: no ``AgentSession``. Ticks until the Orchestrator ends the session (F5)."""
    from app.agents.interview.voice import session as voice_session  # lazy: voice/session.py imports this module

    closed = asyncio.Event()
    # the proctoring close push (+ worker_closed) waits for the leave sequence: it shares the driver's send lock with
    # candidate_left, which waits for that lock only 0.5 s
    proctor_closed = asyncio.Event()
    t0_box: list[Callable[[], float | None]] = [lambda: None]  # the proctor t0 exists only after the wiring below
    driver = OrchestratorDriver(
        client,
        None,
        sid,
        max_failures=settings.orchestrator_max_failures,
        unreachable_s=settings.orchestrator_unreachable_s,
        user_busy=lambda: False,
        contract="v2",
        event_ids=event_ids,
        t0=lambda: t0_box[0](),
        candidate_in_room=lambda: candidate_present(ctx.room, sid),
        language=language,
    )
    driver.set_mode(view)
    mirror = HrMirrorV2(ctx.room, sid)
    driver.on_view = mirror.on_view
    # other-voice sensor (quan_sat only; ``oa`` hears nothing): the process's prewarmed embedder, else a bounded load
    voice_source, local_feed = (None, None)
    if mode is not WorkerMode.oa:  # the quan_sat modes (screening_observe, human_observe)
        voice_source, local_feed = voice_session._start_voice_load(view, voice_session._prewarmed_embedder(ctx))
    t0_box[0] = wire_proctoring_v2(ctx, proctor_closed, sid, driver.send_event, job_id,
                                   **({"local": local_feed} if local_feed is not None else {}))
    voice_load = None  # the embedder, or its load task (``_begin_voice_load``, right before the ``try``)
    voice_tap = None

    gone = False  # the candidate is out of the room right now (F6: the only reason to send candidate_left on close)
    away = False
    armed = False  # presence changes reach the driver only once the bootstrap ran
    background: set[asyncio.Task] = set()
    presence_lock = asyncio.Lock()  # left / rejoined reach the driver in the order they happened

    def _spawn(coro: Any) -> asyncio.Task:
        task = asyncio.create_task(coro)
        background.add(task)
        task.add_done_callback(background.discard)
        return task

    async def _presence(call: Callable[[], Awaitable[None]]) -> None:
        async with presence_lock:
            await call()

    def _dropped() -> None:
        nonlocal away
        if away or closed.is_set() or driver.ended:
            return
        away = True
        _spawn(_presence(driver.on_dropped))

    @ctx.room.on("participant_disconnected")
    def _on_left(participant: Any) -> None:
        nonlocal gone
        if not str(getattr(participant, "identity", "") or "") == candidate_identity(sid):
            return
        gone = True  # every reason: without an AgentSession a clean leave is a drop too
        if armed:
            _dropped()

    @ctx.room.on("participant_connected")
    def _on_back(participant: Any) -> None:
        nonlocal gone, away
        mirror.republish()  # a late HR tab gets the question queue again
        if str(getattr(participant, "identity", "") or "") != candidate_identity(sid):
            return
        gone = False
        if armed and away and not closed.is_set() and not driver.ended:
            away = False
            _spawn(_presence(driver.on_reconnected))

    @ctx.room.on("disconnected")
    def _on_room_gone(*_: Any) -> None:
        closed.set()  # the worker's own disconnect (kicked by a newer job, room closed): leave, say nothing about the candidate

    auto = AutoSubscribe.SUBSCRIBE_NONE if mode is WorkerMode.oa else AutoSubscribe.AUDIO_ONLY
    voice_load = voice_session._begin_voice_load(voice_source)  # the last statement before the ``try`` that cancels it
    try:
        await ctx.connect(auto_subscribe=auto)
        wire_interviewer_presence(ctx.room, sid, driver.send_event)
        if mode is not WorkerMode.oa:
            reporter = DegradedReporter(driver.send_event)
            speaker_stt = build_stt(settings, language, scribe=False)  # the interviewer's own audio: Whisper
            if settings.stt_audio_dump_dir:  # dev only: save each segment STT gets (ProbedSTT); off = unchanged
                speaker_stt = ProbedSTT(speaker_stt, dump_dir=settings.stt_audio_dump_dir)
            # nobody waits for an AI reply here, so a longer pause is free: fewer cuts mid-sentence, fewer fragments
            adapter = StreamAdapter(
                stt=speaker_stt,
                vad=silero.VAD.load(min_speech_duration=_VAD_MIN_SPEECH_S, min_silence_duration=_VAD_MIN_SILENCE_S),
            )

            async def on_final(speaker: Any, text: str) -> None:
                if is_hallucination(text):  # a phrase Whisper invents on silence / noise: never reaches the orchestrator
                    logger.info("v2 job %s: dropped a hallucinated STT transcript (%d chars)", sid, len(text))
                    return
                logger.info("v2 job %s: %s turn heard, %d chars", sid, speaker.role, len(text))  # counts only
                await driver.on_observed_turn(
                    speaker.role,
                    text,
                    participant_id=speaker.identity if speaker.role == "interviewer" else None,
                    name=speaker.name,
                )

            transcriber = SpeakerTranscriber(
                ctx.room, sid, lambda: adapter.stream(), on_final, closed, lambda code: reporter.report("stt", code)
            )
            transcriber.start()
            if local_feed is not None:
                # the candidate's own stream feeds the sensor. No TTS here, so no AI references; the "someone else is
                # talking" hook is the interviewers' own VAD (their voice can leak into the candidate's mic: such
                # segments never teach the candidate's voice). The VAD's trailing silence is this session's. A
                # prewarmed embedder is taken at once (no await); else the load is waited for at most
                # ``VOICE_MODEL_LOAD_TIMEOUT_S`` (the STT already runs: it never waits for it)
                voice_tap = await voice_session._finish_voice_tap(
                    voice_load, local_feed, transcriber.interviewer_speaking, None,
                    vad_tail_s=_VAD_MIN_SILENCE_S, expects_agent_refs=False,
                )
                transcriber.set_voice_tap(voice_tap)
        gone = not candidate_present(ctx.room, sid)
        fresh = await await_candidate_view(ctx.room, sid, view, driver.fetch_view, closed, driver.on_candidate_absent)
        if fresh is None:  # the session ended (or the job closed) before the candidate came: nothing to tell the server
            gone = False
        else:
            await driver.bootstrap(fresh)
            armed = True
            gone = not candidate_present(ctx.room, sid)
            if gone:  # they left between the wait and the bootstrap
                _dropped()
            await _tick_loop(driver, closed)
        # the leave sequence of v1 (R13): disconnect, tell the server (F6: only if the candidate is gone), end the job
        await voice_session._leave_orchestrator_room(ctx, driver, candidate_gone=gone, close_timeout_s=CLOSE_TIMEOUT_S)
        proctor_closed.set()  # candidate_left is out (or skipped): now the last marks and worker_closed
        if background:  # let an in-flight drop / rejoin finish before cancelling what is left
            await asyncio.wait(set(background), timeout=_BACKGROUND_WAIT_S)
    finally:
        closed.set()  # stops the transcriber
        proctor_closed.set()  # (a job that failed before the leave still closes its marks)
        for task in list(background):
            task.cancel()
        voice_session._cancel_voice_load(voice_load)
        # stats line, pending embeddings cancelled, vectors dropped; never raises
        await voice_session._close_voice_tap(voice_tap)
        if local_feed is not None:  # also when the tap never came up (idempotent)
            local_feed.close()


async def _tick_loop(driver: OrchestratorDriver, closed: asyncio.Event) -> None:
    """Tick every ``TICK_S`` until ``closed`` or the driver ended (a slow tick never delays leaving)."""
    closed_wait = asyncio.create_task(closed.wait())
    try:
        while not closed.is_set() and not driver.ended:
            tick = asyncio.create_task(driver.tick_once())
            await asyncio.wait({tick, closed_wait}, return_when=asyncio.FIRST_COMPLETED)
            if not tick.done():
                tick.cancel()
                await asyncio.gather(tick, return_exceptions=True)
            if closed.is_set() or driver.ended:
                break
            with suppress(asyncio.TimeoutError):  # one tick interval, but wake at once on close
                await asyncio.wait_for(asyncio.shield(closed_wait), timeout=TICK_S)
    finally:
        closed_wait.cancel()
