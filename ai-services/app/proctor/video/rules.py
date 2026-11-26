"""Rules that turn the per-frame features of a recording into server-side cheating-signal events.

Pure Python: no MediaPipe, no media, no I/O. `detect` reads a stream of `FrameFeatures` (4 fps, in time order) once and runs
one small state machine per kind. Every threshold is a named field of `VideoRules` (all "Claude chọn": the plan's
defaults, tuned on the OEP dataset later, never here).

Common machinery, used by every kind except the phone (which has its own k-of-n window):
  - A frame either meets the kind's condition (True), does not (False) or cannot tell (None: the measurement is missing).
  - A segment starts at the first True frame and absorbs short gaps: it ends when the time spent out of the condition
    reaches `exit_s` (False and None frames both count as out; an unknown frame is never evidence).
  - A frame covers its own period (the gap to the previous frame, 0.25 s at 4 fps). A segment becomes an event when
    last_true - start + period >= `enter_s`, so "3 s" means three seconds of frames, not 12 frames plus a quarter.
  - A timestamp gap larger than `gap_s` ends every open segment (the missing video is a `recording_gap`, handled elsewhere).
  - `confidence` = fraction of the event's frames that met the condition x the mean detector score where there is one,
    clamped to 0-1. An event with confidence < `counted_min_conf` is never counted.
  - `thumb_ts` = [start, middle, end]; the middle is snapped to the nearest frame that met the condition.
Directions are in the recording's image: yaw > 0 / eye_h > 0 is "right", pitch > 0 / eye_v > 0 is "up" (recordings are not
mirrored).
"""
from collections import Counter
from dataclasses import dataclass, field
from statistics import median
from typing import Iterable

from app.proctor.video.features import FaceBox, FrameFeatures

_EPS = 1e-9


@dataclass(frozen=True)
class VideoRules:
    """Every constant of the server-side video check. All defaults are (Claude chọn) and tuned on OEP in Task 7."""

    # faces
    face_min_h: float = 0.08  # a face counts only if at least this fraction of the frame height
    face_min_score: float = 0.6  # ... and with at least this detector score
    multi_face_min_s: float = 2.0  # two or more faces for at least this long make an event
    static_face_s: float = 30.0  # a second face that does not move this long (and less than static_face_move) is static
    static_face_move: float = 0.02  # max deviation of its centre from the median, in fractions of the frame
    # phone
    phone_min_score: float = 0.5
    phone_k: int = 2  # at least k of the last n detector results above phone_min_score
    phone_n: int = 3
    # gaze
    gaze_baseline_s: float = 60.0  # the median pose over the first this-many seconds with a face is "straight ahead"
    gaze_baseline_min_s: float = 10.0  # with less face time than this the baseline is (0, 0)
    gaze_yaw_deg: float = 28.0  # head turned this far from the baseline (either way)
    gaze_pitch_deg: float = 22.0
    eye_h_thresh: float = 0.35  # |eye_h| above this (eyes only; normalised -1..1)
    eye_v_thresh: float = 0.35
    gaze_enter_s: float = 3.0  # off-pose for this long makes an event
    gaze_exit_s: float = 1.0  # back in range this long ends it; shorter blips do not reset it
    gaze_down_conf_factor: float = 0.6  # looking down may be the keyboard: lower confidence (and never counted)
    # presence / light / freeze
    face_absent_s: float = 5.0
    low_light_mean: float = 40.0  # median brightness (0-255) below this: "low_light", not "face_absent"
    frozen_s: float = 10.0
    frozen_diff: float = 1.0  # mean abs gray difference (0-255) below this is "identical"
    # stream
    frame_period_s: float = 0.25  # nominal period at 4 fps
    flicker_s: float = 0.5  # detector flicker tolerated inside multiple_faces / face_absent / video_frozen
    gap_s: float = 30.0  # a longer hole in the timestamps ends every open episode (also: recording_gap, later task)
    static_face_conf_factor: float = 0.5  # a static second face is probably a poster: low confidence (and never counted)
    counted_min_conf: float = 0.5  # events below this confidence are shown but not counted
    # used by later tasks (audio, windows around browser events)
    speech_min_s: float = 2.0
    check_pad_s: float = 2.0


