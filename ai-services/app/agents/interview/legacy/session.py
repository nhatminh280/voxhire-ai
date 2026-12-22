"""Legacy voice path: the session run by ``entrypoint`` when the Orchestrator is not used, plus its pacing loop, HR sidecar and HR controls."""

import asyncio
import json
import logging
import random
import time
from pathlib import Path
from typing import Any, NamedTuple

from livekit.agents import AgentSession, JobContext, stt
from livekit.agents.stt import StreamAdapter
from livekit.agents.voice.room_io import RoomOptions
from livekit.plugins import silero

from app.agents.interview.stt_probe import ProbedSTT
from app.agents.interview.workflow import build_interviewer_agent
from app.config import settings
from app.agents.interview.domain.pacing import (
    PacingClock,
    PacingSignal,
    is_terminal,
    signal_instruction,
)
from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.domain.transcript_log import TranscriptLog
from app.infra.backend_client import BackendClient
from app.infra.llm import build_llm
from app.infra.stt import build_stt
from app.infra.tts import build_tts
from app.agents.interview.legacy.engine import QuestionEngineDriver, _build_driver
from app.agents.interview.room.publish import (
    _ui_publish_to,
    _hr_identity,
    _packet_sender_identity,
    _sender_trusted,
    _publish_mic_control,
)
from app.agents.interview.room.wiring import (
    _AUTO_SUBSCRIBE,
    _build_turn_handling,
    _wire_transcript,
    _wire_end_control,
    _wire_proctoring,
)

logger = logging.getLogger("interview-agent")


def _start_options(real_dispatch: bool, interview_id: str) -> dict:
    """``session.start`` room kwargs for the dispatch mode (P14 pin).

    Real dispatch pins RoomIO to the candidate identity so the voice pipeline
    links the candidate — never an early-joining observer (unpinned, RoomIO
    links the FIRST qualifying participant by arrival order). Console/dev
    mode stays unpinned: testers join with arbitrary identities.
    """
    if not real_dispatch:
        return {}
    return {
        "room_options": RoomOptions(
            participant_identity=f"candidate-{interview_id}"
        )
    }


_INTRO_DATA_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "sample-intro.json"
)
with _INTRO_DATA_PATH.open(encoding="utf-8") as _fh:
    _INTRO_DATA = json.load(_fh)


def _build_clock(config: SessionConfig) -> PacingClock:
    return PacingClock(
        duration_minutes=config.duration_minutes,
        grace_minutes=config.grace_minutes,
        dead_air_prompt_sec=config.dead_air_prompt_sec,
        max_silence_end_min=config.max_silence_end_min,
        wrap_soon_minutes=config.wrap_soon_minutes,
        now=time.monotonic,
    )


class HRVoiceSidecar(NamedTuple):
    """HR observer voice (P14 tier 2): the sidecar STT + the observer identity.

    ``stt`` is a StreamAdapter over the same STT endpoint the session uses
    (client-side VAD segments speech; each END_OF_SPEECH becomes one HTTP
    recognize call — finals only). ``identity`` is the server-chosen observer
    identity whose MICROPHONE publications it transcribes.
    """

    stt: Any
    identity: str


