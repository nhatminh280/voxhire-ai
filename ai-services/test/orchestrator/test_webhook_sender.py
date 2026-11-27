"""Webhook sender: classify, backoff, headers, retry/dead-letter rules (spec 5.3). No real network."""

from __future__ import annotations

import json
import logging

import httpx
import pytest

from app.orchestrator.background.outbox import MemoryOutbox
from app.orchestrator.background.webhook_sender import (
    DeliveryResult,
    WebhookConfig,
    WebhookSender,
    backoff_s,
    classify,
)
from test.orchestrator.factories import FakeClock

URL = "http://backend.invalid/secret-path/webhooks"
KEY = "super-secret-key-123"


@pytest.fixture
def quiet_http_loggers():
    """What ``serve.main`` does at start-up: httpx / httpcore log request URLs at INFO, so they are kept at WARNING."""
    names = ("httpx", "httpcore")
    old = {name: logging.getLogger(name).level for name in names}
    for name in names:
        logging.getLogger(name).setLevel(logging.WARNING)
    yield
    for name, level in old.items():
        logging.getLogger(name).setLevel(level)


def _hook(session_id: str, seq: int) -> dict:
    return {"event_id": f"{session_id}-{seq}", "seq": seq, "type": "session.state_changed", "session_id": session_id,
            "application_id": "app-1", "ts": "2026-11-17T00:00:00Z",
            "data": {"state": "in_qa", "note": f"candidate-words-{session_id}-{seq}"}}


class Backend:
    """Records requests; ``statuses`` is a callable (request, n) -> status or an exception to raise."""

    def __init__(self, respond=lambda req, n: 200) -> None:
        self.requests: list[httpx.Request] = []
        self.respond = respond

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        out = self.respond(request, len(self.requests))
        if isinstance(out, Exception):
            raise out
        return httpx.Response(out)

    def seqs(self) -> list[tuple[str, int]]:
        return [(json.loads(r.content)["session_id"], json.loads(r.content)["seq"]) for r in self.requests]


def _make(backend: Backend, hooks=(), **cfg):
    clock = FakeClock()
    outbox = MemoryOutbox()
    outbox.enqueue(list(hooks), clock())
    sender = WebhookSender(outbox, WebhookConfig(url=URL, key=KEY, **cfg), clock,
                           transport=httpx.MockTransport(backend))
    return sender, outbox, clock


@pytest.mark.parametrize("status,kind", [(200, "done"), (204, "done"), (409, "done"), (500, "retry"), (503, "retry"),
                                         (408, "retry"), (429, "retry"), (400, "dead"), (401, "dead"),
                                         (404, "dead"), (302, "dead"), (None, "retry")])
def test_classify(status, kind):
    assert classify(status) == kind


def test_backoff_doubles_and_caps():
    assert [backoff_s(n, 300) for n in (1, 2, 3, 4)] == [1, 2, 4, 8]
    assert backoff_s(9, 300) == 256
    assert backoff_s(10, 300) == 300
    assert backoff_s(500, 300) == 300  # no overflow-sized work


def test_config_repr_hides_url_and_key():
    text = repr(WebhookConfig(url=URL, key=KEY))
    assert KEY not in text and "secret-path" not in text and "backend.invalid" not in text


async def test_headers_and_body():
    backend = Backend()
    hook = _hook("a", 1)
    sender, outbox, clock = _make(backend, [hook])
    result = await sender.deliver_once()
    assert result == DeliveryResult(sent=1, retried=0, dead=0)
    (req,) = backend.requests
    assert req.method == "POST" and str(req.url) == URL
    assert req.headers["X-Service-Key"] == KEY
    assert req.headers["X-Contract-Version"] == "2.0"
    assert req.headers["Content-Type"] == "application/json"
    assert json.loads(req.content) == hook
    assert outbox.pending_count() == 0 and outbox.dead("a") == []


async def test_redirect_is_not_followed_and_goes_dead():
    backend = Backend(lambda req, n: 302)
    sender, outbox, _ = _make(backend, [_hook("a", 1)])
    result = await sender.deliver_once()
    assert result == DeliveryResult(0, 0, 1)
    assert len(backend.requests) == 1
    assert [r.seq for r in outbox.dead("a")] == [1]


async def test_retry_backs_off_1_2_4_then_caps_at_300():
    backend = Backend(lambda req, n: 503)
    sender, outbox, clock = _make(backend, [_hook("a", 1)])
    waits = []
    for _ in range(12):
        t0 = clock()
        assert (await sender.deliver_once()).retried == 1
        (row,) = outbox.due(now=1e12)
        waits.append(row.next_attempt_at - t0)
        assert outbox.due(now=row.next_attempt_at - 0.5) == []  # not due before its time
        clock.advance(row.next_attempt_at - t0)
    assert waits == [1, 2, 4, 8, 16, 32, 64, 128, 256, 300, 300, 300]
    assert row.attempts == 12


async def test_first_attempt_at_is_set_once():
    backend = Backend(lambda req, n: 503)
    sender, outbox, clock = _make(backend, [_hook("a", 1)])
    t0 = clock()
    await sender.deliver_once()
    clock.advance(1)
    await sender.deliver_once()
    (row,) = outbox.due(now=1e12)
    assert row.first_attempt_at == t0 and row.attempts == 2


async def test_timeout_is_a_retry():
    backend = Backend(lambda req, n: httpx.ReadTimeout("slow"))
    sender, outbox, _ = _make(backend, [_hook("a", 1)])
    assert await sender.deliver_once() == DeliveryResult(0, 1, 0)
    (row,) = outbox.due(now=1e12)
    assert row.attempts == 1 and outbox.dead("a") == []


