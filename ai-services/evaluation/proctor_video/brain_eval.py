"""The proctor risk brain (`app.proctor.risk.assess`) on real exam video (OEP). Counts only.

The brain was written and tested on hand-made scenarios. This tool asks what it says on real recordings: how often `high`
on a stretch where nothing was labelled (a false high, the worst outcome for an honest candidate), and how often
`medium` or `high` on a stretch with labelled cheating, against what the same events would get by chance.

Input is the cached per-frame features of `replay` (numbers only; this tool never decodes video) made with the phone
detector on EVERY frame (`phone_every=1`, "dense"). The production stream runs the detector on every 4th frame, so the
dense stream is thinned to every 4th result before the server rules read it (the same step as the phone-glimpse run).
From those features:

1. `rules.detect` (option-A defaults) gives the server events; each becomes a `RiskEvent` as the backend stores a server
   event (`source` "server", `counted` as the rules say, `review_status` "unreviewed", `details` = the rule's details plus
   `source`, `confidence`, `server_counted`, cut to the whitelisted keys by the model itself).
2. The video is cut into consecutive segments (the last one absorbs a tail shorter than half a segment). An event belongs
   to the segment its start falls in. Each segment is one `assess` call as a phase `oa` request (or `interview`):
   server_checked, not checking, ai_assist, one recording part = the segment, nothing not checked, and ONE browser marker
   (`detection_unsupported`, detector "usb") so the coverage is complete. That simulates "the browser ran but saw nothing":
   the measurement is of the SERVER-ONLY signal. OEP has no browser events (tab switch, paste, device change), so the
   rules that read them (R2 tab, R3, R4a, R7) can never fire here.
3. A segment is "cheating" when it overlaps a labelled interval by at least `MIN_OVERLAP_S`, else "clean".
4. Chance: the same events moved by a random circular shift of each video (`metrics.shift_events`' method), re-assessed;
   P = share of draws (plus the real run) with at least as many as the real run.

Run from ai-services/ (reads ~/datasets/oep only for the labels):

  .venv/bin/python -m evaluation.proctor_video.brain_eval --oep ~/datasets/oep --cache <dense cache dir> \
      --subjects 1,2,3,10,11 [--seg 600,300] [--chance-n 200] [--set FIELD=value ...] --out runs/<name>.json

`--cache` may be repeated (the features of some subjects in another directory); `--set` runs other `VideoRules` values (the same
flag as `replay --set`).
"""
import argparse
import bisect
import gzip
import json
import math
import random
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import median
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.proctor.risk import BURST_WINDOW_S, assess  # noqa: E402
from app.proctor.risk_models import RecordingPart, RiskEvent, RiskRequest, RiskResult  # noqa: E402
from app.proctor.video.features import FaceBox, FrameFeatures  # noqa: E402
from app.proctor.video.rules import ServerEvent, VideoRules, detect  # noqa: E402
from evaluation.proctor_video import oep, replay  # noqa: E402
from evaluation.proctor_video.metrics import Event, Interval, honest_spans, score  # noqa: E402

MIN_OVERLAP_S = 5.0  # a segment is "cheating" when a labelled interval overlaps it by at least this much
SEGMENTS_S = (3600.0, 600.0, 300.0, 120.0, 60.0)  # 600 and 300 are the asked ones; 3600 = a whole video as one phase;
# 120 and 60 only exist because OEP has almost no clean stretch of 5-10 minutes (the labelled intervals cover it)
PHASES = ("oa", "interview")
PHONE_EVERY = 4  # production: the phone detector runs on every 4th frame
CHANCE_N = 200
CHANCE_SEED = 1
MIN_SHIFT_S = 60.0  # as metrics.chance
LEVELS = ("low", "medium", "high", "insufficient")
# backend/app/routes/room.py SEVERITY, the server kinds (the brain does not read severity; kept so the event is as stored)
SEVERITY = {"multiple_faces": "high", "phone_detected": "high", "gaze_away": "high", "video_frozen": "high",
            "face_absent": "medium", "recording_gap": "medium", "speech_during_oa": "medium", "other_voice": "medium",
            "gaze_down_sustained": "medium", "gaze_down": "low", "low_light": "low"}
