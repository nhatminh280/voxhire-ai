"""B14: silent-proctoring checkpoints (worker POST, HR/service GET).

The route guards run for real here (the conftest override is popped): the
worker's service key writes, the owning HR may read, everyone else is
refused. DB-gated like test_interviews_api (needs TEST_DATABASE_URL).
"""

import io
from uuid import uuid4

import pytest
from app.config import settings

SERVICE_KEY = "test-service-key"

CV_BYTES = b"Nguyen Van A\nSkills\nPython, FastAPI\n"


def _cp(cid="iid:tab_switch:1000.000", **over):
    cp = {
        "checkpoint_id": cid,
        "kind": "tab_switch",
        "start_ts": 1000.0,
        "end_ts": 1004.0,
        "start_s": 12.5,
        "end_s": 16.5,
        "n_signals": 2,
        "note": "Chuyen tab (2 tin hieu)",
    }
    cp.update(over)
    return cp


async def _create(client) -> str:
    resp = await client.post(
        "/api/v1/interviews/generate-link",
        data={
            "jd_text": "We need a Python/FastAPI backend engineer.",
            "position": "Backend Engineer",
        },
        files={"cv_file": ("cv.txt", io.BytesIO(CV_BYTES), "text/plain")},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["interview_id"]


@pytest.fixture
def real_guard(monkeypatch):
    """Run the real interview route guards with a known service key."""
    from app.api.deps import CANDIDATE_OR_STAFF, STAFF_ONLY
    from app.main import app

    monkeypatch.setattr(settings, "internal_service_key", SERVICE_KEY)
    popped = {
        dep: app.dependency_overrides.pop(dep.dependency, None)
        for dep in (CANDIDATE_OR_STAFF, STAFF_ONLY)
    }
    yield
    for dep, override in popped.items():
        if override is not None:
            app.dependency_overrides[dep.dependency] = override


def _svc():
    return {"X-Service-Key": SERVICE_KEY}


def _url(iid):
    return f"/api/v1/interviews/{iid}/proctor-checkpoints"


async def _push(client, iid, *cps, headers=None):
    return await client.post(
        _url(iid), json={"checkpoints": list(cps)}, headers=headers or _svc()
    )


async def _read(client, iid):
    resp = await client.get(_url(iid), headers={"Authorization": f"Bearer {client.hr_token}"})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_one_checkpoint_round_trips(app_client, real_guard):
    iid = await _create(app_client)
    resp = await _push(app_client, iid, _cp())
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True, "count": 1}
    assert await _read(app_client, iid) == [_cp()]


async def test_resend_with_larger_values_overwrites(app_client, real_guard):
    iid = await _create(app_client)
    await _push(app_client, iid, _cp())
    await _push(
        app_client,
        iid,
        _cp(end_ts=1013.9, end_s=26.4, n_signals=5, note="Chuyen tab (5 tin hieu)"),
    )
    rows = await _read(app_client, iid)
    assert len(rows) == 1
    assert rows[0]["end_ts"] == 1013.9
    assert rows[0]["end_s"] == 26.4
    assert rows[0]["n_signals"] == 5
    assert rows[0]["note"] == "Chuyen tab (5 tin hieu)"


async def test_two_ids_make_two_checkpoints_ordered_by_start_s(
    app_client, real_guard
):
    iid = await _create(app_client)
    later = _cp("iid:gaze_away:2000.000", kind="gaze_away", start_s=900.0, end_s=905.0)
    await _push(app_client, iid, later, _cp())
    rows = await _read(app_client, iid)
    assert [r["checkpoint_id"] for r in rows] == [
        "iid:tab_switch:1000.000",
        "iid:gaze_away:2000.000",
    ]


