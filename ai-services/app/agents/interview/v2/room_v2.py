"""Room layer of the v2 worker (spec 6.1, 6.2): identities, HR-only messages, the mode helper, ``request_fnc``.

Identities in a v2 room: ``candidate-<sid>``, ``hr-<sid>-<n>`` (n = 1..5, hidden in ``oa`` and ``screening``/``ai``),
``iv-<sid>-<n>`` (interviewer link) and the worker ``agent-<sid>``. HR-only messages (``ui:proctor_*``,
``ui:hr_questions``) never go to ``iv-*`` or ``candidate-*``.
"""

import asyncio
import json
import logging
import re
from enum import Enum
from typing import Any

from app.config import settings

logger = logging.getLogger("interview-agent")

# F3: a hidden HR token is absent from ``room.remote_participants`` (and fires no ``participant_connected``), so the
# worker cannot discover HR in oa and screening/ai. It also targets the fixed identities ``hr-<sid>-1`` .. ``-5``
# (LiveKit drops destinations that are not in the room). The backend numbers the HR tabs 1..HR_TAB_MAX.
HR_TAB_MAX = 5

_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def agent_identity(sid: str) -> str:
    """The worker's room identity for a v2 session."""
    return f"agent-{sid}"


def candidate_identity(sid: str) -> str:
    """The candidate's room identity (assigned by the backend token)."""
    return f"candidate-{sid}"


def hr_prefix(sid: str) -> str:
    """Prefix of every HR identity of the session (with the trailing hyphen: ``s1`` is not ``s10``)."""
    return f"hr-{sid}-"


def iv_prefix(sid: str) -> str:
    """Prefix of every interviewer-link identity of the session."""
    return f"iv-{sid}-"


def is_hr(identity: str, sid: str) -> bool:
    """True for an HR identity of this session."""
    return identity.startswith(hr_prefix(sid))


def is_interviewer(identity: str, sid: str) -> bool:
    """True for a person who interviews in this session: the interviewer link (``iv-``) or HR (``hr-``)."""
    return identity.startswith((iv_prefix(sid), hr_prefix(sid)))


class WorkerMode(str, Enum):
    """What the worker does in a session (spec 6.1)."""

    oa = "oa"
    screening_ai = "screening_ai"
    screening_observe = "screening_observe"
    human_observe = "human_observe"

    @property
    def silent(self) -> bool:
        """The worker never speaks: every mode but ``screening_ai``. ``OrchestratorDriver.set_mode`` holds the same
        rule (F12); ``test_driver_silent_rule_agrees_with_worker_mode`` pins them together."""
        return self is not WorkerMode.screening_ai


_MODES = {
    ("oa", None): WorkerMode.oa,
    ("screening", "ai"): WorkerMode.screening_ai,
    ("screening", "quan_sat"): WorkerMode.screening_observe,
    ("human", "quan_sat"): WorkerMode.human_observe,
}


def mode_of(view: dict) -> WorkerMode:
    """The worker mode of a ``GET /sessions/{id}`` view; ``ValueError`` for a combination the spec (3.1) does not have."""
    session_type, mode = view.get("session_type"), view.get("mode")
    try:
        return _MODES[(session_type, mode)]
    except (KeyError, TypeError):  # TypeError: an unhashable value in a malformed view
        raise ValueError("unknown session_type / mode combination") from None


def hr_identities(room: Any, sid: str) -> list[str]:
    """Sorted union of the HR identities found in the room and the fixed ``hr-<sid>-1`` .. ``-HR_TAB_MAX`` (F3)."""
    found = {i for i in room.remote_participants if is_hr(i, sid)}
    fixed = {f"{hr_prefix(sid)}{n}" for n in range(1, HR_TAB_MAX + 1)}
    return sorted(found | fixed)


async def publish_to_hr(room: Any, sid: str, payload: str) -> int:
    """Send ``payload`` to the HR identities only; returns how many were targeted (0 when the send failed).

    Best-effort like v1's ``_ui_publish_to``: a failure is logged (class name only) and never raised."""
    identities = hr_identities(room, sid)
    try:
        await room.local_participant.publish_data(payload, reliable=True, destination_identities=identities)
    except Exception as exc:  # noqa: BLE001 - a UI / monitoring hint, never fails the session
        logger.info("hr-only publish skipped: %s", type(exc).__name__)
        return 0
    return len(identities)


class HrMirrorV2:
    """v2 twin of the HR part of v1's ``_RoomMirror``: ``ui:hr_questions`` (with text) to HR only, when it changes.

    It never sends ``ui:progress`` to the room: in v2 the UI follows the backend's ``session.progress`` webhook."""

    def __init__(self, room: Any, sid: str) -> None:
        self._room = room
        self._sid = sid
        self._hr: list | None = None
        self._bg: set[asyncio.Task] = set()

    def _send_hr(self) -> None:
        payload = json.dumps({"type": "ui:hr_questions", "items": self._hr or []})
        task = asyncio.create_task(publish_to_hr(self._room, self._sid, payload))
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    def on_view(self, view: dict) -> None:
        """Called with every view the Orchestrator returns; sends only when the question queue changed."""
        hr = view.get("hr_questions")
        if isinstance(hr, list) and hr != self._hr:
            self._hr = hr
            self._send_hr()

    def republish(self) -> None:
        """Repeat the last known queue (an HR tab that has just joined)."""
        if self._hr is not None:
            self._send_hr()


async def accept_job(req: Any) -> None:
    """``request_fnc``: accept a v2 job under ``agent-<session_id>``; anything else exactly as livekit's default."""
    sid = _session_id_of(req.job.metadata) if settings.orchestrator_contract == "v2" else None
    if sid is None:
        await req.accept()
        return
    await req.accept(identity=agent_identity(sid), name="AI")


def _session_id_of(metadata: str | None) -> str | None:
    """The valid ``session_id`` in the dispatch metadata, else None."""
    try:
        data = json.loads(metadata) if metadata else None
    except ValueError:
        return None
    sid = data.get("session_id") if isinstance(data, dict) else None
    return sid if isinstance(sid, str) and _SESSION_ID.fullmatch(sid) else None
