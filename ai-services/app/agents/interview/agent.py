import asyncio
import json
import logging
import os
import random
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from livekit.agents import (
    AgentSession,
    JobContext,
    TurnHandlingOptions,
    WorkerOptions,
    cli,
)
from livekit.plugins import silero
from livekit.plugins.turn_detector.multilingual import MultilingualModel

from app.agents.interview.workflow import build_interviewer_agent
from app.agents.interview.lifecycle import load_mock_session, prepare_session
from app.config import settings
from app.agents.interview.domain.pacing import (
    PacingClock,
    PacingSignal,
    is_terminal,
    signal_instruction,
)
from app.agents.interview.domain.question_engine import (
    REPROMPT_LINES,
    SKIP_LINES,
    WRAP_UP_INSTRUCTIONS,
    CurrentQuestion,
    EngineAction,
    EngineActionKind,
    QuestionEngine,
)
from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.domain.transcript_log import TranscriptLog
from app.infra.backend_client import BackendClient
from app.infra.llm import build_llm
from app.infra.mcp_client import build_mcp_server
from app.infra.stt import build_stt
from app.infra.tts import build_tts

logger = logging.getLogger("interview-agent")


async def entrypoint(ctx: JobContext) -> None:
    metadata = json.loads(ctx.job.metadata) if ctx.job.metadata else {}
    backend = BackendClient(settings.backend_url)

    if metadata.get("interview_id"):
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

    # Shared flag: set while a proctoring reminder (say + resume reply) is
    # in progress so the pacing loop skips its own generate_reply and the two
    # producers never race on the session's speech pipeline. Built before the
    # driver so proctoring and the engine see the same event.
    reminding = asyncio.Event()

    # Question-engine driver (P10b): None when the flag is off or the plan
    # carries no paced questions (v1) → the legacy LLM-led flow, unchanged.
    driver = _build_driver(session, plan, config, closed, reminding)

    await ctx.connect()
    # Wired after connect (no event can fire before session.start): the
    # transcript wiring publishes ui:transcript to the connected room.
    _wire_transcript(
        session,
        backend,
        config.interview_id,
        transcript,
        clock,
        driver,
        ctx.room,
    )
    await session.start(agent=agent, room=ctx.room)

    _wire_proctoring(
        session,
        ctx,
        closed,
        reminding,
        backend,
        config.interview_id,
        config.language,
        driver,
    )
    _wire_end_control(ctx, closed)
    if driver is not None:
        # Room wiring for the engine: ui:phase_changed broadcasts + mode
        # tracking (the backend's ui:switch_mode goes to all participants).
        driver.wire_room(ctx.room)

    # Intro spoken verbatim (no LLM, no token cap). Language matches the
    # session: "vi" → Vietnamese variants, anything else → English variants.
    _intro_lang = "vi" if str(config.language or "").lower().startswith("vi") else "en"
    await session.say(random.choice(_INTRO_DATA[_intro_lang]))
    if driver is not None:
        # Engine-driven session: the driver asks the first planned question
        # verbatim (the LLM only ever reacts — see the engine prompt variant).
        driver.start()
    else:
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
    await _run_pacing(session, clock, closed, reminding, driver)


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


# Minimum seconds between two interim ui:transcript publishes (P11): the STT
# stream re-reports the growing hypothesis many times per second; the UI only
# needs a live-caption feel, not every token.
_UI_INTERIM_MIN_INTERVAL = 0.5


async def _ui_room_publish(room: Any, payload: str) -> None:
    """Best-effort room data publish for UI hints (never fails the loop)."""
    try:
        await room.local_participant.publish_data(payload, reliable=True)
    except Exception as exc:  # noqa: BLE001 - UI hint only
        logger.info("ui publish skipped: %s", str(exc)[:120])


