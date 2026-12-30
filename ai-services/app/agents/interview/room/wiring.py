"""Room wiring of the Orchestrator voice session: transcript, end control, the proctor t0, turn handling."""

import asyncio
import json
import logging
import time
from collections.abc import Callable

from livekit.agents import AgentSession, AutoSubscribe, JobContext, TurnHandlingOptions

from app.agents.interview.room_counter import persist_value
from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.domain.transcript_log import TranscriptLog
from app.agents.interview.room.publish import _packet_sender_identity, _sender_is_server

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


def _wire_transcript(
    session: AgentSession,
    transcript: TranscriptLog,
    *,
    record_candidate: bool = True,
) -> Callable[..., None]:
    """Record each finalized turn of the session in ``transcript``.

    Returns ``record(role, text)`` for turns the session does not report itself: the Orchestrator path (no LLM in
    the session) records candidate turns by hand with ``record_candidate=False`` (the Orchestrator owns timing and
    keeps the transcript: nothing is flushed or shown from here).
    """

    def record(role: str, content: str) -> None:
        """Append one final turn."""
        transcript.append(role, content, ts=time.time())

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


PROCTOR_T0_KEY = "proctor_t0"  # room metadata: when the interview began (wall-clock s), shared by every job of the room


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
