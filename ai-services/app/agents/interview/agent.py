import asyncio
import json
import logging
import os
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

from livekit import rtc
from livekit.agents import (
    Agent,
    AgentSession,
    JobContext,
    TurnHandlingOptions,
    WorkerOptions,
    cli,
    room_io,
    stt,
)
from livekit.agents.voice.room_io.types import DEFAULT_CLOSE_ON_DISCONNECT_REASONS
from livekit.plugins import silero
from livekit.plugins.turn_detector.multilingual import MultilingualModel

from app.agents.interview.mic_watch import MicWatch
from app.agents.interview.proctor_policy import STILL_AWAY, ProctorEpisodes
from app.agents.interview.speech_meter import SpeechMeter
from app.agents.interview.workflow import build_interviewer_agent
from app.agents.interview.lifecycle import load_mock_session, prepare_session
from app.config import settings
from app.agents.interview.domain.pacing import PacingClock, is_terminal, signal_instruction
from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.domain.transcript_log import TranscriptLog
from app.agents.interview.orchestrator_path import (
    OrchestratorClient,
    OrchestratorDriver,
    OrchestratorUnavailable,
)
from app.infra.backend_client import BackendClient
from app.infra.llm import build_llm
from app.infra.mcp_client import build_mcp_server
from app.infra.stt import build_stt
from app.infra.tts import build_tts
from app.orchestrator.config import TimingRules
from app.orchestrator.utterance import is_hallucination

logger = logging.getLogger("interview-agent")

_ORCH_TICK_S = 1.0  # Orchestrator path: pause between two ticks
_ORCH_USER_QUIET_S = 3.0  # R7: the candidate counts as busy this long after they stop speaking
_ORCH_CLOSE_TIMEOUT_S = 10.0  # R13: how long to wait for candidate_left after leaving the room
_ORCH_DISCONNECT_TIMEOUT_S = 5.0  # bound for ctx.room.disconnect() when leaving
_ORCH_BACKGROUND_WAIT_S = 5.0  # bound for in-flight drop/rejoin calls at cleanup
_REJOIN_GRACE_S = 2.0  # the window timer fires this long after rejoin_window_s (server clock)


