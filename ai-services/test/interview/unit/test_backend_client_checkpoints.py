"""BackendClient.upsert_proctor_checkpoints: service key, body, never raises."""

import logging

import httpx
import pytest

from app.contracts import ProctorCheckpoint
from app.infra.backend_client import BackendClient


def _cp(n=2):
    return ProctorCheckpoint(
        checkpoint_id="iv:gaze_away:1000.000", kind="gaze_away", start_ts=1000.0,
        end_ts=1006.0, start_s=0.0, end_s=6.0, n_signals=n,
        note="Nhìn ra ngoài màn hình (2 tín hiệu trong khoảng 6 giây)",
    )


class _Response:
    def __init__(self, status):
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            req = httpx.Request("POST", "http://x")
            raise httpx.HTTPStatusError("boom", request=req, response=httpx.Response(self.status_code, request=req))


def _patch(monkeypatch, status=200, error=None):
    calls: list[dict] = []

    class _Client:
        def __init__(self, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return None

        async def post(self, url, headers=None, json=None, **_):
            calls.append({"url": url, "headers": headers, "json": json})
            if error is not None:
                raise error
            return _Response(status)

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    return calls


async def test_upsert_posts_the_checkpoints_with_the_service_key(monkeypatch):
    calls = _patch(monkeypatch)
    client = BackendClient("http://backend:8000", service_key="k")
    cp = _cp()

    assert await client.upsert_proctor_checkpoints("iv", [cp]) is True

    assert calls == [{
        "url": "http://backend:8000/api/v1/interviews/iv/proctor-checkpoints",
        "headers": {"X-Service-Key": "k"},
        "json": {"checkpoints": [cp.model_dump()]},
    }]


async def test_upsert_404_returns_false_and_logs_counts_only(monkeypatch, caplog):
    _patch(monkeypatch, status=404)
    client = BackendClient("http://backend:8000", service_key="k")

    with caplog.at_level(logging.WARNING):
        assert await client.upsert_proctor_checkpoints("iv", [_cp(), _cp(3)]) is False

    msgs = [r.getMessage() for r in caplog.records]
    assert len(msgs) == 1
    assert "404" in msgs[0] and "2 checkpoints" in msgs[0]
    assert "gaze_away" not in msgs[0] and "Nhìn" not in msgs[0]


async def test_upsert_network_error_returns_false(monkeypatch, caplog):
    _patch(monkeypatch, error=httpx.ConnectError("secret-host down"))
    client = BackendClient("http://backend:8000")

    with caplog.at_level(logging.WARNING):
        assert await client.upsert_proctor_checkpoints("iv", [_cp()]) is False

    msgs = [r.getMessage() for r in caplog.records]
    assert len(msgs) == 1 and "ConnectError" in msgs[0] and "secret-host" not in msgs[0]
