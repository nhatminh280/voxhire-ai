"""AssemblyAI batch STT for the post-session report: upload, create a transcript, poll, read the text, delete it.

One kept-alive ``httpx.AsyncClient``; failures surface as ``ReportSttError`` with a short code (never the response
body, which can hold the candidate's words).
"""
import asyncio
import logging
import time

import httpx

logger = logging.getLogger(__name__)

SPEECH_MODELS = ["assemblyai-stt-3-7", "universal-2"]
MAX_KEYTERMS = 200


class ReportSttError(Exception):
    """A report transcription failed; ``code`` is ``http_<status>``, ``rate_limited``, ``timeout`` or ``error``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class AssemblyAIClient:
    """Transcribes one turn's audio bytes (ogg/opus or wav) with the session vocabulary as keyterms."""

    def __init__(self, api_key: str, *, base_url: str = "https://api.assemblyai.com", poll_s: float = 1.0,
                 timeout_s: float = 60.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._poll_s, self._timeout_s = poll_s, timeout_s
        self._http = httpx.AsyncClient(base_url=base_url, headers={"authorization": api_key}, timeout=timeout_s,
                                       transport=transport)

    async def transcribe(self, audio: bytes, keyterms: list[str], language: str = "vi") -> str:
        """The transcript text of ``audio``; the transcript is deleted from AssemblyAI once read (best effort)."""
        transcript_id: str | None = None
        try:
            up = await self._send("POST", "/v2/upload", content=audio,
                                  headers={"content-type": "application/octet-stream"})
            body: dict = {"audio_url": up["upload_url"], "language_code": language, "speech_models": SPEECH_MODELS}
            if keyterms:
                body["keyterms_prompt"] = list(keyterms)[:MAX_KEYTERMS]
            transcript_id = (await self._send("POST", "/v2/transcript", json=body))["id"]
            deadline = time.monotonic() + self._timeout_s
            while True:
                job = await self._send("GET", f"/v2/transcript/{transcript_id}")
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
            if transcript_id:
                await self._delete(transcript_id)

    async def aclose(self) -> None:
        await self._http.aclose()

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

    async def _delete(self, transcript_id: str) -> None:
        try:
            resp = await self._http.delete(f"/v2/transcript/{transcript_id}")
        except Exception as exc:  # noqa: BLE001 - best effort, the report already has its text
            logger.warning("assemblyai delete failed: %s", type(exc).__name__)
            return
        if resp.status_code >= 400:  # the transcript may still be on AssemblyAI: the status only, never the body
            logger.warning("assemblyai delete failed: http_%d", resp.status_code)