@dataclass
class ServerEvent:
    """One event found by the server; maps to the bridge's `new_events` item (start/end are recording timestamps)."""

    kind: str
    start_ts: float
    end_ts: float
    confidence: float
    counted: bool
    details: dict = field(default_factory=dict)
    thumb_ts: list[float] = field(default_factory=list)


# ---------------------------------------------------------------- helpers

@dataclass
class _Span:
    """A closed segment: the frames from its start to its last True frame, each with whether it met the condition."""

    start: float
    end: float
    frames: list[tuple[FrameFeatures, bool]]

    @property
    def hits(self) -> list[FrameFeatures]:
        return [f for f, hit in self.frames if hit]

    @property
    def fraction(self) -> float:
        return len(self.hits) / len(self.frames) if self.frames else 0.0


class _Segments:
    """Segment builder with enter/exit hysteresis (see the module docstring)."""

    def __init__(self, enter_s: float, exit_s: float):
        self.enter_s, self.exit_s = enter_s, exit_s
        self._reset()

    def _reset(self) -> None:
        self._start: float | None = None
        self._last_true = 0.0
        self._last_period = 0.0
        self._frames: list[tuple[FrameFeatures, bool]] = []

    def feed(self, f: FrameFeatures, period: float, cond: bool | None) -> _Span | None:
        closed = None
        if self._start is not None:
            out = f.ts - self._last_true - (period if cond else 0.0)
            if out >= self.exit_s - _EPS:
                closed = self._close()
        if cond and self._start is None:
            self._start = f.ts
        if self._start is not None:
            self._frames.append((f, bool(cond)))
            if cond:
                self._last_true, self._last_period = f.ts, period
        return closed

    def flush(self) -> _Span | None:
        return self._close() if self._start is not None else None

    def _close(self) -> _Span | None:
        start, last, p, frames = self._start, self._last_true, self._last_period, self._frames
        self._reset()
        while frames and not frames[-1][1]:
            frames.pop()  # the exit tail is not part of the event
        if not frames or last - start + p < self.enter_s - _EPS:
            return None
        return _Span(start, last, frames)


def _thumbs(start: float, end: float, hits: list[float]) -> list[float]:
    mid = (start + end) / 2.0
    return [start, min(hits, key=lambda t: abs(t - mid)) if hits else mid, end]


def _conf(fraction: float, score: float = 1.0) -> float:
    return round(max(0.0, min(1.0, fraction * score)), 3)


def _event(rules: VideoRules, kind: str, span_start: float, span_end: float, hit_ts: list[float], confidence: float,
           counted: bool, details: dict) -> ServerEvent:
    return ServerEvent(kind=kind, start_ts=span_start, end_ts=span_end, confidence=confidence,
                       counted=bool(counted and confidence >= rules.counted_min_conf - _EPS), details=details,
                       thumb_ts=_thumbs(span_start, span_end, hit_ts))


def _valid_faces(f: FrameFeatures, rules: VideoRules) -> list[FaceBox]:
    return [b for b in f.faces if b.h >= rules.face_min_h and b.score >= rules.face_min_score]


def _center(b: FaceBox) -> tuple[float, float]:
    return b.x + b.w / 2.0, b.y + b.h / 2.0


# ---------------------------------------------------------------- rules

class _Rule:
    def __init__(self, rules: VideoRules, out: list[ServerEvent]):
        self.rules, self.out = rules, out

    def feed(self, f: FrameFeatures, period: float) -> None:
        raise NotImplementedError

    def brk(self) -> None:
        """A hole in the timestamps: end whatever is open."""
        self.finish()

    def finish(self) -> None:
        raise NotImplementedError


