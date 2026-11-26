"""Scoring of detector events against labelled intervals. Pure Python, counts only (no frames, no speech).

- An interval is HIT when at least one COUNTED event overlaps it within +-`tol_s` (the event's [start, end] against the
  interval's [start, end] widened by tol_s each side). Uncounted events (gaze_down, low_light, static faces, low
  confidence) never hit and are never false: HR does not see them in the counts.
- A FALSE event is a counted event that overlaps no interval (widened by tol_s) but does overlap an honest span. The
  rate is false events per 10 minutes of honest time. Honest spans are the video outside the labelled intervals
  (`honest_spans`), so the rate is "false alarms while nothing labelled happens".
- OFFSET of a hit interval = start of the earliest matching event - interval start (seconds, signed: positive = late).
- CPU = process CPU seconds per minute of video.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from statistics import median
from typing import Iterable, Sequence

_EPS = 1e-9
Interval = tuple[float, float, str]  # (start_s, end_s, type)
Span = tuple[float, float]


@dataclass(frozen=True)
class Event:
    """One detector event in video seconds."""

    kind: str
    start: float
    end: float
    counted: bool = True
    confidence: float = 1.0


def as_events(server_events: Iterable) -> list[Event]:
    """ServerEvent (start_ts, end_ts) -> Event."""
    return [Event(e.kind, e.start_ts, e.end_ts, e.counted, e.confidence) for e in server_events]


@dataclass
class TypeCount:
    hits: int = 0
    total: int = 0

    @property
    def recall(self) -> float | None:
        return self.hits / self.total if self.total else None


def _r(v: float | None, n: int = 3) -> float | None:
    return None if v is None else round(v, n)


@dataclass
class Metrics:
    per_type: dict[str, TypeCount] = field(default_factory=dict)
    per_type_long: dict[str, TypeCount] = field(default_factory=dict)  # intervals of at least `long_s` seconds only
    false_events: int = 0
    false_by_kind: dict[str, int] = field(default_factory=dict)
    honest_s: float = 0.0
    offsets: list[float] = field(default_factory=list)
    cpu_s: float | None = None
    video_s: float | None = None

    def recall(self, type_: str | None = None, long: bool = False) -> float | None:
        """Recall of one type, or of all types together (None when there is no interval)."""
        table = self.per_type_long if long else self.per_type
        if type_ is not None:
            rows = [table[type_]] if type_ in table else []
        else:
            rows = list(table.values())
        total = sum(r.total for r in rows)
        return sum(r.hits for r in rows) / total if total else None

    @property
    def false_per_10min(self) -> float | None:
        return self.false_events / (self.honest_s / 600.0) if self.honest_s > 0 else None

    @property
    def median_offset_s(self) -> float | None:
        return median(self.offsets) if self.offsets else None

    @property
    def median_abs_offset_s(self) -> float | None:
        return median(abs(o) for o in self.offsets) if self.offsets else None

    @property
    def cpu_s_per_video_min(self) -> float | None:
        return self.cpu_s / (self.video_s / 60.0) if self.cpu_s is not None and self.video_s else None

    def to_dict(self) -> dict:
        """Counts and derived numbers for the JSON output."""
        def table(t):
            return {k: {"hits": c.hits, "total": c.total, "recall": _r(c.recall)} for k, c in sorted(t.items())}
        return {
            "per_type": table(self.per_type), "per_type_long": table(self.per_type_long),
            "recall_all": _r(self.recall()), "recall_all_long": _r(self.recall(long=True)),
            "false_events": self.false_events, "false_by_kind": dict(sorted(self.false_by_kind.items())),
            "honest_s": round(self.honest_s, 1), "false_per_10min": _r(self.false_per_10min, 2),
            "median_offset_s": _r(self.median_offset_s, 2), "median_abs_offset_s": _r(self.median_abs_offset_s, 2),
            "offsets_n": len(self.offsets), "cpu_s_per_video_min": _r(self.cpu_s_per_video_min, 2),
        }


def _near(e: Event, a: float, b: float, tol_s: float) -> bool:
    return e.start <= b + tol_s + _EPS and e.end >= a - tol_s - _EPS


def score(events: Sequence[Event], gt_intervals: Sequence[Interval], honest_spans: Sequence[Span], tol_s: float = 2.0,
          long_s: float = 5.0, cpu_s: float | None = None, video_s: float | None = None) -> Metrics:
    """Score the counted `events` against `gt_intervals` (see the module docstring)."""
    counted = sorted((e for e in events if e.counted), key=lambda e: e.start)
    m = Metrics(cpu_s=cpu_s, video_s=video_s)
    for a, b, t in gt_intervals:
        hit_events = [e for e in counted if _near(e, a, b, tol_s)]
        for table, wanted in ((m.per_type, True), (m.per_type_long, b - a >= long_s - _EPS)):
            if wanted:
                c = table.setdefault(t, TypeCount())
                c.total += 1
                c.hits += bool(hit_events)
        if hit_events:
            m.offsets.append(round(min(e.start for e in hit_events) - a, 6))
    m.honest_s = sum(max(0.0, b - a) for a, b in honest_spans)
    false = Counter(
        e.kind for e in counted
        if not any(_near(e, a, b, tol_s) for a, b, _ in gt_intervals)
        and any(e.start <= hb + _EPS and e.end >= ha - _EPS for ha, hb in honest_spans))
    m.false_by_kind = dict(false)
    m.false_events = sum(false.values())
    return m


def honest_spans(video_s: float, gt_intervals: Sequence[Interval], pad_s: float = 2.0) -> list[Span]:
    """The parts of [0, video_s] that are not within `pad_s` of any labelled interval."""
    busy: list[list[float]] = []
    for a, b, _ in sorted(gt_intervals, key=lambda g: g[0]):
        lo, hi = max(0.0, a - pad_s), min(video_s, b + pad_s)
        if hi <= lo:
            continue
        if busy and lo <= busy[-1][1] + _EPS:
            busy[-1][1] = max(busy[-1][1], hi)
        else:
            busy.append([lo, hi])
    out, cursor = [], 0.0
    for lo, hi in busy:
        if lo > cursor + _EPS:
            out.append((cursor, lo))
        cursor = max(cursor, hi)
    if video_s > cursor + _EPS:
        out.append((cursor, video_s))
    return out


def hits_by_kind(events: Sequence[Event], gt_intervals: Sequence[Interval], tol_s: float = 2.0) -> dict[str, dict[str, int]]:
    """For each interval type, for each event kind: how many intervals have an event of that kind within +-tol_s.

    Counted and uncounted events alike: this is a diagnostic of what the detectors SEE (for example whether `gaze_down`
    covers a type), not of what HR is shown."""
    table: dict[str, dict[str, int]] = defaultdict(dict)
    for a, b, t in gt_intervals:
        table.setdefault(t, {})
        for kind in {e.kind for e in events if _near(e, a, b, tol_s)}:
            table[t][kind] = table[t].get(kind, 0) + 1
    return {t: dict(sorted(v.items())) for t, v in sorted(table.items())}


def pool(parts: Iterable[Metrics]) -> Metrics:
    """Add up several videos' counts (recall and rates then follow from the sums)."""
    out = Metrics()
    cpu = video = 0.0
    have_cpu = False
    for p in parts:
        for src, dst in ((p.per_type, out.per_type), (p.per_type_long, out.per_type_long)):
            for t, c in src.items():
                d = dst.setdefault(t, TypeCount())
                d.hits += c.hits
                d.total += c.total
        out.false_events += p.false_events
        for k, n in p.false_by_kind.items():
            out.false_by_kind[k] = out.false_by_kind.get(k, 0) + n
        out.honest_s += p.honest_s
        out.offsets += p.offsets
        if p.cpu_s is not None and p.video_s:
            cpu, video, have_cpu = cpu + p.cpu_s, video + p.video_s, True
    if have_cpu:
        out.cpu_s, out.video_s = cpu, video
    return out


def count_kinds(events: Sequence[Event], kinds: Iterable[str], min_conf: float = 0.5) -> list[Event]:
    """What-if: the same events, but those of `kinds` with at least `min_conf` confidence are counted."""
    kinds = set(kinds)
    return [Event(e.kind, e.start, e.end, e.counted or (e.kind in kinds and e.confidence >= min_conf), e.confidence)
            for e in events]
