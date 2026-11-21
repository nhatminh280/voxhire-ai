"""OpusTurnAudio: the whole-turn buffer, encoded to opus while the candidate speaks; ogg_bytes() any time, no flush."""

import io

import av
import numpy as np
import pytest
from livekit import rtc

from app.agents.interview.voice.turn_audio import BIT_RATE, PRE_ROLL_S, OpusTurnAudio, join_turn_audio

TOL = 0.03  # the encoder's lookahead and the last part frame (< 20 ms) not emitted yet
_rng = np.random.default_rng(7)


def _frame(seconds: float = 0.1, rate: int = 16000, channels: int = 1) -> rtc.AudioFrame:
    n = round(rate * seconds)
    t = np.arange(n) / rate
    mono = np.sin(2 * np.pi * 440 * t) * 6000 + _rng.normal(0, 800, n)
    pcm = np.repeat(mono, channels).astype(np.int16)  # interleaved, as LiveKit's frames
    return rtc.AudioFrame(data=pcm.tobytes(), sample_rate=rate, num_channels=channels, samples_per_channel=n)


def _push(audio: OpusTurnAudio, seconds: float, frame_s: float = 0.1, **kw) -> None:
    for _ in range(round(seconds / frame_s)):
        audio.push(_frame(frame_s, **kw))


def _decoded(ogg: bytes) -> tuple[float, str, int]:
    """Seconds decoded back from an ogg file, its codec and channel count."""
    with av.open(io.BytesIO(ogg)) as c:
        stream = c.streams.audio[0]
        samples, rate = 0, 48000
        for frame in c.decode(stream):
            samples, rate = samples + frame.samples, frame.sample_rate
        return samples / rate, stream.codec_context.name, stream.codec_context.channels


def test_round_trip_gives_back_the_audio_as_opus():
    audio = OpusTurnAudio()
    audio.open()
    _push(audio, 3.0)
    assert abs(audio.audio_s - 3.0) < 1e-6
    seconds, codec, channels = _decoded(audio.ogg_bytes())
    assert abs(seconds - 3.0) < TOL and codec == "opus" and channels == 1
    assert BIT_RATE == 32000


def test_ogg_bytes_can_be_taken_again_while_the_turn_grows():
    audio = OpusTurnAudio()
    audio.open()
    _push(audio, 1.0)
    first = audio.ogg_bytes()
    _push(audio, 1.5)  # the live encoder was not flushed: it goes on
    second = audio.ogg_bytes()
    assert abs(_decoded(first)[0] - 1.0) < TOL
    assert abs(_decoded(second)[0] - 2.5) < TOL
    assert len(second) > len(first)


def test_bit_rate_is_about_32_kbit():
    audio = OpusTurnAudio()
    audio.open()
    _push(audio, 10.0)
    kbit_s = len(audio.ogg_bytes()) * 8 / 10.0 / 1000
    assert 24 < kbit_s < 40


@pytest.mark.parametrize("rate, channels", [(48000, 1), (24000, 1), (8000, 1), (44100, 1), (22050, 2), (48000, 2)])
def test_any_rate_or_layout_and_odd_frame_sizes(rate, channels):
    audio = OpusTurnAudio()
    audio.open()
    _push(audio, 1.4, frame_s=0.007, rate=rate, channels=channels)  # 7 ms frames: the encoder buffers
    seconds, codec, mono = _decoded(audio.ogg_bytes())
    assert abs(seconds - 1.4) < TOL and codec == "opus" and mono == 1


def test_a_frame_with_another_rate_mid_turn_is_resampled():
    audio = OpusTurnAudio()
    audio.open()
    _push(audio, 0.5, rate=16000)
    _push(audio, 0.5, rate=44100)
    assert abs(_decoded(audio.ogg_bytes())[0] - 1.0) < TOL


def test_before_the_turn_opens_only_the_pre_roll_is_kept():
    audio = OpusTurnAudio()
    _push(audio, 10.0)  # silence / the agent's question before the candidate speaks
    assert abs(audio.audio_s - PRE_ROLL_S) < 1e-6 and PRE_ROLL_S == 1.0
    assert audio.ogg_bytes() == b""  # nothing encoded while closed
    audio.open()
    _push(audio, 0.5)
    assert abs(audio.audio_s - 1.5) < 1e-6
    assert abs(_decoded(audio.ogg_bytes())[0] - 1.5) < TOL  # the lead-in + the speech


def test_discard_keeps_the_last_second_as_the_lead_in():
    audio = OpusTurnAudio()
    audio.open()
    _push(audio, 3.0)
    audio.discard()
    assert not audio.is_open and abs(audio.audio_s - PRE_ROLL_S) < 1e-6
    _push(audio, 0.3)  # closed again: the pre-roll window slides
    assert abs(audio.audio_s - PRE_ROLL_S) < 1e-6
    audio.open()
    _push(audio, 0.5)
    assert abs(_decoded(audio.ogg_bytes())[0] - 1.5) < TOL


def test_discard_of_a_short_turn_keeps_all_of_it():
    audio = OpusTurnAudio()
    audio.open()
    _push(audio, 0.4)
    audio.discard()
    assert abs(audio.audio_s - 0.4) < 1e-6


def test_reset_drops_everything():
    audio = OpusTurnAudio()
    _push(audio, 0.5)
    audio.open()
    _push(audio, 2.0)
    audio.reset()
    assert audio.audio_s == 0 and not audio.is_open and audio.ogg_bytes() == b""
    audio.open()
    _push(audio, 0.5)
    assert abs(_decoded(audio.ogg_bytes())[0] - 0.5) < TOL  # a fresh encoder, nothing of the old turn


def test_open_twice_keeps_the_turn():
    audio = OpusTurnAudio()
    audio.open()
    _push(audio, 0.5)
    audio.open()  # a second START in the same turn
    _push(audio, 0.5)
    assert abs(_decoded(audio.ogg_bytes())[0] - 1.0) < TOL


# ---------- the report STT's audio of a turn: its segments joined ----------

def test_join_turn_audio_joins_the_segments_with_a_gap():
    ogg = join_turn_audio([_frame(1.0, rate=24000), _frame(1.0, rate=24000)])
    assert ogg.startswith(b"OggS")
    seconds, codec, channels = _decoded(ogg)
    assert abs(seconds - 2.3) <= 0.1 and codec == "opus" and channels == 1  # 1.0 + 0.3 of silence + 1.0


def test_join_turn_audio_of_nothing_is_empty():
    assert join_turn_audio([]) == b""