async def entrypoint(ctx: JobContext) -> None:
    metadata = json.loads(ctx.job.metadata) if ctx.job.metadata else {}
    backend = BackendClient(settings.backend_url)

    if metadata.get("interview_id"):
        # Language switch [Rv23]: before prepare_session, so a session the Orchestrator
        # runs never touches the legacy plan.
        language = (metadata.get("config") or {}).get("language")
        if uses_orchestrator(language, settings.orchestrator_languages):
            handled = await _run_orchestrator_session(ctx, metadata, backend)
            if handled:
                return
            if not settings.orchestrator_fallback_legacy:  # R12
                logger.warning(
                    "orchestrator unavailable for interview %s; fallback disabled — ending",
                    metadata["interview_id"],
                )
                await backend.end_interview(metadata["interview_id"])
                return
            logger.warning(
                "orchestrator unavailable for interview %s; falling back to the legacy path",
                metadata["interview_id"],
            )
        plan, config = await prepare_session(
            metadata, backend.fetch_interview_context
        )
        mcp_servers = [build_mcp_server(settings.mcp_sse_url)]
    else:
        # No dispatch metadata (e.g. `python -m app.agents.interview.agent`
        # without a job): run a bundled mock plan with MCP disabled so the
        # worker starts fully standalone. The
        # session language comes from settings (LANGUAGE=vi runs a Vietnamese
        # console interview); the real path gets it from dispatch metadata.
        console_meta = {
            **metadata,
            "config": {"language": settings.language, **(metadata.get("config") or {})},
        }
        plan, config = load_mock_session(
            settings.mock_plan_path or None, metadata=console_meta
        )
        mcp_servers = []
        logger.warning(
            "no dispatch metadata; dev/console mode — mock plan, MCP disabled "
            "(interview %s)",
            config.interview_id,
        )
    logger.info("prepared session for interview %s", config.interview_id)

    agent = build_interviewer_agent(plan, config, mcp_servers=mcp_servers)

    session = AgentSession(
        stt=build_stt(settings, config.language),
        llm=build_llm(settings),
        tts=build_tts(settings, config.language),
        vad=silero.VAD.load(),
        turn_handling=_build_turn_handling(config),
        mcp_servers=mcp_servers,
    )

    transcript = TranscriptLog()
    clock = _build_clock(config)

    # Stop pacing the moment the session closes (e.g. participant disconnect);
    # otherwise generate_reply raises "AgentSession isn't running".
    closed = asyncio.Event()

    @session.on("close")
    def _on_close(_ev) -> None:  # noqa: ANN001 (livekit event type)
        closed.set()

    _wire_transcript(session, backend, config.interview_id, transcript, clock)

    await ctx.connect()
    await session.start(agent=agent, room=ctx.room)

    # Shared flag: set while a proctoring reminder (say + resume reply) is
    # in progress so the pacing loop skips its own generate_reply and the two
    # producers never race on the session's speech pipeline.
    reminding = asyncio.Event()

    _wire_proctoring(
        session, ctx, closed, reminding, backend, config.interview_id, config.language
    )
    _wire_end_control(ctx, closed)

    # Intro spoken verbatim (no LLM, no token cap). Language matches the
    # session: "vi" → Vietnamese variants, anything else → English variants.
    _intro_lang = "vi" if str(config.language or "").lower().startswith("vi") else "en"
    await session.say(random.choice(_INTRO_DATA[_intro_lang]))
    # After the intro the LLM knows the candidate's name and role from
    # interview_brief in the system prompt; it addresses them directly and
    # asks the first question. tool_choice="none" avoids the MCP-loop delay.
    await session.generate_reply(
        instructions="You just introduced yourself. "
        "If the candidate has already said something (e.g. 'Hi', 'Hello', 'Ready'), "
        "acknowledge it warmly with one short phrase before continuing. "
        "Then address the candidate by name from your context, briefly acknowledge "
        "the role they are applying for, and ask your very first interview question "
        "— one concise question — then stop and wait for their answer. "
        "Do NOT repeat the introduction.",
        tool_choice="none",
    )

    clock.start()
    await _run_pacing(session, clock, closed, reminding)


def uses_orchestrator(language: str | None, languages: list[str]) -> bool:
    """True when ``language`` starts with one of ``languages`` (case-insensitive); None → False."""
    lang = str(language or "").lower()
    return bool(lang) and any(lang.startswith(p.lower()) for p in languages if p)


class OrchestratorVoiceAgent(Agent):
    """Voice shell for the Orchestrator path: no LLM, it only forwards each final turn."""

    def __init__(self, on_turn: Callable[[str], Awaitable[None]]) -> None:
        super().__init__(instructions="")
        self._on_turn = on_turn
        self._tasks: set[asyncio.Task] = set()  # [Rv21] keep references so tasks are not GC'd

    async def stt_node(self, audio, model_settings) -> AsyncIterator:  # noqa: ANN001
        """R1: drop a FINAL transcript that is a known STT hallucination; other events pass.

        S3: log VAD segment length and STT latency / empty answers (lengths only, no text).
        """
        meter = SpeechMeter()

        def _log(line: str | None) -> None:
            if line is not None:
                logger.info(line)

        try:
            async for ev in Agent.default.stt_node(self, audio, model_settings):
                if not isinstance(ev, str):
                    if ev.type == stt.SpeechEventType.START_OF_SPEECH:
                        _log(meter.start())
                    elif ev.type == stt.SpeechEventType.END_OF_SPEECH:
                        _log(meter.end())
                text = ev if isinstance(ev, str) else (
                    ev.alternatives[0].text
                    if ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT and ev.alternatives
                    else ""
                )
                if text:
                    _log(meter.final(len(text)))
                if text and is_hallucination(text):
                    logger.info("dropped a hallucinated STT transcript (%d chars)", len(text))
                    continue
                yield ev
        finally:
            _log(meter.close())

    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:  # noqa: ANN001
        text = new_message.text_content or ""
        if is_hallucination(text):  # R1 lớp C: lọt qua stt_node (turn ghép) thì chặn ở đây
            logger.info("dropped a hallucinated turn (%d chars)", len(text))
            return
        task = asyncio.create_task(self._on_turn(text))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


