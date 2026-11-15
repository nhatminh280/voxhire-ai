"""Media utilities called by the backend (SOW-13 P6; never by the browser).

``POST /api/v1/media/remux`` — a browser recording in, the same streams in
a seekable container out (Cues + Duration, no re-encode). The backend
replaces the stored recording with it so the HR player can jump to an
integrity moment.
"""

import asyncio
import logging
import os
import tempfile
from typing import Annotated

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from app.infra.media.remux import MEDIA_TYPES, remux

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/media", tags=["media"])


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


@router.post(
    "/remux",
    response_class=FileResponse,
    responses={200: {"content": {"video/webm": {}, "video/mp4": {}}}},
)
async def remux_recording(
    file: Annotated[UploadFile, File(description="A browser recording (webm / mp4)")],
) -> FileResponse:
    """The recording, remuxed; 422 when it cannot be read or copied."""
    fd, out_path = tempfile.mkstemp(prefix="remux-", suffix=".media")
    os.close(fd)
    try:
        fmt = await asyncio.to_thread(remux, file.file, out_path)
    except ValueError as exc:
        _unlink(out_path)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        _unlink(out_path)
        raise
    logger.info("remuxed %s to %s (%d bytes)", file.filename, fmt, os.path.getsize(out_path))
    return FileResponse(
        out_path, media_type=MEDIA_TYPES[fmt], background=BackgroundTask(_unlink, out_path)
    )
