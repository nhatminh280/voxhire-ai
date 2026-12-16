"""Server-side re-check of one proctored phase's recording: `analyze_session`.

Input: the parts (webm files) of one phase and the events the browser reported. Output: new events found by the server, a
verdict for each browser gaze_away / multiple_faces event, what was and was not checked, and the time it took.

- Parts are decoded in time order into ONE feature stream (4 fps; the phone detector on every 4th frame), so the gaze
  baseline (the first `gaze_baseline_s` of face time) and every open episode carry over a cut between parts. Frames
  that would go back in time (overlapping parts) are dropped. Features are never reset per part.
- `recording_gap`: every hole of at least `gap_s` between the phase start, the declared parts and the phase end. With no
  parts, the whole phase is one hole.
- OA only: the audio check (`audio.analyze_audio`): `speech_during_oa`, and `other_voice` when there is enough speech.
  The OA phase also never counts sustained looking down (typing looks down). The screening phase (a spoken
  conversation) lists every gaze kind but counts none; otherwise it is checked like the interview.
- Browser events: `gaze_away` is "seen" when at least `check_gaze_frac` of the measurable frames in
  [start - check_pad_s, end + check_pad_s] are off the baseline pose (judged with the browser's own thresholds
  `check_gaze_yaw_deg` / `check_eye_thresh`, not the server detector's), `multiple_faces` when any frame there has two
  valid faces that are not in a static (poster) track of the rules; when the only extra faces there are static, the
  verdict is "seen" with `details.static = True` and confidence at most 0.5 (HR reads "seen, likely a picture"). The padded window only adds context: the event's own [start, end] must hold frames worth at least
  `check_min_cover` of its duration, else the verdict is "unknown" (also with no models, no frames, too few measurable
  frames). The "not_seen" confidence is scaled by the share of the event that was covered.
- `not_checked`: "server_video" when the vision models are missing or the video pass failed; in OA, "server_audio" when no part
  had decodable audio or the audio pass failed (nothing about speech was checked); "server_voice" when audio was decoded but
  the voice embedder is missing (`speech_during_oa` still runs, `other_voice` could not be judged); "server_voice_enrol" when
  there was an embedder and audio but the candidate's voice was never learned (too little speech): other voices could
  not be judged.
- `details.spans_gap = True` on an event whose time covers a hole between declared parts (it includes unrecorded time).
- `episode_id` = "srv:" + sha1(session_id | kind | round(start_ts, 1))[:16], stable across re-runs (a clash of the same kind
  within 0.1 s gets a counter in the hash, in time order, so ids stay unique and stable).

Privacy: frames, audio and voice vectors stay in memory; logs carry counts and durations only. At most 2 worker threads
(video and audio run side by side), and the video decoder uses 2 threads.
"""
import hashlib
import logging
import os
import time
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Literal

from pydantic import BaseModel, Field

from app.proctor.video import audio
from app.proctor.video.features import FrameFeatures, VisionModels, extract
from app.proctor.video.frames import iter_frames
from app.proctor.video.rules import ServerEvent, VideoRules, detect, gaze_off_flags, valid_faces
from app.proctor.voice_embed import VoiceEmbedder

logger = logging.getLogger(__name__)

CHECKED_KINDS = ("gaze_away", "multiple_faces")
_EPS = 1e-6


class PartIn(BaseModel):
    path: str  # relative to the media root
    started_at: float  # epoch seconds
    ended_at: float


class BrowserEventIn(BaseModel):
    id: str | int
    kind: str
    started_at: float
    ended_at: float


class AnalyzeRequest(BaseModel):
    session_id: str
    phase: Literal["oa", "interview", "screening"]
    started_at: float
    ended_at: float
    parts: list[PartIn] = Field(default_factory=list)
    browser_events: list[BrowserEventIn] = Field(default_factory=list)
    budget_s: float | None = None  # the backend's time budget for the whole request (the route clamps it)


class NewEvent(BaseModel):
    kind: str
    start_ts: float
    end_ts: float
    confidence: float
    counted: bool
    details: dict = Field(default_factory=dict)
    thumb_ts: list[float] = Field(default_factory=list)
    episode_id: str


class Check(BaseModel):
    event_id: str | int
    server_check: Literal["seen", "not_seen", "unknown"]
    confidence: float
    details: dict = Field(default_factory=dict)  # {"static": True}: the only extra faces seen were a still picture


class Coverage(BaseModel):
    video_s: float  # seconds of video the parts declare
    analyzed_s: float  # seconds of video the server actually decoded and analysed
    not_checked: list[str] = Field(default_factory=list)


class Timing(BaseModel):
    cpu_s: float  # process CPU time (shared with other work in the process)
    wall_s: float


class AnalyzeResult(BaseModel):
    new_events: list[NewEvent]
    checks: list[Check]
    coverage: Coverage
    timing: Timing