def _build_orchestrator_session(config: SessionConfig) -> AgentSession:
    """STT + TTS + VAD only: the words come from the Orchestrator, so no llm, no MCP."""
    return AgentSession(
        stt=build_stt(settings, config.language),
        tts=build_tts(settings, config.language),
        vad=silero.VAD.load(min_speech_duration=settings.orchestrator_vad_min_speech_s),
        turn_handling=_build_turn_handling(config),
    )


class _UserBusy:
    """R7: busy while the candidate speaks, and for a short while after they stop."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._session = None
        self._stopped_at: float | None = None

    def attach(self, session: AgentSession) -> None:
        self._session = session

        @session.on("user_state_changed")
        def _on_state(ev) -> None:  # noqa: ANN001 (livekit event type)
            if ev.old_state == "speaking" and ev.new_state != "speaking":
                self._stopped_at = self._clock()

    def __call__(self) -> bool:
        if self._session is None:
            return False
        if self._session.user_state == "speaking":
            return True
        return (
            self._stopped_at is not None
            and self._clock() - self._stopped_at < _ORCH_USER_QUIET_S
        )


class _AgentBusy:
    """I1: busy while the agent speaks, so no tick (and no silence nudge) lands during a question."""

    def __init__(self) -> None:
        self._session = None

    def attach(self, session: AgentSession) -> None:
        self._session = session

    def __call__(self) -> bool:
        return self._session is not None and self._session.agent_state == "speaking"


def _rejoin_window_s() -> float:
    return float(TimingRules().rejoin_window_s)


def _is_candidate(participant) -> bool:  # noqa: ANN001 (livekit Participant)
    """Only the candidate counts (join-token identity ``candidate-<interview_id>``), not HR/agents."""
    return str(getattr(participant, "identity", "") or "").startswith("candidate-")


async def _leave_orchestrator_room(ctx: JobContext, driver: OrchestratorDriver) -> None:
    """Leave sequence (R13): disconnect the room (ctx.shutdown() alone does not, in livekit-agents
    1.6.9, so join-token could still see this agent on a reload), then tell the server the
    candidate left, then let the job end."""
    try:
        await asyncio.wait_for(ctx.room.disconnect(), _ORCH_DISCONNECT_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - leaving anyway
        logger.warning("room disconnect failed or timed out: %r", exc)
    try:
        await asyncio.wait_for(driver.on_session_closed(), _ORCH_CLOSE_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.warning("orchestrator candidate_left did not finish in %.0f s", _ORCH_CLOSE_TIMEOUT_S)
    ctx.shutdown()


async def _cancel(task: asyncio.Task) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _run_orchestrator_session(ctx: JobContext, metadata: dict, backend: BackendClient) -> bool:
    """Run one interview through the Orchestrator. False = it was unreachable at start (R12):
    nothing of LiveKit was built, the caller decides (legacy fallback or end)."""
    config = SessionConfig.from_metadata(metadata)
    interview_id = config.interview_id
    detail = await backend.fetch_interview_context(interview_id)
    # KEO TẠM — xoá khi: B8 (BE tạo buổi theo hợp đồng; worker chỉ gửi {"interview_id"} và nhận buổi đã có)
    body = {
        "interview_id": interview_id,
        "voxhire_detail": detail,
        "default_level": settings.orchestrator_default_level,
    }

    reminding = asyncio.Event()  # set while a proctoring reminder holds the line (R19)
    user_busy = _UserBusy()
    agent_busy = _AgentBusy()
    driver = OrchestratorDriver(
        OrchestratorClient(settings.orchestrator_url),
        backend,
        interview_id,
        max_failures=settings.orchestrator_max_failures,
        unreachable_s=settings.orchestrator_unreachable_s,
        reminding=reminding,
        user_busy=user_busy,
        agent_busy=agent_busy,
        report_playout=True,  # R6: the server counts the silence window from the end of playout
    )
    try:
        view = await driver.start(body)
    except OrchestratorUnavailable as exc:
        logger.warning("orchestrator unavailable for interview %s: %s", interview_id, exc)
        return False

    session = _build_orchestrator_session(config)
    driver.session = session
    user_busy.attach(session)
    agent_busy.attach(session)
    # The pacing clock is legacy-only: the Orchestrator owns timing. The session does not add
    # the candidate's turn to its chat context (no LLM), so on_turn records it itself.
    record = _wire_transcript(
        session, backend, interview_id, TranscriptLog(), None, record_candidate=False
    )

    async def on_turn(text: str) -> None:
        if text.strip():
            record("candidate", text)
        await driver.on_candidate_turn(text)

    closed = asyncio.Event()
    mic = MicWatch()  # S2: the candidate's own mic, apart from the proctoring mute and its restore
    _wire_proctoring(
        session, ctx, closed, reminding, backend, interview_id, config.language,
        on_end=driver.mark_ended,  # R14
        episodes=ProctorEpisodes(  # S1: count away episodes, not reminders
            end_after=_PROCTOR_END_AFTER, cooldown_s=_PROCTOR_REMINDER_COOLDOWN
        ),
        on_mic_lock=mic.lock_changed,
    )
    _wire_end_control(ctx, closed, on_end=driver.mark_ended)  # R14

    @session.on("close")
    def _on_close(_ev) -> None:  # noqa: ANN001 (livekit event type)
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
        proctor_own = mic.is_proctor_event(is_muted)  # read before muted() consumes the flag
        state = mic.muted(is_muted)
        if state is not None:
            logger.info("candidate mic %s reported", "muted" if state else "unmuted")
            _spawn(driver.on_mic(state))
        elif proctor_own:
            logger.info("candidate mic event ignored (proctoring lock)")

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
        nonlocal away, rejoin_timer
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
        nonlocal away, rejoin_timer
        if not _is_candidate(participant) or closed.is_set() or not away or expiring:
            return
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
    try:
        await ctx.connect()
        # Link the candidate explicitly: by default RoomIO links the FIRST standard participant,
        # which would be HR if they join first (then a clean leave closes nothing).
        await session.start(
            agent=OrchestratorVoiceAgent(on_turn),
            room=ctx.room,
            room_options=room_io.RoomOptions(participant_identity=f"candidate-{interview_id}"),
        )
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
    finally:
        if rejoin_timer is not None:
            rejoin_timer.cancel()
        if closed_wait is not None:
            closed_wait.cancel()

    # R13a: leave the room, tell the server, then end the job.
    await _leave_orchestrator_room(ctx, driver)
    if background:  # let an in-flight drop/rejoin finish before cancelling what is left
        await asyncio.wait(set(background), timeout=_ORCH_BACKGROUND_WAIT_S)
    for task in list(background):
        task.cancel()
    return True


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
        opts["turn_detection"] = MultilingualModel()
    except Exception as exc:
        logger.warning(
            "turn-detector model unavailable (%s); using VAD endpointing", exc
        )
        opts["turn_detection"] = "vad"
    return opts


def _build_clock(config: SessionConfig) -> PacingClock:
    return PacingClock(
        duration_minutes=config.duration_minutes,
        grace_minutes=config.grace_minutes,
        dead_air_prompt_sec=config.dead_air_prompt_sec,
        max_silence_end_min=config.max_silence_end_min,
        wrap_soon_minutes=config.wrap_soon_minutes,
        now=time.monotonic,
    )


def _wire_transcript(
    session: AgentSession,
    backend: BackendClient,
    interview_id: str,
    transcript: TranscriptLog,
    clock: PacingClock | None,
    *,
    record_candidate: bool = True,
) -> Callable[[str, str], None]:
    """Record each finalized turn and flush it incrementally to the backend.

    Returns ``record(role, text)`` for turns the session does not report itself (the
    Orchestrator path records candidate turns by hand with ``record_candidate=False``);
    it shares the flush lock with the session events [Rv9].
    """
    flush_lock = asyncio.Lock()
    flush_tasks: set[asyncio.Task] = set()  # keep references so tasks are not GC'd

    def record(role: str, content: str) -> None:
        transcript.append(role, content, ts=time.time())
        task = asyncio.create_task(
            _flush(backend, interview_id, transcript, flush_lock)
        )
        flush_tasks.add(task)
        task.add_done_callback(flush_tasks.discard)

    @session.on("conversation_item_added")
    def _on_item(ev) -> None:  # noqa: ANN001 (livekit event type)
        # The event also fires for non-message items (e.g. AgentHandoff), which
        # have no role/text — skip anything that isn't a chat message turn.
        item_role = getattr(ev.item, "role", None)
        if item_role not in ("user", "assistant"):
            return
        role = "candidate" if item_role == "user" else "agent"
        content = getattr(ev.item, "text_content", None) or ""
        if role == "candidate":
            if not record_candidate:
                return
            if clock is not None:
                clock.note_activity()
        record(role, content)

    return record


# Pre-written reminder lines live in data/sample-reminder.json so they can be
# edited/localized without touching code. Each is spoken VERBATIM via
# session.say() (TTS only, no LLM round-trip) so the warning lands the instant
# the agent barges in — generating the line through the LLM left a long,
# unnatural silence after the interrupt.
_REMINDER_DATA_PATH = (
    Path(__file__).resolve().parent / "data" / "sample-reminder.json"
)
with _REMINDER_DATA_PATH.open(encoding="utf-8") as _fh:
    _REMINDER_DATA = json.load(_fh)

_INTRO_DATA_PATH = (
    Path(__file__).resolve().parent / "data" / "sample-intro.json"
)
with _INTRO_DATA_PATH.open(encoding="utf-8") as _fh:
    _INTRO_DATA = json.load(_fh)

# Minimum seconds between two spoken proctoring reminders, so the agent does
# not talk over itself. Short enough that while a violation PERSISTS (the browser
# re-reports it every ~15-20s) the agent keeps nudging until it stops.
_PROCTOR_REMINDER_COOLDOWN = float(settings.proctoring_cooldown_seconds)
# After this many high-severity warnings for the same behaviour, the agent gives
# a final notice and leaves the meeting (ends the interview).
_PROCTOR_END_AFTER = int(settings.proctoring_max_violations)
# Whether to allow candidate to interrupt the proctoring reminder.
_PROCTOR_ALLOW_INTERRUPTIONS = settings.proctoring_allow_interruptions
_PROCTOR_MIC_ACK_TIMEOUT = 0.4


def _proctor_line(kind: str, count: int, language: str) -> tuple[str | None, bool]:
    """Pick the verbatim reminder line for ``kind`` at occurrence ``count``.

    Returns ``(line, ending)`` where ``ending`` is True once the count reaches
    ``_PROCTOR_END_AFTER`` (final notice before leaving). ``line`` is None for an
    unknown kind, which the caller ignores.
    """
    lang = "vi" if str(language or "").lower().startswith("vi") else "en"
    interjections = _REMINDER_DATA.get("interjections", {}).get(lang)

    if count >= _PROCTOR_END_AFTER:
        line = _REMINDER_DATA["final_notice"][lang].get(kind)
        if line and interjections:
            line = f"{random.choice(interjections)} {line}"
        return line, True

    levels = _REMINDER_DATA["reminders"][lang].get(kind)
    if not levels:
        return None, False
    line = levels[min(count, len(levels)) - 1]
    # Lead with a varied attention-grabbing interjection so the barge-in sounds
    # natural and human, not like a canned alarm firing the same words each time.
    if interjections:
        line = f"{random.choice(interjections)} {line}"
    return line, False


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
    """

    @ctx.room.on("data_received")
    def _on_control(packet) -> None:  # noqa: ANN001 (livekit DataPacket)
        try:
            msg = json.loads(bytes(packet.data).decode())
        except Exception:  # noqa: BLE001 - ignore non-JSON / unrelated packets
            return
        if msg.get("type") == "control:end":
            logger.info("control:end received — leaving the meeting")
            if on_end is not None:  # R14: VoxHire ended it; the Orchestrator path stops sending
                on_end()
            closed.set()