async def test_late_older_copy_keeps_the_larger_values(app_client, real_guard):
    iid = await _create(app_client)
    await _push(
        app_client,
        iid,
        _cp(end_ts=1013.9, end_s=26.4, n_signals=5, note="Chuyen tab (5 tin hieu)"),
    )
    # The older request arrives second: it must not shrink the checkpoint.
    await _push(app_client, iid, _cp())
    rows = await _read(app_client, iid)
    assert len(rows) == 1
    assert rows[0]["end_ts"] == 1013.9
    assert rows[0]["end_s"] == 26.4
    assert rows[0]["n_signals"] == 5
    assert rows[0]["note"] == "Chuyen tab (5 tin hieu)"


async def test_same_id_twice_in_one_request_and_empty_list(app_client, real_guard):
    iid = await _create(app_client)
    resp = await _push(app_client, iid, _cp(), _cp(n_signals=3, end_s=20.0))
    assert resp.status_code == 200, resp.text
    rows = await _read(app_client, iid)
    assert len(rows) == 1 and rows[0]["n_signals"] == 3 and rows[0]["end_s"] == 20.0
    empty = await _push(app_client, iid)
    assert empty.json() == {"ok": True, "count": 0}


async def test_checkpoints_are_scoped_to_their_interview(app_client, real_guard):
    a, b = await _create(app_client), await _create(app_client)
    await _push(app_client, a, _cp())
    assert len(await _read(app_client, a)) == 1
    assert await _read(app_client, b) == []


async def test_no_checkpoints_reads_as_empty_list(app_client, real_guard):
    iid = await _create(app_client)
    resp = await app_client.get(_url(iid), headers=_svc())
    assert resp.status_code == 200
    assert resp.json() == []


async def test_post_refuses_everything_but_the_service_key(app_client, real_guard):
    from app.services.auth_service import create_candidate_token

    iid = await _create(app_client)
    body = {"checkpoints": [_cp()]}

    assert (await app_client.post(_url(iid), json=body)).status_code == 401
    wrong = await app_client.post(
        _url(iid), json=body, headers={"X-Service-Key": "nope"}
    )
    assert wrong.status_code == 401
    hr = await app_client.post(
        _url(iid), json=body, headers={"Authorization": f"Bearer {app_client.hr_token}"}
    )
    assert hr.status_code == 403
    cand = await app_client.post(
        _url(iid),
        json=body,
        headers={"X-Candidate-Token": create_candidate_token(iid, None)},
    )
    assert cand.status_code == 403
    assert await _read(app_client, iid) == []


async def test_get_is_staff_only(app_client, real_guard):
    from app.services.auth_service import create_candidate_token

    iid = await _create(app_client)
    await _push(app_client, iid, _cp())

    assert (await app_client.get(_url(iid))).status_code == 401
    cand = await app_client.get(
        _url(iid), headers={"X-Candidate-Token": create_candidate_token(iid, None)}
    )
    assert cand.status_code == 403
    svc = await app_client.get(_url(iid), headers=_svc())
    assert svc.status_code == 200 and len(svc.json()) == 1


async def test_get_refuses_another_hr_user(app_client, real_guard):
    iid = await _create(app_client)
    reg = await app_client.post(
        "/api/v1/auth/register",
        json={
            "username": "Other HR",
            "email": "other.hr@example.com",
            "password": "pw-123456",
        },
    )
    assert reg.status_code == 201, reg.text
    other = await app_client.get(
        _url(iid), headers={"Authorization": f"Bearer {reg.json()['access_token']}"}
    )
    assert other.status_code == 403


async def test_unknown_interview_is_404(app_client, real_guard):
    missing = str(uuid4())
    assert (await _push(app_client, missing, _cp())).status_code == 404
    get = await app_client.get(_url(missing), headers=_svc())
    assert get.status_code == 404


async def test_invalid_body_is_422(app_client, real_guard):
    iid = await _create(app_client)
    no_id = {k: v for k, v in _cp().items() if k != "checkpoint_id"}
    resp = await app_client.post(
        _url(iid), json={"checkpoints": [no_id]}, headers=_svc()
    )
    assert resp.status_code == 422
    zero = await _push(app_client, iid, _cp(n_signals=0))
    assert zero.status_code == 422
