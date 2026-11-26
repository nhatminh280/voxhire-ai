"""Rules that turn the per-frame features of a recording into server-side cheating-signal events.

Pure Python: no MediaPipe, no media, no I/O. `detect` reads a stream of `FrameFeatures` (4 fps, in time order) once and runs
one small state machine per kind. Every threshold is a named field of `VideoRules` (all "Claude chọn": the plan's
defaults, tuned on the OEP dataset later, never here).

Common machinery (every kind except the phone, which has its own k-of-n window):
  - A frame either meets the kind's condition (True), does not (False) or cannot tell (None: the measurement is missing).
  - A segment goes IDLE -> PENDING (a run of True frames) -> ACTIVE (hit time >= `enter_s`) -> closed. Before entry only
    blips shorter than the entry tolerance are absorbed (gaze: one frame; other kinds: `flicker_s`); once active, in-range
    stretches shorter than `exit_s` are absorbed. False and None frames both count as out; an unknown frame is never
    evidence.
  - A frame covers its own period (the gap to the previous frame, 0.25 s at 4 fps), so "3 s" is 12 frames at 4 fps.
  - A timestamp gap larger than `gap_s` ends every open segment (the missing video is a `recording_gap`, handled elsewhere).
  - `confidence` = fraction of the event's frames (start to last hit) that met the condition: certainty only. The mean
    detector score, where there is one, is `details.score`. Events below `counted_min_conf` are never counted.
  - `thumb_ts` = [start, middle, end]; the middle is snapped to the nearest frame that met the condition.
Directions are in the recording's image: yaw > 0 / eye_h > 0 is "right", pitch > 0 / eye_v > 0 is "up" (recordings are not
mirrored).
"""
import math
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
    face_min_h: float = 0.08  # (Claude chọn) a face counts only if at least this fraction of the frame height
    face_min_score: float = 0.6  # (Claude chọn) ... and with at least this detector score
    multi_face_min_s: float = 2.0  # (Claude chọn) two or more faces for at least this long make an event
    static_face_s: float = 30.0  # (Claude chọn) a face track present this long and hardly moving is a poster
    static_face_move_rel: float = 0.15  # (Claude chọn) its 90th-percentile centre drift, divided by its median face height,
    #                                     must stay below this. Relative, not absolute: a distant live face is small, and
    #                                     2 % of the frame is within what a seated person holds; a poster's drift is
    #                                     detector jitter only (about 0.02 of its height), a live head 0.1-0.2.
    static_face_first_s: float = 10.0  # (Claude chọn) a track first seen more than this after the first face frame of the
    #                                    phase is never static: a poster is there from the start, a person walks in
    static_match_dist: float = 0.04  # (Claude chọn) max centre jump (frame fractions) between frames of one track
    static_size_ratio: float = 2.0  # (Claude chọn) a face joins a track only if its height is within this ratio
    static_drift_pct: float = 90.0  # (Claude chọn) percentile of the drift used (robust against a few jittery frames)
    static_track_keep_s: float = 60.0  # (Claude chọn) a short track unseen this long is dropped (keeps matching cheap)
    static_candidate_tie_frac: float = 0.9  # (Claude chọn) tracks with at least this share of the most frames tie for
    #                                          "the candidate" (the track with the most frames, never static)
    static_candidate_sole_frac: float = 0.5  # (Claude chọn) secondary guard: a still track that was the only face this
    #                                          share of its time is the candidate (e.g. its track broke after a lean)
    # phone
    phone_min_score: float = 0.5  # (Claude chọn)
    phone_k: int = 2  # (Claude chọn) at least k of the last n detector results above phone_min_score
    phone_n: int = 3  # (Claude chọn)
    # gaze
    gaze_baseline_s: float = 60.0  # (Claude chọn) median pose over the first this-many seconds with a face = straight
    gaze_baseline_min_s: float = 10.0  # (Claude chọn) with less face time than this the baseline is zero
    gaze_yaw_deg: float = 28.0  # (Claude chọn) head turned this far from the baseline (either way)
    gaze_pitch_deg: float = 22.0  # (Claude chọn)
    eye_h_thresh: float = 0.35  # (Claude chọn) |eye_h - its baseline| above this (normalised -1..1)
    eye_v_thresh: float = 0.35  # (Claude chọn)
    gaze_enter_s: float = 3.0  # (Claude chọn) off-pose for this long (hit time) makes an event
    gaze_entry_blip_s: float = 0.25  # (Claude chọn) before entry only one-frame blips are tolerated
    gaze_exit_s: float = 1.0  # (Claude chọn) once entered, back in range this long ends it; shorter stretches are absorbed
    gaze_down_long_s: float = 15.0  # (Claude chọn) one gaze_down this long becomes a counted gaze_down_sustained
    gaze_down_window_s: float = 300.0  # (Claude chọn) rolling window for the share of time spent looking down
    gaze_down_frac: float = 0.20  # (Claude chọn) share of that window that makes gaze_down_sustained
    # presence / light / freeze
    face_absent_s: float = 5.0  # (Claude chọn)
    low_light_mean: float = 40.0  # (Claude chọn) median brightness (0-255) below this: "low_light", not "face_absent"
    near_black_mean: float = 10.0  # (Claude chọn) median brightness below this: details.near_black (covered camera)
    frozen_s: float = 10.0  # (Claude chọn)
    frozen_diff: float = 1.0  # (Claude chọn) mean abs gray difference (0-255) below this is "identical"
    frozen_face_drift: float = 0.005  # (Claude chọn) frozen also needs face boxes unmoved by less than this
    # stream
    frame_period_s: float = 0.25  # (Claude chọn) nominal period at 4 fps
    period_max_s: float = 1.0  # (Claude chọn) the largest gap between frames still taken as a frame period
    flicker_s: float = 0.5  # (Claude chọn) detector flicker tolerated in multiple_faces / face_absent / video_frozen
    gap_s: float = 30.0  # (Claude chọn) a longer hole in the timestamps ends every open episode
    counted_min_conf: float = 0.5  # (Claude chọn) events whose hit fraction is below this are shown but not counted
    # used by later tasks (audio, windows around browser events)
    speech_min_s: float = 2.0  # (Claude chọn)
    check_pad_s: float = 2.0  # (Claude chọn)

    def __post_init__(self):
        if not 1 <= self.phone_k <= self.phone_n:
            raise ValueError("phone_k must satisfy 1 <= phone_k <= phone_n")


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
    """Segment builder: IDLE -> PENDING (a run of True frames) -> ACTIVE (enough hit time) -> closed.

    PENDING tolerates blips shorter than `entry_blip_s` (None: the same as `exit_s`); a longer break throws the run away
    and a new one starts at the next True frame. The run turns ACTIVE when its hit time (True frames x their period)
    reaches `enter_s`. ACTIVE absorbs in-range stretches shorter than `exit_s` and closes at the first longer one.
    """

    def __init__(self, enter_s: float, exit_s: float, entry_blip_s: float | None = None):
        self.enter_s, self.exit_s, self.entry_blip_s = enter_s, exit_s, entry_blip_s
        self._reset()

    def _reset(self) -> None:
        self._start: float | None = None
        self._last_true = 0.0
        self._hit_s = 0.0
        self._active = False
        self._frames: list[tuple[FrameFeatures, bool]] = []

    def feed(self, f: FrameFeatures, period: float, cond: bool | None) -> _Span | None:
        closed = None
        if self._start is not None:
            out = f.ts - self._last_true - (period if cond else 0.0)
            if self._active or self.entry_blip_s is None:
                broken = out >= self.exit_s - _EPS
            else:
                broken = out > self.entry_blip_s + _EPS
            if broken:
                closed = self._close()
        if cond and self._start is None:
            self._start = f.ts
        if self._start is not None:
            self._frames.append((f, bool(cond)))
            if cond:
                self._last_true = f.ts
                self._hit_s += period
                if self._hit_s >= self.enter_s - _EPS:
                    self._active = True
        return closed

    def flush(self) -> _Span | None:
        return self._close() if self._start is not None else None

    def _close(self) -> _Span | None:
        start, last, active, frames = self._start, self._last_true, self._active, self._frames
        self._reset()
        while frames and not frames[-1][1]:
            frames.pop()  # the exit tail is not part of the event
        if not frames or not active:
            return None
        return _Span(start, last, frames)


