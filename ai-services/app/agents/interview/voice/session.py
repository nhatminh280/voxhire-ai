"""One Orchestrator-driven interview: room wiring, the tick loop, the leave sequence."""
import asyncio
import logging
import os
import threading
from collections.abc import Callable

from livekit import rtc
from livekit.agents import JobContext, room_io
from livekit.agents.voice.room_io.types import DEFAULT_CLOSE_ON_DISCONNECT_REASONS

from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.domain.transcript_log import TranscriptLog
from app.agents.interview.mic_watch import MicWatch
from app.agents.interview.orchestrator_path import (
    OrchestratorClient,
    OrchestratorDriver,
    OrchestratorUnavailable,
)
from app.agents.interview.room.publish import _hr_identity, _RoomMirror
from app.agents.interview.room.wiring import (
    _AUTO_SUBSCRIBE,
    _wire_end_control,
    _wire_proctoring,
    _wire_transcript,
)
from app.agents.interview.stt_probe import ProbedSTT
from app.agents.interview.v2.proctor_v2 import LocalProctorFeed, wire_proctoring_v2
from app.agents.interview.v2.room_v2 import HrMirrorV2
from app.agents.interview.v2.speakers_v2 import wire_interviewer_presence
from app.agents.interview.v2.worker_v2 import (
    CLOSE_TIMEOUT_S as V2_CLOSE_TIMEOUT_S,
    V2Start,
    await_candidate_view,
    candidate_present,
    wire_voice_reports,
)
from app.agents.interview.voice.agent import (
    OrchestratorVoiceAgent,
    _AgentBusy,
    _build_orchestrator_session,
    _stt_in_flight,
    _UserBusy,
)
from app.agents.interview.voice.report_stt import (
    TurnRefs,
    build_report_stt,
    close_report_stt,
    drain_report_stt,
    quiet_send,
)
from app.agents.interview.voice.stt import (
    _build_asr_fixer,
    _build_quiet_stt,
    _build_turn_stt,
    _close_quiet_stt,
    _close_turn_stt,
    _vocabulary_handler,
    _whole_turn_client,
)
from app.agents.interview.voice.voice_tap import VAD_END_SILENCE_S, VoiceTap
from app.asr_fix import phonetic
from app.config import settings
from app.infra.backend_client import BackendClient
from app.orchestrator.config import TimingRules
from app.proctor.voice import VoiceSensor
from app.proctor.voice_embed import VoiceEmbedder

logger = logging.getLogger("interview-agent")

_ORCH_TICK_S = 1.0  # Orchestrator path: pause between two ticks
_ORCH_CLOSE_TIMEOUT_S = 10.0  # R13: how long to wait for candidate_left after leaving the room
_ORCH_DISCONNECT_TIMEOUT_S = 5.0  # bound for ctx.room.disconnect() when leaving
_ORCH_BACKGROUND_WAIT_S = 5.0  # bound for in-flight drop/rejoin calls at cleanup
_REJOIN_GRACE_S = 2.0  # the window timer fires this long after rejoin_window_s (server clock)


def _rejoin_window_s() -> float:
    return float(TimingRules().rejoin_window_s)


def _is_candidate(participant) -> bool:  # noqa: ANN001 (livekit Participant)
    """Only the candidate counts (join-token identity ``candidate-<interview_id>``), not HR/agents."""
    return str(getattr(participant, "identity", "") or "").startswith("candidate-")


