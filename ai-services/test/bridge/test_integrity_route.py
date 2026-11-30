"""Bridge /integrity: key, 200 RiskResult, 422 for a bad body, 413 above the event cap, ids-only logs."""
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import bridge_router
from app.config import settings
from app.proctor.risk import assess
from app.proctor.risk_models import RiskRequest, RiskResult
from test.proctor.risk_helpers import HOUR, T0

URL = "/api/v1/bridge/integrity"
HEAD = {"X-Service-Key": "k"}


def body(events=(), **kw):
    b = {"phase": "oa", "language": "vi", "started_at": T0, "ended_at": T0 + HOUR,
         "recording_parts": [{"started_at": T0, "ended_at": T0 + HOUR}], "events": list(events)}
    b.update(kw)
    return b


def event(i, kind="tab_hidden", **kw):
    e = {"id": f"e{i}", "kind": kind, "started_at": T0 + 10 + i, "ended_at": T0 + 12 + i}
    e.update(kw)
    return e


@pytest.fixture
def http(monkeypatch):
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    app = FastAPI()
    app.include_router(bridge_router.router)
    return TestClient(app)


def test_key_required(http, monkeypatch):
    assert http.post(URL, json=body()).status_code == 401
    assert http.post(URL, json=body(), headers={"X-Service-Key": "wrong"}).status_code == 401
    monkeypatch.setattr(settings, "ai_bridge_key", "")
    assert http.post(URL, json=body(), headers=HEAD).status_code == 503


def test_200_is_the_risk_result(http):
    payload = body([event(1), event(2, kind="paste", details={"text": "secret words"})])
    r = http.post(URL, json=payload, headers=HEAD)
    assert r.status_code == 200
    assert r.json() == assess(RiskRequest(**payload)).model_dump(mode="json")
    RiskResult(**r.json())


def test_live_call_with_open_part_returns_the_alert(http):
    # mid-phase: the backend sends the open recording part with no end; the alert is in the JSON
    payload = body([event(i, kind="tab_switch") for i in range(6)])
    payload.update(server_checking=True, server_checked=False,
                   recording_parts=[{"started_at": payload["started_at"], "ended_at": None}])
    r = http.post(URL, json=payload, headers=HEAD)
    assert r.status_code == 200 and r.json()["alert"] == "Chuyển tab: 6 lần trong vòng 5 phút."


def test_extra_keys_are_ignored(http):
    r = http.post(URL, json=body(session_id="s1", candidate_name="x"), headers=HEAD)
    assert r.status_code == 200


@pytest.mark.parametrize("bad", [{"phase": "exam"}, {"language": "fr"}, {"started_at": "not a time"},
                                 {"events": [{"id": "e1"}]}, {"events": "none"}])
def test_bad_body_is_422(http, bad):
    assert http.post(URL, json=body(**bad), headers=HEAD).status_code == 422


def test_missing_required_field_is_422(http):
    assert http.post(URL, json={"phase": "oa"}, headers=HEAD).status_code == 422


def test_event_cap(http):
    at_cap = body([event(i) for i in range(bridge_router.MAX_INTEGRITY_EVENTS)])
    assert http.post(URL, json=at_cap, headers=HEAD).status_code == 200
    over = body([event(i) for i in range(bridge_router.MAX_INTEGRITY_EVENTS + 1)])
    r = http.post(URL, json=over, headers=HEAD)
    assert r.status_code == 413
    assert r.json()["detail"] == "too_many_events"


def test_log_has_no_event_details(http, caplog):
    caplog.set_level(logging.DEBUG)
    payload = body([event(1, kind="paste", details={"text": "very secret clipboard words"})])
    assert http.post(URL, json=payload, headers=HEAD).status_code == 200
    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "bridge integrity" in logged
    assert "very secret clipboard words" not in logged


def test_event_details_other_than_the_whitelist_are_dropped(http):
    marker = event(0, kind="device_change", details={"inventory": True, "devices": ["Minh's AirPods"]})
    payload = body([marker], server_checked=True)
    clean = body([event(0, kind="device_change", details={"inventory": True})], server_checked=True)
    r = http.post(URL, json=payload, headers=HEAD)
    assert r.status_code == 200 and r.json() == http.post(URL, json=clean, headers=HEAD).json()
    assert r.json()["level"] == "low"