async def test_connect_error_is_a_retry():
    backend = Backend(lambda req, n: httpx.ConnectError("down"))
    sender, outbox, _ = _make(backend, [_hook("a", 1)])
    assert await sender.deliver_once() == DeliveryResult(0, 1, 0)


async def test_timeout_config_is_passed_to_the_request():
    seen = []

    def respond(req, n):
        seen.append(req.extensions["timeout"])
        return 200

    sender, _, _ = _make(Backend(respond), [_hook("a", 1)], timeout_s=5.0)
    await sender.deliver_once()
    assert seen[0] == {"connect": 5.0, "read": 5.0, "write": 5.0, "pool": 5.0}


async def test_expired_after_24h_goes_dead(caplog):
    backend = Backend(lambda req, n: 503)
    sender, outbox, clock = _make(backend, [_hook("a", 1), _hook("a", 2)], max_age_s=86_400)
    await sender.deliver_once()  # first_attempt_at = t0
    clock.advance(86_399)
    assert (await sender.deliver_once()).retried == 1  # one second short: still retrying
    clock.advance(1_000)  # past the cap and past due
    with caplog.at_level(logging.ERROR):
        result = await sender.deliver_once()
    assert result.dead == 1
    (dead,) = outbox.dead("a")
    assert dead.seq == 1
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    msg = errors[0].getMessage()
    assert "a" in msg and "seq=1" in msg and "attempts=" in msg
    # seq 2 is now the lowest pending row of the session
    assert [r.seq for r in outbox.due(now=1e12)] == [2]


async def test_expiry_boundary_is_inclusive():
    backend = Backend(lambda req, n: 503)
    sender, outbox, clock = _make(backend, [_hook("a", 1)], max_age_s=100)
    await sender.deliver_once()
    clock.advance(100)
    assert (await sender.deliver_once()).dead == 1
    assert [r.seq for r in outbox.dead("a")] == [1]


async def test_permanent_4xx_goes_dead_and_next_seq_follows():
    backend = Backend(lambda req, n: 400 if n == 1 else 200)
    sender, outbox, _ = _make(backend, [_hook("a", 1), _hook("a", 2)])
    assert await sender.deliver_once() == DeliveryResult(0, 0, 1)
    assert [r.seq for r in outbox.dead("a")] == [1]
    assert await sender.deliver_once() == DeliveryResult(1, 0, 0)  # same loop of the caller: seq 2 goes out
    assert backend.seqs() == [("a", 1), ("a", 2)]
    assert outbox.pending_count() == 0


async def test_409_counts_as_delivered():
    sender, outbox, _ = _make(Backend(lambda req, n: 409), [_hook("a", 1)])
    assert await sender.deliver_once() == DeliveryResult(1, 0, 0)
    assert outbox.pending_count() == 0 and outbox.dead("a") == []


async def test_failure_of_one_session_does_not_block_another():
    backend = Backend(lambda req, n: 503 if json.loads(req.content)["session_id"] == "a" else 200)
    sender, outbox, _ = _make(backend, [_hook("a", 1), _hook("b", 1)])
    assert await sender.deliver_once() == DeliveryResult(1, 1, 0)


async def test_nothing_due_is_a_noop():
    backend = Backend()
    sender, _, _ = _make(backend, [])
    assert await sender.deliver_once() == DeliveryResult(0, 0, 0)
    assert backend.requests == []


async def test_backend_down_then_up_delivers_in_order():
    state = {"up": False}
    backend = Backend(lambda req, n: 200 if state["up"] else 503)
    hooks = [_hook(s, q) for s in ("a", "b") for q in (1, 2, 3)]
    sender, outbox, clock = _make(backend, hooks)
    start = clock()
    while clock() - start < 3 * 3600:
        await sender.deliver_once()
        nxt = [r.next_attempt_at for r in outbox.due(now=1e12)]
        clock.advance(max(1.0, min(nxt) - clock()))
    assert len(backend.requests) > 6  # it kept trying during the 3 hours
    assert outbox.pending_count() == 6  # nothing delivered while down
    state["up"] = True
    sent_before = len(backend.requests)
    for _ in range(10):
        result = await sender.deliver_once()
        if not (result.sent or result.dead):
            clock.advance(300)
            if outbox.pending_count() == 0:
                break
    delivered = backend.seqs()[sent_before:]
    assert [s for s in delivered if s[0] == "a"] == [("a", 1), ("a", 2), ("a", 3)]
    assert [s for s in delivered if s[0] == "b"] == [("b", 1), ("b", 2), ("b", 3)]
    assert len(delivered) == 6  # no seq repeated after a 200
    assert outbox.pending_count() == 0
    assert outbox.dead("a") == [] and outbox.dead("b") == []


async def test_log_never_has_url_key_or_body(caplog, quiet_http_loggers):
    outcomes = iter([503, httpx.ConnectError(f"cannot reach {URL} key={KEY}"), 400, 200])
    backend = Backend(lambda req, n: next(outcomes))
    sender, outbox, clock = _make(backend, [_hook("a", 1), _hook("b", 1), _hook("c", 1), _hook("d", 1)])
    with caplog.at_level(logging.DEBUG):
        await sender.deliver_once()
    text = "\n".join(f"{r.name} {r.getMessage()} {r.exc_text or ''}" for r in caplog.records)
    for secret in (URL, "secret-path", KEY, "candidate-words", "backend.invalid"):
        assert secret not in text
    assert "ConnectError" in text and "503" in text and "400" in text
