"""Integrity evidence and recordings of a session (SOW-13 §5.3).

- ``POST /sessions/{sid}/integrity-events/{eid}/frames`` — the candidate's
  browser attaches the camera frames around a look-away / extra face /
  phone moment (7 frames at 1 s spacing over [start − 3 s, start + 3 s]);
- ``GET /sessions/{sid}/integrity`` — counts + the timeline placed on the
  candidate's video (seek = start − 5 s), for HR and the interviewer;
- ``GET /sessions/{sid}/recordings`` — the session's recording parts (HR).

The events themselves are written by ``POST …/proctor-event`` and the parts
by the recording chunk / upload routes (``session.py``).
"""

import asyncio
import json
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CANDIDATE_OR_STAFF, INTERVIEWER_OR_STAFF, STAFF_ONLY
from app.api.interviews._shared import _get_or_404
from app.databases.session import get_session
from app.models.integrity import IntegrityEvent
from app.services import integrity_service, recording_parts, recording_service

router = APIRouter(tags=["integrity"])

Db = Annotated[AsyncSession, Depends(get_session)]

MAX_FRAMES = 8
MAX_FRAME_BYTES = 300 * 1024
# Sniffed from the bytes (the multipart content type is the browser's word).
_IMAGE_TYPES = (
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
)


def _image_type(data: bytes) -> tuple[str, str] | None:
    """``(content type, extension)`` of a JPEG / PNG / WebP image, else None."""
    for magic, content_type, ext in _IMAGE_TYPES:
        if data.startswith(magic):
            return content_type, ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None


def _offsets(raw: str, n: int) -> list[int]:
    """The frames' offsets from the event start (ms): a JSON list, one per frame."""
    try:
        values = json.loads(raw)
    except ValueError:
        values = None
    if (
        not isinstance(values, list)
        or len(values) != n
        or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values)
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="offsets must be a JSON list of numbers, one per frame",
        )
    return [round(v) for v in values]


async def _read_image(upload: UploadFile) -> tuple[bytes, str, str]:
    """``(bytes, content type, extension)``; 413 / 415 for a frame that is not one."""
    data = await upload.read(MAX_FRAME_BYTES + 1)
    if len(data) > MAX_FRAME_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"A frame is larger than {MAX_FRAME_BYTES // 1024} KB",
        )
    kind = _image_type(data)
    if kind is None:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Frames must be JPEG, PNG or WebP images",
        )
    return data, *kind


@router.post(
    "/sessions/{interview_id}/integrity-events/{event_id}/frames",
    dependencies=[CANDIDATE_OR_STAFF],
    summary="Attach the camera frames around one integrity event",
)
async def upload_integrity_frames(
    interview_id: UUID,
    event_id: UUID,
    frames: Annotated[
        list[UploadFile], File(description="≤ 8 JPEG / PNG / WebP images, ≤ 300 KB each")
    ],
    offsets: Annotated[
        str, Form(description="JSON list: each frame's offset from the event start (ms)")
    ],
    session: Db,
) -> dict:
    """Store the frames in the recordings bucket (``{sid}/integrity/{eid}/{i}.jpg``).

    A resend replaces the event's frames. 404 when the event is not this
    session's.
    """
    interview = await _get_or_404(session, interview_id)
    target = interview.active_session
    event = await session.get(IntegrityEvent, event_id)
    if event is None or event.session_id != target.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    if not 1 <= len(frames) <= MAX_FRAMES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Send 1 to {MAX_FRAMES} frames",
        )
    at = _offsets(offsets, len(frames))
    images = [await _read_image(upload) for upload in frames]

    stored = []
    try:
        for i, ((data, content_type, ext), offset_ms) in enumerate(zip(images, at, strict=True)):
            key = f"{target.id}/integrity/{event.id}/{i}.{ext}"
            await asyncio.to_thread(recording_service.put_bytes, key, data, content_type)
            stored.append({"key": key, "offset_ms": offset_ms})
    except RuntimeError as exc:  # storage not initialised
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Recording storage unavailable: {exc}",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to store the frames: {exc}",
        ) from exc
    event.frames = stored
    await session.commit()
    return {"ok": True, "event_id": str(event.id), "frames": stored}


@router.get(
    "/sessions/{interview_id}/integrity",
    dependencies=[INTERVIEWER_OR_STAFF],
    summary="The session's integrity summary and timeline (jump links into the video)",
)
async def get_integrity(interview_id: UUID, session: Db) -> dict:
    """``{total, counts, unsupported, devices, events: [...]}`` (SOW-13 §5.3).

    Each event is placed on the stored candidate video part that covers it
    (``recording_id`` + ``seek_s`` = start − 5 s); its frames carry
    presigned URLs.
    """
    interview = await _get_or_404(session, interview_id)
    target = interview.active_session
    parts = await recording_parts.list_parts(session, target.id, presign_urls=False)
    stored = [p for p in parts if p.get("status") == "ready"]
    summary = await integrity_service.summary(session, target.id)
    events = await integrity_service.events(
        session, target.id, parts=stored, presign=recording_parts.presign
    )
    return {**summary, "events": events}


@router.get(
    "/sessions/{interview_id}/recordings",
    dependencies=[STAFF_ONLY],
    summary="The session's recording parts (presigned URLs for the stored ones)",
)
async def list_recordings(interview_id: UUID, session: Db) -> list[dict]:
    """``[{id, kind, speaker, display_name, url, started_at, ended_at, duration_s, status, …}]``."""
    interview = await _get_or_404(session, interview_id)
    return await recording_parts.list_parts(session, interview.active_session.id)