CAVEATS = [
    "5 videos only (3 actors, 2 real students); few clean segments, so every rate rests on a handful of segments",
    "in-sample: the server rules (option A) were tuned on these same 5 videos",
    "no browser events in OEP: tab switch / paste / device-change rules (R2 tab, R3, R4a, R7) never fire; the browser marker "
    "only makes the coverage complete ('browser ran but saw nothing'), so this is the SERVER-ONLY signal",
    "OEP interval types are unnamed numbers; the actors were told to cheat, the real students' cheats were induced",
    "one segment is one assess call, as if the segment were a whole phase; an event belongs to the segment its start is in",
]


def caveats(videos: Sequence["VideoData"], rules_set: Sequence[str] = ()) -> list[str]:
    """CAVEATS as they are for the 5 option-A videos; with another number of videos or `--set` values the first two lines
    (counts and in-sample) are written for this run instead."""
    if len(videos) == 5 and not rules_set:
        return list(CAVEATS)
    actors = sum(1 for v in videos if v.group == "actor")
    rules = (f"rules with {', '.join(rules_set)} instead of the option-A defaults (whether they were chosen on these same "
             "videos is for the run's report to say)" if rules_set else "the server rules (option A) as they are")
    return [f"{len(videos)} videos ({actors} actors, {len(videos) - actors} real students); few clean segments, so every rate "
            "rests on a handful of segments", rules, *CAVEATS[2:]]


# ------------------------------------------------------------------ features

def load_dense(path: Path) -> tuple[list[FrameFeatures], dict]:
    """The cached dense features (phone detector on every frame). Unlike `replay.load_features` this does not compare the
    whole `meta` (the cache was written by the phone-glimpse branch, whose meta may differ); it checks what matters here:
    the cache version, 4 fps, and `phone_every` 1. Raises ValueError otherwise."""
    with gzip.open(path, "rt") as fh:
        data = json.load(fh)
    meta = data.get("meta") or {}
    if data.get("version") != replay.CACHE_VERSION:
        raise ValueError(f"{path.name}: cache version {data.get('version')}")
    if meta.get("phone_every") != 1 or meta.get("fps") != 4.0:
        raise ValueError(f"{path.name}: not a dense 4 fps cache (meta {meta})")
    feats = [FrameFeatures(**{**r, "faces": [FaceBox(**b) for b in r["faces"]]}) for r in data["features"]]
    return feats, data["perf"]


def thin_phone(feats: Sequence[FrameFeatures], every: int = PHONE_EVERY) -> list[FrameFeatures]:
    """What extraction with `phone_every=every` would have given: the phone score kept on every `every`-th frame only."""
    return [f if i % every == 0 else replace(f, phone_score=None) for i, f in enumerate(feats)]


# ------------------------------------------------------------------ events

def risk_events(video: str, server: Sequence[ServerEvent]) -> list[RiskEvent]:
    """Server events as the backend stores them (`services._upsert_server_event`): source "server", counted as the rules say,
    unreviewed, details + source + confidence + server_counted (the model keeps the whitelisted keys). Times are video
    seconds used as epoch seconds."""
    out, used = [], Counter()
    for e in sorted(server, key=lambda e: (e.start_ts, e.kind)):
        key = (e.kind, round(e.start_ts, 1))
        n = used[key]
        used[key] += 1
        out.append(RiskEvent(
            id=f"{video}:{e.kind}:{e.start_ts:.1f}:{n}", kind=e.kind, source="server", severity=SEVERITY.get(e.kind, "medium"),
            counted=bool(e.counted), review_status="unreviewed", started_at=e.start_ts, ended_at=e.end_ts,
            details={**e.details, "source": "server", "confidence": e.confidence, "server_counted": bool(e.counted)}))
    return out


def server_events(feats: Sequence[FrameFeatures], phase: str, rules: VideoRules = VideoRules()) -> list[ServerEvent]:
    """The rules' events on the production (1 fps phone) stream. Phase oa: gaze_down_sustained listed, not counted."""
    return detect(thin_phone(feats), rules, count_sustained_down=(phase != "oa"))


def shift_risk_events(events: Sequence[RiskEvent], video_s: float, k: float) -> list[RiskEvent]:
    """Every event moved k seconds later, wrapping round the end of the video; its length is kept (as `metrics.shift_events`)."""
    out = []
    for e in events:
        start = (e.started_at + k) % video_s
        out.append(e.model_copy(update={"started_at": start, "ended_at": start + (e.ended_at - e.started_at)}))
    return out