def _wire_hr_control(
    session: AgentSession,
    ctx: JobContext,
    closed: asyncio.Event,
    driver: "QuestionEngineDriver | None",
    interview_id: str,
) -> None:
    """Apply HR observer controls relayed by the backend (P12 tier 1 + 1.5).

    The backend's ``POST /{id}/hr/control`` (and send-agent-message for
    tier-1.5 speak) relays each action into the room via server SDK sends,
    which arrive here with ``participant=None``. Every handler first verifies
    the sender — a server relay or an ``hr-`` identity, never a candidate.
    The observer's own token is subscribe-only (it cannot publish data at
    all), so the ``hr-`` prefix allowance is pure defense in depth.

    - ``hr:skip_question``: the driver advances at the next safe boundary
      (skips never cut a playing reply mid-sentence and never stack on a
      parked ask; a second press while one is parked is dropped).
    - ``hr:mic``: the worker re-publishes a targeted ``control:mic`` at the
      candidate's browser — the stock client only honors the worker's
      targeted publishes, so the relay must be re-issued here.
    - ``hr:say`` (tier 1.5): speak the text as the interviewer. The spoken
      turn flows through the normal pipeline: tagged as a follow-up, flushed
      to the backend, and published to every room as ``ui:transcript``.
      Dropped (logged) while another speak-as line plays, or while the engine has speech in flight / an action parked —
      and while it plays, the engine's pacing loop is frozen so no
      reprompt/skip fires underneath it (stacking speech can hang the
      session).
    """
    # Strong refs for fire-and-forget tasks (same GC reason as elsewhere).
    bg: set[asyncio.Task] = set()
    # Single-flight for hr:say: stacking speech calls can
    # hang the session — a second request while one plays is dropped+logged.
    say_task: asyncio.Task | None = None

    def _relay_mic(action: str) -> None:
        lock_id = f"hr-{time.time_ns()}"

        async def _run() -> None:
            try:
                await _publish_mic_control(
                    ctx.room, interview_id, action, lock_id, "hr_control"
                )
            except Exception as exc:  # noqa: BLE001 - best-effort
                logger.info("hr mic control skipped: %s", str(exc)[:120])

        task = asyncio.create_task(_run())
        bg.add(task)
        task.add_done_callback(bg.discard)

    @ctx.room.on("data_received")
    def _on_hr(packet) -> None:  # noqa: ANN001 (livekit DataPacket)
        nonlocal say_task
        mtype = None
        try:
            msg = json.loads(bytes(packet.data).decode())
            mtype = msg.get("type") if isinstance(msg, dict) else None
        except Exception:  # noqa: BLE001 - ignore non-JSON packets
            return
        if not (isinstance(mtype, str) and mtype.startswith("hr:")):
            return
        if not _sender_trusted(packet, ("hr-",)):
            logger.info(
                "%s from %s dropped (untrusted sender)",
                mtype,
                _packet_sender_identity(packet) or "?",
            )
            return

        if closed.is_set():
            return

        if mtype == "hr:skip_question":
            if driver is None:
                logger.info("hr:skip_question ignored: no question engine")
                return
            driver.hr_skip()
            return

        if mtype == "hr:queue_question":
            # Relayed by the backend to this worker only (never the whole
            # room: the candidate must not receive the question text).
            if driver is not None:
                driver.queue_hr_question(
                    msg.get("id"), str(msg.get("phase_id") or ""), msg.get("text")
                )
                return
            qid = str(msg.get("id") or "").strip()[:64]
            if not qid:
                return
            refusal = json.dumps({"type": "ui:hr_questions", "items": [{
                "id": qid,
                "text": " ".join(str(msg.get("text") or "").split())[:500],
                "phase": str(msg.get("phase_id") or ""),
                "status": "rejected",
                "reason": "this session runs without the question engine, so it has no question queue",
            }]})
            task = asyncio.create_task(
                _ui_publish_to(ctx.room, refusal, [_hr_identity(interview_id)])
            )
            bg.add(task)
            task.add_done_callback(bg.discard)
            return

        if mtype == "hr:mic":
            _relay_mic("mute" if msg.get("action") == "mute" else "restore")
            return

        if mtype == "hr:say":
            text = str(msg.get("message") or "").strip()
            if not text:
                return
            if say_task is not None and not say_task.done():
                logger.info("hr:say dropped: a speak-as line is still playing")
                return
            if driver is not None and driver.hr_say_busy():
                # Engine speech in flight or an action parked (the reaction
                # window) — speaking now would stack a second live handle on
                # the in-flight exchange (P12 review).
                logger.info("hr:say dropped: engine speech in flight / pending")
                return

            async def _speak_as() -> None:
                try:
                    if driver is not None:
                        # Freeze the pacing loop (silence clock + stale
                        # recovery) for the duration — no reprompt/skip may
                        # fire underneath the HR line. Turn intake stays
                        # open so this very line can land as a turn.
                        driver.say_pause()
                    handle = session.say(text, allow_interruptions=True)
                    await handle.wait_for_playout()
                except Exception as exc:  # noqa: BLE001 - best-effort
                    logger.info("hr:say skipped: %s", str(exc)[:120])
                finally:
                    if driver is not None:
                        driver.say_resume()

            say_task = asyncio.create_task(_speak_as())
            bg.add(say_task)
            say_task.add_done_callback(bg.discard)