def _wire_proctoring(
    session: AgentSession,
    ctx: JobContext,
    closed: asyncio.Event,
    reminding: asyncio.Event,
    backend: BackendClient,
    interview_id: str,
    language: str,
    on_end: Callable[[], None] | None = None,
    episodes: ProctorEpisodes | None = None,
    on_mic_lock: Callable[[bool], None] | None = None,
) -> None:
    """React to anti-cheat signals the candidate's browser broadcasts.

    The backend forwards each proctoring violation into the room as a
    ``{"type": "proctor:violation", ...}`` message. The browser RE-REPORTS a
    violation that persists, so on each high-severity signal the agent speaks a
    short, pre-written reminder, escalating as it recurs. After
    ``_PROCTOR_END_AFTER`` warnings for the same behaviour it gives a final
    notice and ENDS the interview (leaves the meeting). It naturally stops once
    the candidate corrects the behaviour (the events stop arriving).

    Proctoring warnings must not be interrupted by the candidate, but playing
    them over an active microphone can create loud full-duplex artifacts. The
    agent asks the browser to mute the candidate mic, clears the in-flight user
    turn, waits for any current agent audio to finish interrupting, and only
    then plays the warning. It does not schedule a follow-up ``generate_reply``;
    the candidate's next answer drives the normal reply flow.

    With ``episodes`` (Orchestrator path, S1) the count is per EPISODE of absence, not per
    reminder: the policy decides when to speak and when the session ends, and is told when
    each reminder finished playing. Without it the legacy per-reminder counting runs as before.

    ``on_mic_lock`` (S2) is told when the worker's own mic mute starts (True, just before the mute
    request) and ends (False, just after the restore), so the mute is not mistaken for the candidate's.
    """
    last_reminder = 0.0
    total_violations: int = 0  # Count ALL violations together, regardless of type
    mic_ack_waiters: dict[str, asyncio.Future[bool]] = {}
    # Single-flight guard: never run two reminders at once, and keep a strong ref
    # so the task isn't GC'd. Stacking speech calls can hang the session.
    reminder_task: asyncio.Task | None = None

    async def _publish_mic_control(action: str, lock_id: str) -> None:
        payload = json.dumps(
            {
                "type": "control:mic",
                "action": action,
                "reason": "proctoring_warning",
                "lock_id": lock_id,
            }
        )
        await ctx.room.local_participant.publish_data(
            payload,
            reliable=True,
            destination_identities=[f"candidate-{interview_id}"],
        )

    async def _mute_candidate(lock_id: str) -> None:
        fut = asyncio.get_running_loop().create_future()
        mic_ack_waiters[lock_id] = fut
        try:
            await _publish_mic_control("mute", lock_id)
            try:
                await asyncio.wait_for(fut, timeout=_PROCTOR_MIC_ACK_TIMEOUT)
                logger.info("proctoring mic muted: %s", lock_id)
            except asyncio.TimeoutError:
                logger.info("proctoring mic mute ack timed out: %s", lock_id)
        except Exception as exc:  # noqa: BLE001 - warning must still land
            logger.info("proctoring mic mute skipped: %s", str(exc)[:120])
        finally:
            mic_ack_waiters.pop(lock_id, None)

    async def _restore_candidate_mic(lock_id: str) -> None:
        try:
            await _publish_mic_control("restore", lock_id)
        except Exception as exc:  # noqa: BLE001 - best-effort
            logger.info("proctoring mic restore skipped: %s", str(exc)[:120])

    def _clear_user_audio_turn() -> None:
        try:
            session.clear_user_turn()
        except Exception as exc:  # noqa: BLE001 - no in-flight turn is fine
            logger.info("proctoring clear user turn skipped: %s", str(exc)[:120])

    async def _act(line: str, ending: bool, count: int, kind: str) -> None:
        # Block pacing while the warning itself is queued so it does not
        # race the speech pipeline. Do not generate a resume turn here;
        # the candidate's next answer should drive the next normal reply.
        lock_id = f"proctor-{time.time_ns()}"
        reminding.set()
        try:
            if on_mic_lock is not None:
                on_mic_lock(True)  # S2: the mute that follows is ours
            await _mute_candidate(lock_id)
            _clear_user_audio_turn()
            try:
                await session.interrupt(force=True)
            except Exception:  # noqa: BLE001 - nothing to interrupt is fine
                pass
            logger.info(
                "proctoring reminder speaking: %s allow_interruptions=%s",
                lock_id,
                _PROCTOR_ALLOW_INTERRUPTIONS,
            )
            handle = session.say(
                line, allow_interruptions=_PROCTOR_ALLOW_INTERRUPTIONS
            )
            await handle.wait_for_playout()
            _clear_user_audio_turn()

        except Exception as exc:  # noqa: BLE001 - best-effort
            logger.info("proctoring reminder skipped: %s", str(exc)[:120])
        finally:
            await _restore_candidate_mic(lock_id)
            if on_mic_lock is not None:
                on_mic_lock(False)  # S2: the restore is done (its unmute event may still arrive)
            reminding.clear()
            if episodes is not None:  # S1: the cooldown runs from the end of playout
                episodes.reminder_done(time.monotonic())

        if ending:
            # Mark the interview ended, then close the session so the agent
            # actually leaves the meeting (closed → pacing loop exits →
            # entrypoint returns → worker disconnects).
            logger.warning(
                "ending interview %s after %d proctoring violations (%s)",
                interview_id, count, kind,
            )
            if on_end is not None:  # R14
                on_end()
            try:
                await backend.end_interview(interview_id)
            except Exception:  # noqa: BLE001 - leave regardless
                logger.exception("backend end_interview failed")
            closed.set()

    def _on_episode_signal(kind: str) -> None:
        """Episodes path (S1): the policy groups signals and decides when to speak."""
        nonlocal reminder_task
        assert episodes is not None
        if closed.is_set():
            return
        lang = "vi" if str(language or "").lower().startswith("vi") else "en"
        if kind not in _REMINDER_DATA["reminders"][lang]:
            return  # unknown kind — nothing to say
        before = episodes.count
        cue = episodes.on_signal(kind, time.monotonic())
        if cue is None:
            if episodes.count > before:
                logger.info("proctoring episode %d opened during cooldown", episodes.count)
            return
        if cue.step == "still":
            line, ending = STILL_AWAY[lang], False
            logger.info(
                "proctoring episode %d still open: one more reminder", cue.count
            )
        else:
            line, _ = _proctor_line(cue.kind, cue.count, language)
            ending = cue.ending  # the policy owns the end decision
            logger.info("proctoring episode %d opened (%s)", cue.count, cue.kind)
            if not line:  # no line for this kind: release the line, nothing to speak
                episodes.reminder_done(time.monotonic())
                return
        reminder_task = asyncio.create_task(_act(line, ending, cue.count, cue.kind))

    @ctx.room.on("data_received")
    def _on_data(packet) -> None:  # noqa: ANN001 (livekit DataPacket)
        nonlocal last_reminder, reminder_task, total_violations
        try:
            msg = json.loads(bytes(packet.data).decode())
        except Exception:  # noqa: BLE001 - ignore non-JSON / unrelated packets
            return
        if msg.get("type") == "control:mic_ack":
            lock_id = str(msg.get("lock_id") or "")
            fut = mic_ack_waiters.get(lock_id)
            if fut is not None and not fut.done():
                fut.set_result(bool(msg.get("ok", False)))
            return
        if msg.get("type") != "proctor:violation":
            return

        kind = msg.get("kind")
        logger.info("proctoring violation: %s (%s)", kind, msg.get("severity"))
        if msg.get("severity") != "high":
            return

        if episodes is not None:
            _on_episode_signal(kind)
            return

        now = time.monotonic()
        if closed.is_set() or now - last_reminder < _PROCTOR_REMINDER_COOLDOWN:
            return
        # A reminder is still being spoken — don't stack another speech call.
        if reminder_task is not None and not reminder_task.done():
            return

        # Count ANY violation toward the total - don't distinguish between types
        total_violations += 1
        count = total_violations
        line, ending = _proctor_line(kind, count, language)
        if not line:
            return  # unknown kind — nothing to say
        last_reminder = now

        reminder_task = asyncio.create_task(_act(line, ending, count, kind))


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
            ok = await backend.append_transcript_turn(
                interview_id, turn.role, turn.content, turn.ts
            )
            if not ok:
                break
            flushed += 1
        transcript.mark_flushed(flushed)


