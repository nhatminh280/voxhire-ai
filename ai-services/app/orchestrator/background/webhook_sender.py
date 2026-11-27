"""Webhook sender (spec 5.3): POST each due outbox row to the BE, classify the answer, retry or dead-letter.

One call of ``deliver_once`` handles the rows that are due now, one after another. A row that fails with a
temporary error waits ``backoff_s`` (1, 2, 4... up to ``backoff_cap_s``) and holds back only its own session
(the outbox gives one row per session). A permanent error, or a row that has been failing for ``max_age_s``,
goes to the dead-letter and the next ``seq`` of that session becomes due on the following call.

Logs carry only counts, session id, ``seq``, HTTP status and exception class names: never the URL, the key,
the body, or the text of a send error.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, NamedTuple

import httpx

from app.orchestrator.background.outbox import Outbox, WebhookRow

logger = logging.getLogger("app.orchestrator.webhook_sender")

CONTRACT_VERSION = "2.0"


@dataclass(frozen=True)
class WebhookConfig:
    """Where and how the webhooks go out. ``url`` and ``key`` (``BACKEND_WEBHOOK_URL`` / ``_KEY``) are never shown in ``repr``.
    httpx logs the URL of each request at INFO: ``serve.main`` keeps its loggers at WARNING."""

    url: str = field(repr=False)
    key: str = field(repr=False)
    timeout_s: float = 5.0
    max_age_s: float = 86_400
    backoff_cap_s: float = 300.0


class DeliveryResult(NamedTuple):
    """Counts of one delivery pass."""

    sent: int
    retried: int
    dead: int


def classify(status: int | None) -> Literal["done", "retry", "dead"]:
    """``None`` (network error / timeout) retries; 2xx and 409 are done; 5xx, 408, 429 retry; the rest is dead."""
    if status is None:
        return "retry"
    if 200 <= status <= 299 or status == 409:
        return "done"
    if 500 <= status <= 599 or status in (408, 429):
        return "retry"
    return "dead"


def backoff_s(attempts: int, cap: float) -> float:
    """Wait after the ``attempts``-th failure: 1, 2, 4... never above ``cap``."""
    if attempts >= 64:  # 2 ** 63 is far past any cap; avoid building a huge int
        return cap
    return min(2 ** (attempts - 1), cap)


class WebhookSender:
    """Delivers the due rows of an outbox to the BE."""

    def __init__(
        self,
        outbox: Outbox,
        config: WebhookConfig,
        clock: Callable[[], float] = time.time,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._outbox = outbox
        self._config = config
        self._clock = clock
        self._transport = transport

    async def deliver_once(self) -> DeliveryResult:
        """Send every row that is due now (in order of the outbox) and apply the outcome to each."""
        rows = await asyncio.to_thread(self._outbox.due, self._clock())
        sent = retried = dead = 0
        if not rows:
            return DeliveryResult(0, 0, 0)
        async with httpx.AsyncClient(
            transport=self._transport, timeout=self._config.timeout_s, follow_redirects=False
        ) as client:
            for row in rows:
                status = await self._post(client, row)
                kind = classify(status)
                now = self._clock()
                if kind == "done":
                    await asyncio.to_thread(self._outbox.mark_sent, row.session_id, row.seq, now)
                    sent += 1
                elif kind == "dead":
                    await asyncio.to_thread(self._outbox.to_dead, row.session_id, row.seq, f"http_{status}", now)
                    logger.error(
                        "webhook dead-lettered: session=%s seq=%s status=%s attempts=%s",
                        row.session_id, row.seq, status, row.attempts + 1)
                    dead += 1
                elif now - (row.first_attempt_at or now) >= self._config.max_age_s:
                    await asyncio.to_thread(self._outbox.to_dead, row.session_id, row.seq, "expired", now)
                    logger.error(
                        "webhook expired, dead-lettered: session=%s seq=%s attempts=%s",
                        row.session_id, row.seq, row.attempts + 1)
                    dead += 1
                else:
                    attempts = row.attempts + 1
                    await asyncio.to_thread(
                        self._outbox.mark_retry, row.session_id, row.seq, attempts,
                        now + backoff_s(attempts, self._config.backoff_cap_s), row.first_attempt_at or now)
                    logger.info(
                        "webhook will retry: session=%s seq=%s status=%s attempts=%s",
                        row.session_id, row.seq, status, attempts)
                    retried += 1
        if sent or retried or dead:
            logger.info("webhook pass: sent=%s retried=%s dead=%s", sent, retried, dead)
        return DeliveryResult(sent, retried, dead)

    async def _post(self, client: httpx.AsyncClient, row: WebhookRow) -> int | None:
        """The HTTP status, or ``None`` when the request failed before an answer (network error, timeout)."""
        try:
            response = await client.post(
                self._config.url,
                json=row.body,
                headers={
                    "X-Service-Key": self._config.key,
                    "X-Contract-Version": CONTRACT_VERSION,
                    "Content-Type": "application/json",
                },
            )
        except Exception as exc:  # noqa: BLE001 - any send failure is a retry; only the class name is logged
            logger.warning(
                "webhook send failed: session=%s seq=%s error=%s", row.session_id, row.seq, type(exc).__name__)
            return None
        return response.status_code
