"""Room data publishing helpers: UI hints, HR-only sends, mic control, sender trust."""

import asyncio
import json
import logging
from typing import Any

logger = logging.getLogger("interview-agent")


async def _ui_room_publish(room: Any, payload: str) -> None:
    """Best-effort room data publish for UI hints (never fails the loop)."""
    try:
        await room.local_participant.publish_data(payload, reliable=True)
    except Exception as exc:  # noqa: BLE001 - UI hint only
        logger.info("ui publish skipped: %s", str(exc)[:120])


async def _ui_publish_to(room: Any, payload: str, identities: list[str]) -> None:
    """Best-effort publish to the named participants only (never the candidate:
    HR-only data such as the text of the HR observer's queued questions)."""
    try:
        await room.local_participant.publish_data(
            payload, reliable=True, destination_identities=identities
        )
    except Exception as exc:  # noqa: BLE001 - UI hint only
        logger.info("targeted ui publish skipped: %s", str(exc)[:120])


def _hr_identity(interview_id: str) -> str:
    """The HR observer's room identity (the backend's observer token)."""
    return f"hr-{interview_id}"


class _RoomMirror:
    """Mirrors the Orchestrator's view into the room (vi sessions).

    ``progress`` (parts, question number — never question text) goes to the
    whole room as ``ui:progress``; ``hr_questions`` (with text) goes to the HR
    observer only as ``ui:hr_questions``. Only changes are published, and
    ``republish`` repeats both for a participant who just (re)joined.
    """

    def __init__(self, room: Any, hr_identity: str) -> None:
        self._room = room
        self._hr_identity = hr_identity
        self._progress: dict | None = None
        self._hr: list | None = None
        self._bg: set[asyncio.Task] = set()

    def _spawn(self, coro) -> None:  # noqa: ANN001 (coroutine)
        task = asyncio.create_task(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    def _send_progress(self) -> None:
        payload = json.dumps({"type": "ui:progress", **(self._progress or {})})
        self._spawn(_ui_room_publish(self._room, payload))

    def _send_hr(self) -> None:
        payload = json.dumps({"type": "ui:hr_questions", "items": self._hr or []})
        self._spawn(_ui_publish_to(self._room, payload, [self._hr_identity]))

    def on_view(self, view: dict) -> None:
        progress = view.get("progress")
        if isinstance(progress, dict) and progress != self._progress:
            self._progress = progress
            self._send_progress()
        hr = view.get("hr_questions")
        if isinstance(hr, list) and hr != self._hr:
            self._hr = hr
            self._send_hr()

    def republish(self) -> None:
        if self._progress is not None:
            self._send_progress()
        if self._hr:
            self._send_hr()


# ---------------------------------------------------------------------------
# Sender trust (P12): every data-message handler must verify WHO published a
# packet before acting on it. LiveKit data packets carry ``participant=None``
# when sent by a server SDK (the backend's send_room_data relays) and a
# RemoteParticipant when published by a room participant — that distinction
# is the whole basis of the checks below. The stock clients honor messages
# from any sender, so the worker is the only place a spoof can be stopped.
# ---------------------------------------------------------------------------


def _packet_sender_identity(packet: Any) -> str | None:
    """The publishing participant's identity; None for a server SDK send."""
    participant = getattr(packet, "participant", None)
    return getattr(participant, "identity", None)


def _sender_is_server(packet: Any) -> bool:
    """True only when the backend relayed the packet (server SDK send)."""
    return _packet_sender_identity(packet) is None


def _sender_trusted(packet: Any, prefixes: tuple[str, ...]) -> bool:
    """True when the sender is the backend relay or matches a trusted prefix."""
    identity = _packet_sender_identity(packet)
    return identity is None or identity.startswith(prefixes)


async def _publish_mic_control(
    room: Any,
    interview_id: str,
    action: str,
    lock_id: str,
    reason: str,
) -> None:
    """Target the candidate's browser with one mic control (best-effort).

    ``action`` is ``mute`` or ``restore``; ``reason`` names who asked
    (``hr_control``). Used by the HR observer controls (P12).
    """
    payload = json.dumps(
        {
            "type": "control:mic",
            "action": action,
            "reason": reason,
            "lock_id": lock_id,
        }
    )
    await room.local_participant.publish_data(
        payload,
        reliable=True,
        destination_identities=[f"candidate-{interview_id}"],
    )
