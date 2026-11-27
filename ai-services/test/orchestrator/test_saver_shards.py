"""The checkpoint saver split into shards (final review I3): ``ORCH_SAVER_SHARDS`` savers over one pool, a session's
calls always on the same one, so one session's checkpoint I/O never waits for another's lock.

Memory shards for the routing; with ``-m postgres`` the server's own saver (``postgres_checkpointer``) on the
throwaway container. A lock held by the test, never a sleep, decides who waits.
"""

from __future__ import annotations

import os
import threading
import uuid

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import CandidateJoined
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import saver_shards
from app.orchestrator.store.graph import Session
from app.orchestrator.store.saver import ShardedSaver, shard_of
from test.orchestrator.factories import RULES, V2_T0, v2_ctx

BOUND = 5.0  # safety net for a thread that must finish; never what a test waits for


def _ids_on_two_shards(prefix: str, shards: int) -> tuple[str, str]:
    a = f"{prefix}a"
    b = next(f"{prefix}b{i}" for i in range(100) if shard_of(f"{prefix}b{i}", shards) != shard_of(a, shards))
    return a, b


def _thread(saver, sid: str) -> dict:
    return {"configurable": {"thread_id": sid}}


def test_saver_shards_setting():
    assert saver_shards({}) == 8 and saver_shards({"ORCH_SAVER_SHARDS": " "}) == 8
    assert saver_shards({"ORCH_SAVER_SHARDS": "3"}) == 3
    for bad in ("0", "-1", "1.5", "x"):
        with pytest.raises(ValueError, match="ORCH_SAVER_SHARDS"):
            saver_shards({"ORCH_SAVER_SHARDS": bad})


def test_shard_of_is_stable_and_spreads():
    assert shard_of("s-1", 8) == shard_of("s-1", 8)
    assert len({shard_of(f"s-{i}", 8) for i in range(200)}) == 8


def test_a_session_lives_on_one_shard_and_survives_a_restart():
    shards = [MemorySaver() for _ in range(4)]
    saver = ShardedSaver(shards)
    a, b = _ids_on_two_shards("s-", 4)
    for sid in (a, b):
        session = Session.create_from_context(sid, v2_ctx(), mock_ports(), RULES, saver)
        session.send(CandidateJoined(ts=V2_T0 + 1))
    for sid in (a, b):
        holders = [i for i, s in enumerate(shards) if s.get_tuple(_thread(s, sid)) is not None]
        assert holders == [shard_of(sid, 4)]  # every checkpoint of the session went to its own shard
    again = Session.attach(a, mock_ports(), ShardedSaver(shards), RULES)  # a new saver over the same stores
    assert again.ctx.state.value == "precheck"
    assert len(list(again._graph.get_state_history(again._config))) >= 2  # the history reads through its shard
    saver.delete_thread(a)
    assert saver.get_tuple(_thread(saver, a)) is None and saver.get_tuple(_thread(saver, b)) is not None


@pytest.mark.postgres
def test_postgres_sessions_on_different_shards_do_not_wait_for_each_other():
    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    from app.orchestrator.serve import postgres_checkpointer

    saver, pool = postgres_checkpointer(dsn)  # the server's saver, as configured by default
    a, b = _ids_on_two_shards(f"pg-{uuid.uuid4().hex[:12]}-", 8)
    try:
        for sid in (a, b):
            Session.create_from_context(sid, v2_ctx(), mock_ports(), RULES, saver)
        # the lock of a's saver is held (as by a long read of a's ctx): a's next call waits, b's does not
        lock = saver.shards[shard_of(a, len(saver.shards))].lock if isinstance(saver, ShardedSaver) else saver.lock
        done: dict[str, bool] = {}

        def read(sid: str) -> None:
            done[sid] = saver.get_tuple(_thread(saver, sid)) is not None

        with lock:
            tb = threading.Thread(target=read, args=(b,))
            tb.start()
            tb.join(BOUND)
            assert done.get(b) is True, "a session on another shard waited for this lock"
            ta = threading.Thread(target=read, args=(a,))
            ta.start()
            ta.join(0.2)
            assert a not in done  # a's own calls do wait: one session, one shard, in order
        ta.join(BOUND)
        assert done.get(a) is True
        # the shards share the tables: another shard count reads the same sessions
        other, other_pool = postgres_checkpointer(dsn, shards=3)
        try:
            assert all(other.get_tuple(_thread(other, sid)) is not None for sid in (a, b))
        finally:
            other_pool.close()
    finally:
        try:
            for sid in (a, b):
                saver.delete_thread(sid)
        finally:
            pool.close()
