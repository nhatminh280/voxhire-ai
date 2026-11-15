"""Cached WAV → LiveKit frames (task 3.14)."""

import io
import struct
import wave

import pytest

from app.infra.tts import wav


def _wav(rate=24000, channels=1, width=2, samples=480) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * samples * channels if width == 2 else b"\x01" * samples)
    return buf.getvalue()


def test_pcm_rate_and_channels_come_from_the_header():
    pcm, rate, channels = wav.pcm_of(_wav(rate=22050, channels=2, samples=100))
    assert (rate, channels, len(pcm)) == (22050, 2, 400)


def test_a_streamed_wav_with_a_placeholder_size_is_read_to_the_end():
    data = bytearray(_wav(samples=300))
    i = data.index(b"data")
    data[i + 4:i + 8] = struct.pack("<I", 0xFFFFFFFF)
    data[4:8] = struct.pack("<I", 0xFFFFFFFF)
    pcm, _rate, _ch = wav.pcm_of(bytes(data))
    assert len(pcm) == 600


@pytest.mark.parametrize("data", [b"ID3...", _wav(width=1)])
def test_anything_but_16_bit_pcm_wav_is_refused(data):
    with pytest.raises(ValueError):
        wav.pcm_of(data)


async def test_frames_are_20_ms_with_a_shorter_last_one():
    frames = [f async for f in wav.frames(_wav(rate=24000, samples=1000))]
    assert [f.samples_per_channel for f in frames] == [480, 480, 40]
    assert all(f.sample_rate == 24000 and f.num_channels == 1 for f in frames)
