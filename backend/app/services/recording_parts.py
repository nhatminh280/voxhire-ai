"""Recording parts of a session (SOW-13 P6, §5.3).

One part per recorder start (``session_recordings``). A session recorded by
the older single-file recorder has no parts, only
``interview_sessions.recording_url`` + ``recording_started_at``; it is
listed as one ``legacy`` video part so the overview and the jump links work
for it too.

Write side (the recording chunk / upload routes): ``open_part`` creates the
row on a part's first chunk or upload, with ``started_at`` on the server
clock; ``mark_ready`` records the stored object; ``close_idle`` stores what
the chunks of a dead page hold (crash, reload: its final upload never came).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.recording import SessionRecording
from app.models.session import InterviewSession
from app.services import recording_service
from app.services.recording_service import presigned_recording_url

logger = logging.getLogger(__name__)

# A part still recording with no chunk for this long belongs to a page that
# died: a live recorder sends a chunk every 30 s (60 s in a throttled
# background tab).
IDLE_S = 120.0
_CONTENT_TYPE = {"video": "video/webm", "audio": "audio/webm"}


class PartConflict(Exception):
    """The recording id belongs to another session."""


def content_type(kind: str) -> str:
    """The default content type of a part's file (when the upload names none)."""
    return _CONTENT_TYPE.get(kind, "video/webm")


def server_start(
    started_at: float | None, client_now: float | None, *, now: float | None = None
) -> float:
    """A recorder's start (browser clock, epoch s) on the server clock.

    Shifted by the skew ``server now - client_now``; the server's now when
    the browser sent no start.
    """
    now = time.time() if now is None else now
    if started_at is None:
        return now
    if client_now is None:
        return started_at
    return started_at + (now - client_now)


async def open_part(
    db: AsyncSession,
    target: InterviewSession,
    recording_id: uuid.UUID,
    *,
    kind: str,
    speaker: str,
    identity: str | None = None,
    display_name: str | None = None,
    started_at: float | None = None,
    client_now: float | None = None,
) -> SessionRecording:
    """The part ``recording_id`` of ``target``, created on its first chunk or upload.

    The first call decides kind, speaker, names and ``started_at``; later
    calls return the row as it is. Raises ``PartConflict`` when the id is
    another session's part.
    """
    rec = await db.get(SessionRecording, recording_id)
    if rec is not None:
        if rec.session_id != target.id:
            raise PartConflict(str(recording_id))
        return rec
    rec = SessionRecording(
        id=recording_id,
        session_id=target.id,
        kind=kind,
        speaker=speaker,
        identity=identity,
        display_name=display_name,
        started_at=server_start(started_at, client_now),
        status="recording",
    )
    db.add(rec)
    await db.flush()
    return rec


def mark_ready(
    target: InterviewSession,
    rec: SessionRecording,
    *,
    key: str,
    size: int,
    ended_at: float,
) -> bool:
    """Record that the part is stored at ``key``.

    The first stored candidate video part is also the session's single
    recording for older consumers (``recording_url`` + ``recording_started_at``
    — set together so they describe the same file). True when it became it.
    """
    rec.key = key
    rec.status = "ready"
    rec.size_bytes = size
    rec.ended_at = ended_at if rec.started_at is None else max(ended_at, rec.started_at)
    if rec.kind == "video" and rec.speaker == "candidate" and not target.recording_url:
        target.recording_url = key
        target.recording_started_at = rec.started_at
        return True
    return False


async def close_idle(
    db: AsyncSession,
    target: InterviewSession,
    *,
    exclude: uuid.UUID | None = None,
    now: float | None = None,
) -> list[SessionRecording]:
    """Store the parts of pages that died (no commit); the parts it stored.

    A part still ``recording`` whose last chunk is older than ``IDLE_S`` is
    uploaded as its chunks hold it (``ended_at`` = the last chunk); one with
    no chunk at all is ``failed``. Best effort: a part that cannot be stored
    now stays as it is.
    """
    now = time.time() if now is None else now
    rows = (await db.scalars(
        select(SessionRecording).where(
            SessionRecording.session_id == target.id,
            SessionRecording.status == "recording",
        )
    )).all()
    stored: list[SessionRecording] = []
    for rec in rows:
        if rec.id == exclude:
            continue
        last_chunk = recording_service.part_chunk_mtime(rec.id)
        if last_chunk is None:
            if rec.started_at is not None and now - rec.started_at > IDLE_S:
                rec.status = "failed"
            continue
        if now - last_chunk < IDLE_S:
            continue
        try:
            key, size = await asyncio.to_thread(
                recording_service.store_part, target.id, rec.id, None, 0,
                content_type(rec.kind),
            )
        except ValueError:  # only an empty chunk file: nothing was recorded
            rec.status = "failed"
            continue
        except Exception:  # tried again on the next upload
            logger.warning("could not store the idle part %s", rec.id, exc_info=True)
            continue
        mark_ready(target, rec, key=key, size=size, ended_at=last_chunk)
        stored.append(rec)
    return stored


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