async def _run_pacing(
    session: AgentSession,
    clock: PacingClock,
    closed: asyncio.Event,
    driver: "QuestionEngineDriver | None" = None,
) -> None:
    """Tick the clock; pump pacing instructions; end on a terminal signal.

    Stops promptly when the session closes (participant disconnect) so we never
    call generate_reply on a dead session.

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


async def run_legacy_session(
    ctx: JobContext,
    backend: BackendClient,
    plan: Any,
    config: SessionConfig,
    mcp_servers: list,
    real_dispatch: bool,
) -> None:
    """The legacy voice session (no Orchestrator): intro, the question-engine driver or the LLM-led flow, then pacing.

    ``entrypoint`` calls it once it has the plan, the session config and the MCP servers of the dispatch (or of console mode).
    """
    logger.info("prepared session for interview %s", config.interview_id)

    agent = build_interviewer_agent(plan, config, mcp_servers=mcp_servers)

    session = AgentSession(
        stt=ProbedSTT(build_stt(settings, config.language, scribe=False)),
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

    # Question-engine driver (P10b): None when the flag is off or the plan
    # carries no paced questions (v1) → the legacy LLM-led flow, unchanged.
    driver = _build_driver(session, plan, config, closed)

    # HR voice sidecar (P14 tier 2, HR_VOICE_ENABLED): a second STT stream
    # transcribes the observer's mic into the transcript as role "hr". The
    # StreamAdapter wrap is mandatory — the plugin's raw stream() would dial
    # a /realtime websocket our whisper-compatible endpoint does not serve
    # (the framework wraps the session STT the same way). Kill-switched and
    # real-dispatch-only; the agent pipeline itself never sees HR audio (the
    # pinned input below drops every non-candidate track).
    hr_voice: "HRVoiceSidecar | None" = None
    if real_dispatch and settings.hr_voice_enabled:
        hr_voice = HRVoiceSidecar(
            stt=StreamAdapter(
                stt=build_stt(settings, config.language, scribe=False),
                vad=silero.VAD.load(),
            ),
            identity=f"hr-{config.interview_id}",
        )
        logger.info("hr voice sidecar armed for hr-%s", config.interview_id)

    await ctx.connect(auto_subscribe=_AUTO_SUBSCRIBE)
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
        hr_voice=hr_voice,
        closed=closed,
    )
    # Pin the voice pipeline to the candidate (P14): unpinned, RoomIO links
    # the FIRST qualifying participant by arrival order — an HR observer
    # joining before the candidate would capture the link (every candidate
    # track ignored forever, and with close_on_disconnect the observer's
    # browser closing would kill the whole session). Console/dev mode stays
    # unpinned (testers join with arbitrary identities).
    await session.start(
        agent=agent,
        room=ctx.room,
        **_start_options(real_dispatch, config.interview_id),
    )

    _wire_proctoring(ctx, closed, backend, config.interview_id)
    _wire_end_control(ctx, closed)
    # HR observer controls (P12): skip / mic / speak-as, relayed by the
    # backend. Wired for every session — the relays simply never arrive when
    # nobody observes.
    _wire_hr_control(session, ctx, closed, driver, config.interview_id)
    if driver is not None:
        # Room wiring for the engine: ui:phase_changed broadcasts + mode
        # tracking (the backend's ui:switch_mode goes to all participants),
        # and the HR observer's question queue (sent to HR only).
        driver.wire_room(ctx.room, _hr_identity(config.interview_id))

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
    await _run_pacing(session, clock, closed, driver)
