import io
import logging
import os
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
