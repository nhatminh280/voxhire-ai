"""Play a cached WAV file through a LiveKit session (task 3.14).

``session.say(text, audio=frames)`` plays given audio instead of calling TTS.
The parser is lenient on sizes: a server that streams its WAV writes a
placeholder data size (0 or 0xFFFFFFFF), so the PCM is everything after the
``data`` header. Only 16-bit PCM is accepted (what our TTS servers return).
"""

import struct
from collections.abc import AsyncIterator

from livekit import rtc

FRAME_MS = 20


def pcm_of(wav: bytes) -> tuple[bytes, int, int]:
    """(16-bit PCM, sample rate, channels) of a WAV file; ValueError when it is not one."""
    if len(wav) < 12 or wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    pos, fmt = 12, None
    while pos + 8 <= len(wav):
        chunk, size = wav[pos:pos + 4], struct.unpack("<I", wav[pos + 4:pos + 8])[0]
        body = pos + 8
        if chunk == b"fmt ":
            audio_format, channels, rate, _byte_rate, _align, bits = struct.unpack(
                "<HHIIHH", wav[body:body + 16])
            if audio_format not in (1, 0xFFFE) or bits != 16 or channels < 1:
                raise ValueError("only 16-bit PCM WAV can be played")
            fmt = (rate, channels)
        elif chunk == b"data":
            if fmt is None:
                raise ValueError("WAV data before its format")
            end = len(wav) if size in (0, 0xFFFFFFFF) else min(len(wav), body + size)
            pcm = wav[body:end]
            frame_bytes = 2 * fmt[1]
            return pcm[:len(pcm) - len(pcm) % frame_bytes], fmt[0], fmt[1]
        pos = body + size + (size & 1)
    raise ValueError("WAV file without audio data")


async def frames(wav: bytes, frame_ms: int = FRAME_MS) -> AsyncIterator[rtc.AudioFrame]:
    """The file as ``frame_ms`` audio frames (the last one may be shorter)."""
    pcm, rate, channels = pcm_of(wav)
    per_frame = max(1, rate * frame_ms // 1000)
    step = per_frame * channels * 2
    for start in range(0, len(pcm), step):
        chunk = pcm[start:start + step]
        yield rtc.AudioFrame(chunk, rate, channels, len(chunk) // (2 * channels))
