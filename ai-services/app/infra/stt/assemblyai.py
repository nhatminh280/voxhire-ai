"""AssemblyAI batch STT for the post-session report: upload, create a transcript, poll, read the text, delete it.

One kept-alive ``httpx.AsyncClient``; failures surface as ``ReportSttError`` with a short code (never the response
body, which can hold the candidate's words).

AssemblyAI only deletes a transcript once it is final (``completed`` / ``error``): a ``DELETE`` while it is queued or
processing answers 400 and deletes nothing. So a request that stops before that (cancelled by the drain or ``aclose``,
its poll timed out or failed) hands its id to a **cleanup**: its own task (the request's cancellation does not reach
it) that polls until the transcript is final, then deletes it, and sends nothing else; bounded by ``CLEANUP_MAX_S``.
Every id created and not deleted yet stays recorded (``undeleted``): what is left when the worker stops goes to the
pending-delete file (``pending_deletes.py``), swept by a later session.
"""
import asyncio
import logging
import time
from collections.abc import Callable

import httpx

from app.infra.stt.pending_deletes import TRANSCRIPT_ID

logger = logging.getLogger(__name__)

SPEECH_MODELS = ["assemblyai-stt-3-7", "universal-2"]
MAX_KEYTERMS = 200
FINAL_STATUSES = ("completed", "error")
# Claude chọn: a cleanup polls at most this long for the transcript to become final. AssemblyAI answers a short turn
# in 4,4–8,8 s (opus, 23 câu: p50 5,6 s, max 7,8 s), a 90 s turn in a few times that; still not final 30 s after the
# hand-off (on top of the request's own 60 s for a timed-out one) means a job stuck on their side: the id stays recorded
# for the pending-delete file rather than one GET a second for ever. At a leave the shutdown window is shorter anyway.
CLEANUP_MAX_S = 30.0
_GONE = ("http_400", "http_404")  # a GET answering this: AssemblyAI no longer has the id