def episode_id(session_id: str, kind: str, start_ts: float, n: int = 0) -> str:
    """Stable id of a server event: the same session, kind and start (to 0.1 s) always give the same id."""
    key = f"{session_id}|{kind}|{round(start_ts, 1):.1f}" + (f"|{n}" if n else "")
    return "srv:" + hashlib.sha1(key.encode()).hexdigest()[:16]


def _resolve(media_root: str, rel: str) -> str | None:
    """The part's file inside the media root, or None (missing, not a file, or outside the root)."""
    root = os.path.realpath(media_root)
    full = os.path.realpath(os.path.join(root, rel))
    if os.path.commonpath([root, full]) != root or not os.path.isfile(full):
        return None
    return full


def recording_gaps(req: AnalyzeRequest, rules: VideoRules) -> list[ServerEvent]:
    """A `recording_gap` for every hole of at least `gap_s` between phase start, the (declared) parts and phase end."""
    holes: list[tuple[float, float]] = []
    cursor = req.started_at
    for p in sorted(req.parts, key=lambda p: p.started_at):
        if p.started_at - cursor >= rules.gap_s - _EPS:
            holes.append((cursor, p.started_at))
        cursor = max(cursor, p.ended_at)
    if req.ended_at - cursor >= rules.gap_s - _EPS:
        holes.append((cursor, req.ended_at))
    return [ServerEvent(kind="recording_gap", start_ts=a, end_ts=b, confidence=1.0, counted=True,
                        details={"gap_s": round(b - a, 1)}, thumb_ts=[]) for a, b in holes]


class _VideoOut:
    def __init__(self) -> None:
        self.events: list[ServerEvent] = []
        self.features: list[FrameFeatures] = []
        self.real_faces: dict[float, int] = {}  # the rules' static-track result (see rules.detect)
        self.analyzed_s = 0.0
        self.ok = True


def _analyze_video(parts: list[tuple[float, str]], models: VisionModels, rules: VideoRules,
                   count_sustained_down: bool, count_gaze: bool = True) -> _VideoOut:
    """One pass over every part in order: frames -> features -> rules, as one stream."""
    out = _VideoOut()

    def frames():
        last = float("-inf")
        for started_at, path in parts:
            first = latest = None
            for fr in iter_frames(path, rules.fps, started_at):
                if fr.ts <= last:  # overlapping parts: never go back in time
                    continue
                last = fr.ts
                first = fr.ts if first is None else first
                latest = fr.ts
                yield fr
            if first is not None:
                out.analyzed_s += latest - first + 1.0 / rules.fps

    def stream():
        for feat in extract(frames(), models, rules.phone_every):
            out.features.append(feat)
            yield feat

    try:
        out.events = detect(stream(), rules, count_sustained_down, out.real_faces, count_gaze)
    except Exception as exc:  # whatever happened, the interview and its report are untouched
        logger.warning("proctor video: analysis failed (%s)", type(exc).__name__)
        out.ok = False
    return out


def _check(be: BrowserEventIn, feats: list[FrameFeatures], ts: list[float], flags: list[bool | None] | None,
           rules: VideoRules, real_faces: dict[float, int] | None = None) -> Check:
    unknown = Check(event_id=be.id, server_check="unknown", confidence=0.0)
    # the event's own frames decide whether there is a verdict at all; the padded window only adds context
    inside = bisect_right(ts, be.ended_at) - bisect_left(ts, be.started_at)
    duration = max(be.ended_at - be.started_at, 0.0)
    cover = 1.0 if duration <= 0 else min(1.0, inside / (duration * rules.fps))
    if inside < 1 or cover < rules.check_min_cover - _EPS:
        return unknown
    lo = bisect_left(ts, be.started_at - rules.check_pad_s)
    hi = bisect_right(ts, be.ended_at + rules.check_pad_s)
    if be.kind == "gaze_away":
        known = [f for f in (flags or [])[lo:hi] if f is not None]
        if len(known) < max(1, rules.check_min_frames):
            return unknown
        frac = sum(known) / len(known)
        seen = frac >= rules.check_gaze_frac - _EPS
        return Check(event_id=be.id, server_check="seen" if seen else "not_seen",
                     confidence=round(frac if seen else (1.0 - frac) * cover, 3))
    window = feats[lo:hi]
    if len(window) < max(1, rules.check_min_frames):
        return unknown
    two = [f for f in window if len(valid_faces(f, rules)) >= 2]
    real = [f for f in two if (real_faces or {}).get(f.ts, 2) >= 2]  # the rules' static tracks: a picture is no person
    frac = len(real) / len(window)
    if frac > 0:
        return Check(event_id=be.id, server_check="seen", confidence=round(0.5 + 0.5 * frac, 3))
    if two:  # two faces on screen, but the extra one is a still picture (poster): seen, likely a picture
        return Check(event_id=be.id, server_check="seen", confidence=0.5, details={"static": True})
    return Check(event_id=be.id, server_check="not_seen", confidence=round(cover, 3))


