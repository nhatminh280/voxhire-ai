import io
import logging
import os
import shutil
from typing import BinaryIO
from uuid import UUID

import boto3

from app.config import settings
from app.databases.minio_client import _endpoint_url, get_minio

logger = logging.getLogger(__name__)

_presign_client = None

_CHUNK_TMP_DIR = os.environ.get("RECORDING_TMP_DIR", "/tmp/recordings")


def _presign_client_or_init():
    """Lazy boto3 client signed against the browser-facing public endpoint.

    Presigned download URLs must be bound to the host HR's browser resolves,
    not the internal Docker hostname — mirrors the livekit_url/public_url split.
    """
    global _presign_client
    if _presign_client is None:
        _presign_client = boto3.client(
            "s3",
            endpoint_url=_endpoint_url(
                settings.minio_public_endpoint, settings.minio_public_secure
            ),
            aws_access_key_id=settings.minio_access_key,
            aws_secret_access_key=settings.minio_secret_key,
            region_name=settings.minio_region,
        )
    return _presign_client

_EXT_BY_TYPE = {
    "video/webm": "webm",
    "video/mp4": "mp4",
    "audio/webm": "webm",
}


def _object_key(interview_id: UUID, content_type: str) -> str:
    ext = _EXT_BY_TYPE.get(content_type.split(";")[0].strip(), "webm")
    return f"{interview_id}/recording.{ext}"


def get_chunk_path(interview_id: UUID) -> str:
    """Return the temp file path used to accumulate in-progress recording chunks."""
    os.makedirs(_CHUNK_TMP_DIR, exist_ok=True)
    return os.path.join(_CHUNK_TMP_DIR, f"{interview_id}.webm")


def append_chunk(interview_id: UUID, data: bytes) -> int:
    """Append a raw webm chunk to the temp file; return bytes written."""
    path = get_chunk_path(interview_id)
    with open(path, "ab") as f:
        f.write(data)
    return len(data)


def upload_recording(
    interview_id: UUID,
    stream: BinaryIO,
    length: int,
    content_type: str,
) -> str:
    """Upload the recording to MinIO.

    If periodic chunk uploads have already deposited data in the temp file,
    combine them with the final blob (which may be empty) before uploading.
    """
    client = get_minio()
    key = _object_key(interview_id, content_type)
    chunk_path = get_chunk_path(interview_id)
    ct = content_type.split(";")[0].strip() or "application/octet-stream"

    if os.path.exists(chunk_path):
        with open(chunk_path, "rb") as f:
            combined = f.read()
        if length > 0:
            combined += stream.read()
        try:
            os.unlink(chunk_path)
        except OSError:
            pass
        body: BinaryIO = io.BytesIO(combined)
        total_length = len(combined)
    else:
        body = stream
        total_length = length

    client.put_object(
        Bucket=settings.minio_bucket_recordings,
        Key=key,
        Body=body,
        ContentLength=total_length,
        ContentType=ct,
    )
    logger.info(
        "Recording stored: %s/%s (%d bytes)",
        settings.minio_bucket_recordings, key, total_length,
    )
    return key


# ── Recording parts (SOW-13 P6) ──────────────────────────────────────────────
# One part per recorder start, keyed by the browser's recording id: its
# periodic chunks pile up in their own temp file and the final upload stores
# chunks + last blob as {session_id}/rec/{recording_id}.webm.

_PARTS_DIR = "parts"


def part_key(session_id: UUID, recording_id: UUID) -> str:
    """The S3 key of one recording part in the recordings bucket."""
    return f"{session_id}/rec/{recording_id}.webm"


def part_chunk_path(recording_id: UUID) -> str:
    """The temp file that accumulates one part's chunks until its final upload."""
    directory = os.path.join(_CHUNK_TMP_DIR, _PARTS_DIR)
    os.makedirs(directory, exist_ok=True)
    return os.path.join(directory, f"{recording_id}.webm")


def part_chunk_mtime(recording_id: UUID) -> float | None:
    """When the part's last chunk arrived (server clock), or None without chunks."""
    try:
        return os.path.getmtime(part_chunk_path(recording_id))
    except OSError:
        return None


def append_part_chunk(recording_id: UUID, data: bytes) -> int:
    """Append one chunk to the part's temp file; return bytes written."""
    with open(part_chunk_path(recording_id), "ab") as f:
        f.write(data)
    return len(data)


def store_part(
    session_id: UUID,
    recording_id: UUID,
    stream: BinaryIO | None,
    length: int,
    content_type: str,
) -> tuple[str, int]:
    """Upload a part (its chunks, then the final blob) to S3: ``(key, bytes)``.

    The chunk file is deleted only once the object is stored: when the upload
    fails it is put back as it was, so the final upload can be sent again.
    Raises ``ValueError`` when there is nothing to store.
    """
    client = get_minio()
    key = part_key(session_id, recording_id)
    path = part_chunk_path(recording_id)
    ct = content_type.split(";")[0].strip() or "application/octet-stream"
    if not os.path.exists(path):
        if length <= 0 or stream is None:
            raise ValueError("empty recording")
        client.put_object(
            Bucket=settings.minio_bucket_recordings, Key=key, Body=stream,
            ContentLength=length, ContentType=ct,
        )
        return key, length
    before = os.path.getsize(path)
    try:
        if stream is not None and length > 0:
            with open(path, "ab") as f:
                shutil.copyfileobj(stream, f)
        total = os.path.getsize(path)
        if total == 0:
            raise ValueError("empty recording")
        with open(path, "rb") as body:
            client.put_object(
                Bucket=settings.minio_bucket_recordings, Key=key, Body=body,
                ContentLength=total, ContentType=ct,
            )
    except Exception:
        os.truncate(path, before)  # the final blob comes again with a retry
        raise
    try:
        os.unlink(path)
    except OSError:
        pass
    logger.info(
        "Recording part stored: %s/%s (%d bytes)",
        settings.minio_bucket_recordings, key, total,
    )
    return key, total


def put_bytes(key: str, data: bytes, content_type: str) -> None:
    """Store a small object (an integrity evidence frame) in the recordings bucket."""
    get_minio().put_object(
        Bucket=settings.minio_bucket_recordings, Key=key, Body=data,
        ContentLength=len(data), ContentType=content_type,
    )


def presigned_recording_url(object_key: str) -> str:
    """Mint a time-limited, browser-playable download URL for a recording."""
    return _presign_client_or_init().generate_presigned_url(
        "get_object",
        Params={
            "Bucket": settings.minio_bucket_recordings,
            "Key": object_key,
        },
        ExpiresIn=settings.recording_url_ttl,
    )
