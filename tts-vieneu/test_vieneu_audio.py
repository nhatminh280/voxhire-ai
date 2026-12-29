"""Pure PCM helpers: leading trim, trailing cap, WAV header, float -> s16."""

import array
import math
import struct

import pytest

RATE = 24000


def tone(ms: int, amp: int = 8000) -> bytes:
    n = RATE * ms // 1000
    return array.array(
        "h", (int(amp * math.sin(2 * math.pi * 300 * i / RATE)) for i in range(n))
    ).tobytes()


def silence(ms: int) -> bytes:
    return bytes(2 * (RATE * ms // 1000))


def ms_of(pcm: bytes) -> float:
    return len(pcm) / 2 / RATE * 1000


@pytest.fixture
def audio(vieneu_modules):
    return vieneu_modules[0]


def run(trimmer, *chunks: bytes) -> bytes:
    out = b"".join(trimmer.feed(c) for c in chunks)
    return out + trimmer.finish()


def test_leading_silence_trimmed_to_keep(audio):
    out = run(audio.StreamTrimmer(rate=RATE), silence(300) + tone(200))
    # 40 ms kept (10 ms windows) + the 200 ms tone; never the full 300 ms.
    assert 230 <= ms_of(out) <= 250


def test_leading_trim_spans_silent_first_chunks(audio):
    out = run(audio.StreamTrimmer(rate=RATE), silence(200), silence(200), tone(100))
    assert 130 <= ms_of(out) <= 150


def test_trailing_silence_capped(audio):
    out = run(audio.StreamTrimmer(rate=RATE), tone(200) + silence(500))
    assert 200 <= ms_of(out) <= 320  # tone + at most 120 ms of tail


def test_short_trailing_silence_kept_whole(audio):
    out = run(audio.StreamTrimmer(rate=RATE), tone(200) + silence(60))
    assert ms_of(out) == pytest.approx(260, abs=1)


def test_internal_silence_between_chunks_is_preserved(audio):
    # A pause between sentences arrives as its own chunk: it must come out whole.
    out = run(audio.StreamTrimmer(rate=RATE), tone(100), silence(400), tone(100))
    assert ms_of(out) == pytest.approx(600, abs=1)


def test_speech_is_emitted_without_waiting_for_the_end(audio):
    trimmer = audio.StreamTrimmer(rate=RATE)
    first = trimmer.feed(silence(100) + tone(200) + silence(300))
    assert ms_of(first) >= 200  # the tone is out immediately; only silence waits


def test_all_silent_stream_emits_nothing(audio):
    assert run(audio.StreamTrimmer(rate=RATE), silence(300), silence(300)) == b""


def test_output_is_whole_samples(audio):
    trimmer = audio.StreamTrimmer(rate=RATE)
    out = trimmer.feed(tone(50)[:-1]) + trimmer.finish()  # odd byte count in
    assert len(out) % 2 == 0


def test_wav_header_has_unknown_length_sizes(audio):
    header = audio.wav_header(RATE)
    assert header[:4] == b"RIFF" and header[8:12] == b"WAVE"
    assert struct.unpack_from("<I", header, 4)[0] == 0xFFFFFFFF
    assert header[-8:-4] == b"data"
    assert struct.unpack_from("<I", header, len(header) - 4)[0] == 0xFFFFFFFF
    channels, rate = struct.unpack_from("<HI", header, 22)[0], struct.unpack_from("<I", header, 24)[0]
    assert (channels, rate) == (1, RATE)
    assert struct.unpack_from("<H", header, 34)[0] == 16  # bits per sample


def test_float_to_pcm16_clips_and_scales(audio):
    import numpy as np

    pcm = audio.float_to_pcm16(np.array([0.0, 0.5, 1.0, -1.0, 2.0, -2.0], dtype=np.float32))
    values = array.array("h")
    values.frombytes(pcm)
    assert list(values) == [0, 16383, 32767, -32767, 32767, -32768]