def _thumbs(start: float, end: float, hits: list[float]) -> list[float]:
    mid = (start + end) / 2.0
    return [start, min(hits, key=lambda t: abs(t - mid)) if hits else mid, end]


def _event(rules: VideoRules, kind: str, start: float, end: float, hit_ts: list[float], confidence: float,
           counted: bool, details: dict) -> ServerEvent:
    """`confidence` is the hit fraction (certainty); the detector score, if any, goes in `details["score"]`."""
    confidence = round(max(0.0, min(1.0, confidence)), 3)
    return ServerEvent(kind=kind, start_ts=start, end_ts=end, confidence=confidence,
                       counted=bool(counted and confidence >= rules.counted_min_conf - _EPS), details=details,
                       thumb_ts=_thumbs(start, end, hit_ts))


def _valid_faces(f: FrameFeatures, rules: VideoRules) -> list[FaceBox]:
    return [b for b in f.faces if b.h >= rules.face_min_h and b.score >= rules.face_min_score]


def _center(b: FaceBox) -> tuple[float, float]:
    return b.x + b.w / 2.0, b.y + b.h / 2.0


def _percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile."""
    v = sorted(values)
    return v[max(0, min(len(v) - 1, math.ceil(pct / 100.0 * len(v)) - 1))]


# ---------------------------------------------------------------- rules

class _Rule:
    def __init__(self, rules: VideoRules, out: list[ServerEvent]):
        self.rules, self.out = rules, out

    def feed(self, f: FrameFeatures, period: float) -> None:
        raise NotImplementedError

    def brk(self) -> None:
        """A hole in the timestamps: end whatever is open."""
        self.flush()

    def flush(self) -> None:
        raise NotImplementedError

    def finish(self) -> None:
        """End of the stream."""
        self.flush()


class _SegmentRule(_Rule):
    """A rule made of one `_Segments` and a `condition` + `close` pair."""

    enter_s = 0.0
    exit_s = 0.0
    entry_blip_s: float | None = None

    def __init__(self, rules: VideoRules, out: list[ServerEvent]):
        super().__init__(rules, out)
        self.segs = _Segments(self.enter_s, self.exit_s, self.entry_blip_s)

    def condition(self, f: FrameFeatures) -> bool | None:
        raise NotImplementedError

    def close(self, span: _Span) -> None:
        raise NotImplementedError

    def feed(self, f: FrameFeatures, period: float) -> None:
        span = self.segs.feed(f, period, self.condition(f))
        if span:
            self.close(span)

    def flush(self) -> None:
        span = self.segs.flush()
        if span:
            self.close(span)


class _Track:
    """A face followed across frames by nearest centre."""

    def __init__(self, tid: int, box: FaceBox):
        self.id, self.h = tid, box.h
        self.cx, self.cy = _center(box)
        self.first_ts = self.last_ts = 0.0
        self.presence_s = 0.0
        self.frames = 0
        self.sole = 0  # frames where it was the only valid face
        self.centers: list[tuple[float, float]] = []
        self.heights: list[float] = []


class _MultipleFaces(_SegmentRule):
    """Two or more valid faces (h >= face_min_h, score >= face_min_score) for >= multi_face_min_s of hit time; flicker up
    to flicker_s is tolerated; ends after flicker_s with fewer than two.

    Static faces (posters): every valid face is linked into a track by nearest centre (within static_match_dist and a
    height ratio of static_size_ratio, size order irrelevant). A track is a poster when it is present >= static_face_s,
    its static_drift_pct percentile of centre drift (Chebyshev, from its median centre) divided by its median face height is
    < static_face_move_rel, it first appeared within static_face_first_s of the phase's first face frame, and it was NOT
    mostly the only face in the frame (>= static_candidate_sole_frac of its time: a still candidate whose track broke).
    The candidate, the track with the most frames among those there from the start (`_candidate`), is never static. This is
    judged over the whole session in `finish`. Known limit: an accomplice who is in view from the start and holds still is
    indistinguishable from a poster and is reported uncounted. Each raw event is then re-cut on the faces left after removing poster
    tracks: the parts with >= 2 left are normal counted events; if none is left but posters were involved, the raw event is
    reported with details.static=True, counted False.
    """

    def __init__(self, rules, out):
        self.enter_s, self.exit_s = rules.multi_face_min_s, rules.flicker_s
        super().__init__(rules, out)
        self._tracks: list[_Track] = []
        self._next_id = 0
        self._ids: dict[float, list[tuple[int, FaceBox]]] = {}  # frames with 2+ valid faces: (track id, box)
        self._raw: list[_Span] = []
        self._first_face_ts: float | None = None  # the phase's first frame with a valid face

    def condition(self, f):
        return len(_valid_faces(f, self.rules)) >= 2

    def feed(self, f, period):
        if self._first_face_ts is None and _valid_faces(f, self.rules):
            self._first_face_ts = f.ts
        pairs = self._assign(f, _valid_faces(f, self.rules), period)
        if len(pairs) >= 2:
            self._ids[f.ts] = pairs
        super().feed(f, period)

    def _assign(self, f: FrameFeatures, faces: list[FaceBox], period: float) -> list[tuple[int, FaceBox]]:
        r = self.rules
        self._tracks = [t for t in self._tracks if f.ts - t.last_ts <= r.static_track_keep_s
                        or t.presence_s >= r.static_face_s]
        options = []
        for fi, b in enumerate(faces):
            cx, cy = _center(b)
            for t in self._tracks:
                d = max(abs(cx - t.cx), abs(cy - t.cy))
                ratio = b.h / t.h if t.h > 0 else math.inf
                if d <= r.static_match_dist and 1.0 / r.static_size_ratio <= ratio <= r.static_size_ratio:
                    options.append((d, fi, t.id))
        options.sort()
        taken_f, taken_t, link = set(), set(), {}
        for d, fi, tid in options:
            if fi not in taken_f and tid not in taken_t:
                taken_f.add(fi)
                taken_t.add(tid)
                link[fi] = tid
        by_id = {t.id: t for t in self._tracks}
        pairs = []
        for fi, b in enumerate(faces):
            if fi in link:
                t = by_id[link[fi]]
            else:
                t = _Track(self._next_id, b)
                t.first_ts = f.ts
                self._next_id += 1
                self._tracks.append(t)
            t.cx, t.cy = _center(b)
            t.h, t.last_ts = b.h, f.ts
            t.presence_s += period
            t.frames += 1
            t.sole += len(faces) == 1
            t.centers.append((t.cx, t.cy))
            t.heights.append(b.h)
            pairs.append((t.id, b))
        return pairs

    def close(self, span):
        self._raw.append(span)

    def _rel_drift(self, t: _Track) -> float:
        """The track's drift percentile from its median centre, divided by its median face height."""
        mx, my = median(c[0] for c in t.centers), median(c[1] for c in t.centers)
        drift = _percentile([max(abs(c[0] - mx), abs(c[1] - my)) for c in t.centers], self.rules.static_drift_pct)
        return drift / median(t.heights) if t.heights else math.inf

    def _late(self, t: _Track) -> bool:
        return self._first_face_ts is None or t.first_ts - self._first_face_ts > self.rules.static_face_first_s + _EPS

    def _candidate(self) -> int | None:
        """The candidate's track: the one with the most frames among the tracks there from the start. Tracks within
        static_candidate_tie_frac of the maximum are ties (a poster has more frames than a candidate who drops out now and
        then); a tie goes to the track that moves more (a poster only jitters), then to the larger sole-face share."""
        r = self.rules
        cands = [t for t in self._tracks if not self._late(t)]
        if not cands:
            return None
        top = max(t.frames for t in cands)
        near = [t for t in cands if t.frames >= r.static_candidate_tie_frac * top - _EPS]
        return max(near, key=lambda t: (self._rel_drift(t), t.sole / t.frames, -t.id)).id

    def _poster_ids(self) -> set[int]:
        r, ids, candidate = self.rules, set(), self._candidate()
        for t in self._tracks:
            if t.id == candidate or self._late(t):
                continue  # the candidate is never static; a face that walked in after the start is not a poster
            if t.presence_s < r.static_face_s - _EPS or t.sole >= r.static_candidate_sole_frac * t.frames:
                continue
            if self._rel_drift(t) < r.static_face_move_rel:
                ids.add(t.id)
        return ids

    def _emit(self, span: _Span, faces_of, static: bool, posters: int = 0) -> None:
        hits = span.hits
        scores = [sorted((b.score for b in faces_of(f)), reverse=True)[1] for f in hits]
        self.out.append(_event(
            self.rules, "multiple_faces", span.start, span.end, [f.ts for f in hits], span.fraction, not static,
            {"static": static, "score": round(sum(scores) / len(scores), 3), "static_faces": posters,
             "max_faces": max(len(faces_of(f)) for f in hits)}))

    def finish(self):
        super().finish()
        r, posters = self.rules, self._poster_ids()

        def real(f):
            return [b for tid, b in self._ids.get(f.ts, []) if tid not in posters]

        def raw_faces(f):
            return [b for _, b in self._ids.get(f.ts, [])]

        for span in self._raw:
            removed = max(len(self._ids[f.ts]) - len(real(f)) for f in span.hits)
            sub, found = _Segments(self.enter_s, self.exit_s), []
            for f, hit in span.frames:
                s = sub.feed(f, r.frame_period_s, bool(hit and len(real(f)) >= 2))
                if s:
                    found.append(s)
            s = sub.flush()
            if s:
                found.append(s)
            if found:
                for s in found:
                    self._emit(s, real, False, removed)
            elif removed:
                self._emit(span, raw_faces, True, removed)