async def _leave_orchestrator_room(
    ctx: JobContext,
    driver: OrchestratorDriver,
    *,
    candidate_gone: bool | None = None,
    close_timeout_s: float | None = None,
) -> None:
    """Leave sequence (R13): disconnect the room (ctx.shutdown() alone does not, in livekit-agents
    1.6.9, so join-token could still see this agent on a reload), then tell the server the
    candidate left, then let the job end.

    v2 (F6) passes ``candidate_gone``: True only when the candidate left on their own, so the worker's own disconnect
    says nothing about them; ``close_timeout_s`` bounds the wait for that call. v1 passes neither."""
    try:
        await asyncio.wait_for(ctx.room.disconnect(), _ORCH_DISCONNECT_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - leaving anyway
        logger.warning("room disconnect failed or timed out: %r", exc)
    bound = _ORCH_CLOSE_TIMEOUT_S if close_timeout_s is None else close_timeout_s
    try:
        closing = driver.on_session_closed() if candidate_gone is None else driver.on_session_closed(candidate_gone=candidate_gone)
        await asyncio.wait_for(closing, bound)
    except asyncio.TimeoutError:
        logger.warning("orchestrator candidate_left did not finish in %.0f s", bound)
    ctx.shutdown()


VOICE_MODEL_LOAD_TIMEOUT_S = 3.0  # how long the session start waits for the voice model before going on without it (Claude chọn)


VOICE_EMBEDDER_KEY = "voice_embedder"  # ``proc.userdata`` key of the embedder the worker process loaded at prewarm
PREWARM_LOAD_TIMEOUT_S = 5.0  # the prewarm gives up on the load after this long (Claude chọn; livekit allows 10 s)


def prewarm_voice_embedder(proc) -> None:  # noqa: ANN001 (livekit JobProcess)
    """LiveKit ``prewarm_fnc``: load the other_voice model once per worker process, so a session never waits for it.

    Only with ``settings.proctor_voice_check`` and a model path; the embedder goes to ``proc.userdata`` (memory only).
    The load runs in a daemon thread and is given up after ``PREWARM_LOAD_TIMEOUT_S`` (livekit closes a process whose
    init takes more than 10 s, which would keep the worker from taking any job): one INFO line, no embedder, the session
    then falls back to its own bounded load. A missing / unusable model leaves it unset after one INFO line
    (``VoiceEmbedder.load`` logs it); a prewarm must never stop the worker, so any other error is one INFO line too."""
    try:
        if not settings.proctor_voice_check or not settings.proctor_voice_model:
            return
        path = settings.proctor_voice_model
        box: list[VoiceEmbedder | None] = []
        failure: list[str] = []

        def _load() -> None:
            try:
                box.append(VoiceEmbedder.load(path))
            except Exception as exc:  # noqa: BLE001 - reported below, once
                failure.append(type(exc).__name__)

        worker = threading.Thread(target=_load, name="voice-prewarm", daemon=True)
        worker.start()
        worker.join(PREWARM_LOAD_TIMEOUT_S)
        if worker.is_alive():  # a late result is dropped: ``box`` is never read again
            logger.info("voice check: model not loaded in %.1f s at prewarm, other_voice sensor loads per session",
                        PREWARM_LOAD_TIMEOUT_S)
            return
        if failure:
            logger.info("voice check: prewarm failed (%s), other_voice sensor loads per session", failure[0])
            return
        embedder = box[0] if box else None
        if embedder is not None:
            proc.userdata[VOICE_EMBEDDER_KEY] = embedder
            logger.info("voice check: model loaded at prewarm")
    except Exception as exc:  # noqa: BLE001 - the sensor is optional
        logger.info("voice check: prewarm failed (%s), other_voice sensor loads per session", type(exc).__name__)


def _prewarmed_embedder(ctx) -> VoiceEmbedder | None:  # noqa: ANN001 (livekit JobContext)
    """The embedder the process loaded at prewarm, or None (tests, prewarm not run, no model). Never raises."""
    try:
        userdata = ctx.proc.userdata
        return userdata.get(VOICE_EMBEDDER_KEY) if isinstance(userdata, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _start_voice_load(
    v2: object | None, embedder: VoiceEmbedder | None = None
) -> tuple["VoiceEmbedder | str | None", LocalProctorFeed | None]:
    """What the other_voice sensor will use, decided at once (no await), plus the worker-local proctoring feed its marks
    will use. ``v2`` is any marker of a v2 job (None: v1 / legacy: off); also off without ``proctor_voice_check``.
    ``embedder`` is the process's prewarmed one: used as it is. Without one, the model path of a file that exists (a
    missing one logs one INFO line in ``load`` and costs nothing); ``_begin_voice_load`` then starts the load. Never
    raises. Returns ``(embedder or path or None, feed or None)``."""
    if v2 is None or not settings.proctor_voice_check:
        return None, None
    try:
        if embedder is not None:
            return embedder, LocalProctorFeed()
        path = settings.proctor_voice_model
        if not path or not os.path.isfile(path):
            VoiceEmbedder.load(path)  # answers None at once (one INFO line); nothing to wait for
            return None, None
        return path, LocalProctorFeed()
    except Exception as exc:  # noqa: BLE001 - the sensor is optional
        logger.warning("voice check: setup failed (%s), other_voice sensor off", type(exc).__name__)
        return None, None


def _begin_voice_load(source: "VoiceEmbedder | str | None") -> "VoiceEmbedder | asyncio.Task | None":
    """Start loading the model in a thread when ``source`` is a path (the task is awaited later, bounded, by
    ``_finish_voice_tap``); an embedder or None pass through. Call it right before the ``try`` that cancels the task:
    nothing that can raise may sit between. Never raises."""
    if not isinstance(source, str):
        return source
    try:
        return asyncio.create_task(asyncio.to_thread(VoiceEmbedder.load, source))
    except Exception as exc:  # noqa: BLE001 - the sensor is optional
        logger.warning("voice check: setup failed (%s), other_voice sensor off", type(exc).__name__)
        return None


def _cancel_voice_load(load: "VoiceEmbedder | asyncio.Task | None") -> None:
    """A session that ends before the load was awaited: the load task must not outlive it."""
    if isinstance(load, asyncio.Future) and not load.done():
        load.cancel()


def _vad_tail_s(session) -> float:  # noqa: ANN001
    """The trailing silence of a VAD segment: the session's VAD ``min_silence_duration`` (silero's default when unknown)."""
    value = getattr(getattr(session, "vad", None), "min_silence_duration", None)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else VAD_END_SILENCE_S


async def _finish_voice_tap(
    load: "VoiceEmbedder | asyncio.Task | None",
    feed: LocalProctorFeed | None,
    agent_speaking: Callable[[], bool],
    session,  # noqa: ANN001
    *,
    vad_tail_s: float | None = None,
    expects_agent_refs: bool = True,
) -> VoiceTap | None:
    """The voice tap: at once (no await) when ``load`` is the prewarmed embedder; else once the model is loaded, waiting
    at most ``VOICE_MODEL_LOAD_TIMEOUT_S``. None (one INFO line, the feed closed unused) when the load times out, fails
    or finds no usable model. A cancel here cancels the load. ``vad_tail_s``: the VAD's trailing silence (default: read
    from ``session.vad``). ``expects_agent_refs=False``: observe modes, the AI never speaks (no reference warning)."""
    if load is None or feed is None:
        return None
    embedder = None
    if isinstance(load, asyncio.Future):
        try:
            embedder = await asyncio.wait_for(load, VOICE_MODEL_LOAD_TIMEOUT_S)
        except asyncio.TimeoutError:
            logger.info("voice check: model not ready in %.1f s, other_voice sensor off", VOICE_MODEL_LOAD_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - the sensor is optional
            logger.info("voice check: model load failed (%s), other_voice sensor off", type(exc).__name__)
    else:
        embedder = load
    tap = None
    if embedder is not None:
        try:
            tail = _vad_tail_s(session) if vad_tail_s is None else vad_tail_s
            tap = VoiceTap(embedder, VoiceSensor(), feed, agent_speaking=agent_speaking, vad_tail_s=tail,
                           expects_agent_refs=expects_agent_refs)
        except Exception as exc:  # noqa: BLE001
            logger.warning("voice check: setup failed (%s), other_voice sensor off", type(exc).__name__)
    if tap is None:
        try:
            feed.close()
        except Exception:  # noqa: BLE001
            pass
    return tap


async def _close_voice_tap(tap: VoiceTap | None) -> None:
    """Close the voice tap (pending embeddings cancelled, vectors dropped, feed closed). Never raises."""
    if tap is None:
        return
    try:
        await tap.aclose()
    except Exception as exc:  # noqa: BLE001 - closing: the error that is going on matters more
        logger.warning("voice check: close failed (%s)", type(exc).__name__)


async def _cancel(task: asyncio.Task) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _run_orchestrator_session(
    ctx: JobContext, metadata: dict, backend: BackendClient | None, v2: V2Start | None = None
) -> bool:
    """Run one interview through the Orchestrator. False = it was unreachable at start (R12):
    nothing of LiveKit was built, the caller decides (legacy fallback or end).

    ``v2`` (``worker_v2.run_v2_session``, screening/ai only): the session already exists, so there is no backend
    (``backend`` is None) and no ``start``; the job's one v2 client / ``EventIds`` / first view come with it, and the v2
    pieces (HR mirror, proctoring, interviewer presence, waiting for the candidate) replace their v1 twins."""
    config = SessionConfig.from_metadata(metadata)
    interview_id = config.interview_id
    if v2 is None:
        detail = await backend.fetch_interview_context(interview_id)
        # KEO TẠM — xoá khi: B8 (BE tạo buổi theo hợp đồng; worker chỉ gửi {"interview_id"} và nhận buổi đã có)
        body = {
            "interview_id": interview_id,
            "voxhire_detail": detail,
            "default_level": settings.orchestrator_default_level,
        }

    # the other_voice sensor: the process's prewarmed embedder at once, else the model loads in the background from just
    # before the ``try`` below (``_begin_voice_load``); the feed is needed by the proctoring wiring
    voice_source, local_feed = _start_voice_load(v2, _prewarmed_embedder(ctx) if v2 is not None else None)
    voice_load: "VoiceEmbedder | asyncio.Task | None" = None
    voice_tap: VoiceTap | None = None  # attached after the connect (``_finish_voice_tap``)
    user_busy = _UserBusy()
    agent_busy = _AgentBusy()
    fixer = _build_asr_fixer(config.language)  # before the driver: it reads the fixer's in_flight and vocabulary
    # the report STT (v2 screening/ai, Vietnamese, STT_REPORT_BATCH + ASSEMBLYAI_API_KEY; else None): each committed
    # turn re-transcribed by AssemblyAI in the background, its text sent through the driver once the candidate is quiet
    report_stt = build_report_stt(config.language, v2.view.get("mode"), quiet_send(
        lambda event: driver.send_event(event), busy=user_busy, ended=lambda: driver.ended)) if v2 is not None else None
    # the whole-turn re-transcription (None when stt_whole_turn is off): its own client (one request per run, the
    # vocabulary prompt when the fixer exists and the style is not "off"); never the session's STT, so it is not a
    # segment in flight.
    turn_stt = _build_turn_stt(config.language)
    quiet_stt = _build_quiet_stt(config.language)  # None when orchestrator_quiet_check is off
    on_vocabulary = _vocabulary_handler(fixer, _whole_turn_client(turn_stt), report_stt)
    t0_box: list[Callable[[], float | None]] = [lambda: None]  # v2: the proctor t0 exists after its wiring below
    driver = OrchestratorDriver(
        v2.client if v2 is not None else OrchestratorClient(settings.orchestrator_url),
        backend,
        interview_id,
        max_failures=settings.orchestrator_max_failures,
        unreachable_s=settings.orchestrator_unreachable_s,
        user_busy=user_busy,
        agent_busy=agent_busy,
        # the fixer's time (and a quiet-check request) counts as an STT request in flight: a turn on its way
        stt_in_flight=lambda: (_stt_in_flight(driver.session) + (fixer.in_flight if fixer is not None else 0)
                               + voice.quiet_in_flight),
        # live run g2: a FINAL yielded to LiveKit and not delivered yet is a turn on its way (fixer or not)
        undelivered_finals=lambda: voice.undelivered_finals(),
        # R4c: the STT stream's VAD segment is open (the session's VAD may already have ended): a held reply waits
        speech_open=lambda: voice.speech_open(),
        report_playout=True,  # R6: the server counts the silence window from the end of playout
        language=config.language,  # R2: the worker's own lines (apology, failure) in the session language
        **({"on_vocabulary": on_vocabulary} if on_vocabulary is not None else {}),
        **({"asr_in_flight": lambda: fixer.in_flight} if fixer is not None else {}),
        **({"contract": "v2", "event_ids": v2.event_ids, "t0": lambda: t0_box[0](),
            "candidate_in_room": lambda: candidate_present(ctx.room, interview_id)} if v2 is not None else {}),
    )
    if v2 is not None:
        driver.set_mode(v2.view)
    mirror = _RoomMirror(ctx.room, _hr_identity(interview_id)) if v2 is None else HrMirrorV2(ctx.room, interview_id)
    driver.on_view = mirror.on_view  # every Orchestrator reply: ui:progress + HR's queue
    try:
        view = (await driver.start(body)) if v2 is None else v2.view
    except OrchestratorUnavailable as exc:
        logger.warning("orchestrator unavailable for interview %s: %s", interview_id, exc)
        await _close_turn_stt(turn_stt)
        await _close_quiet_stt(quiet_stt)
        await close_report_stt(report_stt)
        return False
    except BaseException:  # nothing runs the whole-turn STT yet: close its clients before the error goes on
        await _close_turn_stt(turn_stt)
        await _close_quiet_stt(quiet_stt)
        await close_report_stt(report_stt)
        raise

    session = _build_orchestrator_session(config)
    driver.session = session
    user_busy.attach(session)
    agent_busy.attach(session)

    # R4: the two timestamps the driver measures the merge window with (livekit state changes)
    @session.on("agent_state_changed")
    def _agent_state(ev) -> None:  # noqa: ANN001 (livekit event type)
        if ev.new_state == "speaking":
            driver.note_agent_speaking()

    @session.on("user_state_changed")
    def _user_state(ev) -> None:  # noqa: ANN001 (livekit event type)
        if ev.new_state == "speaking":
            driver.note_user_speaking()

    # The pacing clock is legacy-only: the Orchestrator owns timing. The session does not add
    # the candidate's turn to its chat context (no LLM), so on_turn records it itself.
    record = _wire_transcript(
        session, backend, interview_id, TranscriptLog(), None, record_candidate=False
    )  # v2: backend None, nothing is flushed (the Orchestrator keeps the transcript)

    async def on_turn(text: str, asr: list[dict] | None = None, ref: str | None = None) -> None:
        if text.strip():
            record("candidate", text)  # the corrected words, as the Orchestrator gets them
        kw = {} if ref is None else {"ref": ref}  # report STT: the turn's piece (no ref: the call as before)
        if asr is None:
            await driver.on_candidate_turn(text, **kw)
        else:
            await driver.on_candidate_turn(text, asr, **kw)

    # only the probe has the counts: any other STT goes as None (the agent then reads "a FINAL is due" itself). With
    # the report STT the agent turns on the probe's audio keeping (each segment's audio, for the turn's report upload)
    probe = session.stt if isinstance(getattr(session, "stt", None), ProbedSTT) else None
    voice = OrchestratorVoiceAgent(on_turn, on_drop=driver.note_dropped_transcript,
                                   on_empty=driver.note_segment_empty, on_text=driver.note_user_text,
                                   on_drop_turn=driver.note_dropped_turn, on_lost=driver.note_turn_lost,
                                   fixer=fixer, last_question=lambda: driver.last_said,
                                   # candidate speaking / an STT request running: the tracked FINALs do not expire
                                   busy=lambda: user_busy.speaking_now() or _stt_in_flight(session) > 0,
                                   # the segment probe's counts say whether a segment's words are still on their way
                                   turn_stt=turn_stt, segment_stt=probe,
                                   # quiet check: whispers the VAD misses, heard once through its own STT client
                                   quiet_stt=quiet_stt, agent_speaking=agent_busy,
                                   # refs unique in the session: the job id in each (a redispatch restarts the count)
                                   report_stt=report_stt,
                                   turn_refs=TurnRefs(v2.job_id) if report_stt is not None else None)
    closed = asyncio.Event()
    # v2: the proctoring close push (+ worker_closed) starts on its own event, set only AFTER the leave sequence has sent
    # (or skipped) candidate_left: both use the driver's send lock and candidate_left waits for it only 0.5 s
    proctor_closed = asyncio.Event()
    mic = MicWatch()  # S2: the candidate's own mic mute state
    if v2 is None:
        _wire_proctoring(ctx, closed, backend, interview_id)
    else:  # marks go only to the Orchestrator; the reader of the room's t0 feeds candidate_joined
        t0_box[0] = wire_proctoring_v2(ctx, proctor_closed, interview_id, driver.send_event, v2.job_id,
                                       **({"local": local_feed} if local_feed is not None else {}))
        wire_voice_reports(session, driver, closed)

        @ctx.room.on("disconnected")
        def _on_room_gone(*_) -> None:  # noqa: ANN002
            # The worker's own disconnect (kicked by a newer job, room closed): RoomIO does not close the session for
            # it, so stop the loop here. candidate_out is left alone: nothing is said about the candidate.
            closed.set()
    _wire_end_control(ctx, closed, on_end=driver.mark_ended)  # R14

    @session.on("close")
    def _on_close(_ev) -> None:  # noqa: ANN001 (livekit event type)
        # nothing yielded is coming any more (and its timer must not outlive the session); the whole-turn run is dropped
        voice.clear_undelivered()
        closed.set()  # reload / leave: R13a, handled after the loop

    # R13b (controller ruling, corrected): a network drop while the AgentSession is still open.
    # A clean leave/reload (client-initiated) also fires participant_disconnected, just BEFORE
    # RoomIO closes the session: that one belongs to the close path, so it is ignored here.
    # The frontend SDK reconnects with its old token without calling join-token, so no new agent
    # is dispatched: keep this job. driver.on_dropped sends candidate_left WITHOUT ending (ticks
    # pause), and a rejoin_window_s timer starts. participant_connected inside the window
    # cancels it and the driver sends candidate_rejoined (the server FSM repeats the open line);
    # when the window runs out the server gets one tick (its deadline fires) and we leave.
    away = False
    candidate_out = False  # v2 (F6): the candidate is out of the room right now: the only reason for candidate_left at close
    expiring = False  # the timer fired: too late for a rejoin, we are leaving
    rejoin_timer: asyncio.Task | None = None
    background: set[asyncio.Task] = set()
    presence_lock = asyncio.Lock()  # left / rejoined reach the driver in the order they happened

    def _spawn(coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        background.add(task)
        task.add_done_callback(background.discard)
        return task

    async def _presence(call) -> None:
        async with presence_lock:
            await call()

    def _mic_changed(is_muted: bool) -> None:
        """S2: a mic state was seen; only a change of the candidate's OWN mute goes to the driver."""
        state = mic.muted(is_muted)
        if state is not None:
            logger.info("candidate mic %s reported", "muted" if state else "unmuted")
            _spawn(driver.on_mic(state))

    def _report_mic() -> None:
        """S2: read the candidate's mic as it is now (at join, after a rejoin)."""
        for participant in ctx.room.remote_participants.values():
            if not _is_candidate(participant):
                continue
            for publication in participant.track_publications.values():
                if publication.source == rtc.TrackSource.SOURCE_MICROPHONE:
                    _mic_changed(bool(publication.muted))
                    return

    async def _reconnected() -> None:
        await driver.on_reconnected()
        _report_mic()  # the server cleared the mic state when the candidate left

    async def _rejoin_expired() -> None:
        nonlocal expiring
        await asyncio.sleep(_rejoin_window_s() + _REJOIN_GRACE_S)
        expiring = True
        logger.info("interview %s: candidate did not come back in time — leaving", interview_id)
        await driver.on_window_expired()
        closed.set()

    @ctx.room.on("participant_disconnected")
    def _on_participant_left(participant) -> None:  # noqa: ANN001 (livekit Participant)
        nonlocal away, rejoin_timer, candidate_out
        if v2 is not None and _is_candidate(participant):
            candidate_out = True
        if not _is_candidate(participant) or closed.is_set() or driver.ended or away:
            return
        if getattr(participant, "disconnect_reason", None) in DEFAULT_CLOSE_ON_DISCONNECT_REASONS:
            return  # clean leave: the session close that follows handles it
        away = True
        mic.reset()  # S2: the server clears the mic state on candidate_left; it is read again on return
        _spawn(_presence(driver.on_dropped))
        rejoin_timer = asyncio.create_task(_rejoin_expired())

    @ctx.room.on("participant_connected")
    def _on_participant_back(participant) -> None:  # noqa: ANN001 (livekit Participant)
        nonlocal away, rejoin_timer, candidate_out, expiring
        if v2 is not None and _is_candidate(participant):
            candidate_out = False
        if not closed.is_set():
            mirror.republish()  # a reloaded page or a late HR observer gets the state again
        # v1: after the local window ran out the return is ignored. v2 (M2): the server's rejoin hold may still accept
        # them, so it decides: candidate_rejoined goes out and its reply says if it is too late (an end state ends the job)
        if not _is_candidate(participant) or closed.is_set() or not away or (expiring and v2 is None):
            return
        expiring = False
        away = False
        if rejoin_timer is not None:
            rejoin_timer.cancel()
            rejoin_timer = None
        _spawn(_presence(_reconnected))

    def _mic_event(participant, publication, is_muted: bool) -> None:  # noqa: ANN001 (livekit types)
        if _is_candidate(participant) and publication.source == rtc.TrackSource.SOURCE_MICROPHONE:
            _mic_changed(is_muted)

    @ctx.room.on("track_muted")
    def _on_track_muted(participant, publication) -> None:  # noqa: ANN001 (livekit types)
        _mic_event(participant, publication, True)

    @ctx.room.on("track_unmuted")
    def _on_track_unmuted(participant, publication) -> None:  # noqa: ANN001 (livekit types)
        _mic_event(participant, publication, False)

    @ctx.room.on("track_published")
    def _on_track_published(publication, participant) -> None:  # noqa: ANN001 (livekit types)
        # NB: this event passes (publication, participant), the reverse of track_muted / track_unmuted.
        # A mic published already muted never fires track_muted.
        if publication.muted:
            _mic_event(participant, publication, True)

    closed_wait: asyncio.Task | None = None
    if v2 is not None:
        # F1: the keepalive starts here, before the connect and the wait for the candidate, so both are covered (nothing
        # awaits between the driver and here: the voice model loads in a task started just below, awaited in the try).
        # M3: it stops on any exit of the try below (``except``) or of the leave.
        driver.start_keepalive()
    voice_load = _begin_voice_load(voice_source)  # R2: the last statement before the ``try`` that cancels it
    try:
        await ctx.connect(auto_subscribe=_AUTO_SUBSCRIBE)
        if v2 is not None:  # interviewers / HR joining or leaving, told to the Orchestrator (spec 5.2)
            wire_interviewer_presence(ctx.room, interview_id, driver.send_event)
            candidate_out = not candidate_present(ctx.room, interview_id)
        if fixer is not None:
            # the first G2P call loads the model (milliseconds, more on a cold disk): do it here, not on the first candidate turn
            try:
                await asyncio.to_thread(phonetic.keys, ["khởi động"])
            except Exception as exc:  # noqa: BLE001 - the fixer copes (a failed fix passes the raw words)
                logger.warning("asr fix g2p warm-up failed: %s", type(exc).__name__)
        # The other_voice model has been loading since the top: wait for it only a moment, then go on without the sensor
        # (the voice agent gets its tap before the session starts, so no frame is missed).
        voice_tap = await _finish_voice_tap(voice_load, local_feed, agent_busy, session)
        voice.set_voice_tap(voice_tap)
        # Link the candidate explicitly: by default RoomIO links the FIRST standard participant,
        # which would be HR if they join first (then a clean leave closes nothing).
        await session.start(
            agent=voice,
            room=ctx.room,
            room_options=room_io.RoomOptions(participant_identity=f"candidate-{interview_id}"),
        )
        if v2 is not None:
            # F4: the Q&A resumes only once the candidate is in the room; the view is read again after the wait
            view = await await_candidate_view(
                ctx.room, interview_id, view, driver.fetch_view, closed, driver.on_candidate_absent
            )
            if view is None:  # the session ended (or the job closed) while nobody was there: nothing to tell the server
                candidate_out = False
                closed.set()
        if view is not None:
            # Always: the driver holds candidate turns until bootstrap ran, even for precheck/in_quiz.
            await driver.bootstrap(view)
            _report_mic()  # S2: a mic that was already muted when the candidate joined

        closed_wait = asyncio.create_task(closed.wait())
        while not closed.is_set() and not driver.ended:
            tick = asyncio.create_task(driver.tick_once())
            # a slow tick must not delay leaving: race it against close
            await asyncio.wait({tick, closed_wait}, return_when=asyncio.FIRST_COMPLETED)
            if not tick.done():
                await _cancel(tick)
            if closed.is_set() or driver.ended:
                break
            try:  # wait one tick interval, but wake at once on close
                await asyncio.wait_for(asyncio.shield(closed_wait), timeout=_ORCH_TICK_S)
            except asyncio.TimeoutError:
                pass
    except BaseException:
        _cancel_voice_load(voice_load)
        if v2 is not None:  # M3: the job failed before the leave: nothing else would stop the keepalive
            driver.mark_ended()
        await _close_turn_stt(turn_stt)
        await _close_quiet_stt(quiet_stt)  # never raises: the error goes on as it was
        await _close_voice_tap(voice_tap)  # never raises
        await close_report_stt(report_stt)  # never raises (bounded): the requests left are cancelled
        raise
    finally:
        if rejoin_timer is not None:
            rejoin_timer.cancel()
        if closed_wait is not None:
            closed_wait.cancel()

    try:
        # R13a: leave the room, tell the server, then end the job.
        if v2 is None:
            await _leave_orchestrator_room(ctx, driver)
        else:  # F6: candidate_left only if the candidate is the one who left, not when this worker was kicked
            try:
                await _leave_orchestrator_room(
                    ctx, driver, candidate_gone=candidate_out, close_timeout_s=V2_CLOSE_TIMEOUT_S
                )
                # report STT: no turn can commit any more; the revisions still on their way go out BEFORE worker_closed
                # (the server packs the evidence after it), bounded by REPORT_DRAIN_S, the rest keep the live text
                # (their AssemblyAI ids go to the cleanup, which worker_closed never waits for: it goes from its own
                # task once proctor_closed is set below).
                # Budget: LiveKit gives the entrypoint 15 s from the start of the shutdown, then cancels it. Started by
                # our ctx.shutdown() above: this 4 s + the background wait 5 s + the report close (cleanups up to
                # 11 s after the drain began, then <= 2,5 s of file work) <= ~13,5 s; worker_closed (push 5 s + 4 s)
                # starts at +4 s. Started by LiveKit (room gone, worker shutting down): the disconnect 5 s +
                # candidate_left 4 s came first, 5 + 4 + 4 + 5 + 1 = 19 s > 15 s, so the entrypoint can be cancelled.
                # Then the turns already sent keep their live (Groq) text, the finally below still sets proctor_closed
                # (the push and worker_closed go from their own task; proctor_v2's shutdown callback awaits them after
                # the entrypoint), and the report close saves the AssemblyAI ids left to the pending-delete file at
                # once. A cancel still in the loop above never sets proctor_closed: that shutdown callback sends
                # worker_closed.
                await drain_report_stt(report_stt)
            finally:
                driver.mark_ended()  # M3: also when the leave was cut short: the keepalive must not outlive the job
                proctor_closed.set()  # candidate_left is out (or skipped): now the last marks and worker_closed
        if background:  # let an in-flight drop/rejoin finish before cancelling what is left
            await asyncio.wait(set(background), timeout=_ORCH_BACKGROUND_WAIT_S)
        for task in list(background):
            task.cancel()
    finally:
        await _close_turn_stt(turn_stt)
        await _close_quiet_stt(quiet_stt)  # after the leave: the session (and its stt_node) is gone by now
        await _close_voice_tap(voice_tap)  # the pending embeddings are cancelled, the vectors dropped
        await close_report_stt(report_stt)
    return True
