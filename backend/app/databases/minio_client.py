"""S3-compatible object storage client.

Works with MinIO (dev via Docker) and VNG Cloud vStorage (prod) — both expose
the S3 API so the same boto3 client handles both; only env vars change.

Buckets configured via MINIO_BUCKET_CVS / _RECORDINGS / _REPORTS.
On vStorage, point all three at the same bucket (e.g. hr-interview-platform)
and object keys naturally separate data by prefix.
"""

import logging

import boto3
from botocore.exceptions import ClientError

from app.config import settings

logger = logging.getLogger(__name__)

_client = None


def _endpoint_url(endpoint: str, secure: bool) -> str:
    """Build a full URL from endpoint. Handles both 'host:port' and 'https://host' forms."""
    if endpoint.startswith(("http://", "https://")):
        return endpoint
    scheme = "https" if secure else "http"
    return f"{scheme}://{endpoint}"


def get_minio():
    """Return the singleton S3 client (call init_minio first)."""
    if _client is None:
        raise RuntimeError("S3 client not initialised — call init_minio()")
    return _client


def init_minio() -> None:
    """Connect to the S3-compatible endpoint and ensure all required buckets exist."""
    global _client

    _client = boto3.client(
        "s3",
        endpoint_url=_endpoint_url(settings.minio_endpoint, settings.minio_secure),
        aws_access_key_id=settings.minio_access_key,
        aws_secret_access_key=settings.minio_secret_key,
        region_name=settings.minio_region,
    )

    buckets = [
        settings.minio_bucket_cvs,
        settings.minio_bucket_recordings,
        settings.minio_bucket_reports,
    ]

    for bucket in set(buckets):
        try:
            _client.head_bucket(Bucket=bucket)
            logger.debug("S3: bucket '%s' exists", bucket)
        except ClientError as exc:
            code = str(exc.response["Error"]["Code"])
            if code in ("404", "NoSuchBucket"):
                try:
                    _client.create_bucket(Bucket=bucket)
                    logger.info("S3: created bucket '%s'", bucket)
                except ClientError as create_exc:
                    logger.error("S3: could not create bucket '%s': %s", bucket, create_exc)
                    raise
            elif code in ("403", "AccessDenied", "Forbidden"):
                # vStorage forbids HeadBucket for some keys even when object
                # read/write is allowed. The bucket exists — don't disable
                # storage over a metadata-only permission gap.
                logger.info(
                    "S3: bucket '%s' exists but HeadBucket is forbidden — "
                    "assuming it is usable for object ops", bucket
                )
            else:
                logger.error("S3: could not check bucket '%s': %s", bucket, exc)
                raise

    logger.info(
        "S3 connected: %s (buckets: %s)",
        settings.minio_endpoint,
        ", ".join(sorted(set(buckets))),
    )
