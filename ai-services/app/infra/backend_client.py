"""Thin async HTTP client for the backend interview API.

Used at startup to fetch the interview context (plan + CV) and to flush
transcript turns. Transcript flush degrades gracefully if the backend endpoint
does not exist yet (see design doc section 12).
"""

import logging

import httpx

from app.contracts import ProctorCheckpoint

logger = logging.getLogger(__name__)


class BackendClient:
    def __init__(
        self,
        backend_url: str,
        timeout: float = 10.0,
        service_key: str = "",
    ) -> None:
        self._base = backend_url.rstrip("/") + "/api/v1/interviews"
        self._timeout = timeout
        # Every call carries the internal service key: the backend's
        # interview routes are guarded (HR owner / candidate link / service),
        # and the worker-only ones (transcript append, ui-command,
        # switch-mode) accept nothing else.
        self._service_key = service_key

    @property
    def _headers(self) -> dict | None:
        return {"X-Service-Key": self._service_key} if self._service_key else None

    async def fetch_interview_context(self, interview_id: str) -> dict:
        """Return the interview detail (includes the ``plan`` key)."""
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            r = await client.get(f"{self._base}/{interview_id}", headers=self._headers)
            r.raise_for_status()
            return r.json()

    async def end_interview(self, interview_id: str) -> bool:
        """End the interview (mark completed + generate the report). Best-effort."""
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                r = await client.post(
                    f"{self._base}/{interview_id}/end", headers=self._headers
                )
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
                    f"{self._base}/{interview_id}/switch-mode",
                    params={"mode": mode},
                    headers=self._headers,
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
                                      json={"type": type, "payload": payload},
                                      headers=self._headers)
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

    async def upsert_proctor_checkpoints(
        self, interview_id: str, checkpoints: list[ProctorCheckpoint]
    ) -> bool:
        """Push silent-proctoring checkpoints for HR (upsert by id). Never raises.

        The failure detail (status code or exception type, number of checkpoints, never
        content) is logged at INFO (a 404 means the backend has no B14 route yet); the worker logs the one WARNING line.
        """
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                r = await client.post(
                    f"{self._base}/{interview_id}/proctor-checkpoints",
                    json={"checkpoints": [cp.model_dump() for cp in checkpoints]},
                    headers=self._headers,
                )
                r.raise_for_status()
            return True
        except httpx.HTTPStatusError as exc:
            logger.info(
                "proctor checkpoints push failed (HTTP %s), %d checkpoints",
                exc.response.status_code, len(checkpoints),
            )
            return False
        except Exception as exc:  # noqa: BLE001 - proctoring never stops the interview
            logger.info(
                "proctor checkpoints push failed (%s), %d checkpoints",
                exc.__class__.__name__, len(checkpoints),
            )
            return False

    async def append_transcript_turn(
        self,
        interview_id: str,
        role: str,
        content: str,
        ts: float | None = None,
        *,
        phase_id: str | None = None,
        question_id: str | None = None,
        kind: str | None = None,
        by: str | None = None,
    ) -> bool:
        """Flush a single transcript turn. Returns False (degraded) on 404.

        Question-engine tags (P10b) are additive: keys are only sent when set,
        so untagged turns keep the exact legacy wire format. ``by`` (P12)
        records who issued a skip — "engine" or "hr" — the same way.
        """
        body: dict = {"role": role, "content": content}
        if ts is not None:
            body["ts"] = ts
        if phase_id is not None:
            body["phase_id"] = phase_id
        if question_id is not None:
            body["question_id"] = question_id
        if kind is not None:
            body["kind"] = kind
        if by is not None:
            body["by"] = by
        headers = self._headers
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                r = await client.post(
                    f"{self._base}/{interview_id}/transcript/append",
                    json=body,
                    headers=headers,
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
