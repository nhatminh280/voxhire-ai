"""HR login has no attempt limit (a teammate's typos must not lock the shared account).
Run from the repo root: python -m pytest -q tests/test_login.py"""
from backend.app.entities import User
from backend.app.security import hash_password
from test_recording_limits import client  # noqa: F401
from test_server_proctor import env  # noqa: F401


def test_wrong_passwords_never_block_the_right_one(env, client):  # noqa: F811
    with env.db_session() as d:
        d.add(User(email="hr@x.io", password_hash=hash_password("right-pass-1")))
    for _ in range(12):
        r = client.post("/api/auth/login", json={"email": "HR@x.io", "password": "wrong"})
        assert (r.status_code, r.json()["detail"]) == (401, "invalid_credentials")
    assert client.post("/api/auth/login", json={"email": "hr@x.io", "password": "right-pass-1"}).status_code == 200
