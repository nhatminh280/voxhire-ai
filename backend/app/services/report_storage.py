"""Store evaluation report PDFs in MinIO (reports bucket).

Mirrors recording_service: the inspector PDF (bytes from ai-services) is uploaded
to the `reports` bucket and served back through the backend. The report *data*
(scorecard dict) already lives in Postgres, so only the PDF needs object storage.
"""

import io
import logging
from uuid import UUID

from app.config import settings
from app.databases.minio_client import get_minio

logger = logging.getLogger(__name__)

_CONTENT_TYPE = "application/pdf"


def _object_key(interview_id: UUID) -> str:
    return f"{interview_id}/report.pdf"


def upload_report(interview_id: UUID, pdf_bytes: bytes) -> str:
    """Upload a report PDF into the reports bucket; return its object key."""
    client = get_minio()
    key = _object_key(interview_id)
    client.put_object(
        Bucket=settings.minio_bucket_reports,
        Key=key,
        Body=io.BytesIO(pdf_bytes),
        ContentLength=len(pdf_bytes),
        ContentType=_CONTENT_TYPE,
    )
    logger.info(
        "Report stored: %s/%s (%d bytes)",
        settings.minio_bucket_reports,
        key,
        len(pdf_bytes),
    )
    return key


def download_report(object_key: str) -> bytes:
    """Fetch a report PDF from the reports bucket. Raises if the object is missing."""
    client = get_minio()
    resp = client.get_object(Bucket=settings.minio_bucket_reports, Key=object_key)
    return resp["Body"].read()


_presign_client = None


def _presign_client_or_init():
    from app.databases.minio_client import _endpoint_url
    import boto3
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


def presigned_report_url(object_key: str) -> str:
    """Mint a time-limited, browser-downloadable URL for a report PDF."""
    return _presign_client_or_init().generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.minio_bucket_reports, "Key": object_key},
        ExpiresIn=settings.recording_url_ttl,
    )
