"""Recordings in an S3-compatible bucket (Backblaze B2, Cloudflare R2, MinIO), so the candidate's browser uploads and
HR's player downloads straight from the bucket instead of through this server.

Off unless MEDIA_S3_ENDPOINT, MEDIA_S3_BUCKET, MEDIA_S3_ACCESS_KEY and MEDIA_S3_SECRET_KEY are all set; then:

- a new recording part starts a multipart upload at `{sid}/rec/{rid}.webm`; the browser PUTs fixed-size parts to
  presigned URLs (R2 wants every part but the last one the same size: PART_BYTES);
- the merge (services.finalize_part) completes the upload, downloads it, remuxes it with ffmpeg so the video can seek,
  keeps that copy in MEDIA_DIR (the server video check and the thumbnails read it there) and uploads it back over the
  same key;
- HR's media link redirects to a presigned GET of that key;
- retention deletes the object.

A part whose multipart upload could not start records into MEDIA_DIR as before (services finds its chunk folder).
"""
from __future__ import annotations

import logging
import threading
import time

import httpx

from . import config

logger = logging.getLogger(__name__)

PART_BYTES = 5 * 1024 * 1024  # the S3 minimum part size; R2 wants all parts but the last one this size
PART_URL_TTL_S = 3600  # a part URL is asked for again at every 10 s ping, so one hour is plenty
VIEW_URL_TTL_S = 6 * 3600  # the player asks ranges for as long as the page plays the video
CORS_RECHECK_S = 300  # how long a CORS answer is trusted before uploads_allowed() asks the bucket again


class StoreError(Exception):
    """The bucket refused or could not be reached."""


_lock = threading.Lock()
_client = None
_uploads: dict[str, str] = {}  # rid -> multipart upload id (found again in the bucket after a restart)


def enabled() -> bool:
    return bool(config.MEDIA_S3_ENDPOINT and config.MEDIA_S3_BUCKET and config.MEDIA_S3_ACCESS_KEY
                and config.MEDIA_S3_SECRET_KEY)


def endpoint() -> str:
    """MEDIA_S3_ENDPOINT with a scheme: the bucket pages show it bare (s3.<region>.backblazeb2.com)."""
    url = config.MEDIA_S3_ENDPOINT.strip().rstrip("/")
    return url if "://" in url else f"https://{url}"


def _s3():
    """The client; a setting boto3 refuses (a bad endpoint, an unknown region) is a StoreError like a refused call,
    so every caller falls back (disk recording, disk copy) instead of failing the request."""
    global _client
    with _lock:
        if _client is None:
            import boto3
            from botocore.config import Config
            try:
                _client = boto3.client(
                    "s3", endpoint_url=endpoint(), region_name=config.MEDIA_S3_REGION or "auto",
                    aws_access_key_id=config.MEDIA_S3_ACCESS_KEY, aws_secret_access_key=config.MEDIA_S3_SECRET_KEY,
                    config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                                  retries={"max_attempts": 3, "mode": "standard"}, connect_timeout=10,
                                  read_timeout=60))
            except Exception as e:  # noqa: BLE001 — ValueError for the endpoint, botocore errors for the rest
                raise StoreError(f"bucket client: {type(e).__name__}") from e
        return _client


def _call(fn, *args, **kw):
    from boto3.exceptions import Boto3Error  # upload_file wraps its failures in S3UploadFailedError
    from botocore.exceptions import BotoCoreError, ClientError
    try:
        return fn(*args, **kw)
    except (Boto3Error, BotoCoreError, ClientError) as e:
        raise StoreError(str(e)) from e


_cors: dict = {"ok": None, "at": 0.0}


def uploads_allowed() -> bool:
    """The bucket lets PUBLIC_URL's pages PUT (a CORS preflight, as the browser sends it before each part). Without
    that rule every part the page sends is refused and the recording is lost, so start_part records to disk instead.
    The answer is kept CORS_RECHECK_S; a refusal is logged once per check."""
    now = time.monotonic()
    with _lock:
        if _cors["ok"] is not None and now - _cors["at"] < CORS_RECHECK_S:
            return _cors["ok"]
    try:
        r = httpx.options(f"{endpoint()}/{config.MEDIA_S3_BUCKET}/cors-probe.webm", timeout=10,
                          headers={"Origin": config.PUBLIC_URL, "Access-Control-Request-Method": "PUT"})
        methods = r.headers.get("access-control-allow-methods")
        ok = (r.status_code < 300 and r.headers.get("access-control-allow-origin") in (config.PUBLIC_URL, "*")
              and (methods is None or "PUT" in methods.upper()))
    except httpx.HTTPError:
        ok = False
    if not ok:
        logger.warning("recordings: the bucket's CORS rules do not let PUBLIC_URL upload (README \"Recordings in a "
                       "bucket\"); new parts record to disk")
    with _lock:
        _cors.update(ok=ok, at=now)
    return ok


def key(sid: str, rid: str) -> str:
    return f"{sid}/rec/{rid}.webm"


def start_upload(sid: str, rid: str) -> str:
    r = _call(_s3().create_multipart_upload, Bucket=config.MEDIA_S3_BUCKET, Key=key(sid, rid), ContentType="video/webm")
    with _lock:
        _uploads[rid] = r["UploadId"]
    return r["UploadId"]


def _find_upload(sid: str, rid: str) -> str | None:
    with _lock:
        if rid in _uploads:
            return _uploads[rid]
    k = key(sid, rid)
    r = _call(_s3().list_multipart_uploads, Bucket=config.MEDIA_S3_BUCKET, Prefix=k)
    ids = [u["UploadId"] for u in r.get("Uploads", []) if u.get("Key") == k]
    if not ids:
        return None
    with _lock:
        _uploads[rid] = ids[-1]
    return ids[-1]


