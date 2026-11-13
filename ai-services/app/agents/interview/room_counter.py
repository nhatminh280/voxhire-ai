"""Small values in the LiveKit room metadata (R7).

Silent proctoring saves one: ``proctor_t0`` (when the interview began). A page reload makes the candidate leave and
rejoin; the agent dispatch then starts a NEW worker job for the same room, which reads it so its checkpoint times
are measured from the same zero. The room outlives the reload, so the value is saved in its metadata, next to
whatever other keys are there.

Known limitation: saving is a read-modify-write of the whole metadata string (the LiveKit API has no
partial update), so it can race with another writer of the same room metadata. No locking is built.
Logs carry only the exception type / a short error, never the metadata content.
"""

import json
import logging
import math

from livekit import api

logger = logging.getLogger(__name__)


def _parse(metadata: str | None) -> object:
    """The decoded metadata, or ``None`` when it is empty or not JSON."""
    if not metadata:
        return None
    try:
        return json.loads(metadata)
    except ValueError:
        return None


def merged_metadata(metadata: str | None, value: float, key: str) -> str:
    """``metadata`` with ``key`` set to ``value``, every other key kept as is.

    Empty metadata is the normal fresh room. Metadata that is not a JSON object cannot be merged:
    it is replaced by ``{key: value}`` and a warning is logged.
    """
    data = _parse(metadata)
    if not isinstance(data, dict):
        if metadata:
            logger.warning("room metadata is not a JSON object (%d chars): replacing it", len(metadata))
        data = {}
    return json.dumps({**data, key: value})


def read_float(metadata: str | None, key: str) -> float | None:
    """A saved positive finite number (int or float) under ``key``; None for anything else."""
    data = _parse(metadata)
    if not isinstance(data, dict):
        return None
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return float(value)


async def persist_value(api_client, room_name: str, metadata: str | None, key: str, value: float) -> None:
    """Save ``value`` under ``key`` in the room metadata (other keys kept). A failure is only logged."""
    try:
        await api_client.room.update_room_metadata(
            api.UpdateRoomMetadataRequest(room=room_name, metadata=merged_metadata(metadata, value, key))
        )
        logger.info("room metadata key %s saved", key)
    except Exception as exc:  # noqa: BLE001 - permissions, network, room gone: never raise
        logger.warning(
            "could not save room metadata key %s (%s): %s", key, type(exc).__name__, str(exc)[:120]
        )
