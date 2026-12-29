"""Recordings in an S3-compatible bucket (media_store): a part starts a multipart upload and the browser gets presigned
part URLs, its 10 s ping counts parts, the merge completes + remuxes + uploads back, HR's link redirects to the bucket,
retention deletes the object, and every bucket failure falls back or retries like a disk error. The bucket is a fake
here; tests/test_media_store_s3.py runs media_store against a real S3 server. Run from the repo root:
    python -m pytest -q tests/test_media_bucket.py
"""
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server_proctor import env  # noqa: E402,F401
from test_recording_limits import _auth, _session, client  # noqa: E402,F401
from backend.app import media_store, security, services as sv  # noqa: E402
from backend.app.entities import PhaseSession, RecordingPart  # noqa: E402


class FakeBucket:
    def __init__(self):
        self.uploads = {}  # rid -> list of uploaded part bytes (None: no upload open)
        self.objects = {}  # rid -> bytes
        self.fail = set()  # names of the calls that raise StoreError
        self.calls = []

    def _maybe_fail(self, name):
        self.calls.append(name)
        if name in self.fail:
            raise media_store.StoreError(f"{name} failed")

    def start_upload(self, sid, rid):
        self._maybe_fail("start_upload")
        self.uploads[rid] = []
        return "up-" + rid

    def part_url(self, sid, rid, part):
        self._maybe_fail("part_url")
        return f"https://bucket.test/{sid}/rec/{rid}.webm?partNumber={part}"

    def complete(self, sid, rid):
        self._maybe_fail("complete")
        parts = self.uploads.pop(rid, None)
        if parts:
            self.objects[rid] = b"".join(parts)
        return rid in self.objects

    def download(self, sid, rid, path):
        self._maybe_fail("download")
        Path(path).write_bytes(self.objects[rid])

    def upload(self, sid, rid, path):
        self._maybe_fail("upload")
        self.objects[rid] = Path(path).read_bytes()

    def exists(self, sid, rid):
        self._maybe_fail("exists")
        return rid in self.objects

    def view_url(self, sid, rid):
        return f"https://bucket.test/{sid}/rec/{rid}.webm?signed=1"

    def delete(self, sid, rid):
        self._maybe_fail("delete")
        self.objects.pop(rid, None)
        self.uploads.pop(rid, None)


@pytest.fixture
def bucket(monkeypatch):
    b = FakeBucket()
    monkeypatch.setattr(media_store, "enabled", lambda: True)
    monkeypatch.setattr(media_store, "uploads_allowed", lambda: True)
    for name in ("start_upload", "part_url", "complete", "download", "upload", "exists", "view_url", "delete"):
        monkeypatch.setattr(media_store, name, getattr(b, name))
    monkeypatch.setattr(sv, "_FIN_ACTIVE", set(), raising=False)
    monkeypatch.setattr(sv, "_FIN_FAILS", {}, raising=False)
    return b


def _remux(cmd, **kw):
    """ffmpeg that works: the output is the input with a seek index (a marker here)."""
    src, out = cmd[cmd.index("-i") + 1], cmd[-1]
    Path(out).write_bytes(Path(src).read_bytes() + b"+cues")
    return type("P", (), {"returncode": 0})()


def _bucket_part(env, bucket, data=(b"\x1aE\xdf\xa3part1", b"part2")):  # noqa: F811
    """A graded phase with one part recording to the bucket and its parts already uploaded."""
    sid, ids = env.make(parts=(("recording", 0, 300),))
    rid = ids[0]
    with env.db_session() as d:
        d.get(PhaseSession, sid).status = "done"
    bucket.uploads[rid] = list(data)
    return sid, rid


def _status(env, rid):  # noqa: F811
    with env.db_session() as d:
        return d.get(RecordingPart, rid).status


# ─── start + ping ────────────────────────────────────────────────────────────

def test_start_part_hands_out_bucket_urls(env, client, bucket):  # noqa: F811
    sid, cid, v, _ = _session(env)
    r = client.post(f"/api/room/{sid}/recordings", headers=_auth(sid, cid, v))
    assert r.status_code == 200
    body = r.json()
    rid = body["id"]
    assert body["upload"]["part_bytes"] == media_store.PART_BYTES
    assert body["upload"]["part"] == 1
    assert [u.rsplit("=", 1)[1] for u in body["upload"]["urls"]] == ["1", "2"]
    assert rid in bucket.uploads
    assert not (env.media / sid / "rec" / rid).exists()  # no chunk folder: the part records to the bucket
    assert sv.in_bucket(sid, rid)


