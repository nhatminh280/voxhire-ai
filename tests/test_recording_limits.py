"""Recording / frame upload routes: part, chunk-index and size limits, and a raw Blob body that lands on disk intact.
Run from the repo root: python -m pytest -q tests/test_recording_limits.py"""
import io
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server_proctor import env  # noqa: E402,F401
from backend.app import security, services as sv  # noqa: E402
from backend.app.db import get_db  # noqa: E402
from backend.app.entities import Candidate, Case, IntegrityEvent, PhaseSession, RecordingPart  # noqa: E402
from backend.app.main import app  # noqa: E402
from backend.app.routes import room  # noqa: E402


@pytest.fixture
def client(env):  # noqa: F811
    def _db():
        with env.db_session() as d:
            yield d
    app.dependency_overrides[get_db] = _db
    yield TestClient(app)
    app.dependency_overrides.clear()


def _session(env, status="in_progress", parts=0, part_status="recording"):  # noqa: F811
    with env.db_session() as d:
        cand = Candidate(full_name="Lan")
        d.add(cand)
        d.flush()
        case = Case(candidate_id=cand.id, candidate_name="Lan", position="Dev")
        d.add(case)
        d.flush()
        s = PhaseSession(case_id=case.id, order=1, type="oa", mode="proctored", status=status, structure={},
                         consent_at=sv.now() if hasattr(sv, "now") else None, live={})
        d.add(s)
        d.flush()
        ids = []
        for _ in range(parts):
            p = RecordingPart(session_id=s.id, status=part_status)
            d.add(p)
            d.flush()
            ids.append(p.id)
        return s.id, case.id, s.link_version, ids


def _auth(sid, cid, v):
    return {"Authorization": f"Bearer {security.candidate_token(sid, cid, v)}"}


def _put(client, sid, cid, v, rid, n, body=b"x", ctype="video/webm"):
    h = _auth(sid, cid, v)
    if ctype is not None:
        h["Content-Type"] = ctype
    return client.put(f"/api/room/{sid}/recordings/{rid}/chunks/{n}", content=body, headers=h)


def test_start_part_refused_unless_running(env, client):  # noqa: F811
    sid, cid, v, _ = _session(env, status="evaluating")
    r = client.post(f"/api/room/{sid}/recordings", headers=_auth(sid, cid, v))
    assert (r.status_code, r.json()["detail"]) == (409, "not_running")


def test_start_part_when_running(env, client):  # noqa: F811
    sid, cid, v, _ = _session(env)
    r = client.post(f"/api/room/{sid}/recordings", headers=_auth(sid, cid, v))
    assert r.status_code == 200


def test_too_many_parts(env, client):  # noqa: F811
    sid, cid, v, _ = _session(env, parts=sv.MAX_PARTS_PER_SESSION, part_status="ready")
    r = client.post(f"/api/room/{sid}/recordings", headers=_auth(sid, cid, v))
    assert (r.status_code, r.json()["detail"]) == (429, "too_many_parts")


@pytest.mark.parametrize("n,code", [(-1, 422), (5000, 422), (4999, 200), (0, 200)])
def test_chunk_index_bounds(env, client, n, code):  # noqa: F811
    sid, cid, v, (rid,) = _session(env, parts=1)
    (env.media / sid / "rec" / rid).mkdir(parents=True)
    r = _put(client, sid, cid, v, rid, n)
    assert r.status_code == code
    if code == 422:
        assert r.json()["detail"] == "chunk_index_out_of_range"


def test_session_quota(env, client, monkeypatch):  # noqa: F811
    sid, cid, v, (rid,) = _session(env, parts=1)
    d = env.media / sid / "rec" / rid
    d.mkdir(parents=True)
    (d / "00000.bin").write_bytes(b"a" * 10)
    monkeypatch.setattr(sv, "MAX_SESSION_MEDIA_BYTES", 15)
    assert _put(client, sid, cid, v, rid, 1, b"b" * 5).status_code == 200
    r = _put(client, sid, cid, v, rid, 2, b"c")
    assert (r.status_code, r.json()["detail"]) == (413, "session_quota_exceeded")


def test_session_media_bytes_missing_dir(env):  # noqa: F811
    assert sv.session_media_bytes("nope") == 0


def test_chunk_after_phase_end_is_kept(env, client):  # noqa: F811
    sid, cid, v, (rid,) = _session(env, status="evaluating", parts=1)
    (env.media / sid / "rec" / rid).mkdir(parents=True)
    assert _put(client, sid, cid, v, rid, 0).status_code == 200


@pytest.mark.parametrize("ctype", ["video/webm", None, "application/octet-stream"])
def test_raw_blob_lands_intact(env, client, ctype):  # noqa: F811
    sid, cid, v, (rid,) = _session(env, parts=1)
    (env.media / sid / "rec" / rid).mkdir(parents=True)
    body = bytes(range(256)) * 40
    assert _put(client, sid, cid, v, rid, 3, body, ctype).status_code == 200
    assert (env.media / sid / "rec" / rid / "00003.bin").read_bytes() == body
    with env.db_session() as d:
        assert d.get(RecordingPart, rid).chunks == 4


def test_blocking_work_is_in_plain_functions(env):  # noqa: F811
    import inspect
    assert not inspect.iscoroutinefunction(room._store_chunk)
    assert not inspect.iscoroutinefunction(room._store_frames)
    assert not inspect.iscoroutinefunction(room.start_part)


def test_frames_stored_and_oversize_skipped(env, client):  # noqa: F811
    sid, cid, v, _ = _session(env)
    with env.db_session() as d:
        d.add(IntegrityEvent(session_id=sid, episode_id="ep1", kind="gaze_away", severity="high", details={},
                            started_at=sv.now()))
    files = [("files", (f"{i}.jpg", io.BytesIO(b"j" * (400_001 if i == 1 else 10)), "image/jpeg")) for i in range(9)]
    r = client.post(f"/api/room/{sid}/integrity/ep1/frames", files=files, headers=_auth(sid, cid, v))
    assert r.status_code == 200 and r.json() == {"frames": 6}  # 7 read, one over 400 000 bytes dropped