def part_url(sid: str, rid: str, part: int) -> str:
    """A presigned PUT for one part (1-based, as S3 counts them) of the part's open upload."""
    upload_id = _find_upload(sid, rid)
    if upload_id is None:
        raise StoreError("no_upload")
    return _call(_s3().generate_presigned_url, "upload_part", ExpiresIn=PART_URL_TTL_S,
                 Params={"Bucket": config.MEDIA_S3_BUCKET, "Key": key(sid, rid), "UploadId": upload_id,
                         "PartNumber": part})


def exists(sid: str, rid: str) -> bool:
    from botocore.exceptions import ClientError
    try:
        _s3().head_object(Bucket=config.MEDIA_S3_BUCKET, Key=key(sid, rid))
        return True
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
            return False
        raise StoreError(str(e)) from e
    except Exception as e:  # noqa: BLE001 — connection errors
        raise StoreError(str(e)) from e


def complete(sid: str, rid: str) -> bool:
    """Close the part's upload with every part the bucket holds. True when the object exists afterwards (also when an
    earlier merge already completed it); False when nothing was uploaded (the empty upload is aborted)."""
    upload_id = _find_upload(sid, rid)
    if upload_id is None:
        return exists(sid, rid)
    parts, marker = [], 0
    while True:
        r = _call(_s3().list_parts, Bucket=config.MEDIA_S3_BUCKET, Key=key(sid, rid), UploadId=upload_id,
                  PartNumberMarker=marker)
        parts += [{"PartNumber": p["PartNumber"], "ETag": p["ETag"]} for p in r.get("Parts", [])]
        if not r.get("IsTruncated"):
            break
        marker = r["NextPartNumberMarker"]
    if parts:
        _call(_s3().complete_multipart_upload, Bucket=config.MEDIA_S3_BUCKET, Key=key(sid, rid), UploadId=upload_id,
              MultipartUpload={"Parts": sorted(parts, key=lambda p: p["PartNumber"])})
    else:
        _call(_s3().abort_multipart_upload, Bucket=config.MEDIA_S3_BUCKET, Key=key(sid, rid), UploadId=upload_id)
    with _lock:
        _uploads.pop(rid, None)
    return bool(parts) or exists(sid, rid)


def download(sid: str, rid: str, path: str) -> None:
    _call(_s3().download_file, config.MEDIA_S3_BUCKET, key(sid, rid), path, Config=_transfer())


def _transfer():
    """Two threads of 8 MB: little memory in the backend's container and a share of a home uplink, not all of it."""
    from boto3.s3.transfer import TransferConfig
    return TransferConfig(max_concurrency=2, multipart_chunksize=8 * 1024 * 1024)


def upload(sid: str, rid: str, path: str) -> None:
    _call(_s3().upload_file, path, config.MEDIA_S3_BUCKET, key(sid, rid), ExtraArgs={"ContentType": "video/webm"},
          Config=_transfer())


def view_url(sid: str, rid: str) -> str:
    return _call(_s3().generate_presigned_url, "get_object", ExpiresIn=VIEW_URL_TTL_S,
                 Params={"Bucket": config.MEDIA_S3_BUCKET, "Key": key(sid, rid)})  # stored as video/webm already


def delete(sid: str, rid: str) -> None:
    """The object and any upload still open for it (DeleteObject of a missing key is not an error)."""
    upload_id = _find_upload(sid, rid)
    if upload_id is not None:
        _call(_s3().abort_multipart_upload, Bucket=config.MEDIA_S3_BUCKET, Key=key(sid, rid), UploadId=upload_id)
        with _lock:
            _uploads.pop(rid, None)
    _call(_s3().delete_object, Bucket=config.MEDIA_S3_BUCKET, Key=key(sid, rid))


# ─── JD / CV files of a case (case_files.py): plain objects, put and read whole ───

def put_object(key: str, data: bytes, ctype: str) -> None:
    _call(_s3().put_object, Bucket=config.MEDIA_S3_BUCKET, Key=key, Body=data, ContentType=ctype)


def list_prefix(prefix: str) -> list[dict]:
    """Every object under prefix: {"key", "size", "modified"} (modified: an aware datetime)."""
    out, token = [], None
    while True:
        kw = {"Bucket": config.MEDIA_S3_BUCKET, "Prefix": prefix}
        if token:
            kw["ContinuationToken"] = token
        r = _call(_s3().list_objects_v2, **kw)
        out += [{"key": o["Key"], "size": o["Size"], "modified": o["LastModified"]} for o in r.get("Contents", [])]
        if not r.get("IsTruncated"):
            return out
        token = r["NextContinuationToken"]


def delete_keys(keys: list[str]) -> None:
    for k in keys:  # a handful at most (one file per kind): one call each keeps R2 / B2 / MinIO alike
        _call(_s3().delete_object, Bucket=config.MEDIA_S3_BUCKET, Key=k)


def content_disposition(filename: str, inline: bool) -> str:
    """inline (opens in the tab) or attachment, with an ASCII fallback name and the real one in filename* (RFC 6266)."""
    from urllib.parse import quote
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in filename) or "file"
    return f"{'inline' if inline else 'attachment'}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


def object_url(key: str, filename: str, ctype: str, inline: bool) -> str:
    """A presigned GET that names the file as HR uploaded it."""
    return _call(_s3().generate_presigned_url, "get_object", ExpiresIn=VIEW_URL_TTL_S,
                 Params={"Bucket": config.MEDIA_S3_BUCKET, "Key": key, "ResponseContentType": ctype,
                         "ResponseContentDisposition": content_disposition(filename, inline)})
