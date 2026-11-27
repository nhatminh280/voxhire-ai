"""Registry: open sessions (for the sweeper) and replies by event_id. Memory and Postgres share the same tests."""

from __future__ import annotations

import os
import threading
import uuid

import pytest

from app.orchestrator.store.registry import MemoryRegistry, OpenRow, PostgresRegistry


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.postgres)])
def env(request):
    """(registry, prefix): ids are `prefix + name`, so a shared database never mixes rows between runs."""
    if request.param == "memory":
        yield MemoryRegistry(), ""
        return
    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    from app.orchestrator.serve import postgres_checkpointer
    _, pool = postgres_checkpointer(dsn)
    prefix = f"pg-{uuid.uuid4().hex}-"
    registry = PostgresRegistry(pool)
    registry.setup()
    try:
        yield registry, prefix
    finally:
        try:
            with pool.connection() as conn:
                conn.execute("DELETE FROM orchestrator.open_sessions WHERE session_id LIKE %s", (prefix + "%",))
                conn.execute("DELETE FROM orchestrator.event_replies WHERE session_id LIKE %s", (prefix + "%",))
        finally:
            pool.close()


def mine(rows, prefix):
    return [r for r in rows if r.startswith(prefix)] if rows and isinstance(rows[0], str) else [
        r for r in rows if r.session_id.startswith(prefix)]


def test_upsert_then_due(env):
    registry, p = env
    registry.upsert_open(p + "a", "disconnected", 100.0)
    registry.upsert_open(p + "b", "in_qa", None)
    registry.upsert_open(p + "c", "scheduled", 50.0)
    assert mine(registry.due(100.0), p) == [p + "c", p + "a"]  # ascending next_due_at; b has no deadline
    assert mine(registry.due(49.0), p) == []
    assert mine(registry.due(50.0), p) == [p + "c"]  # <= now, boundary included


def test_upsert_overwrites_and_drop(env):
    registry, p = env
    registry.upsert_open(p + "a", "scheduled", 10.0, "oa")
    registry.upsert_open(p + "a", "disconnected", 20.0, None)  # same id: replaced, not duplicated
    rows = mine(registry.open_rows(), p)
    assert rows == [OpenRow(p + "a", "disconnected", 20.0, None)]
    assert mine(registry.due(15.0), p) == []
    registry.drop_open(p + "a")
    assert mine(registry.open_rows(), p) == []
    registry.drop_open(p + "a")  # dropping an unknown id is a no-op
    registry.drop_open(p + "never-existed")


def test_open_rows_lists_every_open_session(env):
    registry, p = env
    registry.upsert_open(p + "a", "in_qa", None)
    registry.upsert_open(p + "b", "disconnected", 7.5, "screening_ai")
    registry.upsert_open(p + "c", "scheduled", 3.0, "oa")
    rows = sorted(mine(registry.open_rows(), p), key=lambda r: r.session_id)
    assert rows == [
        OpenRow(p + "a", "in_qa", None, None),
        OpenRow(p + "b", "disconnected", 7.5, "screening_ai"),
        OpenRow(p + "c", "scheduled", 3.0, "oa"),
    ]
    assert rows[0].session_type is None  # NULL = v1 row


def test_reply_round_trip_and_overwrite(env):
    registry, p = env
    assert registry.get_reply(p + "a", "e1") is None  # nothing saved yet
    reply = {"state": "in_qa", "actions": [{"type": "speak", "text": "xin chào"}]}
    registry.save_reply(p + "a", "e1", reply)
    assert registry.get_reply(p + "a", "e1") == reply
    assert registry.get_reply(p + "a", "e2") is None  # keyed by event_id
    assert registry.get_reply(p + "b", "e1") is None  # and by session
    registry.save_reply(p + "a", "e1", {"state": "closing", "actions": []})
    assert registry.get_reply(p + "a", "e1") == {"state": "closing", "actions": []}


def test_reply_is_a_copy(env):
    registry, p = env
    reply = {"actions": [1]}
    registry.save_reply(p + "a", "e1", reply)
    reply["actions"].append(2)  # caller mutates its dict afterwards
    got = registry.get_reply(p + "a", "e1")
    assert got == {"actions": [1]}
    got["actions"].append(3)
    assert registry.get_reply(p + "a", "e1") == {"actions": [1]}


def test_memory_registry_is_thread_safe():
    registry = MemoryRegistry()

    def work(n: int) -> None:
        for i in range(200):
            registry.upsert_open(f"s{n}-{i}", "in_qa", float(i))
            registry.save_reply(f"s{n}-{i}", "e", {"i": i})

    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(registry.open_rows()) == 800
    assert registry.get_reply("s3-199", "e") == {"i": 199}


@pytest.mark.postgres
def test_postgres_setup_is_idempotent():
    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    from app.orchestrator.serve import postgres_checkpointer
    _, pool = postgres_checkpointer(dsn)
    try:
        registry = PostgresRegistry(pool)
        registry.setup()
        registry.setup()  # a second call must not fail
        with pool.connection() as conn:
            row = conn.execute(
                "SELECT to_regclass('orchestrator.open_sessions') AS a, to_regclass('orchestrator.event_replies') AS b"
            ).fetchone()
        assert row["a"] is not None and row["b"] is not None
    finally:
        pool.close()