class _SegmentRule(_Rule):
    """A rule made of one `_Segments` and a `condition` + `close` pair."""

    enter_s = 0.0
    exit_s = 0.0

    def __init__(self, rules: VideoRules, out: list[ServerEvent]):
        super().__init__(rules, out)
        self.segs = _Segments(self.enter_s, self.exit_s)

    def condition(self, f: FrameFeatures) -> bool | None:
        raise NotImplementedError

    def close(self, span: _Span) -> None:
        raise NotImplementedError

    def feed(self, f: FrameFeatures, period: float) -> None:
        span = self.segs.feed(f, period, self.condition(f))
        if span:
            self.close(span)

    def finish(self) -> None:
        span = self.segs.flush()
        if span:
            self.close(span)


class _MultipleFaces(_SegmentRule):
    """Two or more valid faces. IDLE -> (2+ faces) PENDING -> (>= multi_face_min_s) event; ends after flicker_s with
    fewer than two. Static if the second-largest face stays within static_face_move of its median centre for at least
    static_face_s: probably a poster (counted False, confidence x static_face_conf_factor)."""

    def __init__(self, rules, out):
        self.enter_s, self.exit_s = rules.multi_face_min_s, rules.flicker_s
        super().__init__(rules, out)

    def condition(self, f):
        return len(_valid_faces(f, self.rules)) >= 2

    def close(self, span):
        r = self.rules
        scores, centers = [], []
        for f in span.hits:
            faces = sorted(_valid_faces(f, r), key=lambda b: b.w * b.h, reverse=True)
            scores.append(sorted((b.score for b in faces), reverse=True)[1])  # the weaker of the two best
            centers.append(_center(faces[1]))
        mx, my = median(c[0] for c in centers), median(c[1] for c in centers)
        move = max(max(abs(c[0] - mx), abs(c[1] - my)) for c in centers)
        static = (span.end - span.start + r.frame_period_s >= r.static_face_s - _EPS) and move < r.static_face_move
        conf = _conf(span.fraction, sum(scores) / len(scores)) * (r.static_face_conf_factor if static else 1.0)
        self.out.append(_event(r, "multiple_faces", span.start, span.end, [f.ts for f in span.hits], round(conf, 3),
                               not static, {"static": static, "extra_face_move": round(move, 4),
                                            "max_faces": max(len(_valid_faces(f, r)) for f in span.hits)}))


class _FaceAbsent(_SegmentRule):
    """No valid detector face and no landmarker pose. IDLE -> PENDING -> (>= face_absent_s) event, ended by a face back
    for flicker_s. Classified by the median brightness: dark -> low_light (counted False), else face_absent."""

    def __init__(self, rules, out):
        self.enter_s, self.exit_s = rules.face_absent_s, rules.flicker_s
        super().__init__(rules, out)

    def condition(self, f):
        return not _valid_faces(f, self.rules) and f.yaw is None

    def close(self, span):
        r = self.rules
        bright = median(f.brightness for f in span.hits)
        dark = bright < r.low_light_mean
        self.out.append(_event(r, "low_light" if dark else "face_absent", span.start, span.end,
                               [f.ts for f in span.hits], _conf(span.fraction), not dark,
                               {"median_brightness": round(bright, 1)}))


class _Frozen(_SegmentRule):
    """Near-identical consecutive frames. A frame is evidence when diff_prev < frozen_diff; the first frame (diff 0.0 by
    definition) and frames with diff_prev None (no comparison) are unknown, never evidence."""

    def __init__(self, rules, out):
        self.enter_s, self.exit_s = rules.frozen_s, rules.flicker_s
        super().__init__(rules, out)
        self._seen = False

    def condition(self, f):
        first, self._seen = not self._seen, True
        if first or f.diff_prev is None:
            return None
        return f.diff_prev < self.rules.frozen_diff

    def close(self, span):
        diffs = [f.diff_prev for f in span.hits]
        self.out.append(_event(self.rules, "video_frozen", span.start, span.end, [f.ts for f in span.hits],
                               _conf(span.fraction), True, {"mean_diff": round(sum(diffs) / len(diffs), 3)}))


