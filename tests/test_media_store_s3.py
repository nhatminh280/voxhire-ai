"""media_store against a real S3 server (presigned part PUTs as the browser sends them, complete, download, upload
back, presigned GET with a Range, delete). Skipped unless MEDIA_S3_TEST_ENDPOINT points at a throwaway server, e.g.
SeaweedFS with signature checks on (an identity file with one access key / secret pair):
    docker run --rm -d -p 19000:8333 -v $PWD/s3cfg:/cfg:ro chrislusf/seaweedfs server -s3 -s3.config=/cfg/s3.json
    MEDIA_S3_TEST_ENDPOINT=http://127.0.0.1:19000 MEDIA_S3_TEST_KEY=<key> MEDIA_S3_TEST_SECRET=<secret> \\
        python -m pytest -q tests/test_media_store_s3.py
The bucket `voxhire-test` is created if missing; every object the test writes is deleted again.
"""
import os
import sys
import uuid
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import config, media_store  # noqa: E402

ENDPOINT = os.environ.get("MEDIA_S3_TEST_ENDPOINT", "")
pytestmark = pytest.mark.skipif(not ENDPOINT, reason="MEDIA_S3_TEST_ENDPOINT not set")
BUCKET = "voxhire-test"


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(config, "MEDIA_S3_ENDPOINT", ENDPOINT)
    monkeypatch.setattr(config, "MEDIA_S3_BUCKET", BUCKET)
    monkeypatch.setattr(config, "MEDIA_S3_ACCESS_KEY", os.environ.get("MEDIA_S3_TEST_KEY", ""))
    monkeypatch.setattr(config, "MEDIA_S3_SECRET_KEY", os.environ.get("MEDIA_S3_TEST_SECRET", ""))
    monkeypatch.setattr(config, "MEDIA_S3_REGION", os.environ.get("MEDIA_S3_TEST_REGION", "us-east-1"))
    monkeypatch.setattr(media_store, "_client", None)
    monkeypatch.setattr(media_store, "_uploads", {})
    s3 = media_store._s3()
    try:
        s3.create_bucket(Bucket=BUCKET)
    except s3.exceptions.BucketAlreadyOwnedByYou:
        pass
    return media_store


def test_browser_style_upload_merge_view_and_delete(store, tmp_path):
    sid, rid = str(uuid.uuid4()), str(uuid.uuid4())
    assert store.enabled()
    store.start_upload(sid, rid)
    first = os.urandom(store.PART_BYTES)  # every part but the last one: exactly PART_BYTES
    last = b"tail-bytes"
    for n, body in ((1, first), (2, last)):
        url = store.part_url(sid, rid, n)
        r = httpx.put(url, content=body, headers={"Content-Type": "video/webm"})  # the browser's Blob type
        assert r.status_code == 200, r.text
    assert not store.exists(sid, rid)  # nothing to see before the merge completes it

    store._uploads.clear()  # a restart: the open upload is found again in the bucket
    assert store.complete(sid, rid)
    assert store.complete(sid, rid)  # a second merge finds the object, not an upload
    raw = tmp_path / "raw.webm"
    store.download(sid, rid, str(raw))
    assert raw.read_bytes() == first + last

    remuxed = tmp_path / "out.webm"
    remuxed.write_bytes(b"remuxed" + first)
    store.upload(sid, rid, str(remuxed))
    r = httpx.get(store.view_url(sid, rid), headers={"Range": "bytes=0-6"})
    assert r.status_code == 206 and r.content == b"remuxed"
    assert r.headers["content-type"] == "video/webm"

    store.delete(sid, rid)
    assert not store.exists(sid, rid)
    store.delete(sid, rid)  # deleting again is no error


def test_empty_upload_is_aborted(store):
    sid, rid = str(uuid.uuid4()), str(uuid.uuid4())
    store.start_upload(sid, rid)
    assert store.complete(sid, rid) is False
    with pytest.raises(store.StoreError):
        store.part_url(sid, rid, 1)  # no open upload any more


def test_unreachable_bucket_raises_store_error(store, monkeypatch):
    monkeypatch.setattr(config, "MEDIA_S3_ENDPOINT", "http://127.0.0.1:9")
    monkeypatch.setattr(media_store, "_client", None)
    with pytest.raises(store.StoreError):
        store.exists("s", "r")
    with pytest.raises(store.StoreError):
        store.start_upload("s", "r")
