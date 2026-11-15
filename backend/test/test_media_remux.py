"""The stored recording is replaced by its seekable copy (SOW-13 P6).

No database: S3 and the ai-services remux are faked. The copy replaces the
object only when it looks complete; any failure keeps the original.
"""

import io

import httpx
import pytest

from app.config import settings
from app.services import media_remux

WEBM = b"\x1a\x45\xdf\xa3"  # every webm starts with the EBML magic
ORIGINAL = (WEBM + b"x" * 100, "video/webm")


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {"s/rec/a.webm": ORIGINAL}

    def put_object(self, *, Bucket, Key, Body, ContentLength, ContentType):
        data = Body.read()
        assert len(data) == ContentLength
        self.objects[Key] = (data, ContentType)

    def get_object(self, *, Bucket, Key):
        data, content_type = self.objects[Key]
        return {"Body": io.BytesIO(data), "ContentType": content_type}


@pytest.fixture
def s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(media_remux, "get_minio", lambda: fake)
    return fake


def good(source, filename, dest):
    dest.write(source.read() + b"cues")


def cut(source, filename, dest):  # stopped at a damaged packet
    dest.write(source.read()[:20])


def garbage(source, filename, dest):  # an error page instead of a file
    dest.write(b"<html>bad gateway</html>" * 10)


def down(source, filename, dest):
    raise RuntimeError("ai-services down")


@pytest.mark.parametrize("remux", [cut, garbage, down])
def test_a_failed_or_incomplete_copy_keeps_the_original(s3, remux):
    assert media_remux.remux_object("s/rec/a.webm", remux=remux) is False
    assert s3.objects["s/rec/a.webm"] == ORIGINAL


def test_a_complete_copy_replaces_the_object(s3):
    assert media_remux.remux_object("s/rec/a.webm", remux=good) is True
    assert s3.objects["s/rec/a.webm"] == (ORIGINAL[0] + b"cues", "video/webm")
    assert media_remux.remux_object("missing.webm", remux=good) is False  # never raises


def test_the_http_client_streams_the_file_to_ai_services(s3, monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-service-key")
        body = request.read()
        assert b'name="file"; filename="a.webm"' in body and ORIGINAL[0] in body
        return httpx.Response(200, content=ORIGINAL[0] + b"+cues")

    real_client = httpx.Client
    monkeypatch.setattr(media_remux.httpx, "Client",
                        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(settings, "internal_service_key", "svc-key")
    assert media_remux.remux_object("s/rec/a.webm") is True
    assert seen == {"url": settings.media_remux_url, "key": "svc-key"}
    assert s3.objects["s/rec/a.webm"][0] == ORIGINAL[0] + b"+cues"


def test_an_empty_endpoint_turns_it_off(s3, monkeypatch):
    monkeypatch.setattr(settings, "media_remux_endpoint", "")
    assert media_remux.remux_object("s/rec/a.webm") is False
    assert s3.objects["s/rec/a.webm"] == ORIGINAL
