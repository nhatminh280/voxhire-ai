"""Apply a mutating call once when the client may resend it (SOW-08 §4).

A POST / PUT / PATCH / DELETE carrying ``X-Event-Id`` (the frontend's
``apiFetch`` sends one with every retried mutation) is applied once per
(path, event id):

- the first one runs; a 2xx answer is remembered (status, headers, body);
- a resend after that gets the remembered answer, marked
  ``X-Event-Replayed: 1``, and the handler does not run again;
- a resend while the first is still running gets ``425 Too Early`` with
  ``Retry-After: 1`` (the client's retry list includes 425);
- a non-2xx answer is not remembered, so a failed call can be retried.

Memory only, per process, bounded (``max_entries``, ``ttl_s``): enough for
client retries, which come within seconds to minutes. Calls without the
header, and GET / HEAD / OPTIONS, pass through untouched.
"""

import json
import time
from collections import OrderedDict
from collections.abc import Callable

from starlette.types import ASGIApp, Message, Receive, Scope, Send

HEADER = b"x-event-id"
_MAX_ID_LEN = 128
_READ_ONLY = frozenset({"GET", "HEAD", "OPTIONS"})
_PENDING = object()


class IdempotencyMiddleware:
    """Pure ASGI middleware (it must see the raw response to replay it)."""

    def __init__(self, app: ASGIApp, *, max_entries: int = 10_000, ttl_s: float = 3600.0,
                 max_body: int = 256 * 1024, clock: Callable[[], float] = time.monotonic) -> None:
        self.app = app
        self._max_entries = max_entries
        self._ttl_s = ttl_s
        self._max_body = max_body
        self._clock = clock
        # (path, event id) -> (stored at, _PENDING | (status, headers, body))
        self._seen: OrderedDict[tuple[str, str], tuple[float, object]] = OrderedDict()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in _READ_ONLY:
            await self.app(scope, receive, send)
            return
        event_id = _header(scope, HEADER)
        if not event_id or len(event_id) > _MAX_ID_LEN:
            await self.app(scope, receive, send)
            return
        self._evict()
        key = (scope["path"], event_id)
        entry = self._seen.get(key)
        if entry is not None:
            await (_too_early(send) if entry[1] is _PENDING else _replay(send, entry[1]))
            return
        self._seen[key] = (self._clock(), _PENDING)
        captured: dict = {"status": 0, "headers": [], "body": bytearray(), "too_big": False}

        async def capture(message: Message) -> None:
            if message["type"] == "http.response.start":
                captured["status"] = message["status"]
                captured["headers"] = list(message.get("headers") or [])
            elif message["type"] == "http.response.body" and not captured["too_big"]:
                captured["body"] += message.get("body", b"")
                captured["too_big"] = len(captured["body"]) > self._max_body
            await send(message)

        try:
            await self.app(scope, receive, capture)
        except BaseException:
            self._seen.pop(key, None)  # nothing was applied for sure: let a resend run
            raise
        if 200 <= captured["status"] < 300 and not captured["too_big"]:
            self._seen[key] = (self._clock(), (captured["status"], captured["headers"],
                                              bytes(captured["body"])))
        else:
            self._seen.pop(key, None)

    def _evict(self) -> None:
        now = self._clock()
        while self._seen:
            _key, (at, value) = next(iter(self._seen.items()))
            if len(self._seen) <= self._max_entries and now - at < self._ttl_s:
                break
            if value is _PENDING and now - at < self._ttl_s:
                break  # still running: never drop it from under the call
            self._seen.popitem(last=False)


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers") or []:
        if key.lower() == name:
            return value.decode("latin-1").strip()
    return None


async def _replay(send: Send, stored: object) -> None:
    status, headers, body = stored  # type: ignore[misc]
    await send({"type": "http.response.start", "status": status,
                "headers": [*headers, (b"x-event-replayed", b"1")]})
    await send({"type": "http.response.body", "body": body})


async def _too_early(send: Send) -> None:
    body = json.dumps({"detail": "The same event is still being applied; retry shortly"}).encode()
    await send({"type": "http.response.start", "status": 425,
                "headers": [(b"content-type", b"application/json"), (b"retry-after", b"1"),
                            (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