# ------------------------------------------------------------------ segments

def cut_segments(video_s: float, seg_s: float) -> list[tuple[float, float]]:
    """Consecutive segments of `seg_s`; a tail shorter than half a segment is absorbed by the last one (never dropped), and
    a video shorter than half a segment is one segment."""
    if video_s <= 0:
        return []
    out, a = [], 0.0
    while a < video_s - 1e-9:
        out.append((a, min(a + seg_s, video_s)))
        a += seg_s
    if len(out) > 1 and out[-1][1] - out[-1][0] < seg_s / 2:
        tail = out.pop()
        out[-1] = (out[-1][0], tail[1])
    return out


def label(a: float, b: float, gt: Sequence[Interval]) -> str:
    """"cheating" when a labelled interval overlaps [a, b] by at least MIN_OVERLAP_S, else "clean"."""
    return "cheating" if any(min(b, hi) - max(a, lo) >= MIN_OVERLAP_S for lo, hi, _ in gt) else "clean"


def request(phase: str, a: float, b: float, events: Sequence[RiskEvent]) -> RiskRequest:
    """One segment as a complete-coverage phase request (see the module docstring, point 2)."""
    marker = RiskEvent(id="browser-marker", kind="detection_unsupported", source="browser", severity="low", counted=False,
                       started_at=a, ended_at=a, details={"detector": "usb"})
    return RiskRequest(phase=phase, language="en", started_at=a, ended_at=b, ai_assist=True, server_checked=True,
                       server_checking=False, not_checked=[], events=[marker, *events],
                       recording_parts=[RecordingPart(started_at=a, ended_at=b)])


def events_in(events: Sequence[RiskEvent], starts: Sequence[float], a: float, b: float, last: bool) -> list[RiskEvent]:
    """The events (sorted by start; `starts` is their start list) that start in [a, b) ([a, b] for the last segment)."""
    lo = bisect.bisect_left(starts, a)
    hi = bisect.bisect_right(starts, b) if last else bisect.bisect_left(starts, b)
    return list(events[lo:hi])


def assess_segments(phase: str, events: Sequence[RiskEvent], segs: Sequence[tuple[float, float]]) -> list[RiskResult]:
    ev = sorted(events, key=lambda e: (e.started_at, e.id))
    starts = [e.started_at for e in ev]
    return [assess(request(phase, a, b, events_in(ev, starts, a, b, i == len(segs) - 1)))
            for i, (a, b) in enumerate(segs)]


# ------------------------------------------------------------------ one video, one configuration

@dataclass
class VideoData:
    name: str
    group: str
    video_s: float
    gt: list[Interval]
    events: dict[str, list[RiskEvent]]  # per phase


def high_sources(result: RiskResult, events: Sequence[RiskEvent], level: str = "high") -> list[str]:
    """The findings of that level as "R1:phone_detected+multiple_faces" (the rule and the kinds of the events behind it)."""
    kind = {e.id: e.kind for e in events}
    return sorted({f"{f.rule}:{'+'.join(sorted({kind.get(i, '?') for i in f.event_ids})) or '-'}"
                   for f in result.findings if f.level == level})


def segment_rows(v: VideoData, phase: str, seg_s: float) -> list[dict]:
    segs = cut_segments(v.video_s, seg_s)
    results = assess_segments(phase, v.events[phase], segs)
    ev = sorted(v.events[phase], key=lambda e: (e.started_at, e.id))
    starts = [e.started_at for e in ev]
    rows = []
    for i, ((a, b), r) in enumerate(zip(segs, results)):
        inside = events_in(ev, starts, a, b, i == len(segs) - 1)
        rows.append({"video": v.name, "group": v.group, "a": round(a, 1), "b": round(b, 1), "label": label(a, b, v.gt),
                     "level": r.level, "counted_events": sum(1 for e in inside if e.counted),
                     "high_sources": high_sources(r, inside, "high"), "medium_sources": high_sources(r, inside, "medium")})
    return rows


