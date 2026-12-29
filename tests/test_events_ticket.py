"""The HR live stream opens with a short-lived events-only ticket, never the login JWT.
Run from the repo root: python -m pytest -q tests/test_events_ticket.py"""
import asyncio
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.requests import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server_proctor import env  # noqa: E402,F401
from backend.app import events, security  # noqa: E402
from backend.app.entities import User  # noqa: E402
from backend.app.routes import hr  # noqa: E402


def _request():
    return Request({"type": "http", "headers": [], "client": ("1.2.3.4", 1)})


def _open(ticket):
    return asyncio.run(hr.stream(_request(), ticket))


def _user(env):  # noqa: F811
    with env.db_session() as d:
        u = User(email="hr@x.io", name="HR", password_hash=security.hash_password("old-pass-1"))
        d.add(u)
        d.flush()
        return u.id, u.password_hash


def _code(ex):
    return ex.value.status_code


def test_stream_rejects_hr_jwt_in_query(env):  # noqa: F811
    uid, ph = _user(env)
    with pytest.raises(HTTPException) as ex:
        _open(security.hr_token(uid, ph))
    assert _code(ex) == 403


def test_ticket_requires_hr(env):  # noqa: F811
    t = security.candidate_token("sid", "cid", 1)
    with env.db_session() as d:
        with pytest.raises(HTTPException) as ex:
            security.require_hr(security.actor(authorization=f"Bearer {t}", token="", db=d))
    assert _code(ex) == 403
    # an events ticket is not a login either
    uid, ph = _user(env)
    with env.db_session() as d:
        with pytest.raises(HTTPException) as ex:
            security.actor(authorization=f"Bearer {security.events_ticket(uid, ph)}", token="", db=d)
    assert _code(ex) == 401


def test_ticket_opens_stream(env):  # noqa: F811
    uid, ph = _user(env)
    with env.db_session() as d:
        a = security.actor(authorization=f"Bearer {security.hr_token(uid, ph)}", token="", db=d)
        ticket = hr.events_ticket(a, d)["ticket"]
    c = security.decode(ticket)
    assert (c["scope"], c["sub"], c["pwf"]) == ("events", uid, security.pw_fingerprint(ph))
    resp = _open(ticket)
    assert resp.media_type == "text/event-stream"
    events._subscribers.clear()  # the generator never ran, so it never unsubscribed


def test_ticket_revoked_by_password_change_or_garbage(env):  # noqa: F811
    uid, ph = _user(env)
    old = security.events_ticket(uid, ph)
    with env.db_session() as d:
        d.get(User, uid).password_hash = security.hash_password("new-pass-2")
    for bad in (old, "garbage", security.encode({"scope": "events", "sub": uid}, 5)):
        with pytest.raises(HTTPException) as ex:
            _open(bad)
        assert _code(ex) == 401
