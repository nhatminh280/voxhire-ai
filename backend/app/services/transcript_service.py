"""Speaker-labelled transcript of a human-led session (SOW-13 §5.4).

Owned by the `live` slice. During the call every participant's browser
records its own microphone (one ``session_recordings`` row of kind
``audio`` per recorder start, with the server-clock ``started_at``). After
the call each ready part is transcribed by ai-services
``/api/v1/stt/segments`` — segments in seconds from the part's start,
stored on the part — and every part's segments are merged on the server
clock into ``interview_sessions.transcript``::

    [{speaker, name, t, start_s, end_s, text}]

``t`` is the line's start in epoch seconds; ``start_s`` / ``end_s`` are
seconds from the start of the earliest part. The call ends before the last
uploads land, so the build first waits (up to ``WAIT_FOR_UPLOADS_S``) while
a part is still ``recording``.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid

import httpx
from sqlalchemy import select

from app.common.language import normalize_language
from app.config import settings
from app.databases.minio_client import get_minio
from app.databases.session import SessionLocal
from app.models.recording import SessionRecording
from app.models.session import InterviewSession
from app.services.session_service import resolve_interview

logger = logging.getLogger(__name__)

SEGMENTS_ENDPOINT = "/api/v1/stt/segments"
WAIT_FOR_UPLOADS_S = 180.0  # the browsers' last uploads after control:end
POLL_S = 5.0
ATTEMPTS_BACKOFF_S: tuple[float, ...] = (2.0, 10.0)  # 3 tries per part in all

_sleep = asyncio.sleep  # test seam


async def build(session_id: uuid.UUID) -> list[dict] | None:
    """Build and store the transcript; None when there is nothing to transcribe.

    Transcribes every ready audio part that has no segments yet (a re-run
    reuses the stored ones), merges them all and stores the result on the
    session. A part whose transcription keeps failing is left out. Never
    raises: a failure is logged and gives None.
    """
    try:
        return await _build(session_id)
    except Exception:  # the report is made without a transcript
        logger.exception("transcript build failed for session %s", session_id)
        return None


async def _build(session_id: uuid.UUID) -> list[dict] | None:
    async with SessionLocal() as db:
        interview = await resolve_interview(db, session_id)
        if interview is None:
            return None
        target_id = interview.active_session.id
        language = normalize_language(interview.language)
        candidate_name = interview.candidate_name
    parts = [p for p in await _wait_for_uploads(target_id) if p["status"] == "ready" and p["key"]]
    if not parts:
        return None
    for part in parts:
        if part["segments"] is not None:
            continue
        segments = await _segments_of(part, language)
        if segments is None:
            continue
        part["segments"] = segments
        await _store_segments(part["id"], segments)
    if all(p["segments"] is None for p in parts):
        return None  # nothing could be transcribed: keep what the session has
    # Every ready part counts for the time origin, transcribed or not, so
    # start_s stays the same when a re-run fills a part that failed before.
    lines = merge(parts, candidate_name=candidate_name)
    async with SessionLocal() as db:
        target = await db.get(InterviewSession, target_id)
        target.transcript = lines
        await db.commit()
    logger.info("transcript of session %s: %d lines from %d parts",
                target_id, len(lines), len(parts))
    return lines


def merge(parts: list[dict], *, candidate_name: str | None = None) -> list[dict]:
    """Every part's segments on the server clock, in time order.

    ``parts``: ``{speaker, display_name, started_at, segments}`` dicts, the
    segments in seconds from the part's start. Parts without a start time
    and empty texts are skipped.
    """
    timed = [p for p in parts if p.get("started_at") is not None]
    if not timed:
        return []
    t0 = min(float(p["started_at"]) for p in timed)
    lines = []
    for part in timed:
        began = float(part["started_at"])
        name = _speaker_name(part, candidate_name)
        for seg in part.get("segments") or []:
            text = str(seg.get("text") or "").strip()
            if not text:
                continue
            start = max(0.0, float(seg.get("start") or 0.0))
            end = max(start, float(seg.get("end") or start))
            lines.append({
                "speaker": part["speaker"],
                "name": name,
                "t": round(began + start, 3),
                "start_s": round(began + start - t0, 2),
                "end_s": round(began + end - t0, 2),
                "text": text,
            })
    lines.sort(key=lambda line: (line["t"], line["speaker"]))
    return lines


def _speaker_name(part: dict, candidate_name: str | None) -> str:
    if part.get("display_name"):
        return str(part["display_name"])
    if part.get("speaker") == "candidate":
        return candidate_name or "Candidate"
    return "Interviewer"


def _part(row: SessionRecording) -> dict:
    started = row.started_at
    if started is None and row.created_at is not None:
        started = row.created_at.timestamp()
    return {
        "id": row.id,
        "speaker": row.speaker,
        "display_name": row.display_name,
        "key": row.key,
        "status": row.status,
        "started_at": started,
        "segments": row.segments,
    }


async def _audio_parts(session_id: uuid.UUID) -> list[dict]:
    async with SessionLocal() as db:
        rows = (await db.scalars(
            select(SessionRecording)
            .where(SessionRecording.session_id == session_id, SessionRecording.kind == "audio")
            .order_by(SessionRecording.started_at.nulls_last(), SessionRecording.created_at)
        )).all()
        return [_part(r) for r in rows]


async def _wait_for_uploads(session_id: uuid.UUID) -> list[dict]:
    """The session's audio parts once none is still recording (or the wait is over)."""
    deadline = time.monotonic() + WAIT_FOR_UPLOADS_S
    while True:
        parts = await _audio_parts(session_id)
        recording = [p for p in parts if p["status"] == "recording"]
        if not recording:
            return parts
        if time.monotonic() >= deadline:
            logger.warning("transcript of session %s: %d audio parts never finished uploading",
                           session_id, len(recording))
            return parts
        await _sleep(POLL_S)


