"""Store + sender end to end: an oa session's webhooks reach a fake backend in order, once each (spec 5.3)."""

import json
import os
import uuid

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.background.outbox import MemoryOutbox
from app.orchestrator.store.sessions import SessionStore
from app.orchestrator.background.webhook_sender import WebhookConfig, WebhookSender
from test.orchestrator.factories import V2_T0, FakeClock, make_spec

JOINED = {"type": "candidate_joined"}
PRECHECK = {"type": "precheck_result", "passed": True, "consent": True}
QUIZ_SUBMIT = {"type": "part_submitted", "part": "quiz"}
CODE_SUBMIT_0 = {"type": "part_submitted", "part": "coding", "problem_index": 0}


class FakeBackend:
    def __init__(self) -> None:
        self.bodies: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Service-Key"] == "be-key" and request.headers["X-Contract-Version"] == "2.0"
        self.bodies.append(json.loads(request.content))
        return httpx.Response(200)


@pytest.fixture
def clock():
    return FakeClock(V2_T0)


async def _deliver_all(sender, outbox):
    for _ in range(50):  # every pass sends one row per session, so a session's rows take several passes
        result = await sender.deliver_once()
        if not result.sent and not result.dead:
            break
    assert outbox.pending_count() == 0


async def test_oa_session_end_to_end_webhooks(clock, tmp_path):
    outbox, backend = MemoryOutbox(), FakeBackend()
    store = SessionStore(mock_ports, MemorySaver(), clock, report_dir=tmp_path, outbox=outbox)
    sender = WebhookSender(outbox, WebhookConfig(url="http://be.invalid/hook", key="be-key"), clock,
                           transport=httpx.MockTransport(backend))
    spec = make_spec("oa")
    sid = spec.session_id
    await store.create_v2(spec)
    for event in (JOINED, PRECHECK, QUIZ_SUBMIT, CODE_SUBMIT_0):
        await store.send(sid, event)
    clock.advance(20 * 60 + 1)  # problem 1 runs out of time (no worker: the sweeper ticks)
    await store.sweep_due()
    view = await store.get(sid)
    assert view.state == "evaluating"
    await _deliver_all(sender, outbox)

    seqs = [b["seq"] for b in backend.bodies]
    assert seqs == list(range(1, view.last_seq + 1))  # in order, no gap, none twice
    assert all(b["event_id"] == f"{sid}:{b['seq']}" and b["session_id"] == sid for b in backend.bodies)
    path = [b["data"]["to"] for b in backend.bodies if b["type"] == "session.state_changed"]
    assert path == ["precheck", "in_quiz", "in_coding", "evaluating"]
    assert [b["data"]["from"] for b in backend.bodies if b["type"] == "session.state_changed"][0] == "scheduled"
    closed = [(b["data"]["part"], b["data"]["problem_index"], b["data"]["problem_id"], b["data"]["reason"])
              for b in backend.bodies if b["type"] == "session.part_closed"]
    assert closed == [("quiz", None, None, "submitted"), ("coding", 0, "p1", "submitted"), ("coding", 1, "p2", "time_up")]
    assert await sender.deliver_once() == (0, 0, 0)  # nothing is sent again


@pytest.mark.postgres
async def test_postgres_missed_copy_is_repaired_after_a_restart(clock, tmp_path):
    """Postgres checkpoints + outbox + registry: the copy of seq 2.. is lost (crash), a new store finds the open row,
    copies from the checkpoint history, and the backend still gets 1..n once each."""
    from app.orchestrator.background.outbox import PostgresOutbox
    from app.orchestrator.store.registry import PostgresRegistry
    from app.orchestrator.serve import postgres_checkpointer

    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    sid = f"pg-{uuid.uuid4().hex}"
    spec = make_spec("oa", session_id=sid)
    saver, pool = postgres_checkpointer(dsn)
    registry, outbox = PostgresRegistry(pool), PostgresOutbox(pool)
    registry.setup()
    outbox.setup()
    backend = FakeBackend()
    try:
        first = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry, outbox=outbox)
        await first.create_v2(spec)
        for event in (JOINED, PRECHECK, QUIZ_SUBMIT):
            await first.send(sid, event)
        top = (await first.get(sid)).last_seq
        assert top >= 3 and outbox.high_water(sid) == top
        with pool.connection() as conn:  # the crash: only seq 1 was copied
            conn.execute("DELETE FROM orchestrator.webhook_outbox WHERE session_id = %s AND seq > 1", (sid,))
        assert outbox.high_water(sid) == 1

        second = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry, outbox=outbox)
        assert await second.reopen() >= 1
        await second.sweep_due()
        assert outbox.high_water(sid) == top
        sender = WebhookSender(outbox, WebhookConfig(url="http://be.invalid/hook", key="be-key"), clock,
                               transport=httpx.MockTransport(backend))
        for _ in range(top + 2):
            await sender.deliver_once()
        assert [b["seq"] for b in backend.bodies if b["session_id"] == sid] == list(range(1, top + 1))
    finally:
        try:
            with pool.connection() as conn:
                conn.execute("DELETE FROM orchestrator.webhook_outbox WHERE session_id = %s", (sid,))
            registry.drop_open(sid)
            saver.delete_thread(sid)
        finally:
            pool.close()
