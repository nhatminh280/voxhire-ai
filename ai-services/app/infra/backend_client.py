"""Thin async HTTP client for the backend interview API.

Used at startup to fetch the interview context (plan + CV) and to flush
transcript turns. Transcript flush degrades gracefully if the backend endpoint
does not exist yet (see design doc section 12).
"""

import logging

import httpx

logger = logging.getLogger(__name__)


class BackendClient:
    def __init__(self, backend_url: str, timeout: float = 10.0) -> None:
        self._base = backend_url.rstrip("/") + "/api/v1/interviews"
        self._timeout = timeout

    async def fetch_interview_context(self, interview_id: str) -> dict:
        """Return the interview detail (includes the ``plan`` key)."""
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            r = await client.get(f"{self._base}/{interview_id}")
            r.raise_for_status()
            return r.json()

    async def end_interview(self, interview_id: str) -> bool:
        """End the interview (mark completed + generate the report). Best-effort."""
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                r = await client.post(f"{self._base}/{interview_id}/end")
                r.raise_for_status()
            return True
        except Exception as exc:  # noqa: BLE001 - caller leaves regardless
            logger.warning("end interview failed: %s", exc)
            return False

    async def switch_mode(self, interview_id: str, mode: str) -> bool:
        """Switch the candidate's screen (e.g. ``code``). Best-effort."""
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                r = await client.post(
                    f"{self._base}/{interview_id}/switch-mode", params={"mode": mode}
                )
                r.raise_for_status()
            return True
        except Exception as exc:  # noqa: BLE001 - the interview goes on
            logger.warning("switch mode %r failed: %s", mode, exc)
            return False

    async def ui_command(self, interview_id: str, type: str, payload: dict) -> bool | None:
        """Send a screen command (``ui:problem``, ``ui:timer_warning``...) for the room to show.

        True: sent. None: the endpoint does not exist yet (404), the caller stops asking.
        False: any other failure. Best-effort."""
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                r = await client.post(f"{self._base}/{interview_id}/ui-command",
                                      json={"type": type, "payload": payload})
                r.raise_for_status()
            return True
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return None
            logger.warning("ui command %r failed: %s", type, exc)
            return False
        except Exception as exc:  # noqa: BLE001 - the interview goes on
            logger.warning("ui command %r failed: %s", type, exc)
            return False

    async def append_transcript_turn(
        self,
        interview_id: str,
        role: str,
        content: str,
        ts: float | None = None,
    ) -> bool:
        """Flush a single transcript turn. Returns False (degraded) on 404."""
        body: dict = {"role": role, "content": content}
        if ts is not None:
            body["ts"] = ts
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                r = await client.post(
                    f"{self._base}/{interview_id}/transcript/append", json=body
                )
                r.raise_for_status()
            return True
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                logger.warning(
                    "transcript append endpoint missing (404); buffering only"
                )
                return False
            raise
        except httpx.RequestError as exc:
            # Backend unreachable (e.g. console/dev run with no backend up):
            # degrade gracefully and keep buffering instead of crashing the turn.
            logger.warning(
                "transcript append failed (%s); buffering only",
                exc.__class__.__name__,
            )
            return False