def summarize(rows: Sequence[dict]) -> dict:
    """Level distribution on clean and cheating segments, the false-high rate and the medium-or-high rates."""
    def part(name: str) -> dict:
        rs = [r for r in rows if r["label"] == name]
        dist = Counter(r["level"] for r in rs)
        return {"n": len(rs), "levels": {k: dist.get(k, 0) for k in LEVELS}}

    def rate(hits: int, total: int) -> dict:
        return {"hits": hits, "total": total, "rate": round(hits / total, 3) if total else None}

    clean, cheat = part("clean"), part("cheating")
    mh = lambda p: p["levels"]["medium"] + p["levels"]["high"]  # noqa: E731
    sources = Counter(s for r in rows if r["label"] == "clean" and r["level"] == "high" for s in r["high_sources"])
    medium_sources = Counter(s for r in rows if r["label"] == "clean" and r["level"] == "medium"
                             for s in r["medium_sources"])
    return {"clean": clean, "cheating": cheat,
            "false_high": rate(clean["levels"]["high"], clean["n"]),
            "medium_or_high_on_clean": rate(mh(clean), clean["n"]),
            "medium_or_high_on_cheating": rate(mh(cheat), cheat["n"]),
            "high_on_cheating": rate(cheat["levels"]["high"], cheat["n"]),
            "false_high_rules": dict(sorted(sources.items())), "medium_on_clean_rules": dict(sorted(medium_sources.items()))}


# ------------------------------------------------------------------ chance

def _counts(rows_labels: Sequence[str], results: Sequence[RiskResult]) -> list[int]:
    """[cheating medium+, cheating high, clean medium+, clean high] of one draw."""
    out = [0, 0, 0, 0]
    for lab, r in zip(rows_labels, results):
        base = 0 if lab == "cheating" else 2
        out[base] += r.level in ("medium", "high")
        out[base + 1] += r.level == "high"
    return out


CHANCE_MEASURES = ("cheating_medium_or_high", "cheating_high", "clean_medium_or_high", "clean_high")


