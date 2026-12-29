"""Candidate links end with their phase, and no link token reaches the access log.
Run from the repo root: python -m pytest -q tests/test_link_hardening.py"""
import logging
from datetime import timedelta
from types import SimpleNamespace

import jwt
import pytest

from backend.app import main, services as sv


def _session(type_="interview", when=None, minutes=60):
    return SimpleNamespace(id="sid", case_id="cid", link_version=3, type=type_, scheduled_at=when, duration_min=minutes)


def _ttl(url):
    c = jwt.decode(url.split("?t=")[1], options={"verify_signature": False})
    assert (c["sub"], c["v"]) == ("sid", 3)
    return timedelta(seconds=c["exp"] - sv.now().timestamp())


@pytest.mark.parametrize("url", [sv.candidate_url, sv.reschedule_url])
def test_link_ends_after_its_phase(url):
    start = sv.now() + timedelta(days=3)
    for type_, window in (("interview", timedelta(hours=2)), ("oa", sv.OA_WINDOW)):
        left = _ttl(url(_session(type_, start)))
        # the window, a start at its last minute, then the grace for late uploads
        assert abs(left - (timedelta(days=3, hours=1) + window + sv.LINK_GRACE)) < timedelta(minutes=2)


def test_link_without_a_time_keeps_the_default():
    assert timedelta(days=44) < _ttl(sv.candidate_url(_session())) <= timedelta(days=45)


def test_access_log_hides_tokens():
    r = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                          ("1.2.3.4:5", "GET", "/api/events?a=1&token=eyJhbGc.x.y&b=2", "1.1", 200), None)
    assert logging.getLogger("uvicorn.access").filter(r)
    assert r.getMessage() == '1.2.3.4:5 - "GET /api/events?a=1&token=***&b=2 HTTP/1.1" 200'
    assert main.app
