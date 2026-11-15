"""Recording parts of a session — the read side (SOW-13 P6, §5.3).

One part per recorder start (``session_recordings``; the `integrity` slice
owns the writes). A session recorded by the older single-file recorder has
no parts, only ``interview_sessions.recording_url`` +
``recording_started_at``; it is listed as one ``legacy`` video part so the
overview and the jump links work for it too.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.recording import SessionRecording
from app.models.session import InterviewSession
from app.services.recording_service import presigned_recording_url

logger = logging.getLogger(__name__)


def presign(key: str | None) -> str | None:
    """A browser-playable URL for an object in the recordings bucket, or None."""
    if not key:
        return None
    try:
        return presigned_recording_url(key)
    except Exception:  # storage down: the page shows "unavailable"
        logger.warning("could not presign %s", key, exc_info=True)
        return None


def _row(rec: SessionRecording, *, with_url: bool) -> dict:
    duration = (
        round(rec.ended_at - rec.started_at, 1)
        if rec.ended_at is not None and rec.started_at is not None else None
    )
    return {
        "id": str(rec.id),
        "kind": rec.kind,
        "speaker": rec.speaker,
        "identity": rec.identity,
        "display_name": rec.display_name,
        "key": rec.key,
        "started_at": rec.started_at,
        "ended_at": rec.ended_at,
        "duration_s": duration,
        "status": rec.status,
        "url": presign(rec.key) if with_url and rec.status == "ready" else None,
    }


async def list_parts(
    db: AsyncSession, session_id: uuid.UUID, *, presign_urls: bool = True
) -> list[dict]:
    """Every part of the session, oldest first (see the module docstring)."""
    rows = (await db.scalars(
        select(SessionRecording)
        .where(SessionRecording.session_id == session_id)
        .order_by(SessionRecording.started_at.nulls_last(), SessionRecording.created_at)
    )).all()
    parts = [_row(r, with_url=presign_urls) for r in rows]
    if parts:
        return parts
    sess = await db.get(InterviewSession, session_id)
    if sess is None or not sess.recording_url:
        return []
    return [{
        "id": "legacy",
        "kind": "video",
        "speaker": "candidate",
        "identity": None,
        "display_name": None,
        "key": sess.recording_url,
        "started_at": sess.recording_started_at,
        "ended_at": None,
        "duration_s": None,
        "status": "ready",
        "url": presign(sess.recording_url) if presign_urls else None,
    }]
