"""Pre-synthesised question audio (SOW-09 D17, SOW-08 §3, task 3.14).

An AI-led session reads HR's questions word for word, so their audio is made
before the session: when the session is approved, every question its
structure references is spoken once by ai-services (the worker's own voice)
and stored in S3. The snapshot taken at start carries each question's audio
key; the worker plays that file and only falls back to live TTS when it
cannot fetch it.

- Cache keys are content-addressed (voice + text), so a question shared by
  many sessions is synthesised once and a voice change makes new files.
- Each missing item is retried with backoff (0.5 s → 30 s) within the job's
  budget (``tts_presynth_budget_s``); progress is written as it goes.
- ``session.audio.status``: pending → ready, or failed when the budget ran
  out. A session is not started while its audio is not ready, unless HR
  forces it (``audio.forced``); HR can also run the job again.
"""

import asyncio
import hashlib
import logging
import uuid

import httpx
from botocore.exceptions import ClientError
from sqlalchemy.orm.attributes import flag_modified

from app.common.enums import SessionMode
from app.common.language import normalize_language
from app.config import settings
from app.databases.minio_client import get_minio
from app.databases.session import SessionLocal
from app.models.interview import Interview
from app.services import bank_service, case_sources
from app.services.session_service import resolve_interview

logger = logging.getLogger(__name__)

PREFIX = "tts/"
VOICE_KINDS = frozenset({"intro", "qa", "behavioral", "closing"})  # phases read aloud
BACKOFF_S: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 30.0)

_tasks: set[asyncio.Task] = set()  # strong refs (the loop keeps weak ones)
_running: dict[str, asyncio.Task] = {}  # one job per session at a time


# ----- what a session reads aloud ----------------------------------------------


def needs_audio(interview: Interview) -> bool:
    """An AI-led session whose structure has a voice phase with a question set."""
    target = interview.active_session
    if target.mode != SessionMode.AI_LED or not target.structure:
        return False
    return any(
        p.get("kind") in VOICE_KINDS and _spoken_set(p)
        for p in target.structure.get("phases") or []
    )


def _spoken_set(phase: dict) -> bool:
    refs = phase.get("refs") or {}
    return bool(refs.get("question_set")) or refs.get("from_case") == case_sources.PLAN_QUESTIONS


async def question_texts(db, interview: Interview) -> list[str]:  # db: AsyncSession
    """Every question text of the session's voice phases, in reading order, without repeats."""
    texts: list[str] = []
    for phase in (interview.active_session.structure or {}).get("phases") or []:
        if phase.get("kind") not in VOICE_KINDS or not _spoken_set(phase):
            continue
        ref = (phase.get("refs") or {}).get("question_set")
        if ref:
            item = await bank_service.resolve_ref(db, "question-sets", ref)
        else:  # the case's own plan questions (task 3.17a)
            item = case_sources.resolve(interview, phase).get("question_set")
        for q in (item or {}).get("questions") or []:
            text = (q.get("text") or "").strip()
            if text and text not in texts:
                texts.append(text)
    return texts


def digest(voice: str, text: str) -> str:
    return hashlib.sha256(f"{voice}\n{text.strip()}".encode()).hexdigest()[:40]


def key_for(language: str, voice: str, text: str) -> str:
    return f"{PREFIX}{language}/{digest(voice, text)}.wav"


def is_audio_key(key: str) -> bool:
    """Only cache files may be read through the worker's audio route."""
    rest = key.removeprefix(PREFIX)
    parts = rest.split("/")
    return (key.startswith(PREFIX) and len(parts) == 2 and parts[0] in ("en", "vi")
            and parts[1].endswith(".wav") and parts[1][:-4].isalnum())


def audio_key_for(audio: dict | None, text: str) -> str | None:
    """The cached file of ``text`` for a session's ``audio`` state, if it was made."""
    if not audio or not audio.get("voice"):
        return None
    return (audio.get("keys") or {}).get(digest(audio["voice"], text))


def mark_pending(interview: Interview) -> None:
    """Set before the job starts (same transaction as the approve), so no join slips in."""
    interview.active_session.audio = {
        "status": "pending", "done": 0, "total": None, "keys": {}, "forced": False, "error": None,
    }


def ready(interview: Interview) -> bool:
    """May the session start? True when it reads nothing, its audio is ready, or HR forced it."""
    audio = interview.active_session.audio
    if audio is None:
        return True
    return audio.get("status") == "ready" or bool(audio.get("forced"))


# ----- seams (ai-services and S3) ------------------------------------------------


async def _voice(language: str) -> str:
    async with httpx.AsyncClient(timeout=settings.tts_request_timeout) as client:
        resp = await client.get(f"{settings.tts_url}/voice", params={"language": language})
        resp.raise_for_status()
        return resp.json()["voice"]


