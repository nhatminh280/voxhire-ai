"""The proctoring count in the LiveKit room metadata (R7).

A page reload makes the candidate leave and rejoin; the agent dispatch then starts a NEW worker job
for the same room, and the in-memory count would restart from 0. The room outlives the reload, so the
count is saved in its metadata under ``proctor_episodes``, next to whatever other keys are there.

Known limitation: saving is a read-modify-write of the whole metadata string (the LiveKit API has no
partial update), so it can race with another writer of the same room metadata. No locking is built.
Logs carry only the exception type / a short error, never the metadata content.
"""

import json
import logging

from livekit import api

logger = logging.getLogger(__name__)

PROCTOR_KEY = "proctor_episodes"


def _parse(metadata: str | None) -> object:
    """The decoded metadata, or ``None`` when it is empty or not JSON."""
    if not metadata:
        return None
    try:
        return json.loads(metadata)
    except ValueError:
        return None


def read_count(metadata: str | None, key: str = PROCTOR_KEY) -> int:
    """The saved count; 0 for empty, malformed, non-object metadata or a missing / bad value."""
    data = _parse(metadata)
    if not isinstance(data, dict):
        return 0
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def merged_metadata(metadata: str | None, count: int, key: str = PROCTOR_KEY) -> str:
    """``metadata`` with ``key`` set to ``count``, every other key kept as is.

    Empty metadata is the normal fresh room. Metadata that is not a JSON object cannot be merged:
    it is replaced by ``{key: count}`` and a warning is logged.
    """
    data = _parse(metadata)
    if not isinstance(data, dict):
        if metadata:
            logger.warning("room metadata is not a JSON object (%d chars): replacing it", len(metadata))
        data = {}
    return json.dumps({**data, key: count})


async def persist_count(api_client, room_name: str, metadata: str | None, count: int) -> None:
    """Save ``count`` into the room metadata. Any failure is only logged: the in-memory count works."""
    try:
        await api_client.room.update_room_metadata(
            api.UpdateRoomMetadataRequest(room=room_name, metadata=merged_metadata(metadata, count))
        )
        logger.info("proctoring count %d saved in the room metadata", count)
    except Exception as exc:  # noqa: BLE001 - permissions, network, room gone: never raise
        logger.warning(
            "could not save the proctoring count (%s): %s", type(exc).__name__, str(exc)[:120]
        )