class _Phone(_Rule):
    """k-of-n over the detector's own results (frames with phone_score None are not results). A result is positive at
    score >= phone_min_score. While >= k of the last n results are positive an event is open (it starts at the first
    positive in that window) and it ends at the last positive when fewer remain. Confidence = positive fraction of the
    results in the event x their mean score."""

    def __init__(self, rules, out):
        super().__init__(rules, out)
        self._win: list[tuple[float, bool, float]] = []
        self._seg: list[tuple[float, bool, float]] | None = None

    def feed(self, f, period):
        if f.phone_score is None:
            return
        r = self.rules
        item = (f.ts, f.phone_score >= r.phone_min_score, f.phone_score)
        self._win = (self._win + [item])[-r.phone_n:]
        if sum(1 for _, pos, _ in self._win if pos) >= r.phone_k:
            if self._seg is None:
                first = next(i for i, w in enumerate(self._win) if w[1])
                self._seg = list(self._win[first:])
            else:
                self._seg.append(item)
        else:
            self.finish()

    def brk(self):
        self.finish()
        self._win = []

    def finish(self):
        seg, self._seg = self._seg, None
        if not seg:
            return
        while not seg[-1][1]:
            seg.pop()
        pos = [s for s in seg if s[1]]
        score = sum(s[2] for s in pos) / len(pos)
        self.out.append(_event(self.rules, "phone_detected", seg[0][0], seg[-1][0], [s[0] for s in pos],
                               _conf(len(pos) / len(seg), score), True,
                               {"peak_score": round(max(s[2] for s in pos), 3), "detections": len(pos)}))


