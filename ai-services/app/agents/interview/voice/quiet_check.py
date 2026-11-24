"""Energy detector for quiet speech the VAD missed: finds sound clearly above the noise floor with no VAD segment.

In live tests a whispered answer reaches the server but Silero scores it ~0.2, so no VAD segment opens, no STT runs and the
AI waits out its silence rule. ``QuietCheck`` watches the candidate's frames while the AI listens; when a region of sound
well above the noise floor ends (and the VAD never opened a segment inside it) it hands back that region's frames so the
caller can transcribe it once. Pure: no I/O and no real clock (time is passed in), so it is tested with synthetic frames
and replayed offline (``evaluation/quiet_check/replay.py``).
"""
import math
from collections import deque

import numpy as np
from livekit import rtc

SUB_WINDOW_S = 0.02  # active time is measured at this finer grain, so a click touching a window does not fill it
WINDOW_S = 0.1  # frames are grouped into windows of this length; the RMS is taken per window
FLOOR_SPAN_S = 5.0  # the noise floor looks at this much recent listening time
FLOOR_PERCENTILE = 20  # ... and takes this percentile of the window levels
FLOOR_DEFAULT_DB = -60.0  # used until MIN_FLOOR_S of listening windows are collected
ABOVE_FLOOR_DB = 10.0  # a window is active when it is this far above the floor ...
ABS_MIN_DB = -50.0  # ... and above this absolute level
MIN_ACTIVE_S = 0.3  # a region needs this much active time (drops clicks)
END_QUIET_S = 1.2  # a region ends after this much consecutive inactive time
PRE_ROLL_S = 0.3  # audio kept before the first active window (soft onsets)
# A region is returned only on its own quiet ending. One that reaches this length is noise: dropped (its levels feed the
# floor, no budget spent). (Claude chọn: the user prefers the AI never cutting in, the "không chen ngang" decision; a whisper
# joined with constant noise falls back to today's 30 s silence rule.)
MAX_REGION_S = 15.0
AGENT_GUARD_S = 0.5  # nothing accumulates this long after the AI stops (its echo / tail)
MAX_CHECKS_PER_WAIT = 3  # regions handed back between two AI turns
MIN_FLOOR_S = 1.0  # no region opens before the floor has this much listening time (Claude chọn)

_EPS = 1e-6
_SILENCE_DB = -120.0


def _db(sum_squares: float, n: int) -> float:
    """RMS level in dBFS of int16 samples."""
    if n == 0 or sum_squares <= 0:
        return _SILENCE_DB
    return max(20.0 * math.log10(math.sqrt(sum_squares / n) / 32768.0), _SILENCE_DB)


