"""BackendClient sends the internal service key on every backend call.

The backend's interview routes are guarded (HR owner / candidate link /
service key); the worker-only ones — transcript append, ui-command,
switch-mode — accept nothing else, so a call without the key would 401.
"""

import httpx
import pytest

from app.infra.backend_client import BackendClient


class _Response:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return {"ok": True}


@pytest.fixture
def seen(monkeypatch):
    calls: list[tuple[str, str, dict | None]] = []

    class _Client:
        def __init__(self, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return None

        async def get(self, url, headers=None, **_):
            calls.append(("GET", url, headers))
            return _Response()

        async def post(self, url, headers=None, **_):
            calls.append(("POST", url, headers))
            return _Response()

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    return calls


async def test_every_call_carries_the_service_key(seen):
    client = BackendClient("http://backend:8000", service_key="k")

    await client.fetch_interview_context("iv")
    await client.end_interview("iv")
    await client.switch_mode("iv", "code")
    await client.ui_command("iv", "ui:problem", {"index": 0})
    await client.append_transcript_turn("iv", "agent", "Hello")
    await client.append_transcript_turn("iv", "candidate", "Hi")

    assert len(seen) == 6
    assert all(headers == {"X-Service-Key": "k"} for _, _, headers in seen)


async def test_no_key_configured_sends_no_header(seen):
    client = BackendClient("http://backend:8000")

    await client.fetch_interview_context("iv")

    assert seen == [("GET", "http://backend:8000/api/v1/interviews/iv", None)]
