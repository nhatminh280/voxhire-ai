"""What runs after a session ends (SOW-13 §5.5).

Owned by the `ai` slice: (human-led: ``transcript_service.build``) →
evaluation by ai-services ``/api/v1/reports/session`` → ``report`` v2 →
``COMPLETED``. Called by ``_end_session`` and by the OA submit.
"""

from __future__ import annotations

import uuid


async def run(session_id: uuid.UUID) -> None:
    """Finish one ended session in the background.

    Foundation stub — the `ai` slice implements it.
    """