def test_start_part_falls_back_to_disk_when_the_bucket_fails(env, client, bucket):  # noqa: F811
    bucket.fail.add("start_upload")
    sid, cid, v, _ = _session(env)
    r = client.post(f"/api/room/{sid}/recordings", headers=_auth(sid, cid, v))
    assert r.status_code == 200
    assert "upload" not in r.json()
    rid = r.json()["id"]
    assert (env.media / sid / "rec" / rid).is_dir()
    assert not sv.in_bucket(sid, rid)
    put = client.put(f"/api/room/{sid}/recordings/{rid}/chunks/0", content=b"abc", headers=_auth(sid, cid, v))
    assert put.status_code == 200  # the disk path still takes chunks


def test_next_part_counts_parts_and_returns_the_next_urls(env, client, bucket):  # noqa: F811
    sid, cid, v, _ = _session(env)
    rid = client.post(f"/api/room/{sid}/recordings", headers=_auth(sid, cid, v)).json()["id"]
    with env.db_session() as d:
        d.get(RecordingPart, rid).last_chunk_at = sv.now() - timedelta(seconds=100)
    r = client.post(f"/api/room/{sid}/recordings/{rid}/next-part", json={"done": 3}, headers=_auth(sid, cid, v))
    assert r.status_code == 200
    assert r.json()["part"] == 4
    assert [u.rsplit("=", 1)[1] for u in r.json()["urls"]] == ["4", "5"]
    with env.db_session() as d:
        p = d.get(RecordingPart, rid)
        assert p.chunks == 3
        assert sv.aware(p.last_chunk_at) > sv.now() - timedelta(seconds=5)  # the idle sweep sees a live part
    # a ping with fewer parts never lowers the count
    client.post(f"/api/room/{sid}/recordings/{rid}/next-part", json={"done": 1}, headers=_auth(sid, cid, v))
    with env.db_session() as d:
        assert d.get(RecordingPart, rid).chunks == 3


def test_next_part_refuses_disk_parts_closed_parts_and_bad_counts(env, client, bucket):  # noqa: F811
    sid, cid, v, ids = _session(env, parts=1)
    (env.media / sid / "rec" / ids[0]).mkdir(parents=True)  # a disk part
    h = _auth(sid, cid, v)
    assert client.post(f"/api/room/{sid}/recordings/{ids[0]}/next-part", json={"done": 0}, headers=h).json()["detail"] \
        == "not_a_bucket_part"
    rid = client.post(f"/api/room/{sid}/recordings", headers=h).json()["id"]
    assert client.post(f"/api/room/{sid}/recordings/{rid}/next-part", json={"done": -1}, headers=h).status_code == 422
    assert client.post(f"/api/room/{sid}/recordings/{rid}/next-part", json={"done": sv.MAX_CHUNKS_PER_PART},
                       headers=h).status_code == 422
    with env.db_session() as d:
        d.get(RecordingPart, rid).status = "processing"
    assert client.post(f"/api/room/{sid}/recordings/{rid}/next-part", json={"done": 1}, headers=h).status_code == 409


def test_next_part_session_quota_counts_bucket_parts(env, client, bucket, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sv, "MAX_SESSION_MEDIA_BYTES", 3 * media_store.PART_BYTES)
    sid, cid, v, _ = _session(env)
    h = _auth(sid, cid, v)
    rid = client.post(f"/api/room/{sid}/recordings", headers=h).json()["id"]
    assert client.post(f"/api/room/{sid}/recordings/{rid}/next-part", json={"done": 2}, headers=h).status_code == 200
    r = client.post(f"/api/room/{sid}/recordings/{rid}/next-part", json={"done": 3}, headers=h)
    assert r.status_code == 413 and r.json()["detail"] == "session_quota_exceeded"


def test_next_part_bucket_down_is_503(env, client, bucket):  # noqa: F811
    sid, cid, v, _ = _session(env)
    h = _auth(sid, cid, v)
    rid = client.post(f"/api/room/{sid}/recordings", headers=h).json()["id"]
    bucket.fail.add("part_url")
    r = client.post(f"/api/room/{sid}/recordings/{rid}/next-part", json={"done": 1}, headers=h)
    assert r.status_code == 503 and r.json()["detail"] == "bucket_unavailable"
    with env.db_session() as d:
        assert d.get(RecordingPart, rid).chunks == 1  # the ping still counted


