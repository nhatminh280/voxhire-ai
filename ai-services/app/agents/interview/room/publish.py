"""Room data publishing helpers: sender trust."""

from typing import Any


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
