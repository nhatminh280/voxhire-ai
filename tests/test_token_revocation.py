"""A password change revokes older HR JWTs (fingerprint of the password hash in the token, no DB column).
Run from the repo root: python -m pytest -q tests/test_token_revocation.py"""
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server_proctor import env  # noqa: E402,F401
from backend.app import security  # noqa: E402
from backend.app.entities import User  # noqa: E402
from backend.app.routes import auth  # noqa: E402


def _bearer(t):
    return f"Bearer {t}"


def test_token_issued_before_password_change_is_rejected(env):  # noqa: F811
    with env.db_session() as d:
        d.add(User(email="hr@x.io", name="HR", password_hash=security.hash_password("old-pass-1")))
    with env.db_session() as d:
        a = auth.login(auth.Login(email="hr@x.io", password="old-pass-1"), d)["token"]
        assert security.actor(authorization=_bearer(a), token="", db=d).scope == "hr"
        who = security.actor(authorization=_bearer(a), token="", db=d)
        b = auth.change_password(auth.Password(current="old-pass-1", new="new-pass-2"), who, d)["token"]
    with env.db_session() as d:
        with pytest.raises(HTTPException) as ex:
            security.actor(authorization=_bearer(a), token="", db=d)
        assert (ex.value.status_code, ex.value.detail) == (401, "token_revoked")
        assert security.actor(authorization=_bearer(b), token="", db=d).scope == "hr"


def test_token_without_fingerprint_is_rejected(env):  # noqa: F811
    with env.db_session() as d:
        u = User(email="hr@x.io", name="HR", password_hash=security.hash_password("old-pass-1"))
        d.add(u)
        d.flush()
        old = security.encode({"scope": "hr", "sub": u.id}, 60)
        with pytest.raises(HTTPException) as ex:
            security.actor(authorization=_bearer(old), token="", db=d)
        assert (ex.value.status_code, ex.value.detail) == (401, "token_revoked")


def test_candidate_tokens_unaffected(env):  # noqa: F811
    class NoDb:
        def get(self, *a, **k):
            raise AssertionError("candidate tokens must not query users")

        scalars = get

    t = security.candidate_token("sid", "cid", 1)
    a = security.actor(authorization=_bearer(t), token="", db=NoDb())
    assert (a.scope, a.sub) == ("candidate", "sid")