def test_bucket_pending_bytes_only_counts_open_bucket_parts(env, bucket):  # noqa: F811
    sid, ids = env.make(parts=(("recording", 0, 300), ("recording", 0, 300), ("ready", 0, 300)))
    (env.media / sid / "rec" / ids[1]).mkdir(parents=True)  # the second one records to disk
    with env.db_session() as d:
        for rid in ids:
            d.get(RecordingPart, rid).chunks = 2
        assert sv.bucket_pending_bytes(d, sid) == 2 * media_store.PART_BYTES


def test_bucket_pending_bytes_is_zero_without_a_bucket(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(media_store, "enabled", lambda: False)
    sid, ids = env.make(parts=(("recording", 0, 300),))
    with env.db_session() as d:
        d.get(RecordingPart, ids[0]).chunks = 9
        assert sv.bucket_pending_bytes(d, sid) == 0


# ─── merge ───────────────────────────────────────────────────────────────────

def test_merge_completes_remuxes_keeps_a_copy_and_uploads_it_back(env, bucket, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sv.subprocess, "run", _remux)
    sid, rid = _bucket_part(env, bucket)
    sv.finalize_part(rid)
    assert _status(env, rid) == "ready"
    local = env.media / sid / "rec" / f"{rid}.webm"
    assert local.read_bytes() == b"\x1aE\xdf\xa3part1part2+cues"  # the server check and the thumbnails read this copy
    assert bucket.objects[rid] == b"\x1aE\xdf\xa3part1part2+cues"  # HR's player gets the seekable copy
    assert not (env.media / sid / "rec" / f"{rid}.raw.webm").exists()
    assert sv._FIN_FAILS == {} and sv._FIN_ACTIVE == set()


def test_merge_with_ffmpeg_error_keeps_the_plain_object(env, bucket):  # noqa: F811
    env.ffmpeg_ok = False  # the fixture's ffmpeg exits 1
    sid, rid = _bucket_part(env, bucket)
    sv.finalize_part(rid)
    assert _status(env, rid) == "ready"
    assert (env.media / sid / "rec" / f"{rid}.webm").read_bytes() == b"\x1aE\xdf\xa3part1part2"
    assert "upload" not in bucket.calls  # the bucket already holds that plain copy


def test_merge_with_nothing_uploaded_is_retried_then_failed(env, bucket, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sv.subprocess, "run", _remux)
    sid, rid = _bucket_part(env, bucket, data=())
    sv.finalize_part(rid)
    assert _status(env, rid) == "recording"  # the idle sweep tries again
    sv.finalize_part(rid)
    sv.finalize_part(rid)
    assert _status(env, rid) == "failed"


@pytest.mark.parametrize("call", ["complete", "download", "upload"])
def test_bucket_error_in_the_merge_counts_like_a_disk_error(env, bucket, monkeypatch, call):  # noqa: F811
    monkeypatch.setattr(sv.subprocess, "run", _remux)
    sid, rid = _bucket_part(env, bucket)
    bucket.fail.add(call)
    sv.finalize_part(rid)
    assert _status(env, rid) == "recording"
    rec = env.media / sid / "rec"
    assert not (rec / f"{rid}.raw.webm").exists() and not (rec / f"{rid}.webm").exists()
    assert sv._FIN_FAILS == {rid: 1}
    bucket.fail.clear()
    sv.finalize_part(rid)  # the retry finds the completed object (or the open upload) and finishes
    assert _status(env, rid) == "ready"
    assert bucket.objects[rid] == b"\x1aE\xdf\xa3part1part2+cues"


def test_disk_parts_merge_as_before_with_a_bucket_on(env, bucket, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sv.subprocess, "run", _remux)
    sid, ids = env.make(parts=(("recording", 0, 300),))
    rid = ids[0]
    cdir = env.media / sid / "rec" / rid
    cdir.mkdir(parents=True)
    (cdir / "00000.bin").write_bytes(b"\x1aE\xdf\xa3disk")
    with env.db_session() as d:
        d.get(PhaseSession, sid).status = "done"
        d.get(RecordingPart, rid).chunks = 1
    sv.finalize_part(rid)
    assert _status(env, rid) == "ready"
    assert (env.media / sid / "rec" / f"{rid}.webm").read_bytes() == b"\x1aE\xdf\xa3disk+cues"
    assert not {"complete", "download", "upload"} & set(bucket.calls)


# ─── HR's link ───────────────────────────────────────────────────────────────

def _media(client, rid):  # noqa: F811
    return client.get(f"/api/media/recordings/{rid}", params={"token": security.media_token("rec", rid)},
                      follow_redirects=False)


def test_media_link_redirects_to_the_bucket(env, client, bucket):  # noqa: F811
    sid, rid = _bucket_part(env, bucket)
    bucket.objects[rid] = b"video"
    r = _media(client, rid)
    assert r.status_code == 307
    assert r.headers["location"] == f"https://bucket.test/{sid}/rec/{rid}.webm?signed=1"


def test_media_link_serves_the_disk_copy_when_the_bucket_has_none_or_fails(env, client, bucket):  # noqa: F811
    sid, ids = env.make(parts=(("ready", 0, 300),))
    rid = ids[0]
    (env.media / sid / "rec").mkdir(parents=True, exist_ok=True)
    (env.media / sid / "rec" / f"{rid}.webm").write_bytes(b"on disk")
    r = _media(client, rid)
    assert r.status_code == 200 and r.content == b"on disk"
    bucket.objects[rid] = b"video"
    bucket.fail.add("exists")
    r = _media(client, rid)
    assert r.status_code == 200 and r.content == b"on disk"


def test_media_link_while_still_uploading_is_425(env, client, bucket):  # noqa: F811
    sid, rid = _bucket_part(env, bucket)
    assert _media(client, rid).status_code == 425


# ─── retention ───────────────────────────────────────────────────────────────

def _old_ready_part(env, bucket):  # noqa: F811
    sid, ids = env.make(parts=(("ready", 0, 300),))
    rid = ids[0]
    with env.db_session() as d:
        d.get(RecordingPart, rid).started_at = sv.now() - timedelta(days=400)
    bucket.objects[rid] = b"video"
    rec = env.media / sid / "rec"
    rec.mkdir(parents=True, exist_ok=True)
    (rec / f"{rid}.webm").write_bytes(b"copy")
    return sid, rid


def test_retention_deletes_the_bucket_object_and_the_copy(env, bucket):  # noqa: F811
    sid, rid = _old_ready_part(env, bucket)
    sv.retention()
    assert _status(env, rid) == "deleted"
    assert rid not in bucket.objects
    assert not (env.media / sid / "rec" / f"{rid}.webm").exists()


def test_retention_keeps_the_part_when_the_bucket_delete_fails(env, bucket):  # noqa: F811
    sid, rid = _old_ready_part(env, bucket)
    bucket.fail.add("delete")
    sv.retention()
    assert _status(env, rid) == "ready"  # tried again at the next sweep
    assert (env.media / sid / "rec" / f"{rid}.webm").exists()
    bucket.fail.clear()
    sv.retention()
    assert _status(env, rid) == "deleted"


def test_media_store_is_off_until_all_four_settings_are_set(monkeypatch):
    from backend.app import config
    names = ("MEDIA_S3_ENDPOINT", "MEDIA_S3_BUCKET", "MEDIA_S3_ACCESS_KEY", "MEDIA_S3_SECRET_KEY")
    for n in names:
        monkeypatch.setattr(config, n, "x")
    assert media_store.enabled()
    for n in names:
        monkeypatch.setattr(config, n, "")
        assert not media_store.enabled()
        monkeypatch.setattr(config, n, "x")



# ─── settings boto3 refuses ──────────────────────────────────────────────────

@pytest.mark.parametrize("raw, url", [
    ("s3.eu-central-003.backblazeb2.com", "https://s3.eu-central-003.backblazeb2.com"),  # as the B2 page shows it
    ("https://s3.us-west-004.backblazeb2.com/", "https://s3.us-west-004.backblazeb2.com"),
    ("http://127.0.0.1:9000", "http://127.0.0.1:9000"),
])
def test_endpoint_gets_a_scheme(monkeypatch, raw, url):
    from backend.app import config
    monkeypatch.setattr(config, "MEDIA_S3_ENDPOINT", raw)
    assert media_store.endpoint() == url


def _real_store_with(monkeypatch, endpoint):
    from backend.app import config
    for n, v in (("MEDIA_S3_ENDPOINT", endpoint), ("MEDIA_S3_BUCKET", "b"), ("MEDIA_S3_ACCESS_KEY", "k"),
                 ("MEDIA_S3_SECRET_KEY", "s")):
        monkeypatch.setattr(config, n, v)
    monkeypatch.setattr(media_store, "_client", None)


def test_a_client_boto3_refuses_is_a_store_error(monkeypatch):
    _real_store_with(monkeypatch, "https://bad host with spaces")
    with pytest.raises(media_store.StoreError):
        media_store.start_upload("s", "r")
    with pytest.raises(media_store.StoreError):
        media_store.exists("s", "r")


def test_start_part_records_to_disk_when_the_client_cannot_be_built(env, client, monkeypatch):  # noqa: F811
    _real_store_with(monkeypatch, "https://bad host with spaces")
    monkeypatch.setattr(media_store, "uploads_allowed", lambda: True)  # the CORS rule is fine, the client is not
    sid, cid, v, _ = _session(env)
    r = client.post(f"/api/room/{sid}/recordings", headers=_auth(sid, cid, v))
    assert r.status_code == 200 and "upload" not in r.json()
    assert (env.media / sid / "rec" / r.json()["id"]).is_dir()


# ─── CORS guard ──────────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, status, headers):
        self.status_code, self.headers = status, headers


@pytest.fixture
def cors(monkeypatch):
    from backend.app import config
    _real_store_with(monkeypatch, "s3.eu-central-003.backblazeb2.com")
    monkeypatch.setattr(config, "PUBLIC_URL", "https://vox.example")
    monkeypatch.setattr(media_store, "_cors", {"ok": None, "at": 0.0})
    calls = []
    answer = {"r": _Resp(200, {"access-control-allow-origin": "https://vox.example",
                               "access-control-allow-methods": "GET, PUT, HEAD"})}

    def options(url, headers, timeout):
        calls.append((url, headers))
        if isinstance(answer["r"], Exception):
            raise answer["r"]
        return answer["r"]
    monkeypatch.setattr(media_store.httpx, "options", options)
    return calls, answer


def test_cors_guard_probes_like_the_browser_and_caches(cors):
    calls, _ = cors
    assert media_store.uploads_allowed() is True
    assert media_store.uploads_allowed() is True
    assert len(calls) == 1  # kept CORS_RECHECK_S
    url, headers = calls[0]
    assert url == "https://s3.eu-central-003.backblazeb2.com/b/cors-probe.webm"
    assert headers == {"Origin": "https://vox.example", "Access-Control-Request-Method": "PUT"}


@pytest.mark.parametrize("resp", [
    _Resp(403, {}),  # no CORS rule at all (what B2 answers)
    _Resp(200, {"access-control-allow-origin": "https://other.example"}),
    _Resp(200, {"access-control-allow-origin": "https://vox.example", "access-control-allow-methods": "GET, HEAD"}),
])
def test_cors_guard_refuses_rules_that_do_not_allow_the_upload(cors, resp):
    _, answer = cors
    answer["r"] = resp
    assert media_store.uploads_allowed() is False


def test_cors_guard_refuses_when_the_bucket_is_unreachable_and_asks_again_later(cors, monkeypatch):
    import httpx
    calls, answer = cors
    answer["r"] = httpx.ConnectError("down")
    assert media_store.uploads_allowed() is False
    answer["r"] = _Resp(200, {"access-control-allow-origin": "*"})
    assert media_store.uploads_allowed() is False  # still the cached answer
    monkeypatch.setattr(media_store, "_cors", {"ok": False, "at": -media_store.CORS_RECHECK_S - 1})
    assert media_store.uploads_allowed() is True


def test_start_part_records_to_disk_without_a_cors_rule(env, client, bucket, monkeypatch):  # noqa: F811
    monkeypatch.setattr(media_store, "uploads_allowed", lambda: False)
    sid, cid, v, _ = _session(env)
    r = client.post(f"/api/room/{sid}/recordings", headers=_auth(sid, cid, v))
    assert r.status_code == 200 and "upload" not in r.json()
    assert (env.media / sid / "rec" / r.json()["id"]).is_dir()
    assert "start_upload" not in bucket.calls  # no upload left open in the bucket