class _Gaze(_Rule):
    """Head or eyes away from the straight-ahead pose.

    Baseline: the median yaw/pitch over the first gaze_baseline_s seconds that have a face. Frames are buffered until it is
    known and then replayed, so a look-away in the first minute is still found. With less than gaze_baseline_min_s of face
    time the baseline is (0, 0) ("default"); with less than gaze_baseline_s but enough, the median of what there is
    ("short"). A frame is off when any of |yaw-b_yaw| > gaze_yaw_deg, |pitch-b_pitch| > gaze_pitch_deg, |eye_h| >
    eye_h_thresh, |eye_v| > eye_v_thresh (strictly); missing measurements are skipped and with none the frame is unknown.
    IDLE -> (off) PENDING -> (span >= gaze_enter_s) event; an in-range stretch shorter than gaze_exit_s does not end it.
    Direction per off frame = the axis and sign of the largest deviation relative to its threshold; the event takes the
    majority. "down" becomes gaze_down (counted False, confidence x gaze_down_conf_factor), the rest gaze_away.
    """

    def __init__(self, rules, out):
        super().__init__(rules, out)
        self.segs = _Segments(rules.gaze_enter_s, rules.gaze_exit_s)
        self._buf: list[tuple[FrameFeatures, float] | None] = []  # None = a timestamp hole
        self._yaws: list[float] = []
        self._pitches: list[float] = []
        self._face_s = 0.0
        self._base: tuple[float, float] | None = None
        self._mode = "default"

    def _look(self, f: FrameFeatures) -> tuple[bool | None, str | None]:
        r, (by, bp) = self.rules, self._base
        parts = []  # (axis, deviation / threshold)
        if f.yaw is not None:
            parts.append(("h", (f.yaw - by) / r.gaze_yaw_deg))
        if f.pitch is not None:
            parts.append(("v", (f.pitch - bp) / r.gaze_pitch_deg))
        if f.eye_h is not None:
            parts.append(("h", f.eye_h / r.eye_h_thresh))
        if f.eye_v is not None:
            parts.append(("v", f.eye_v / r.eye_v_thresh))
        if not parts:
            return None, None
        axis, ratio = max(parts, key=lambda p: abs(p[1]))
        if not abs(ratio) > 1.0:
            return False, None
        if axis == "h":
            return True, "right" if ratio > 0 else "left"
        return True, "up" if ratio > 0 else "down"

    def _step(self, f, period):
        span = self.segs.feed(f, period, self._look(f)[0])
        if span:
            self._close(span)

    def _settle(self) -> None:
        r = self.rules
        if self._face_s >= r.gaze_baseline_min_s:
            self._base = (median(self._yaws), median(self._pitches))
            self._mode = "median" if self._face_s >= r.gaze_baseline_s - _EPS else "short"
        else:
            self._base, self._mode = (0.0, 0.0), "default"
        buf, self._buf = self._buf, []
        for item in buf:
            if item is None:
                self._flush_segs()
            else:
                self._step(*item)

    def feed(self, f, period):
        if self._base is not None:
            return self._step(f, period)
        self._buf.append((f, period))
        if f.yaw is not None and f.pitch is not None:
            self._yaws.append(f.yaw)
            self._pitches.append(f.pitch)
            self._face_s += period
            if self._face_s >= self.rules.gaze_baseline_s - _EPS:
                self._settle()

    def _flush_segs(self):
        span = self.segs.flush()
        if span:
            self._close(span)

    def brk(self):
        if self._base is None:
            self._buf.append(None)
        else:
            self._flush_segs()

    def finish(self):
        if self._base is None:
            self._settle()
        self._flush_segs()

    def _close(self, span: _Span) -> None:
        r = self.rules
        looks = [self._look(f)[1] for f in span.hits]
        counts = Counter(looks)
        direction = max(counts, key=lambda d: (counts[d], d))
        down = direction == "down"
        by, bp = self._base

        def peak(vals):
            vals = [abs(v) for v in vals if v is not None]
            return round(max(vals), 3) if vals else None

        hits = span.hits
        details = {
            "direction": direction, "baseline": self._mode,
            "baseline_yaw": round(by, 2), "baseline_pitch": round(bp, 2),
            "peak_yaw_dev": peak([None if f.yaw is None else f.yaw - by for f in hits]),
            "peak_pitch_dev": peak([None if f.pitch is None else f.pitch - bp for f in hits]),
            "peak_eye_h": peak([f.eye_h for f in hits]), "peak_eye_v": peak([f.eye_v for f in hits]),
        }
        conf = _conf(span.fraction) * (r.gaze_down_conf_factor if down else 1.0)
        self.out.append(_event(r, "gaze_down" if down else "gaze_away", span.start, span.end, [f.ts for f in hits],
                               round(conf, 3), not down, details))


# ---------------------------------------------------------------- entry point

def detect(features: Iterable[FrameFeatures], rules: VideoRules = VideoRules()) -> list[ServerEvent]:
    """Run every rule over `features` (time order, one pass) and return the events sorted by start time."""
    out: list[ServerEvent] = []
    machines: list[_Rule] = [cls(rules, out) for cls in (_MultipleFaces, _Phone, _Gaze, _FaceAbsent, _Frozen)]
    prev_ts: float | None = None
    nominal = rules.frame_period_s
    for f in features:
        period = nominal
        if prev_ts is not None:
            gap = f.ts - prev_ts
            if gap > rules.gap_s:
                for m in machines:
                    m.brk()
            elif 0.0 < gap <= 4.0 * nominal:
                period = gap
        prev_ts = f.ts
        for m in machines:
            m.feed(f, period)
    for m in machines:
        m.finish()
    out.sort(key=lambda e: (e.start_ts, e.kind))
    return out