def chance_test(videos: Sequence[VideoData], phase: str, seg_s: float, n: int = CHANCE_N, seed: int = CHANCE_SEED) -> dict:
    """The four counts of the real run against the same events circularly shifted at random (one shift per video per draw,
    in [MIN_SHIFT_S, video_s - MIN_SHIFT_S]), re-assessed. P = (1 + draws >= real) / (1 + n)."""
    cuts = [(cut_segments(v.video_s, seg_s)) for v in videos]
    labels = [[label(a, b, v.gt) for a, b in segs] for v, segs in zip(videos, cuts)]
    actual = [0, 0, 0, 0]
    for v, segs, labs in zip(videos, cuts, labels):
        actual = [x + y for x, y in zip(actual, _counts(labs, assess_segments(phase, v.events[phase], segs)))]
    rnd = random.Random(seed)
    draws: list[list[int]] = []
    for _ in range(n):
        tot = [0, 0, 0, 0]
        for v, segs, labs in zip(videos, cuts, labels):
            lo, hi = (MIN_SHIFT_S, v.video_s - MIN_SHIFT_S) if v.video_s > 2 * MIN_SHIFT_S else (0.0, v.video_s)
            shifted = shift_risk_events(v.events[phase], v.video_s, rnd.uniform(lo, hi))
            tot = [x + y for x, y in zip(tot, _counts(labs, assess_segments(phase, shifted, segs)))]
        draws.append(tot)
    out = {}
    for j, name in enumerate(CHANCE_MEASURES):
        d = sorted(x[j] for x in draws)
        out[name] = {"actual": actual[j], "chance_median": median(d) if d else 0,
                     "chance_p90": d[max(0, min(len(d) - 1, -(-9 * len(d) // 10) - 1))] if d else 0, "n": len(d),
                     "p_one_sided": round((1 + sum(1 for x in d if x >= actual[j])) / (1 + len(d)), 3)}
    return out


# ------------------------------------------------------------------ honest-time false events (extrapolation)

EXTRAPOLATE_MIN = (10, 30, 60)  # session lengths (minutes) for the Poisson extrapolation


def poisson_at_least(mean: float, k: int) -> float:
    """P(N >= k) for N ~ Poisson(mean), k = 1 or 2 (the counts the phone rule reads)."""
    if k <= 0:
        return 1.0
    return 1.0 - math.exp(-mean) * sum(mean ** i / math.factorial(i) for i in range(k))


def poisson_burst(rate_per_s: float, length_s: float, window_s: float, k: int = 2, n: int = 20000, seed: int = 1) -> float:
    """P(some `k` events start within `window_s` of each other) in `length_s` of a Poisson process (simulated, seeded): the
    phone rule's `high` (`PHONE_HIGH_COUNT` phones within `BURST_WINDOW_S`)."""
    rnd = random.Random(seed)
    hits = 0
    for _ in range(n):
        t, times = 0.0, []
        while True:
            t += rnd.expovariate(rate_per_s) if rate_per_s > 0 else length_s + 1
            if t > length_s:
                break
            times.append(t)
        hits += any(times[i + k - 1] - times[i] <= window_s for i in range(len(times) - k + 1))
    return hits / n


def honest_false(videos: Sequence[VideoData], phase: str = "oa", tol_s: float = 2.0) -> dict:
    """What the counted server events do in time with NO labelled cheating (`metrics.score`'s definition of a false event),
    and what that rate means for a whole honest session if the events were independent (Poisson). This fills the gap the
    segment measure leaves: a clean segment of 5-10 minutes does not exist in OEP, but R1 needs only 2 phone detections
    within 5 minutes for `high` (before 29/11: anywhere in the phase), so the rate of false phone events decides how often an honest candidate gets there."""
    per_video, kinds, honest_s = {}, Counter(), 0.0
    for v in videos:
        gt_span = honest_spans(v.video_s, v.gt, tol_s)
        events = [Event(e.kind, e.started_at, e.ended_at if e.ended_at is not None else e.started_at, e.counted)
                  for e in v.events[phase]]
        m = score(events, v.gt, gt_span, tol_s)
        honest_s += m.honest_s
        kinds.update(m.false_by_kind)
        per_video[v.name] = {"honest_s": round(m.honest_s, 1), "false_by_kind": dict(sorted(m.false_by_kind.items())),
                             "false_at_s": sorted(round(e.start) for e in events if e.counted and e.kind == "phone_detected"
                                                  and not any(a - tol_s <= e.end and b + tol_s >= e.start for a, b, _ in v.gt)
                                                  and any(e.start <= hb and e.end >= ha for ha, hb in gt_span))}
    phones = kinds.get("phone_detected", 0)
    rate = phones / honest_s * 60.0 if honest_s else None  # per honest minute
    out = {"honest_s": round(honest_s, 1), "false_by_kind": dict(sorted(kinds.items())), "per_video": per_video,
           "false_phone_per_honest_min": None if rate is None else round(rate, 4), "poisson_honest_session": {}}
    for minutes in EXTRAPOLATE_MIN:
        if rate is not None:
            mean = rate * minutes
            out["poisson_honest_session"][str(minutes)] = {
                "expected_false_phone": round(mean, 2), "p_phone_medium_or_high": round(poisson_at_least(mean, 1), 3),
                "p_phone_high_scattered": round(poisson_at_least(mean, 2), 3),  # the old rule: any 2 in the phase
                "p_phone_high": round(poisson_burst(rate / 60.0, minutes * 60.0, BURST_WINDOW_S), 3)}  # now: 2 within 5 min
    return out


# ------------------------------------------------------------------ whole run

def groups_of(videos: Sequence[VideoData]) -> dict[str, list[VideoData]]:
    out = {"all": list(videos)}
    for v in videos:
        out.setdefault(v.group, []).append(v)
    return out


def run_config(videos: Sequence[VideoData], phase: str, seg_s: float, chance_n: int, seed: int) -> dict:
    rows = [r for v in videos for r in segment_rows(v, phase, seg_s)]
    groups = {}
    for g, vs in groups_of(videos).items():
        names = {v.name for v in vs}
        groups[g] = {"videos": sorted(names), **summarize([r for r in rows if r["video"] in names]),
                     "chance": chance_test(vs, phase, seg_s, chance_n, seed)}
    per_video = {v.name: summarize([r for r in rows if r["video"] == v.name]) for v in videos}
    return {"phase": phase, "segment_s": seg_s, "segments": rows, "groups": groups, "per_video": per_video}


def load_videos(oep_root: Path, cache: Path | Sequence[Path], subjects: set[int] | None,
                rules: VideoRules = VideoRules()) -> list[VideoData]:
    """Every selected subject; its cache file is looked up in each cache directory in turn (several when the features were
    extracted in separate runs)."""
    caches = [cache] if isinstance(cache, Path) else list(cache)
    out = []
    for d in oep.subject_dirs(oep_root, subjects):
        path = next((c / f"{d.name}.json.gz" for c in caches if (c / f"{d.name}.json.gz").is_file()), None)
        if path is None:
            raise FileNotFoundError(f"no dense cache for {d.name}: {caches[0] / (d.name + '.json.gz')}")
        feats, perf = load_dense(path)
        video_s = perf.get("video_s") or feats[-1].ts + 1.0 / rules.fps
        out.append(VideoData(d.name, oep.group_of(oep.subject_number(d.name)), float(video_s), oep.load_gt(d),
                             {p: risk_events(d.name, server_events(feats, p, rules)) for p in PHASES}))
    return out


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, timeout=10,
                              cwd=Path(__file__).resolve().parent).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def build_output(videos: Sequence[VideoData], segs_s: Sequence[float], chance_n: int, seed: int,
                 rules_set: Sequence[str] = ()) -> dict:
    configs = {f"{p}_{int(s)}": run_config(videos, p, s, chance_n, seed) for p in PHASES for s in segs_s}
    info = {v.name: {"group": v.group, "video_s": round(v.video_s, 1), "gt_intervals": len(v.gt),
                     "counted_events_by_kind": {p: dict(sorted(Counter(e.kind for e in v.events[p] if e.counted).items()))
                                                for p in PHASES}} for v in videos}
    extra = {p: {g: honest_false(vs, p) for g, vs in groups_of(videos).items()} for p in PHASES}
    return {"commit": _git("rev-parse", "--short", "HEAD"), "date": time.strftime("%Y-%m-%d"),
            "args": {"segments_s": list(segs_s), "chance_n": chance_n, "chance_seed": seed, "min_overlap_s": MIN_OVERLAP_S,
                     "rules": "VideoRules() defaults (option A)" + (f" with {', '.join(rules_set)}" if rules_set else ""),
                     "phone_every": PHONE_EVERY},
            "caveats": caveats(videos, rules_set), "videos": info, "honest_false": extra, "configs": configs}


def render(out: dict) -> str:
    """The headline numbers as text (pooled, actors, real; per configuration)."""
    lines = []
    for key, c in out["configs"].items():
        lines.append(f"## {key}")
        for g, s in c["groups"].items():
            fh, mc, mk, ch = s["false_high"], s["medium_or_high_on_cheating"], s["medium_or_high_on_clean"], s["chance"]
            ct = ch["cheating_medium_or_high"]
            lines.append(f"{g}: clean n={s['clean']['n']} false-high {fh['hits']}/{fh['total']}, medium+ on clean "
                         f"{mk['hits']}/{mk['total']}; cheating n={s['cheating']['n']} medium+ {mc['hits']}/{mc['total']} "
                         f"(chance median {ct['chance_median']} p90 {ct['chance_p90']} P={ct['p_one_sided']}); "
                         f"false-high rules {s['false_high_rules']}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--oep", type=Path, required=True, help="OEP root (only the labels are read)")
    ap.add_argument("--cache", type=Path, required=True, action="append",
                    help="directory with the dense feature cache (phone_every=1); repeat to read several")
    ap.add_argument("--set", action="append", default=[], metavar="FIELD=value",
                    help="run the rules with this VideoRules value instead of the default (repeatable; `replay --set`)")
    ap.add_argument("--subjects", help="comma list of subject numbers (default: every one with a cache file)")
    ap.add_argument("--seg", default=",".join(str(int(s)) for s in SEGMENTS_S), help="segment lengths in seconds (default 3600,600,300,120,60)")
    ap.add_argument("--chance-n", type=int, default=CHANCE_N)
    ap.add_argument("--chance-seed", type=int, default=CHANCE_SEED)
    ap.add_argument("--out", type=Path, help="write the results (numbers only) as JSON")
    a = ap.parse_args(argv)
    only = {int(x) for x in a.subjects.split(",")} if a.subjects else None
    if only is None:
        only = {oep.subject_number(p.name.split(".")[0]) for c in a.cache for p in c.glob("subject*.json.gz")}
    try:
        rules = replay.parse_overrides(a.set)
        videos = load_videos(a.oep, a.cache, only, rules)
    except (ValueError, FileNotFoundError) as exc:
        print(f"cannot use the cache: {exc}", file=sys.stderr)
        return 2
    out = build_output(videos, [float(x) for x in a.seg.split(",")], a.chance_n, a.chance_seed, a.set)
    print(render(out))
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