class ReportSttError(Exception):
    """A report transcription failed; ``code`` is ``http_<status>``, ``rate_limited``, ``timeout`` or ``error``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class AssemblyAIClient:
    """Transcribes one turn's audio bytes (ogg/opus or wav) with the session vocabulary as keyterms."""

    def __init__(self, api_key: str, *, base_url: str = "https://api.assemblyai.com", poll_s: float = 1.0,
                 timeout_s: float = 60.0, cleanup_max_s: float = CLEANUP_MAX_S,
                 clock: Callable[[], float] = time.monotonic,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._poll_s, self._timeout_s, self._cleanup_max_s = poll_s, timeout_s, cleanup_max_s
        self._clock = clock  # the cleanups' bound
        self._http = httpx.AsyncClient(base_url=base_url, headers={"authorization": api_key}, timeout=timeout_s,
                                       transport=transport)
        self._live: set[str] = set()  # transcripts created on AssemblyAI and not deleted yet
        self._cleanups: set[asyncio.Task] = set()
        self._stopped = False  # ``stop`` ran: no new cleanup, the ids left are the caller's to save

    async def transcribe(self, audio: bytes, keyterms: list[str], language: str = "vi") -> str:
        """The transcript text of ``audio``; the transcript is deleted from AssemblyAI once read (best effort). Stopped
        before the transcript is final (cancelled, timed out, a poll failed), its id goes to a cleanup."""
        transcript_id: str | None = None
        final = False
        try:
            up = await self._send("POST", "/v2/upload", content=audio,
                                  headers={"content-type": "application/octet-stream"})
            body: dict = {"audio_url": up["upload_url"], "language_code": language, "speech_models": SPEECH_MODELS}
            if keyterms:
                body["keyterms_prompt"] = list(keyterms)[:MAX_KEYTERMS]
            transcript_id = self._record(await self._create(body))
            deadline = time.monotonic() + self._timeout_s
            while True:
                job = await self._send("GET", f"/v2/transcript/{transcript_id}")
                final = job["status"] in FINAL_STATUSES
                if job["status"] == "completed":
                    return (job.get("text") or "").strip()
                if job["status"] == "error":
                    raise ReportSttError("error")
                if time.monotonic() >= deadline:
                    raise ReportSttError("timeout")
                await asyncio.sleep(self._poll_s)
        except (KeyError, TypeError):  # a reply without the fields we read
            raise ReportSttError("error") from None
        finally:
            if transcript_id is not None:
                if not final:
                    self._hand_off(transcript_id)
                else:
                    try:
                        await self.delete(transcript_id)  # refused: the id stays recorded
                    except asyncio.CancelledError:
                        self._hand_off(transcript_id)
                        raise

    async def delete(self, transcript_id: str) -> bool:
        """DELETE one transcript: True once AssemblyAI no longer holds it (a 2xx; a 400/404 only when a GET says the id
        is gone, since a 400 also answers one still queued or processing). Never raises but on cancel."""
        try:
            resp = await self._http.delete(f"/v2/transcript/{transcript_id}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - best effort, the id stays recorded
            logger.warning("assemblyai delete failed: %s", type(exc).__name__)
            return False
        if resp.status_code < 400 or (resp.status_code in (400, 404) and await self._gone(transcript_id)):
            self._live.discard(transcript_id)
            return True
        logger.warning("assemblyai delete failed: http_%d", resp.status_code)  # the status only, never the body
        return False

    def undeleted(self) -> list[str]:
        """The transcripts this client created and has not deleted (yet)."""
        return sorted(self._live)

    async def wait_cleanups(self, timeout_s: float) -> None:
        """Give the running cleanups up to ``timeout_s`` to finish."""
        if self._cleanups and timeout_s > 0:
            await asyncio.wait(set(self._cleanups), timeout=timeout_s)

    def stop(self) -> list[str]:
        """No more cleanups (the running ones are cancelled); the ids AssemblyAI may still hold, for the caller to
        save."""
        self._stopped = True
        for task in list(self._cleanups):
            task.cancel()
        return self.undeleted()

    async def aclose(self) -> None:
        self.stop()
        await self._http.aclose()

    async def _create(self, body: dict) -> dict:
        """POST the transcript. Stopped before its reply (cancelled, or the request timed out), the transcript may exist
        with an id never learnt: one count line, nothing else can be done about it."""
        try:
            return await self._send("POST", "/v2/transcript", json=body)
        except asyncio.CancelledError:
            logger.info("report stt: undeletable (no_id)")
            raise
        except ReportSttError as exc:
            if exc.code == "timeout":
                logger.info("report stt: undeletable (no_id)")
            raise

    def _record(self, created: dict) -> str:
        transcript_id = created["id"]
        if not isinstance(transcript_id, str) or not TRANSCRIPT_ID.match(transcript_id):
            raise ReportSttError("error")  # never put into a URL or the file
        self._live.add(transcript_id)
        return transcript_id

    def _hand_off(self, transcript_id: str) -> None:
        """A cleanup for a transcript not final yet, as its own task. After ``stop`` the id only stays recorded."""
        if self._stopped:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._cleanup(transcript_id))
        except RuntimeError:  # no loop any more: the id stays recorded
            return
        self._cleanups.add(task)
        task.add_done_callback(self._cleanups.discard)

    async def _cleanup(self, transcript_id: str) -> None:
        """Poll until the transcript is final, then delete it; its text is never read out. One count line per outcome:
        ``deleted``, ``gone`` (AssemblyAI no longer has it), ``failed`` (the DELETE was refused), ``gave_up`` (still not
        final after ``CLEANUP_MAX_S``). Never raises; cancelled (``stop``), the id stays recorded."""
        deadline = self._clock() + self._cleanup_max_s
        try:
            while True:
                status = None
                try:
                    job = await self._send("GET", f"/v2/transcript/{transcript_id}")
                    status = job.get("status") if isinstance(job, dict) else None
                except ReportSttError as exc:  # a failed poll is polled again, unless the id is gone
                    if exc.code in _GONE:
                        self._live.discard(transcript_id)
                        logger.info("report stt: cleanup (gone)")
                        return
                if status in FINAL_STATUSES:
                    deleted = await self.delete(transcript_id)
                    logger.info("report stt: cleanup (%s)", "deleted" if deleted else "failed")
                    return
                if self._clock() >= deadline:
                    logger.info("report stt: cleanup (gave_up)")
                    return
                await asyncio.sleep(self._poll_s)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a bug must not end as "Task exception was never retrieved"
            logger.warning("report stt: cleanup (%s)", type(exc).__name__)

    async def _gone(self, transcript_id: str) -> bool:
        try:
            await self._send("GET", f"/v2/transcript/{transcript_id}")
        except ReportSttError as exc:
            return exc.code in _GONE
        return False  # still there: queued, processing or final

    async def _send(self, method: str, path: str, **kwargs) -> dict:
        try:
            resp = await self._http.request(method, path, **kwargs)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            raise ReportSttError("rate_limited" if status == 429 else f"http_{status}") from None
        except httpx.TimeoutException:
            raise ReportSttError("timeout") from None
        except (httpx.HTTPError, ValueError, KeyError):
            raise ReportSttError("error") from None