def browser_checks(events: list[BrowserEventIn], out: _VideoOut | None, rules: VideoRules) -> list[Check]:
    """A verdict for each browser gaze_away / multiple_faces event (other kinds get none)."""
    checks = []
    feats = out.features if out is not None and out.ok else []
    ts = [f.ts for f in feats]
    # the browser's own thresholds decide what "off" means when re-checking its mark; the server's gaze detector keeps its own
    check_rules = replace(rules, gaze_yaw_deg=rules.check_gaze_yaw_deg,
                          eye_h_thresh=rules.check_eye_thresh, eye_v_thresh=rules.check_eye_thresh)
    flags = gaze_off_flags(feats, check_rules) if feats and any(e.kind == "gaze_away" for e in events) else None
    real = out.real_faces if out is not None and out.ok else None
    for be in events:
        if be.kind in CHECKED_KINDS:
            checks.append(_check(be, feats, ts, flags, rules, real))
    return checks


def analyze_session(req: AnalyzeRequest, media_root: str, models: VisionModels | None,
                    embedder: VoiceEmbedder | None, rules: VideoRules = VideoRules()) -> AnalyzeResult:
    """Re-check one phase's recording (see the module docstring). Never raises for bad media: a part that cannot be read
    is skipped and shows in `coverage` (declared `video_s` against `analyzed_s`)."""
    wall0, cpu0 = time.perf_counter(), time.process_time()
    declared = sorted(req.parts, key=lambda p: p.started_at)
    readable = [(p.started_at, path) for p in declared if (path := _resolve(media_root, p.path)) is not None]
    if len(readable) < len(declared):
        logger.info("proctor analyze: %d of %d parts unreadable or outside the media root, skipped",
                    len(declared) - len(readable), len(declared))
    oa = req.phase == "oa"
    not_checked: list[str] = []
    video: _VideoOut | None = None
    aud: audio.AudioResult | None = None
    if models is None:
        not_checked.append("server_video")

    def run_audio() -> audio.AudioResult | None:
        try:
            return audio.analyze_audio(readable, rules, embedder)
        except Exception as exc:
            logger.warning("proctor audio: analysis failed (%s)", type(exc).__name__)
            return None

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="proctor-analyze") as pool:
        video_f = pool.submit(_analyze_video, readable, models, rules, not oa,
                               req.phase != "screening") if models is not None else None
        audio_f = pool.submit(run_audio) if oa else None
        video = video_f.result() if video_f is not None else None
        aud = audio_f.result() if audio_f is not None else None
    if video is not None and not video.ok:
        not_checked.append("server_video")
    if oa and (aud is None or aud.parts_read == 0):
        not_checked.append("server_audio")  # the pass failed, or no part had decodable audio: not "checked, no speech"
    elif oa and embedder is None:
        not_checked.append("server_voice")  # speech was checked (speech_during_oa), other voices could not be judged
    elif oa and not aud.enrolled:
        not_checked.append("server_voice_enrol")  # the candidate's voice was never learned: other voices not judged

    events = recording_gaps(req, rules)
    if video is not None and video.ok:
        events += video.events
    if aud is not None:
        events += aud.events
    events.sort(key=lambda e: (e.start_ts, e.kind))
    holes, cursor = [], None
    for p in declared:
        if cursor is not None and p.started_at - cursor > rules.period_max_s:
            holes.append((cursor, p.started_at))
        cursor = p.ended_at if cursor is None else max(cursor, p.ended_at)
    for e in events:
        if e.kind != "recording_gap" and any(e.start_ts < h1 and e.end_ts > h0 for h0, h1 in holes):
            e.details["spans_gap"] = True
    used: dict[tuple[str, float], int] = {}
    new_events = []
    for e in events:
        key = (e.kind, round(e.start_ts, 1))
        n = used.get(key, 0)
        used[key] = n + 1
        new_events.append(NewEvent(
            kind=e.kind, start_ts=e.start_ts, end_ts=e.end_ts, confidence=e.confidence, counted=e.counted,
            details=e.details, thumb_ts=e.thumb_ts, episode_id=episode_id(req.session_id, e.kind, e.start_ts, n)))
    checks = browser_checks(req.browser_events, video, rules)
    result = AnalyzeResult(
        new_events=new_events, checks=checks,
        coverage=Coverage(video_s=round(sum(max(0.0, p.ended_at - p.started_at) for p in declared), 2),
                          analyzed_s=round(video.analyzed_s if video is not None and video.ok else 0.0, 2),
                          not_checked=not_checked),
        timing=Timing(cpu_s=round(time.process_time() - cpu0, 2), wall_s=round(time.perf_counter() - wall0, 2)))
    logger.info("proctor analyze: phase=%s parts=%d events=%d checks=%d analyzed=%.0fs/%.0fs not_checked=%s wall=%.1fs",
                req.phase, len(declared), len(new_events), len(checks), result.coverage.analyzed_s,
                result.coverage.video_s, not_checked, result.timing.wall_s)
    return result