async def _run_pacing(
    session: AgentSession,
    clock: PacingClock,
    closed: asyncio.Event,
    reminding: asyncio.Event,
) -> None:
    """Tick the clock; pump pacing instructions; end on a terminal signal.

    Stops promptly when the session closes (participant disconnect) so we never
    call generate_reply on a dead session.  Skips pacing nudges while a
    proctoring reminder is in progress to avoid racing on the speech pipeline.
    """
    last = None
    while not closed.is_set():
        try:
            # Wake every second, but exit immediately if the session closes.
            await asyncio.wait_for(closed.wait(), timeout=1.0)
            break
        except asyncio.TimeoutError:
            pass
        signal = clock.signal()
        if signal == last:
            continue
        last = signal
        instruction = signal_instruction(signal)
        if instruction:
            # Skip this nudge if a proctoring reminder + resume is in flight;
            # the reminder's own generate_reply already re-establishes the turn.
            if reminding.is_set():
                continue
            # tool_choice="none": pacing nudges are system-driven, never need
            # MCP tools; offering them makes the LLM loop to max steps.
            try:
                await session.generate_reply(
                    instructions=instruction, tool_choice="none"
                )
            except RuntimeError:
                logger.info("session no longer running; stopping pacing")
                break
        if is_terminal(signal):
            logger.info("terminal pacing signal %s — ending session", signal)
            break


