"""Webhook outbox and dead-letter: memory and Postgres share the same tests."""

from __future__ import annotations

import os
import uuid

import pytest

from app.orchestrator.background.outbox import MemoryOutbox, PostgresOutbox, WebhookRow


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.postgres)])
def env(request):
    """(outbox, prefix): session ids are `prefix + name`, so a shared database never mixes rows between runs."""
    if request.param == "memory":
        yield MemoryOutbox(), ""
        return
    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    from app.orchestrator.serve import postgres_checkpointer
    _, pool = postgres_checkpointer(dsn)
    prefix = f"pg-{uuid.uuid4().hex}-"
    outbox = PostgresOutbox(pool)
    outbox.setup()
    try:
        yield outbox, prefix
    finally:
        try:
            with pool.connection() as conn:
                conn.execute("DELETE FROM orchestrator.webhook_outbox WHERE session_id LIKE %s", (prefix + "%",))
                conn.execute("DELETE FROM orchestrator.webhook_dead WHERE session_id LIKE %s", (prefix + "%",))
        finally:
            pool.close()


def _hook(session_id: str, seq: int, type_: str = "session.state_changed") -> dict:
    return {"event_id": f"{session_id}-{seq}", "seq": seq, "type": type_, "session_id": session_id,
            "application_id": "app-1", "ts": "2026-11-17T00:00:00Z", "data": {"state": "in_qa", "n": seq}}


def _ids(rows, prefix):
    return [(r.session_id[len(prefix):], r.seq) for r in rows if r.session_id.startswith(prefix)]


def test_enqueue_is_idempotent(env):
    outbox, p = env
    hooks = [_hook(p + "a", 1), _hook(p + "a", 2)]
    assert outbox.enqueue(hooks, now=0) == 2
    assert outbox.enqueue(hooks, now=5) == 0  # same (session_id, seq) again: skipped
    assert outbox.enqueue([_hook(p + "a", 2), _hook(p + "a", 3)], now=6) == 1  # only the new one counts
    assert _ids(outbox.due(now=10), p) == [("a", 1)]
    row = [r for r in outbox.due(now=10) if r.session_id == p + "a"][0]
    assert row == WebhookRow(p + "a", 1, p + "a-1", "session.state_changed", _hook(p + "a", 1), 0, 0.0, None)


def test_due_gives_the_lowest_pending_seq_per_session(env):
    outbox, p = env
    outbox.enqueue([_hook(p + "a", 1), _hook(p + "a", 2), _hook(p + "b", 1)], now=0)
    assert _ids(outbox.due(now=0), p) == [("a", 1), ("b", 1)]


def test_due_is_ordered_by_next_attempt_and_limited(env):
    outbox, p = env
    outbox.enqueue([_hook(p + "a", 1), _hook(p + "b", 1), _hook(p + "c", 1)], now=0)
    outbox.mark_retry(p + "a", 1, attempts=1, next_attempt_at=30.0, first_attempt_at=1.0)
    outbox.mark_retry(p + "b", 1, attempts=1, next_attempt_at=10.0, first_attempt_at=1.0)
    rows = [r for r in outbox.due(now=100, limit=1000) if r.session_id.startswith(p)]
    assert [r.session_id[len(p):] for r in rows] == ["c", "b", "a"]  # c has next_attempt_at 0
    assert len(outbox.due(now=100, limit=1)) == 1


def test_retry_later_blocks_only_its_session(env):
    outbox, p = env
    outbox.enqueue([_hook(p + "a", 1), _hook(p + "a", 2), _hook(p + "b", 1)], now=0)
    outbox.mark_retry(p + "a", 1, attempts=1, next_attempt_at=100.0, first_attempt_at=7.0)
    assert _ids(outbox.due(now=50), p) == [("b", 1)]  # a2 never overtakes a1
    rows = [r for r in outbox.due(now=100) if r.session_id == p + "a"]
    assert [(r.seq, r.attempts, r.next_attempt_at, r.first_attempt_at) for r in rows] == [(1, 1, 100.0, 7.0)]


def test_sent_then_next_seq_is_due(env):
    outbox, p = env
    outbox.enqueue([_hook(p + "a", 1), _hook(p + "a", 2)], now=0)
    outbox.mark_sent(p + "a", 1, now=3.0)
    assert _ids(outbox.due(now=3), p) == [("a", 2)]
    outbox.mark_sent(p + "a", 2, now=4.0)
    assert _ids(outbox.due(now=4), p) == []
    assert outbox.enqueue([_hook(p + "a", 1)], now=5) == 0  # a sent row still blocks a duplicate


def test_dead_moves_out_and_unblocks(env):
    outbox, p = env
    outbox.enqueue([_hook(p + "a", 1), _hook(p + "a", 2)], now=0)
    outbox.mark_retry(p + "a", 1, attempts=4, next_attempt_at=9.0, first_attempt_at=1.0)
    outbox.to_dead(p + "a", 1, "gave_up_after_retries", now=20.0)
    assert _ids(outbox.due(now=20), p) == [("a", 2)]  # the next message is not blocked by a dead one
    dead = outbox.dead(p + "a")
    assert [(r.session_id, r.seq, r.event_id, r.type, r.body, r.attempts) for r in dead] == [
        (p + "a", 1, p + "a-1", "session.state_changed", _hook(p + "a", 1), 4)]
    assert outbox.high_water(p + "a") == 2
    assert outbox.enqueue([_hook(p + "a", 1)], now=21) == 0  # a dead row still blocks a duplicate
    outbox.to_dead(p + "a", 1, "again", now=22.0)  # unknown row: no-op, no error
    assert len(outbox.dead(p + "a")) == 1


def test_high_water_counts_sent_and_dead(env):
    outbox, p = env
    assert outbox.high_water(p + "a") == 0
    outbox.enqueue([_hook(p + "a", 1), _hook(p + "a", 2), _hook(p + "a", 3)], now=0)
    assert outbox.high_water(p + "a") == 3  # pending counts
    outbox.mark_sent(p + "a", 1, now=1.0)
    outbox.to_dead(p + "a", 2, "boom", now=1.0)
    outbox.mark_sent(p + "a", 3, now=1.0)
    assert outbox.high_water(p + "a") == 3  # sent and dead still count
    assert outbox.high_water(p + "other") == 0


def test_pending_count(env):
    outbox, p = env
    before = outbox.pending_count()
    outbox.enqueue([_hook(p + "a", 1), _hook(p + "a", 2), _hook(p + "b", 1)], now=0)
    assert outbox.pending_count() == before + 3
    outbox.mark_sent(p + "a", 1, now=1.0)
    outbox.to_dead(p + "b", 1, "x", now=1.0)
    assert outbox.pending_count() == before + 1


@pytest.mark.postgres
def test_postgres_setup_is_idempotent():
    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    from app.orchestrator.serve import postgres_checkpointer
    _, pool = postgres_checkpointer(dsn)
    try:
        outbox = PostgresOutbox(pool)
        outbox.setup()
        outbox.setup()
    finally:
        pool.close()
