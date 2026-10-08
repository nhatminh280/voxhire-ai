"""Store candidate CV files in MinIO (cvs bucket).

Mirrors recording_service/report_storage: the raw CV upload is streamed to the
`cvs` bucket so it persists beyond the (ephemeral) container disk and is shared
across replicas. The extracted CV *text/fields* already live in Postgres; only
the original file needs object storage.
"""

import io
import logging
from pathlib import Path
from uuid import UUID

from app.config import settings
from app.databases.minio_client import get_minio

logger = logging.getLogger(__name__)


def _object_key(interview_id: UUID, filename: str) -> str:
    suffix = Path(filename).suffix or ".bin"
    return f"{interview_id}/cv{suffix}"


def upload_cv(interview_id: UUID, filename: str, data: bytes) -> str:
    """Upload a CV file into the cvs bucket; return its object key."""
    client = get_minio()
    key = _object_key(interview_id, filename)
    client.put_object(
        Bucket=settings.minio_bucket_cvs,
        Key=key,
        Body=io.BytesIO(data),
        ContentLength=len(data),
        ContentType="application/octet-stream",
    )
    logger.info(
        "CV stored: %s/%s (%d bytes)", settings.minio_bucket_cvs, key, len(data)
    )
    return key


def download_cv(object_key: str) -> bytes:
    """Fetch a CV file from the cvs bucket. Raises if the object is missing."""
    client = get_minio()
    resp = client.get_object(Bucket=settings.minio_bucket_cvs, Key=object_key)
    return resp["Body"].read()
