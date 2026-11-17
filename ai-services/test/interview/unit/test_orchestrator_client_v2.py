"""Orchestrator v2 client + driver wiring: contract header, worker key, ``get_session``, ``event_id``.

Pin tests (green right after the new keyword arguments exist; they guard v1 staying unchanged):
``test_v1_client_sends_no_v2_headers`` and ``test_v1_driver_adds_no_event_id``.
"""

import re

import httpx
import pytest

from app.agents.interview import orchestrator_path as op
from app.agents.interview.orchestrator_path import EventIds, OrchestratorClient, OrchestratorDriver
from app.config import Settings
from app.contracts import EVENT_ID_PATTERN
from test.interview.unit.test_orchestrator_path import FakeBackend, FakeClient, FakeSession


def _client(contract, handler, key="wk"):
    return OrchestratorClient("http://o", contract=contract, service_key=key,
                              transport=httpx.MockTransport(handler))


def _recorder():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    return seen, handler


async def test_v2_client_sends_contract_header_and_key_on_post_and_get():
    seen, handler = _recorder()
    client = _client("v2", handler)
    await client.create_session({"a": 1})
    await client.send("s-1", {"type": "tick"})
    await client.get_session("s-1")
    await client.vocabulary("s-1")
    assert len(seen) == 4
    for request in seen:
        assert request.headers["X-Contract-Version"] == "2.0"
        assert request.headers["X-Service-Key"] == "wk"


async def test_v2_client_strips_the_key_like_the_server():
    seen, handler = _recorder()
    await _client("v2", handler, key="wk \n").get_session("s-1")
    assert seen[0].headers["X-Service-Key"] == "wk"


async def test_v1_client_sends_no_v2_headers():
    seen, handler = _recorder()
    client = OrchestratorClient("http://o", transport=httpx.MockTransport(handler))
    await client.create_session({})
    await client.send("s-1", {"type": "tick"})
    await client.vocabulary("s-1")
    assert len(seen) == 3
    for request in seen:
        assert "x-contract-version" not in request.headers
        assert "x-service-key" not in request.headers


@pytest.mark.parametrize("key", ["", "   \n"])
def test_v2_client_without_key_refuses_to_build(key):
    with pytest.raises(ValueError) as err:
        OrchestratorClient("http://o", contract="v2", service_key=key)
    assert "ORCH_KEY_WORKER" in str(err.value)


async def test_get_session_path():
    seen, handler = _recorder()
    out = await _client("v2", handler).get_session("s-1")
    assert out == {"ok": True}
    assert seen[0].method == "GET" and seen[0].url.path == "/sessions/s-1"


def test_client_repr_hides_the_key():
    client = OrchestratorClient("http://o", contract="v2", service_key="sekret-key-123")
    assert "sekret-key-123" not in repr(client)


def test_event_ids_are_safe_and_increasing():
    ids = EventIds("AJ_x/y z")
    assert [ids.next(), ids.next()] == ["w-AJ_xyz-1", "w-AJ_xyz-2"]
    assert re.fullmatch(EVENT_ID_PATTERN, ids.next())


def test_event_ids_edge_cases():
    assert EventIds("///").next() == "w-job-1"
    long = EventIds("a" * 500).next()
    assert re.fullmatch(EVENT_ID_PATTERN, long) and len(long) <= 128


class V2Client(FakeClient):
    """FakeClient with ``get_session`` (the v1 fake has none)."""

    async def get_session(self, session_id: str) -> dict:
        return {"session_id": session_id}

    async def send(self, interview_id: str, event: dict) -> dict:
        snapshot = dict(event)  # what went over the wire on this attempt
        result = await super().send(interview_id, snapshot)
        return result


def _driver(contract, *, event_ids=None, client=None):
    log: list[str] = []
    client = client or V2Client()
    driver = OrchestratorDriver(
        client, FakeBackend(log), "iv-1", max_failures=3, unreachable_s=60.0,
        user_busy=lambda: False, contract=contract, event_ids=event_ids)
    driver.session = FakeSession(log)
    driver._ready.set()
    return driver, client


async def test_v2_driver_adds_event_id_except_tick():
    driver, client = _driver("v2", event_ids=EventIds("job-1"))
    await driver._send({"type": "candidate_left"})
    await driver._send({"type": "tick"})
    await driver._send({"type": "candidate_rejoined"})
    assert client.events[0] == {"type": "candidate_left", "event_id": "w-job-1-1"}
    assert client.events[1] == {"type": "tick"}
    assert client.events[2] == {"type": "candidate_rejoined", "event_id": "w-job-1-2"}


async def test_v2_driver_keeps_an_existing_event_id():
    driver, client = _driver("v2", event_ids=EventIds("job-1"))
    await driver._send({"type": "candidate_left", "event_id": "mine-1"})
    assert client.events == [{"type": "candidate_left", "event_id": "mine-1"}]


async def test_v2_driver_without_event_ids_builds_its_own():
    driver, client = _driver("v2")
    await driver._send({"type": "candidate_left"})
    assert re.fullmatch(EVENT_ID_PATTERN, client.events[0]["event_id"])


async def test_bootstrap_retry_resends_the_same_event_id(monkeypatch):
    monkeypatch.setattr(op, "BOOTSTRAP_RETRY_S", 0)
    client = V2Client({"candidate_joined": [httpx.ConnectError("down")]})
    driver, _ = _driver("v2", event_ids=EventIds("job-1"), client=client)
    await driver._post_retry({"type": "candidate_joined"})
    ids = [e["event_id"] for e in client.events if e["type"] == "candidate_joined"]
    assert len(ids) == 2 and ids[0] == ids[1]


async def test_v1_driver_adds_no_event_id():
    driver, client = _driver("v1", event_ids=EventIds("job-1"))
    await driver._send({"type": "candidate_left"})
    await driver._send({"type": "tick"})
    assert client.events == [{"type": "candidate_left"}, {"type": "tick"}]


def test_settings_key_not_in_repr(monkeypatch):
    monkeypatch.delenv("ORCHESTRATOR_CONTRACT", raising=False)
    monkeypatch.delenv("ORCH_KEY_WORKER", raising=False)
    settings = Settings(_env_file=None, orch_key_worker="x-secret-worker")
    assert "x-secret-worker" not in repr(settings)
    assert settings.orch_key_worker == "x-secret-worker"
    assert settings.orchestrator_contract == ""