async def _segments_of(part: dict, language: str) -> list[dict] | None:
    """The part's STT segments, or None when it cannot be read or transcribed."""
    for delay in (*ATTEMPTS_BACKOFF_S, None):
        try:
            audio = await _read(part["key"])
            return await _transcribe(audio, part["key"], language)
        except Exception as exc:  # noqa: BLE001 - retried, then the part is left out
            if delay is None:
                logger.warning("transcript: part %s left out: %s", part["id"], str(exc)[:160])
                return None
            logger.info("transcript: part %s failed, retrying in %.0f s: %s",
                        part["id"], delay, str(exc)[:160])
            await _sleep(delay)
    return None


async def _store_segments(part_id: uuid.UUID, segments: list[dict]) -> None:
    async with SessionLocal() as db:
        row = await db.get(SessionRecording, part_id)
        if row is not None:
            row.segments = segments
            await db.commit()


def _segments_url() -> str:
    return f"{settings.ai_service_url.rstrip('/')}{SEGMENTS_ENDPOINT}"


async def _read(key: str) -> bytes:
    def get() -> bytes:
        obj = get_minio().get_object(Bucket=settings.minio_bucket_recordings, Key=key)
        return obj["Body"].read()
    return await asyncio.to_thread(get)


async def _transcribe(audio: bytes, key: str, language: str) -> list[dict]:
    """ai-services ``POST /api/v1/stt/segments`` → ``[{start, end, text}]``."""
    name = key.rsplit("/", 1)[-1] or "audio.webm"
    headers = (
        {"X-Service-Key": settings.internal_service_key}
        if settings.internal_service_key else None
    )
    async with httpx.AsyncClient(timeout=settings.stt_batch_timeout) as client:
        resp = await client.post(
            _segments_url(),
            files={"file": (name, audio, "application/octet-stream")},
            data={"language": language},
            headers=headers,
        )
        resp.raise_for_status()
        body = resp.json()
    return [
        {"start": float(s.get("start") or 0.0), "end": float(s.get("end") or 0.0),
         "text": str(s.get("text") or "")}
        for s in body.get("segments") or []
        if isinstance(s, dict)
    ]
