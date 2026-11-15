"""Fill lost answer transcripts from the session recording (SOW-08 §3, task 3.15).

An answer saved with ``transcript_status=pending_offline`` lost (part of) its
live transcript: STT gave up while the candidate spoke. Once the recording is
stored, its range — from the answer start (or the end of the question) to the
answer end, in seconds from ``recording_started_at`` — is cut out and
transcribed by ai-services with the interview's Whisper; the answer becomes
``done``. Without a recording or its start time the answers stay pending.
"""

import asyncio
import json
import logging
import uuid

import httpx
from sqlalchemy import select

from app.common.language import normalize_language
from app.config import settings
from app.databases.minio_client import get_minio
from app.databases.session import SessionLocal
from app.models.answer import Answer
from app.services.session_service import resolve_interview

logger = logging.getLogger(__name__)

PAD_S = 0.5  # keep the last word whole
ATTEMPTS_BACKOFF_S: tuple[float, ...] = (2.0, 10.0)  # a failing call is tried 3 times in all

_tasks: set[asyncio.Task] = set()
_running: dict[str, asyncio.Task] = {}


def start(session_id: uuid.UUID) -> asyncio.Task:
    """Run the job for one session in the background (a running one is not doubled)."""
    sid = str(session_id)
    running = _running.get(sid)
    if running is not None and not running.done():
        return running
    task = asyncio.create_task(transcribe_pending(session_id))
    _tasks.add(task)
    _running[sid] = task

    def _done(t: asyncio.Task) -> None:
        _tasks.discard(t)
        if _running.get(sid) is t:
            del _running[sid]

    task.add_done_callback(_done)
    return task


def range_of(answer: Answer, t0: float) -> tuple[float, float]:
    """(start, end) of an answer in seconds from the recording start."""
    begin = answer.t_answer_start or answer.t_question_end or answer.t_question_start
    return max(0.0, begin - t0), max(0.0, answer.t_answer_end - t0) + PAD_S


async def transcribe_pending(session_id: uuid.UUID) -> int:
    """Transcribe the session's pending answers; the number filled. Never raises."""
    try:
        return await _run(session_id)
    except Exception:  # the answers stay pending; logged for the team
        logger.exception("batch stt failed for session %s", session_id)
        return 0


async def _run(session_id: uuid.UUID) -> int:
    async with SessionLocal() as db:
        interview = await resolve_interview(db, session_id)
        if interview is None:
            return 0
        target = interview.active_session
        pending = (await db.scalars(select(Answer).where(
            Answer.session_id == target.id, Answer.transcript_status == "pending_offline",
        ))).all()
        if not pending:
            return 0
        if not target.recording_url or target.recording_started_at is None:
            logger.warning("batch stt: session %s has %d pending answers but no timed recording",
                           target.id, len(pending))
            return 0
        t0 = target.recording_started_at
        ranges = []
        for a in pending:
            start, end = range_of(a, t0)
            if end > start:
                ranges.append({"id": str(a.id), "start": start, "end": end})
        key, language = target.recording_url, normalize_language(interview.language)
    if not ranges:
        return 0
    recording = await _read(key)
    result = await _with_retries(lambda: _transcribe(recording, key, ranges, language))
    if result is None:
        return 0
    texts: dict = result.get("texts") or {}
    async with SessionLocal() as db:
        filled = 0
        for rid, text in texts.items():
            answer = await db.get(Answer, uuid.UUID(rid))
            if answer is None or answer.transcript_status != "pending_offline":
                continue
            live = (answer.transcript or "").strip()
            # what live STT kept stays; the recording's words are the full answer
            answer.transcript = text or live
            answer.transcript_status = "done"
            filled += 1
        await db.commit()
    logger.info("batch stt: %d answers filled for session %s (%d failed)",
                filled, session_id, len(result.get("failed") or []))
    return filled


async def _read(key: str) -> bytes:
    def get() -> bytes:
        obj = get_minio().get_object(Bucket=settings.minio_bucket_recordings, Key=key)
        return obj["Body"].read()
    return await asyncio.to_thread(get)


async def _transcribe(recording: bytes, key: str, ranges: list[dict], language: str) -> dict:
    name = key.rsplit("/", 1)[-1] or "recording.webm"
    async with httpx.AsyncClient(timeout=settings.stt_batch_timeout) as client:
        resp = await client.post(
            settings.stt_ranges_url,
            files={"file": (name, recording, "application/octet-stream")},
            data={"ranges": json.dumps(ranges), "language": language},
        )
        resp.raise_for_status()
        return resp.json()


async def _with_retries(call):  # call: a coroutine factory
    for delay in (*ATTEMPTS_BACKOFF_S, None):
        try:
            return await call()
        except Exception as exc:  # noqa: BLE001 - retried, then the answers stay pending
            if delay is None:
                logger.warning("batch stt gave up: %s", str(exc)[:160])
                return None
            logger.info("batch stt failed, retrying in %.0f s: %s", delay, str(exc)[:160])
            await asyncio.sleep(delay)
    return None
