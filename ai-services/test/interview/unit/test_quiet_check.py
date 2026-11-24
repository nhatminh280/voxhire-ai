"""QuietCheck: pure energy detector for speech the VAD missed (synthetic frames, simulated time)."""
import math

import numpy as np
from livekit import rtc

from app.agents.interview.voice import quiet_check as qc
from app.agents.interview.voice.quiet_check import QuietCheck

SR = 48000
FRAME_S = 0.01


def make_frame(db: float, phase: int, sr: int = SR, frame_s: float = FRAME_S, channels: int = 1) -> rtc.AudioFrame:
    """One frame of a 440 Hz sine whose RMS is ``db`` dBFS (continuous phase from sample ``phase``)."""
    n = int(sr * frame_s)
    amp = (10 ** (db / 20)) * 32768 * math.sqrt(2)
    idx = np.arange(phase, phase + n)
    mono = (amp * np.sin(2 * math.pi * 440 * idx / sr)).astype(np.int16)
    data = np.repeat(mono, channels) if channels > 1 else mono
    return rtc.AudioFrame(data.tobytes(), sr, channels, n)


class Feeder:
    """Drives a QuietCheck with simulated time and collects ``(time, frames)`` of every returned region."""

    def __init__(self, check: QuietCheck | None = None):
        self.check = check or QuietCheck()
        self.t = 0.0
        self.phase = 0
        self.regions: list[tuple[float, list[rtc.AudioFrame]]] = []

    def feed(self, db: float, secs: float) -> None:
        for _ in range(round(secs / FRAME_S)):
            frame = make_frame(db, self.phase)
            self.phase += frame.samples_per_channel
            self.t += FRAME_S
            out = self.check.push(frame, self.t)
            if out is not None:
                self.regions.append((self.t, out))

    def quiet(self, secs: float) -> None:
        self.feed(-60.0, secs)


def duration(frames: list[rtc.AudioFrame]) -> float:
    return sum(f.samples_per_channel / f.sample_rate for f in frames)


def test_quiet_speech_after_silence_returns_region():
    f = Feeder()
    f.quiet(2.0)
    f.feed(-35.0, 1.0)
    end_of_sound = f.t
    f.quiet(1.5)
    assert len(f.regions) == 1
    when, frames = f.regions[0]
    assert abs(duration(frames) - (1.0 + qc.PRE_ROLL_S + qc.END_QUIET_S)) < 0.15
    assert abs(when - (end_of_sound + qc.END_QUIET_S)) < 0.15


def test_vad_start_cancels_region():
    f = Feeder()
    f.quiet(2.0)
    f.feed(-35.0, 0.3)
    f.check.speech_started()
    f.feed(-35.0, 0.7)
    f.quiet(2.0)
    assert f.regions == []


def test_region_after_vad_end_is_checked():
    f = Feeder()
    f.quiet(2.0)
    f.check.speech_started()
    f.feed(-30.0, 0.5)
    f.check.speech_ended()
    f.quiet(1.0)
    f.feed(-35.0, 1.0)
    f.quiet(1.5)
    assert len(f.regions) == 1


def test_agent_speaking_blocks_and_guard():
    f = Feeder()
    f.quiet(2.0)
    f.check.agent_speaking(True, f.t)
    f.feed(-35.0, 1.0)
    f.check.agent_speaking(False, f.t)
    f.feed(-60.0, 0.1)
    f.feed(-35.0, 0.3)  # inside the guard (0.1-0.4 s after the AI stopped)
    f.quiet(2.0)
    assert f.regions == []
    f.feed(-35.0, 1.0)  # well after the guard
    f.quiet(1.5)
    assert len(f.regions) == 1


def test_short_click_ignored():
    f = Feeder()
    f.quiet(2.0)
    f.feed(-30.0, 0.2)
    f.quiet(2.0)
    assert f.regions == []


def test_steady_noise_adapts():
    f = Feeder()
    f.feed(-42.0, 6.0)
    f.quiet(0.0)
    assert f.regions == []


def test_budget_per_wait():
    f = Feeder()
    f.quiet(2.0)
    for _ in range(4):
        f.feed(-35.0, 0.6)
        f.quiet(1.6)
    assert len(f.regions) == qc.MAX_CHECKS_PER_WAIT
    # the AI speaks again: a new wait, a fresh budget
    f.check.agent_speaking(True, f.t)
    f.quiet(1.0)
    f.check.agent_speaking(False, f.t)
    f.quiet(1.0)
    f.feed(-35.0, 0.6)
    f.quiet(1.6)
    assert len(f.regions) == qc.MAX_CHECKS_PER_WAIT + 1


def test_max_region_is_dropped_not_cut():
    # a region that reaches MAX_REGION_S is treated as noise: nothing is returned, no budget spent (Claude chọn)
    f = Feeder()
    f.quiet(2.0)
    f.feed(-35.0, 20.0)
    assert qc.MAX_REGION_S == 15.0
    assert f.regions == []
    assert f.check._checks == 0


def test_long_whisper_with_its_own_ending_is_one_region():
    f = Feeder()
    f.quiet(2.0)
    f.feed(-35.0, 10.0)  # a 10 s whispered answer, no 1.2 s pause inside
    f.quiet(1.5)
    assert len(f.regions) == 1
    assert duration(f.regions[0][1]) >= 10.0


def test_cancel_drops_open_region():
    f = Feeder()
    f.quiet(2.0)
    f.feed(-35.0, 0.6)
    f.check.cancel()
    f.quiet(2.0)
    assert f.regions == []


def test_stereo_16k_frames_of_odd_length():
    f = Feeder()
    f.quiet(2.0)
    check = f.check
    t = f.t
    phase = 0
    for db, secs in ((-35.0, 1.0), (-60.0, 1.5)):
        for _ in range(round(secs / 0.0125)):
            frame = make_frame(db, phase, sr=16000, frame_s=0.0125, channels=2)
            phase += frame.samples_per_channel
            t += 0.0125
            out = check.push(frame, t)
            if out is not None:
                f.regions.append((t, out))
    assert len(f.regions) == 1


def test_misaligned_short_clicks_ignored():
    # loud clicks shorter than MIN_ACTIVE_S must not pass just because they touch whole windows
    for lead, click_s, db in ((2.0, 0.25, -25.0), (2.09, 0.12, -25.0), (2.05, 0.2, -25.0)):
        f = Feeder()
        f.quiet(lead)
        f.feed(db, click_s)
        f.quiet(2.0)
        assert f.regions == [], (lead, click_s)


def test_misaligned_quiet_word_still_returns_region():
    f = Feeder()
    f.quiet(2.05)
    f.feed(-35.0, 0.4)
    f.quiet(1.5)
    assert len(f.regions) == 1


def test_noise_steps_up_and_stays():
    f = Feeder()
    f.quiet(3.0)
    f.feed(-38.0, 60.0)
    assert f.regions == []  # dropped at MAX_REGION_S, the floor learns it: it never reopens a region
