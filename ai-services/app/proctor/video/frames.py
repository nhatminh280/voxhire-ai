"""Video decoding for the server-side proctor check (PyAV).

Recordings come from the browser's MediaRecorder: webm VP8 + Opus, variable frame rate, sometimes truncated. Frames are
kept at about `fps` by their pts (not by a frame counter), downscaled, and handed on one at a time. Frames never leave
the server; logs carry counts only.
"""
import logging
from dataclasses import dataclass
from typing import Iterator

import av
import numpy as np

logger = logging.getLogger(__name__)

_THREADS = 2  # at most 2 cores per session
_LUMA = np.array([0.299, 0.587, 0.114], dtype=np.float32)


@dataclass(frozen=True)
class Frame:
    """One kept frame: `ts` = start_ts + pts seconds, `rgb` = HxWx3 uint8 (downscaled), `brightness` = mean luma 0-255."""

    ts: float
    rgb: np.ndarray
    brightness: float


def _target_size(width: int, height: int, max_w: int) -> tuple[int, int]:
    """Keep the aspect ratio, never upscale, and use even sizes (the scaler prefers them)."""
    if width <= max_w:
        return width, height
    w = max_w - (max_w % 2)
    h = max(2, int(round(height * w / width / 2)) * 2)
    return w, h


def iter_frames(path: str, fps: float, start_ts: float, max_w: int = 640) -> Iterator[Frame]:
    """Yield frames about every 1/fps seconds of pts, with ts = start_ts + pts.

    Stops cleanly (no exception) on a truncated, corrupt or missing file: one INFO/WARNING line with counts only.
    Frames with a missing or backwards pts are dropped.
    """
    step = 1.0 / fps
    try:
        container = av.open(path)
    except (av.error.FFmpegError, OSError, ValueError) as exc:
        logger.warning("proctor video: cannot open recording (%s), 0 frames", type(exc).__name__)
        return
    kept = decoded = 0
    try:
        if not container.streams.video:
            logger.warning("proctor video: recording has no video stream, 0 frames")
            return
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        stream.codec_context.thread_count = _THREADS
        size: tuple[int, int] | None = None
        next_keep = None
        last_pts = None
        try:
            for frame in container.decode(stream):
                decoded += 1
                pts = frame.time
                if pts is None or (last_pts is not None and pts < last_pts):
                    continue
                last_pts = pts
                if next_keep is not None and pts + 1e-6 < next_keep:
                    continue
                next_keep = pts + step if next_keep is None or pts > next_keep + step else next_keep + step
                if size is None:
                    size = _target_size(frame.width, frame.height, max_w)
                rgb = frame.to_ndarray(format="rgb24", width=size[0], height=size[1])
                brightness = float((rgb.reshape(-1, 3).astype(np.float32) @ _LUMA).mean())
                kept += 1
                yield Frame(ts=start_ts + pts, rgb=rgb, brightness=brightness)
        except (av.error.FFmpegError, OSError, ValueError) as exc:  # truncated or corrupt tail: stop, keep what we have
            logger.info("proctor video: decode stopped early (%s) after %d frames", type(exc).__name__, decoded)
    finally:
        container.close()
        logger.info("proctor video: decoded %d frames, kept %d", decoded, kept)