class _PoseLost(_SegmentRule):
    """A valid detector face is there but the landmarker lost the pose (profile, chin on chest) for >= gaze_enter_s:
    gaze_away with direction "unknown", never counted until Task 7 measures how often honest frames lose the pose."""

    def __init__(self, rules, out):
        self.enter_s, self.exit_s, self.entry_blip_s = rules.gaze_enter_s, rules.gaze_exit_s, rules.gaze_entry_blip_s
        super().__init__(rules, out)

    def condition(self, f):
        return bool(_valid_faces(f, self.rules)) and f.yaw is None and f.pitch is None

    def close(self, span):
        self.out.append(_event(self.rules, "gaze_away", span.start, span.end, [f.ts for f in span.hits],
                               span.fraction, False, {"direction": "unknown"}))


class _FaceAbsent(_SegmentRule):
    """No valid detector face and no landmarker pose. Event at >= face_absent_s of hit time, ended by a face back for
    flicker_s. Classified by the median brightness: < low_light_mean -> low_light (counted False; covered=True when it is
    near black, a covered camera), else face_absent (counted)."""

    def __init__(self, rules, out):
        self.enter_s, self.exit_s = rules.face_absent_s, rules.flicker_s
        super().__init__(rules, out)

    def condition(self, f):
        return not _valid_faces(f, self.rules) and f.yaw is None

    def close(self, span):
        r = self.rules
        bright = median(f.brightness for f in span.hits)
        dark = bright < r.low_light_mean
        details = {"median_brightness": round(bright, 1), "near_black": bright < r.near_black_mean}
        if dark:
            details["covered"] = bright < r.near_black_mean
        self.out.append(_event(r, "low_light" if dark else "face_absent", span.start, span.end,
                               [f.ts for f in span.hits], span.fraction, not dark, details))