def _wire_transcript(
    session: AgentSession,
    backend: BackendClient,
    interview_id: str,
    transcript: TranscriptLog,
    clock: PacingClock,
    driver: "QuestionEngineDriver | None" = None,
    room: Any = None,
) -> None:
    """Record each finalized turn, flush it to the backend, and hint the UI.

    Every finalized turn is persisted via the backend flush (unchanged) and
    published to the room as ``ui:transcript`` (``final: true``, tagged with
    phase/question ids when the engine is active). Interim STT hypotheses are
    published throttled (≥``_UI_INTERIM_MIN_INTERVAL``) as ``ui:transcript``
    with ``final: false`` from ``user_input_transcribed``.

    With a question-engine driver attached, turns are also tagged additively
    (phase_id / question_id / kind) and candidate turns feed the engine.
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

    @session.on("conversation_item_added")
    def _on_item(ev) -> None:  # noqa: ANN001 (livekit event type)
        # The event also fires for non-message items (e.g. AgentHandoff), which
        # have no role/text — skip anything that isn't a chat message turn.
        item_role = getattr(ev.item, "role", None)
        if item_role not in ("user", "assistant"):
            return
        role = "candidate" if item_role == "user" else "agent"
        content = getattr(ev.item, "text_content", None) or ""
        tags: _TurnTags | None = None
        if driver is not None:
            if role == "candidate":
                tags = driver.note_candidate_turn(content)
            else:
                tags = driver.note_agent_turn(content)
        if role == "candidate":
            clock.note_activity()
        ts = time.time()
        transcript.append(
            role,
            content,
            ts=ts,
            phase_id=tags.phase_id if tags else None,
            question_id=tags.question_id if tags else None,
            kind=tags.kind if tags else None,
        )
        payload = {
            "type": "ui:transcript",
            "role": role,
            "text": content,
            "ts": ts,
            "final": True,
        }
        if tags is not None and tags.phase_id is not None:
            payload["phase_id"] = tags.phase_id
        if tags is not None and tags.question_id is not None:
            payload["question_id"] = tags.question_id
        _publish_ui(payload)
        task = asyncio.create_task(
            _flush(backend, interview_id, transcript, flush_lock)
        )
        bg.add(task)
        task.add_done_callback(bg.discard)

    @session.on("user_input_transcribed")
    def _on_interim(ev) -> None:  # noqa: ANN001 (livekit event type)
        # Finals arrive via conversation_item_added (tagged, persisted); this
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

# Spoken engine lines (P10b): re-prompt and skip lines per language, edited
# like the intro/reminder data without touching code. The question text itself
# comes from the plan; these only cover the engine's own interjections. The
# engine's built-in constants act as fallback when a language is missing.
_REPROMPT_DATA_PATH = (
    Path(__file__).resolve().parent / "data" / "sample-reprompt.json"
)
with _REPROMPT_DATA_PATH.open(encoding="utf-8") as _fh:
    _REPROMPT_DATA = json.load(_fh)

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


class _TurnTags(NamedTuple):
    """Additive transcript tags for one engine-driven turn."""

    phase_id: str | None
    question_id: str | None
    kind: str  # ask | reprompt | skip | answer | followup


def _engine_line(bucket: dict, lang: str, fallback: dict) -> str:
    """Pick a spoken engine line: file bucket first, engine constants behind."""
    lines = bucket.get(lang) or [fallback[lang]]
    return random.choice(lines)


class QuestionEngineDriver:
    """Drives the question engine against the live session (design doc F4).

    Speaks each planned question verbatim via ``session.say`` (single-flight,
    playout-serialized like the proctoring reminders so speech calls never
    stack), tags engine turns in the transcript, broadcasts ``ui:phase_changed``
    to the room, and freezes the engine during proctoring reminders and the
    coding phase. The LLM only reacts inside a question: the next question is
    asked only after that reaction has finished playing (assistant items fire
    post-playout, so the speech pipeline is idle when the next ask starts).
    """

    def __init__(
        self,
        session: AgentSession,
        engine: QuestionEngine,
        closed: asyncio.Event,
        reminding: asyncio.Event,
        language: str = "en",
        *,
        reaction_timeout: float = 10.0,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._session = session
        self._engine = engine
        self._closed = closed
        self._reminding = reminding
        self._lang = (
            "vi" if str(language or "").lower().startswith("vi") else "en"
        )
        self._reaction_timeout = reaction_timeout
        self._now = now
        self._room: Any = None  # set by wire_room()
        self._mode = "interview"  # tracks ui:switch_mode broadcasts
        self._proctor_pauses = 0
        self._pending: EngineAction | None = None
        self._pending_since = 0.0
        # Single-flight guard (proctoring idiom): never run two engine
        # speeches at once, and keep a strong ref so the task isn't GC'd.
        self._task: asyncio.Task | None = None
        # Strong refs for short fire-and-forget broadcast tasks (same reason).
        self._bg: set[asyncio.Task] = set()
        # Spoken engine line → its transcript tags. Keyed by exact content so
        # tagging survives any emission/ordering timing in the speech pipeline.
        self._line_tags: dict[str, _TurnTags] = {}
        self._last_context: CurrentQuestion | None = None

    # ------------------------------------------------------------------ wiring

    def wire_room(self, room: Any) -> None:
        """Attach the room: broadcast channel + ui:switch_mode tracking.

        The backend's switch-mode route broadcasts to ALL participants, so the
        worker sees mode changes on the room's data channel and can freeze the
        engine while the candidate is in the coding assignment.
        """
        self._room = room

        @room.on("data_received")
        def _on_mode(packet) -> None:  # noqa: ANN001 (livekit DataPacket)
            try:
                msg = json.loads(bytes(packet.data).decode())
            except Exception:  # noqa: BLE001 - ignore non-JSON packets
                return
            if msg.get("type") != "ui:switch_mode":
                return
            mode = "code" if msg.get("mode") == "code" else "interview"
            if mode == self._mode:
                return
            self._mode = mode
            self._apply_pause()
            logger.info("question engine mode: %s", mode)

    def start(self) -> None:
        """Ask the first planned question (called after the intro line)."""
        self._perform(self._engine.begin())

    # ------------------------------------------------------------ turn intake

    def note_candidate_turn(self, content: str) -> _TurnTags | None:
        """A finalized candidate turn: feed the engine, return its tags.

        Returns answer-tags when a real answer advanced the engine, None for
        babble / paused / continuation turns (they stay untagged). The next
        question is NOT spoken here — it waits for the LLM's reaction to land
        (see :meth:`note_agent_turn`).
        """
        if self._proctor_pauses or self._pending is not None:
            return None
        if not self.owns_wait():
            return None
        ctx = self._engine.current()
        action = self._engine.note_answer(content)
        if ctx is None or action.kind is EngineActionKind.NONE:
            return None
        self._last_context = ctx
        self._broadcast("answered", ctx)
        self._pending = action
        self._pending_since = self._now()
        return _TurnTags(ctx.phase_id, ctx.question.id, "answer")

    def note_agent_turn(self, content: str) -> _TurnTags | None:
        """A finalized agent turn: tag engine lines; land pending asks.

        Engine-spoken lines match by exact content (timing-immune). Any other
        agent line while the engine runs is an LLM reaction/follow-up inside
        the current question — and the signal that a pending next-question ask
        (or wrap-up) may now be spoken.
        """
        if self._proctor_pauses or self._reminding.is_set():
            return None  # a proctoring reminder is playing, not a reaction
        tags = self._line_tags.get(content)
        if tags is not None:
            return tags
        if self._pending is not None:
            self._fire_pending()
        if not self.owns_wait():
            return None
        ctx = self._last_context
        if ctx is None:
            return None
        return _TurnTags(ctx.phase_id, ctx.question.id, "followup")

    # ------------------------------------------------------------- pacing loop

    def tick(self) -> None:
        """1s-loop probe: stale-recover a pending ask, then check silence."""
        if self._proctor_pauses:
            return
        if (
            self._pending is not None
            and self._now() - self._pending_since >= self._reaction_timeout
        ):
            # The LLM reaction never landed (generation failed / no reply) —
            # ask anyway so the engine never stalls on a lost reaction.
            self._fire_pending()
        if self._mode != "interview":
            return
        action = self._engine.check()
        if action.kind is not EngineActionKind.NONE:
            self._perform(action)

    def owns_wait(self) -> bool:
        """True while the engine owns the current candidate wait.

        Used by the pacing loop to suppress the session-level DEAD_AIR nudge —
        the engine's own per-question cadence (re-prompt → skip) handles that
        silence. ABANDON / WRAP_SOON / FORCE_END stay untouched.
        """
        return self._mode == "interview" and not self._engine.is_exhausted()

    # ------------------------------------------------------ pause arbitration

    def pause(self) -> None:
        """Freeze the engine while a proctoring reminder / mic lock plays."""
        self._proctor_pauses += 1
        self._apply_pause()

    def resume(self) -> None:
        if self._proctor_pauses > 0:
            self._proctor_pauses -= 1
        self._apply_pause()

    def _apply_pause(self) -> None:
        """One arbitration point — the engine has a single pause flag, so the
        driver owns the bookkeeping for the two pause sources (proctoring and
        code mode) and only touches the engine when the aggregate state flips."""
        if self._proctor_pauses or self._mode != "interview":
            self._engine.pause()
        else:
            self._engine.resume()

    # ----------------------------------------------------------------- speech

    def _perform(self, action: EngineAction) -> None:
        """Speak one engine action. Single-flight; strong ref (GC safety)."""
        if action.kind is EngineActionKind.NONE:
            return
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._speak(action))

    async def _speak(self, action: EngineAction) -> None:
        try:
            if self._closed.is_set():
                return
            if action.kind is EngineActionKind.ASK:
                await self._ask_question(action.current)
            elif action.kind is EngineActionKind.REPROMPT:
                await self._say_line(
                    _engine_line(
                        _REPROMPT_DATA["reprompt"], self._lang, REPROMPT_LINES
                    ),
                    "reprompt",
                    action.current,
                    event="reprompted",
                )
                self._engine.playout_done()
            elif action.kind is EngineActionKind.ADVANCE:
                # A skipped question: acknowledge the skip, then ask the next.
                await self._say_line(
                    _engine_line(_REPROMPT_DATA["skip"], self._lang, SKIP_LINES),
                    "skip",
                    self._last_context,
                    event="skipped",
                )
                await self._ask_question(action.current)
            elif action.kind is EngineActionKind.EXHAUSTED:
                if action.speak:
                    await self._say_line(
                        _engine_line(
                            _REPROMPT_DATA["skip"], self._lang, SKIP_LINES
                        ),
                        "skip",
                        self._last_context,
                        event="skipped",
                    )
                self._broadcast("exhausted", self._last_context)
                await self._wrap_up(action.instruction)
        except Exception as exc:  # noqa: BLE001 - the interview must survive
            logger.warning(
                "engine action failed (%s): %s", action.kind, str(exc)[:120]
            )

    async def _ask_question(self, ctx: CurrentQuestion | None) -> None:
        if ctx is None:
            return
        line = ctx.question.text
        handle = self._session.say(line, allow_interruptions=True)
        self._line_tags[line] = _TurnTags(ctx.phase_id, ctx.question.id, "ask")
        self._last_context = ctx
        self._broadcast("ask", ctx)
        await handle.wait_for_playout()
        # The silence clock starts at playout end, not at say() time.
        self._engine.playout_done()

    async def _say_line(
        self,
        line: str,
        kind: str,
        ctx: CurrentQuestion | None,
        *,
        event: str,
    ) -> None:
        handle = self._session.say(line, allow_interruptions=True)
        self._line_tags[line] = _TurnTags(
            ctx.phase_id if ctx else None,
            ctx.question.id if ctx else None,
            kind,
        )
        self._broadcast(event, ctx)
        await handle.wait_for_playout()

    async def _wrap_up(self, instruction: str | None) -> None:
        """Hand the close-out to the LLM with the engine's wrap-up instruction."""
        try:
            await self._session.generate_reply(
                instructions=instruction or WRAP_UP_INSTRUCTIONS["en"],
                tool_choice="none",
            )
        except RuntimeError:
            logger.info("session no longer running; engine wrap-up skipped")

    def _fire_pending(self) -> None:
        action = self._pending
        self._pending = None
        if action is not None:
            self._perform(action)

    # -------------------------------------------------------------- broadcast

    def _broadcast(self, event: str, ctx: CurrentQuestion | None) -> None:
        """Hint the UI about a question transition (consumed from P11 on)."""
        if self._room is None:
            return
        payload = {
            "type": "ui:phase_changed",
            "event": event,
            "phase_id": ctx.phase_id if ctx else None,
            "phase_kind": ctx.phase_kind if ctx else None,
            "phase_title": ctx.phase_title if ctx else None,
            "question_id": ctx.question.id if ctx else None,
            "question_index": ctx.index if ctx else None,
            "question_total": ctx.total if ctx else None,
        }
        task = asyncio.create_task(self._publish(json.dumps(payload)))
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def _publish(self, payload: str) -> None:
        await _ui_room_publish(self._room, payload)