class QuietCheck:
    """Feed every candidate frame to ``push``; it returns a region's frames once, when the region is complete."""

    def __init__(self, *, sample_rate_hint: int = 48000):
        self.sample_rate_hint = sample_rate_hint  # frames carry their own rate; kept for callers that size buffers
        self._floor: deque[float] = deque(maxlen=round(FLOOR_SPAN_S / WINDOW_S))
        self._min_floor_windows = round(MIN_FLOOR_S / WINDOW_S)
        self._agent_speaking = False
        self._guard_until = 0.0
        self._vad_open = False
        self._checks = 0
        self._buf: deque[tuple[float, float, rtc.AudioFrame]] = deque()  # recent frames: pre-roll, then the region
        self._reset_window()
        self._reset_region()

    # --- signals from the caller ---

    def speech_started(self) -> None:
        """The STT stream's VAD opened a segment: the normal path owns this speech, drop any open region."""
        self._vad_open = True
        self.cancel()

    def speech_ended(self) -> None:
        """The VAD closed its segment: listening resumes."""
        self._vad_open = False
        self.cancel()

    def agent_speaking(self, speaking: bool, now: float) -> None:
        """AI state. While it speaks (and ``AGENT_GUARD_S`` after) nothing accumulates; a stop starts a new wait."""
        if speaking:
            if not self._agent_speaking:
                self._agent_speaking = True
                self.cancel()
        elif self._agent_speaking:
            self._agent_speaking = False
            self._guard_until = now + AGENT_GUARD_S
            self._checks = 0

    def cancel(self) -> None:
        """Drop the open region, the partial window and the buffered frames (the floor is kept)."""
        self._reset_window()
        self._reset_region()
        self._buf.clear()

    # --- audio ---

    def push(self, frame: rtc.AudioFrame, now: float) -> list[rtc.AudioFrame] | None:
        """Feed one frame that arrived at ``now`` (seconds); returns the region's frames once it is complete."""
        dur = frame.samples_per_channel / frame.sample_rate
        start = now - dur
        if self._agent_speaking or start < self._guard_until or self._vad_open:
            self.cancel()
            return None
        samples = np.frombuffer(frame.data, dtype=np.int16).astype(np.float64)
        if self._win_n == 0:
            self._win_start = start
        sq = float(np.dot(samples, samples))
        self._win_sq += sq
        self._win_n += samples.size
        self._win_dur += dur
        self._sub_sq += sq
        self._sub_n += samples.size
        self._sub_dur += dur
        if self._sub_dur + _EPS >= SUB_WINDOW_S:
            self._close_sub()
        self._buf.append((start, now, frame))
        if self._win_dur + _EPS < WINDOW_S:
            if self._region_start is None:
                self._trim(now)
            return None
        if self._sub_n:
            self._close_sub()
        win_start, win_dur, subs = self._win_start, self._win_dur, self._subs
        db = _db(self._win_sq, self._win_n)
        self._reset_window()
        return self._on_window(db, subs, win_start, win_dur, now)

    # --- internals ---

    def _on_window(
        self, db: float, subs: list[tuple[float, float]], win_start: float, win_dur: float, now: float
    ) -> list[rtc.AudioFrame] | None:
        threshold = self._threshold_db()
        active = db >= threshold
        active_s = sum(d for d, sub_db in subs if sub_db >= threshold)
        if self._region_start is None:
            if active and len(self._floor) >= self._min_floor_windows:
                self._region_start = win_start - PRE_ROLL_S
                self._region_first = win_start
                self._active_s = active_s
                self._quiet_s = 0.0
                self._region_dbs = [db]
                return None
            self._floor.append(db)  # a window outside any region is listening time
            self._trim(now)
            return None
        # inside a region the floor is frozen, so a long sound cannot raise it and end itself
        self._region_dbs.append(db)
        if active:
            self._active_s += active_s
            self._quiet_s = 0.0
        else:
            self._quiet_s += win_dur
        cut = now - self._region_first + _EPS >= MAX_REGION_S
        if self._quiet_s + _EPS >= END_QUIET_S or cut:
            return self._finish(cut)
        return None

    def _finish(self, cut: bool) -> list[rtc.AudioFrame] | None:
        region_start, active_s, dbs = self._region_start, self._active_s, self._region_dbs
        frames = [f for _, end, f in self._buf if end > region_start]
        self._buf.clear()
        self._reset_region()
        dropped = active_s + _EPS < MIN_ACTIVE_S or self._checks >= MAX_CHECKS_PER_WAIT
        if cut or dropped:
            # a region that is not speech worth checking (steady noise that stepped up, a click, one cut at MAX_REGION_S)
            # is background: let the floor learn it, so it cannot reopen a region every MAX_REGION_S (Claude chọn)
            self._floor.extend(dbs)
            return None
        self._checks += 1
        return frames

    def _threshold_db(self) -> float:
        if len(self._floor) < self._min_floor_windows:
            floor = FLOOR_DEFAULT_DB
        else:
            floor = float(np.percentile(self._floor, FLOOR_PERCENTILE))
        return max(floor + ABOVE_FLOOR_DB, ABS_MIN_DB)

    def _close_sub(self) -> None:
        self._subs.append((self._sub_dur, _db(self._sub_sq, self._sub_n)))
        self._sub_sq, self._sub_n, self._sub_dur = 0.0, 0, 0.0

    def _trim(self, now: float) -> None:
        """Keep only the pre-roll (plus the partial window) while no region is open."""
        horizon = now - (PRE_ROLL_S + 2 * WINDOW_S)
        while self._buf and self._buf[0][1] < horizon:
            self._buf.popleft()

    def _reset_window(self) -> None:
        self._win_sq = 0.0
        self._win_n = 0
        self._win_dur = 0.0
        self._win_start = 0.0
        self._sub_sq = 0.0
        self._sub_n = 0
        self._sub_dur = 0.0
        self._subs: list[tuple[float, float]] = []  # (duration, dBFS) of the window's sub-windows

    def _reset_region(self) -> None:
        self._region_start: float | None = None
        self._region_first = 0.0
        self._active_s = 0.0
        self._quiet_s = 0.0
        self._region_dbs: list[float] = []  # window levels of the open region
