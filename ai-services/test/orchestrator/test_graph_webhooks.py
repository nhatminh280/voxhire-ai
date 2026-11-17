"""The graph step builds the webhooks and writes them, with ``seq``, in the same checkpoint as the state (spec 5.3)."""

import os
import uuid

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import CandidateJoined, PrecheckResult, Tick, Variant
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.store.graph import Session
from app.orchestrator.store.runner import Runner
from test.orchestrator.factories import RULES, V2_T0, make_request, v2_ctx

SID = "s-screening"
JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)


def _session(saver=None):
    return Session.create_from_context(SID, v2_ctx(), mock_ports(), RULES, saver or MemorySaver())


def test_step_writes_webhooks_and_seq_in_one_checkpoint():
    s = _session()
    s.send(JOIN)
    assert s.ctx.webhook_seq == len(s.last_webhooks) > 0
    assert s.last_webhooks[0]["seq"] == 1


def test_a_new_event_clears_the_last_webhooks_until_its_step_ends():
    s = _session()
    s.send(JOIN)
    n = s.ctx.webhook_seq
    s.send(Tick(ts=V2_T0 + 1))  # changes nothing: no webhook, seq stays
    assert s.last_webhooks == [] and s.ctx.webhook_seq == n


def test_webhooks_since_walks_back_over_several_steps():
    s = _session()
    s.send(JOIN)
    s.send(PRECHECK)
    s.send(Tick(ts=V2_T0 + 70))
    got = s.webhooks_since(0)
    assert [w["seq"] for w in got] == list(range(1, s.ctx.webhook_seq + 1))
    assert s.ctx.webhook_seq >= 2
    assert [w["seq"] for w in s.webhooks_since(1)] == list(range(2, s.ctx.webhook_seq + 1))
    assert s.webhooks_since(s.ctx.webhook_seq) == []


def test_webhooks_since_crosses_history_pages():
    from app.orchestrator.store import graph as graph_module

    s = _session()
    s.send(JOIN)
    s.send(PRECHECK)
    t = V2_T0 + 70
    for i in range(graph_module._HISTORY_PAGE * 2):  # each event writes several checkpoints: well over one page
        s.send(Tick(ts=t + i * 400))
    newest = s.ctx.webhook_seq
    assert len(list(s._graph.get_state_history(s._config))) > 2 * graph_module._HISTORY_PAGE
    assert [w["seq"] for w in s.webhooks_since(0)] == list(range(1, newest + 1))
    assert [w["seq"] for w in s.webhooks_since(newest - 1)] == [newest]


def test_finish_pending_step_keeps_its_webhooks(monkeypatch):
    saver = MemorySaver()
    s = _session(saver)
    real = Runner.process
    calls = {"n": 0}

    def flaky(self, ctx, events):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return real(self, ctx, events)

    monkeypatch.setattr(Runner, "process", flaky)
    with pytest.raises(RuntimeError):
        s.send(JOIN)
    assert s.ctx.webhook_seq == 0 and s.webhooks_since(0) == []
    s.finish_pending()
    assert s.ctx.webhook_seq > 0
    assert [w["seq"] for w in s.webhooks_since(0)] == list(range(1, s.ctx.webhook_seq + 1))


def test_old_checkpoint_without_webhook_channel_still_runs():
    """Review Focus 1: a checkpoint written before the ``webhooks`` channel and ``webhook_seq`` field."""
    saver = MemorySaver()
    s = _session(saver)
    old_ctx = v2_ctx().model_dump(mode="json")
    del old_ctx["webhook_seq"]
    s._graph.update_state(s._config, {"ctx": old_ctx})  # same keys an old run wrote
    # an old checkpoint has no "webhooks" value at all: attach as a fresh process would
    old = Session.attach(SID, mock_ports(), saver, RULES)
    assert old.last_webhooks == [] and old.webhooks_since(0) == []
    old.send(JOIN)
    assert old.ctx.webhook_seq == len(old.last_webhooks) > 0
    assert [w["seq"] for w in old.webhooks_since(0)] == list(range(1, old.ctx.webhook_seq + 1))


def test_last_webhooks_default_when_channel_missing():
    saver = MemorySaver()
    s = Session.create_from_context(SID, v2_ctx(), mock_ports(), RULES, saver)
    state = s._graph.get_state(s._config)
    assert "webhooks" not in state.values or state.values["webhooks"] == []
    assert s.last_webhooks == []


def test_v1_session_has_no_webhooks():
    s = Session.create("v1-1", make_request(), Variant.V3, mock_ports())
    s.send(CandidateJoined(ts=3600.0))
    assert s.last_webhooks == [] and s.ctx.webhook_seq == 0 and s.webhooks_since(0) == []


def test_webhooks_since_raises_on_a_gap():
    s = _session()
    s.send(JOIN)
    s.send(PRECHECK)
    s._graph.update_state(s._config, {"ctx": {**s.ctx.model_dump(mode="json"), "webhook_seq": s.ctx.webhook_seq + 5}})
    with pytest.raises(RuntimeError, match="webhook history has a gap"):
        s.webhooks_since(0)


@pytest.mark.postgres
def test_postgres_checkpointer_round_trips_the_webhook_channel():
    from app.orchestrator.serve import postgres_checkpointer

    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    sid = f"pg-{uuid.uuid4().hex}"
    saver, pool = postgres_checkpointer(dsn)
    try:
        s = Session.create_from_context(sid, v2_ctx(), mock_ports(), RULES, saver)
        s.send(JOIN)
        s.send(PRECHECK)
        for i in range(10):  # more checkpoints than one history page
            s.send(Tick(ts=V2_T0 + 70 + i * 400))
        n = s.ctx.webhook_seq
        assert n >= 2
        pool.close()
        saver, pool = postgres_checkpointer(dsn)  # "restart"
        again = Session.attach(sid, mock_ports(), saver, RULES)
        assert [w["seq"] for w in again.webhooks_since(0)] == list(range(1, n + 1))
        assert again.ctx.webhook_seq == n and again.last_webhooks == []  # the last tick changed nothing
    finally:
        try:
            saver.delete_thread(sid)
        finally:
            pool.close()


def test_webhooks_since_reads_history_in_bounded_pages(monkeypatch):
    from app.orchestrator.store import graph as graph_module

    s = _session()
    s.send(JOIN)
    s.send(PRECHECK)
    for i in range(graph_module._HISTORY_PAGE * 2):
        s.send(Tick(ts=V2_T0 + 70 + i * 400))
    limits = []
    real = s._graph.get_state_history

    def spy(config, **kw):
        limits.append(kw.get("limit"))
        return real(config, **kw)

    monkeypatch.setattr(s._graph, "get_state_history", spy)
    s.webhooks_since(0)
    assert len(limits) > 1 and set(limits) == {graph_module._HISTORY_PAGE}