async def _synthesize(text: str, language: str) -> bytes:
    async with httpx.AsyncClient(timeout=settings.tts_request_timeout) as client:
        resp = await client.post(f"{settings.tts_url}/speech",
                                 json={"text": text, "language": language})
        resp.raise_for_status()
        return resp.content


async def _exists(key: str) -> bool:
    def head() -> bool:
        try:
            get_minio().head_object(Bucket=settings.minio_bucket_recordings, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return False
            raise
        return True
    return await asyncio.to_thread(head)


async def _put(key: str, data: bytes) -> None:
    await asyncio.to_thread(
        lambda: get_minio().put_object(Bucket=settings.minio_bucket_recordings, Key=key,
                                       Body=data, ContentType="audio/wav"))


async def read(key: str) -> bytes:
    """One cached file (the worker plays it); raises when it is missing."""
    def get() -> bytes:
        obj = get_minio().get_object(Bucket=settings.minio_bucket_recordings, Key=key)
        return obj["Body"].read()
    return await asyncio.to_thread(get)


# ----- the job -------------------------------------------------------------------


def start(session_id: uuid.UUID) -> asyncio.Task | None:
    """Run the job for one session in the background (a running one is not doubled)."""
    sid = str(session_id)
    running = _running.get(sid)
    if running is not None and not running.done():
        return running
    task = asyncio.create_task(presynthesize(session_id))
    _tasks.add(task)
    _running[sid] = task

    def _done(t: asyncio.Task) -> None:
        _tasks.discard(t)
        if _running.get(sid) is t:
            del _running[sid]

    task.add_done_callback(_done)
    return task


async def presynthesize(session_id: uuid.UUID) -> None:
    """Make every missing file of one session; never raises (the state says how it went)."""
    try:
        await _run(session_id)
    except Exception:  # recorded on the session, never fatal
        logger.exception("tts pre-synthesis crashed for session %s", session_id)
        await _save(session_id, status="failed", error="internal error")


async def _run(session_id: uuid.UUID) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settings.tts_presynth_budget_s
    async with SessionLocal() as db:
        interview = await resolve_interview(db, session_id)
        if interview is None or not needs_audio(interview):
            return
        language = normalize_language(interview.language)
        texts = await question_texts(db, interview)
        forced = bool((interview.active_session.audio or {}).get("forced"))
    voice = await _retry(lambda: _voice(language), deadline, "voice")
    if voice is None:
        await _save(session_id, status="failed", language=language, total=len(texts), done=0,
                    keys={}, forced=forced, error="the TTS service is unreachable")
        return
    keys: dict[str, str] = {}
    state = {"status": "pending", "voice": voice, "language": language, "total": len(texts),
             "done": 0, "keys": keys, "forced": forced, "error": None}
    await _save(session_id, **state)
    for text in texts:
        key = key_for(language, voice, text)
        made = await _retry(lambda k=key, t=text: _make(k, t, language), deadline, "item")
        if made is None:
            state.update(status="failed", error="the TTS service kept failing")
            await _save(session_id, **state)
            return
        keys[digest(voice, text)] = key
        state["done"] += 1
        await _save(session_id, **state)
    state["status"] = "ready"
    await _save(session_id, **state)
    logger.info("tts pre-synthesis ready for session %s (%d questions)", session_id, len(texts))


async def _make(key: str, text: str, language: str) -> bool:
    if not await _exists(key):
        await _put(key, await _synthesize(text, language))
    return True


async def _retry(call, deadline: float, what: str):  # call: a coroutine factory
    """``await call()`` with backoff until it succeeds or the budget runs out (None)."""
    loop = asyncio.get_running_loop()
    attempt = 0
    while True:
        try:
            return await call()
        except Exception as exc:  # noqa: BLE001 - retried, then reported on the session
            delay = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
            if loop.time() + delay > deadline:
                logger.warning("tts pre-synthesis %s gave up: %s", what, str(exc)[:160])
                return None
            logger.info("tts pre-synthesis %s failed (attempt %d), retrying: %s",
                        what, attempt + 1, str(exc)[:160])
            await asyncio.sleep(delay)
            attempt += 1


async def _save(session_id: uuid.UUID, **audio) -> None:
    async with SessionLocal() as db:
        interview = await resolve_interview(db, session_id)
        if interview is None:
            return
        target = interview.active_session
        merged = {**(target.audio or {}), **audio}
        merged["forced"] = bool((target.audio or {}).get("forced")) or bool(audio.get("forced"))
        target.audio = merged
        flag_modified(target, "audio")
        await db.commit()