class _Frozen(_SegmentRule):
    """Near-identical consecutive frames: diff_prev < frozen_diff AND the valid face boxes unmoved (same count, each
    centre drift < frozen_face_drift) from the previous frame. The first frame (diff 0.0 by definition) and frames with
    diff_prev None (no comparison) are unknown, never evidence."""

    def __init__(self, rules, out):
        self.enter_s, self.exit_s = rules.frozen_s, rules.flicker_s
        super().__init__(rules, out)
        self._prev: FrameFeatures | None = None

    def _faces_unchanged(self, a: FrameFeatures, b: FrameFeatures) -> bool:
        fa = sorted(_valid_faces(a, self.rules), key=lambda x: x.w * x.h, reverse=True)
        fb = sorted(_valid_faces(b, self.rules), key=lambda x: x.w * x.h, reverse=True)
        if len(fa) != len(fb):
            return False
        for x, y in zip(fa, fb):
            (ax, ay), (bx, by) = _center(x), _center(y)
            if max(abs(ax - bx), abs(ay - by)) >= self.rules.frozen_face_drift:
                return False
        return True

    def condition(self, f):
        prev, self._prev = self._prev, f
        if prev is None or f.diff_prev is None:
            return None
        return f.diff_prev < self.rules.frozen_diff and self._faces_unchanged(prev, f)

    def close(self, span):
        hits = span.hits
        diffs = [f.diff_prev for f in hits]
        bright = median(f.brightness for f in hits)
        self.out.append(_event(self.rules, "video_frozen", span.start, span.end, [f.ts for f in hits], span.fraction,
                               True, {"mean_diff": round(sum(diffs) / len(diffs), 3),
                                      "near_black": bright < self.rules.near_black_mean}))


