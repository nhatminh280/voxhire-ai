"""IdempotencyMiddleware on a bare ASGI app: X-Event-Id makes a mutation apply once."""

import asyncio

import httpx

from app.common.idempotency import IdempotencyMiddleware


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _app(calls: list, *, status: int = 200, gate: asyncio.Event | None = None):
    async def app(scope, receive, send):
        calls.append(scope["path"])
        if gate is not None:
            await gate.wait()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b'{"n": %d}' % len(calls)})
    return app


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_a_resend_gets_the_first_answer_and_the_handler_runs_once():
    calls: list = []
    async with _client(IdempotencyMiddleware(_app(calls))) as c:
        a = await c.post("/x", headers={"X-Event-Id": "e1"})
        b = await c.post("/x", headers={"X-Event-Id": "e1"})
        other_path = await c.post("/y", headers={"X-Event-Id": "e1"})
    assert calls == ["/x", "/y"]
    assert a.json() == b.json() == {"n": 1} and b.headers["x-event-replayed"] == "1"
    assert other_path.json() == {"n": 2}  # the key is (path, event id)


async def test_without_the_header_or_on_a_read_nothing_is_remembered():
    calls: list = []
    async with _client(IdempotencyMiddleware(_app(calls))) as c:
        await c.post("/x")
        await c.post("/x")
        await c.get("/x", headers={"X-Event-Id": "e1"})
        await c.get("/x", headers={"X-Event-Id": "e1"})
    assert len(calls) == 4


async def test_a_failed_call_is_not_remembered():
    calls: list = []
    async with _client(IdempotencyMiddleware(_app(calls, status=503))) as c:
        await c.post("/x", headers={"X-Event-Id": "e1"})
        await c.post("/x", headers={"X-Event-Id": "e1"})
    assert len(calls) == 2


async def test_a_resend_while_the_first_still_runs_is_told_to_retry():
    calls: list = []
    gate = asyncio.Event()
    async with _client(IdempotencyMiddleware(_app(calls, gate=gate))) as c:
        first = asyncio.create_task(c.post("/x", headers={"X-Event-Id": "e1"}))
        while not calls:
            await asyncio.sleep(0)
        early = await c.post("/x", headers={"X-Event-Id": "e1"})
        gate.set()
        done = await first
    assert early.status_code == 425 and early.headers["retry-after"] == "1"
    assert done.status_code == 200 and calls == ["/x"]


async def test_entries_expire():
    calls: list = []
    clock = _Clock()
    async with _client(IdempotencyMiddleware(_app(calls), ttl_s=60, clock=clock)) as c:
        await c.post("/x", headers={"X-Event-Id": "e1"})
        clock.t = 61
        await c.post("/x", headers={"X-Event-Id": "e1"})
    assert len(calls) == 2


async def test_the_oldest_entries_go_first_when_full():
    calls: list = []
    async with _client(IdempotencyMiddleware(_app(calls), max_entries=2)) as c:
        for eid in ("a", "b", "c"):
            await c.post("/x", headers={"X-Event-Id": eid})
        await c.post("/x", headers={"X-Event-Id": "a"})  # evicted: runs again
        await c.post("/x", headers={"X-Event-Id": "c"})  # kept: replayed
    assert len(calls) == 4