def _bridge_livekit_env() -> None:
    """Expose LiveKit credentials to the LiveKit CLI.

    ``config.Settings`` loads the repo-root ``.env`` into our settings object,
    but the LiveKit CLI reads ``LIVEKIT_*`` straight from ``os.environ`` and does
    not load that file. Bridge the values across so a single ``.env`` stays the
    source of truth. ``console`` mode runs fully local (mic/speakers) and never
    dials the server, so fall back to dev placeholders to keep it zero-config.
    """
    os.environ.setdefault(
        "LIVEKIT_URL", settings.livekit_url or "ws://localhost:7880"
    )
    os.environ.setdefault(
        "LIVEKIT_API_KEY", settings.livekit_api_key or "devkey"
    )
    os.environ.setdefault(
        "LIVEKIT_API_SECRET", settings.livekit_api_secret or "devsecret"
    )


def _start_health_server() -> None:
    """Minimal HTTP server on PORT (default 8080) for container liveness probes.

    Container platforms commonly probe GET /health on $PORT before routing
    traffic or marking a service healthy. The LiveKit worker doesn't expose
    HTTP, so we spin up a tiny server in a daemon thread that stays alive for
    the worker's lifetime.
    """
    import http.server
    import threading

    port = int(os.environ.get("PORT", 8080))

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/health":
                body = b'{"status":"ok","service":"interview-agent"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *_) -> None:  # suppress per-request stdout noise
            pass

    server = http.server.HTTPServer(("0.0.0.0", port), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info("health server listening on :%d", port)


if __name__ == "__main__":
    _bridge_livekit_env()
    _start_health_server()
    cli.run_app(
        WorkerOptions(entrypoint_fnc=entrypoint, agent_name=settings.agent_name)
    )