def _build_driver(
    session: AgentSession,
    plan: Any,
    config: SessionConfig,
    closed: asyncio.Event,
    reminding: asyncio.Event,
    now: Callable[[], float] = time.monotonic,
) -> "QuestionEngineDriver | None":
    """Build the question-engine driver, or None when disabled / v1 plan.

    Flag off, or a plan without paced questions (v1 carries no ``phases``) →
    None → the session runs the legacy LLM-led flow byte-identically.
    """
    if not config.question_engine_enabled:
        return None
    engine = QuestionEngine(
        getattr(plan, "phases", None),
        per_question_silence_sec=config.per_question_silence_sec,
        question_reprompt_max=config.question_reprompt_max,
        question_babble_min_words=config.question_babble_min_words,
        language=config.language,
        now=now,
    )
    if engine.question_count() == 0:
        return None
    return QuestionEngineDriver(
        session, engine, closed, reminding, config.language, now=now
    )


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


def _wire_end_control(ctx: JobContext, closed: asyncio.Event) -> None:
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
            closed.set()


def _wire_proctoring(
    session: AgentSession,
    ctx: JobContext,
    closed: asyncio.Event,
    reminding: asyncio.Event,
    backend: BackendClient,
    interview_id: str,
    language: str,
    driver: "QuestionEngineDriver | None" = None,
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

    When a question-engine driver is attached, its per-question silence clock
    is frozen for the duration of the reminder (the engine must not re-prompt
    or skip over a proctoring interjection).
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

        async def _act() -> None:
            # Block pacing while the warning itself is queued so it does not
            # race the speech pipeline. Do not generate a resume turn here;
            # the candidate's next answer should drive the next normal reply.
            lock_id = f"proctor-{time.time_ns()}"
            reminding.set()
            if driver is not None:
                driver.pause()  # freeze the engine's per-question clock
            try:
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
                if driver is not None:
                    driver.resume()
                reminding.clear()

            if ending:
                # Mark the interview ended, then close the session so the agent
                # actually leaves the meeting (closed → pacing loop exits →
                # entrypoint returns → worker disconnects).
                logger.warning(
                    "ending interview %s after %d proctoring violations (%s)",
                    interview_id, count, kind,
                )
                try:
                    await backend.end_interview(interview_id)
                except Exception:  # noqa: BLE001 - leave regardless
                    logger.exception("backend end_interview failed")
                closed.set()

        reminder_task = asyncio.create_task(_act())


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
                interview_id,
                turn.role,
                turn.content,
                turn.ts,
                phase_id=turn.phase_id,
                question_id=turn.question_id,
                kind=turn.kind,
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
    driver: "QuestionEngineDriver | None" = None,
) -> None:
    """Tick the clock; pump pacing instructions; end on a terminal signal.

    Stops promptly when the session closes (participant disconnect) so we never
    call generate_reply on a dead session.  Skips pacing nudges while a
    proctoring reminder is in progress to avoid racing on the speech pipeline.

    With the question engine attached, each tick first probes the engine
    (silence → re-prompt → skip), and the session-level DEAD_AIR nudge stays
    suppressed while the engine owns the wait — the engine's own cadence
    handles that silence. ABANDON / WRAP_SOON / FORCE_END are never suppressed.
    """
    last = None
    while not closed.is_set():
        try:
            # Wake every second, but exit immediately if the session closes.
            await asyncio.wait_for(closed.wait(), timeout=1.0)
            break
        except asyncio.TimeoutError:
            pass
        if driver is not None:
            driver.tick()
        signal = clock.signal()
        if signal == last:
            continue
        last = signal
        if signal is PacingSignal.DEAD_AIR and driver is not None and (
            driver.owns_wait()
        ):
            # `last` is not updated here, so the moment the engine stops
            # owning the wait (exhausted / code mode) the dead-air nudge can
            # still fire exactly once.
            continue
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
