"""Speaker-labelled transcript of a human-led session (SOW-13 §5.4).

Owned by the `live` slice: after the call, every mic-only audio part
(candidate + each interviewer) is transcribed by ai-services
``/api/v1/stt/segments`` and the segments are merged on the server clock
into ``interview_sessions.transcript``.
"""

from __future__ import annotations

import uuid


async def build(session_id: uuid.UUID) -> list[dict] | None:
    """Build and store the transcript; None when there is nothing to transcribe.

    Foundation stub — the `live` slice implements it.
    """
    return None
