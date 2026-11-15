"""Make a stored recording seekable (SOW-13 P6).

A browser ``MediaRecorder`` writes its webm as a live stream: no Cues (the
seek index) and no Duration, so a player cannot jump to "event − 5 s".
After a final upload the object is sent to ai-services
``/api/v1/media/remux``, which copies the streams into a fresh container
(no re-encode) that has both, and the object is replaced by that copy.

Best effort: any failure leaves the original object in place and is only
logged. Files stay on disk (temp files), never whole in memory.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from collections.abc import Callable
from typing import BinaryIO

import httpx

from app.config import settings
from app.databases.minio_client import get_minio

logger = logging.getLogger(__name__)

# (source file, its file name, destination file) -> None; writes the
# remuxed file into the destination, raises on failure.
Remux = Callable[[BinaryIO, str, BinaryIO], None]

_EBML_MAGIC = b"\x1a\x45\xdf\xa3"  # first bytes of every webm / matroska file
# A stream copy is about as big as its source. A much smaller copy means the
# remuxer stopped early (a corrupt tail): the complete original is kept.
_MIN_RATIO = 0.5


def http_remux(source: BinaryIO, filename: str, dest: BinaryIO) -> None:
    """Send ``source`` to ai-services and stream the remuxed file into ``dest``."""
    key = settings.internal_service_key
    headers = {"X-Service-Key": key} if key else None
    with (
        httpx.Client(timeout=settings.media_remux_timeout) as client,
        client.stream(
            "POST",
            settings.media_remux_url,
            files={"file": (filename, source, "application/octet-stream")},
            headers=headers,
        ) as resp,
    ):
        resp.raise_for_status()
        dest.writelines(resp.iter_bytes())


def remux_object(key: str, *, remux: Remux | None = None) -> bool:
    """Replace the recording ``key`` by its seekable copy.

    True when the object was replaced, False when it was left as it is (the
    remux is off, failed, or produced something that does not look like a
    complete copy). Never raises: it runs as a background task.
    """
    if remux is None:
        if not settings.media_remux_endpoint:
            return False
        remux = http_remux
    try:
        return _remux_object(key, remux)
    except Exception:  # best effort: the original stays
        logger.warning("remux of %s failed; the original stays", key, exc_info=True)
        return False


def _remux_object(key: str, remux: Remux) -> bool:
    client = get_minio()
    bucket = settings.minio_bucket_recordings
    with tempfile.TemporaryFile() as src, tempfile.TemporaryFile() as out:
        obj = client.get_object(Bucket=bucket, Key=key)
        shutil.copyfileobj(obj["Body"], src)
        content_type = obj.get("ContentType") or "video/webm"
        size = src.tell()
        if size == 0:
            return False
        src.seek(0)
        remux(src, os.path.basename(key) or "recording.webm", out)
        remuxed = out.tell()
        out.seek(0)
        if not _looks_complete(content_type, out.read(12), size, remuxed):
            logger.warning(
                "remux of %s kept the original (%d -> %d bytes)", key, size, remuxed
            )
            return False
        out.seek(0)
        client.put_object(
            Bucket=bucket, Key=key, Body=out, ContentLength=remuxed,
            ContentType=content_type,
        )
    logger.info("recording %s remuxed (%d -> %d bytes)", key, size, remuxed)
    return True


def _looks_complete(content_type: str, head: bytes, size: int, remuxed: int) -> bool:
    if remuxed < size * _MIN_RATIO:
        return False
    if "webm" in content_type or "matroska" in content_type:
        return head.startswith(_EBML_MAGIC)
    if "mp4" in content_type:
        return head[4:8] == b"ftyp"
    return True
