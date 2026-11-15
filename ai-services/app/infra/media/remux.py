"""Remux a browser recording so a player can seek in it (SOW-13 P6).

A ``MediaRecorder`` file is written as a live stream: no Cues (the seek
index) and no Duration in its header, so the HR player cannot jump to
"event − 5 s". Copying its packets into a new container written to a
seekable file makes libavformat write both. Nothing is re-encoded, so it is
fast and lossless. WebM stays WebM; an MP4 (Safari's recorder) stays MP4,
with its index moved to the front (``faststart``).
"""

from __future__ import annotations

import logging
from typing import BinaryIO

import av

logger = logging.getLogger(__name__)

MEDIA_TYPES = {"webm": "video/webm", "mp4": "video/mp4"}
_MP4_INPUTS = ("mp4", "mov")


def remux(source: str | BinaryIO, dest_path: str) -> str:
    """Copy every audio / video packet of ``source`` into a new file at ``dest_path``.

    Returns the container written: ``"webm"`` or ``"mp4"`` (the input's
    family). A damaged tail ends the copy early instead of failing it.
    Raises ``ValueError`` for an unreadable file, one without audio or
    video, or one with no packet that could be copied.
    """
    try:
        inp = av.open(source, mode="r")
    except av.FFmpegError as exc:
        raise ValueError(f"unreadable media: {exc}") from exc
    with inp:
        streams = [s for s in inp.streams if s.type in ("audio", "video")]
        if not streams:
            raise ValueError("no audio or video stream")
        fmt = "mp4" if any(name in inp.format.name for name in _MP4_INPUTS) else "webm"
        options = {"movflags": "+faststart"} if fmt == "mp4" else {}
        try:
            out = av.open(dest_path, mode="w", format=fmt, options=options)
        except av.FFmpegError as exc:
            raise ValueError(f"cannot write {fmt}: {exc}") from exc
        with out:
            try:
                mapping = {s.index: out.add_stream_from_template(s) for s in streams}
            except (av.FFmpegError, ValueError) as exc:
                raise ValueError(f"these streams do not fit in {fmt}: {exc}") from exc
            copied, dropped = _copy(inp, streams, mapping, out)
    if not copied:
        raise ValueError("no packet could be copied")
    if dropped:
        logger.warning("remux: %d packets dropped (out of order or damaged)", dropped)
    return fmt


def _copy(inp, streams, mapping, out) -> tuple[int, int]:  # PyAV containers
    copied = dropped = 0
    try:
        for packet in inp.demux(streams):
            if packet.dts is None:  # the demuxer's end-of-stream marker
                continue
            packet.stream = mapping[packet.stream.index]
            try:
                out.mux(packet)
            except av.FFmpegError:  # e.g. a timestamp going backwards
                dropped += 1
                continue
            copied += 1
    except av.FFmpegError as exc:  # a truncated tail (the page died mid-chunk)
        logger.warning("remux stopped at a damaged packet: %s", exc)
    return copied, dropped