class _Phone(_Rule):
    """k-of-n over the detector's own results (frames with phone_score None are not results). A result is positive at
    score >= phone_min_score. While >= k of the last n results are positive an event is open (it starts at the first
    positive in that window) and it ends at the last positive when fewer remain. Confidence = positive fraction of the
    results in the event; the mean positive score is `details.score`."""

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
            self.flush()

    def brk(self):
        self.flush()
        self._win = []

    def flush(self):
        seg, self._seg = self._seg, None
        if not seg:
            return
        while not seg[-1][1]:
            seg.pop()
        pos = [s for s in seg if s[1]]
        self.out.append(_event(self.rules, "phone_detected", seg[0][0], seg[-1][0], [s[0] for s in pos],
                               len(pos) / len(seg), True,
                               {"score": round(sum(s[2] for s in pos) / len(pos), 3),
                                "peak_score": round(max(s[2] for s in pos), 3), "detections": len(pos)}))


@dataclass
class _Down:
    start: float
    end: float
    confidence: float
    hits: list[float]


class _Gaze(_Rule):
    """Head or eyes away from the straight-ahead pose.

    Baseline: the median yaw/pitch (and eye_h/eye_v) over the first gaze_baseline_s seconds that have a pose. Frames are
    buffered until it is known and then replayed, so a look-away in the first minute is still found. With less than
    gaze_baseline_min_s of face time the baseline is zero ("default"); with less than gaze_baseline_s but enough, the
    median of what there is ("short"). A frame is off when any of |yaw-b_yaw| > gaze_yaw_deg, |pitch-b_pitch| >
    gaze_pitch_deg, |eye_h-b_eh| > eye_h_thresh, |eye_v-b_ev| > eye_v_thresh (strictly); missing parts are skipped and with
    none left the frame is unknown.
    Entry: IDLE -> PENDING at an off frame; only one-frame blips are tolerated; ACTIVE once the run has gaze_enter_s of
    off frames. Exit: in range for gaze_exit_s; shorter stretches are absorbed. The hit fraction is the confidence.
    Direction per off frame = the axis and sign of the largest deviation relative to its threshold. Inside an event the
    direction class (down vs not down) is cut wherever it holds for >= gaze_enter_s: back-to-back events, each with its
    majority direction. Down -> gaze_down (never counted). Sustained down-looking (one gaze_down >= gaze_down_long_s, or
    >= gaze_down_frac of any gaze_down_window_s) adds a gaze_down_sustained event, counted unless count_sustained_down
    is False (the OA phase, where typing looks down).
    """

    def __init__(self, rules, out, count_sustained_down: bool = True):
        super().__init__(rules, out)
        self.count_sustained_down = count_sustained_down
        self.segs = _Segments(rules.gaze_enter_s, rules.gaze_exit_s, rules.gaze_entry_blip_s)
        self._buf: list[tuple[FrameFeatures, float] | None] = []  # None = a timestamp hole
        self._samples: list[FrameFeatures] = []
        self._face_s = 0.0
        self._base = (0.0, 0.0, 0.0, 0.0)  # yaw, pitch, eye_h, eye_v
        self._ready = False
        self._mode = "default"
        self._down: list[_Down] = []
        self._down_frames: list[tuple[float, float]] = []  # (ts, period) of every off-and-down frame, however short its run

    def _look(self, f: FrameFeatures) -> tuple[bool | None, str | None]:
        r, (by, bp, bh, bv) = self.rules, self._base
        parts = []  # (axis, deviation / threshold)
        if f.yaw is not None:
            parts.append(("h", (f.yaw - by) / r.gaze_yaw_deg))
        if f.pitch is not None:
            parts.append(("v", (f.pitch - bp) / r.gaze_pitch_deg))
        if f.eye_h is not None:
            parts.append(("h", (f.eye_h - bh) / r.eye_h_thresh))
        if f.eye_v is not None:
            parts.append(("v", (f.eye_v - bv) / r.eye_v_thresh))
        if not parts:
            return None, None
        axis, ratio = max(parts, key=lambda p: abs(p[1]))
        if not abs(ratio) > 1.0:
            return False, None
        if axis == "h":
            return True, "right" if ratio > 0 else "left"
        return True, "up" if ratio > 0 else "down"

    def _step(self, f, period):
        hit, direction = self._look(f)
        if hit and direction == "down":
            self._down_frames.append((f.ts, period))
        span = self.segs.feed(f, period, hit)
        if span:
            self._close(span)

    def _settle(self) -> None:
        r, s = self.rules, self._samples
        if self._face_s >= r.gaze_baseline_min_s:
            def med(vals):
                vals = [v for v in vals if v is not None]
                return median(vals) if vals else 0.0
            self._base = (med(f.yaw for f in s), med(f.pitch for f in s), med(f.eye_h for f in s),
                          med(f.eye_v for f in s))
            self._mode = "median" if self._face_s >= r.gaze_baseline_s - _EPS else "short"
        else:
            self._base, self._mode = (0.0, 0.0, 0.0, 0.0), "default"
        self._ready = True
        buf, self._buf, self._samples = self._buf, [], []
        for item in buf:
            if item is None:
                self.flush()
            else:
                self._step(*item)

    def feed(self, f, period):
        if self._ready:
            return self._step(f, period)
        self._buf.append((f, period))
        if f.yaw is not None and f.pitch is not None:
            self._samples.append(f)
            self._face_s += period
            if self._face_s >= self.rules.gaze_baseline_s - _EPS:
                self._settle()

    def flush(self):
        span = self.segs.flush()
        if span:
            self._close(span)

    def brk(self):
        if self._ready:
            self.flush()
        else:
            self._buf.append(None)

    def finish(self):
        if not self._ready:
            self._settle()
        self.flush()
        self._sustained()

    def _groups(self, span: _Span) -> list[list[int]]:
        """Indices (into span.frames) of the hit frames of each direction-class group."""
        r = self.rules
        runs: list[tuple[bool, list[int]]] = []  # (is_down, hit indices) of consecutive hit frames of one class
        for i, (f, hit) in enumerate(span.frames):
            if not hit:
                continue
            down = self._look(f)[1] == "down"
            if runs and runs[-1][0] == down:
                runs[-1][1].append(i)
            else:
                runs.append((down, [i]))
        groups: list[tuple[bool, list[int]]] = []
        lead: list[int] = []
        for down, idx in runs:
            solid = len(idx) * r.frame_period_s >= r.gaze_enter_s - _EPS
            if solid and groups and groups[-1][0] == down:
                groups[-1][1].extend(idx)
            elif solid:
                groups.append((down, lead + idx))
                lead = []
            elif groups:
                groups[-1][1].extend(idx)
            else:
                lead = lead + idx
        if not groups:
            return [lead]
        return [idx for _, idx in groups]

    def _close(self, span: _Span) -> None:
        r = self.rules
        by, bp, bh, bv = self._base
        for idx in self._groups(span):
            frames = span.frames[idx[0]:idx[-1] + 1]
            hits = [f for f, hit in frames if hit]
            looks = Counter(self._look(f)[1] for f in hits)
            direction = max(looks, key=lambda d: (looks[d], d))
            down = direction == "down"

            def peak(vals):
                vals = [abs(v) for v in vals if v is not None]
                return round(max(vals), 3) if vals else None

            details = {
                "direction": direction, "baseline": self._mode,
                "baseline_yaw": round(by, 2), "baseline_pitch": round(bp, 2),
                "baseline_eye_h": round(bh, 3), "baseline_eye_v": round(bv, 3),
                "peak_yaw_dev": peak([None if f.yaw is None else f.yaw - by for f in hits]),
                "peak_pitch_dev": peak([None if f.pitch is None else f.pitch - bp for f in hits]),
                "peak_eye_h": peak([None if f.eye_h is None else f.eye_h - bh for f in hits]),
                "peak_eye_v": peak([None if f.eye_v is None else f.eye_v - bv for f in hits]),
            }
            frac = len(hits) / len(frames)
            ev = _event(r, "gaze_down" if down else "gaze_away", hits[0].ts, hits[-1].ts, [f.ts for f in hits], frac,
                        not down, details)
            self.out.append(ev)
            if down:
                self._down.append(_Down(ev.start_ts, ev.end_ts, ev.confidence, [f.ts for f in hits]))

    def _sustained(self) -> None:
        """gaze_down_sustained: one gaze_down >= gaze_down_long_s, or down time >= gaze_down_frac of any rolling
        gaze_down_window_s. The window sums the period of every off-and-down frame (not only frames inside an entered
        gaze_down event), so many short glances down add up. Overlapping triggers merge into one event. Confidence: the
        entered event's own confidence for a "long" trigger; 1.0 when a "frequent" trigger is involved (every counted
        frame met the down condition)."""
        r, frames = self.rules, self._down_frames
        pad = r.frame_period_s
        episodes: list[list] = []  # [start, end, reasons, confidences of long members]
        for d in self._down:
            if d.end - d.start + pad >= r.gaze_down_long_s - _EPS:
                episodes.append([d.start, d.end, {"long"}, [d.confidence]])
        need = r.gaze_down_frac * r.gaze_down_window_s
        lo, total = 0, 0.0  # frames[lo:i + 1] are the down frames inside the window ending at frame i
        for i, (ts, period) in enumerate(frames):
            total += period
            w_start = ts + period - r.gaze_down_window_s
            while frames[lo][0] < w_start - _EPS:
                total -= frames[lo][1]
                lo += 1
            if total >= need - _EPS:
                episodes.append([frames[lo][0], ts, {"frequent"}, []])
        episodes.sort(key=lambda e: e[0])
        merged: list[list] = []
        for ep in episodes:
            if merged and ep[0] <= merged[-1][1] + _EPS:
                m = merged[-1]
                m[1], m[2], m[3] = max(m[1], ep[1]), m[2] | ep[2], m[3] + ep[3]
            else:
                merged.append(ep)
        for start, end, reasons, confs in merged:
            inside = [(t, p) for t, p in frames if start - _EPS <= t <= end + _EPS]
            conf = 1.0 if "frequent" in reasons or not confs else sum(confs) / len(confs)
            self.out.append(_event(r, "gaze_down_sustained", start, end, [t for t, _ in inside], conf,
                                   self.count_sustained_down,
                                   {"reasons": sorted(reasons), "down_s": round(sum(p for _, p in inside), 2)}))


# ---------------------------------------------------------------- entry point

def detect(features: Iterable[FrameFeatures], rules: VideoRules = VideoRules(),
           count_sustained_down: bool = True) -> list[ServerEvent]:
    """Run every rule over `features` (time order, one pass) and return the events sorted by start time.

    `count_sustained_down=False` still emits `gaze_down_sustained` but uncounted (the OA phase: typing looks down).
    """
    out: list[ServerEvent] = []
    machines: list[_Rule] = [
        _MultipleFaces(rules, out), _Phone(rules, out), _Gaze(rules, out, count_sustained_down),
        _PoseLost(rules, out), _FaceAbsent(rules, out), _Frozen(rules, out),
    ]
    prev_ts: float | None = None
    for f in features:
        period = rules.frame_period_s
        if prev_ts is not None:
            gap = f.ts - prev_ts
            if gap > rules.gap_s:
                for m in machines:
                    m.brk()
            elif 0.0 < gap <= rules.period_max_s:
                period = gap
        prev_ts = f.ts
        for m in machines:
            m.feed(f, period)
    for m in machines:
        m.finish()
    out.sort(key=lambda e: (e.start_ts, e.kind))
    return out
