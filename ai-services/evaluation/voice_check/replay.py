"""Offline replay of the other_voice sensor on a recorded session (dev tool; the recordings are private, OUTSIDE git).

Runs the real ``VoiceTap`` + ``VoiceSensor`` (so the numbers match the live worker) over wavs written by the hidden
recorder (``rec.py``: one 16 kHz mono wav per participant, the same wall-clock start; ``events.jsonl`` has each file's
``record_start`` t0). The candidate wav is cut into 10 ms frames and fed with simulated time; the VAD START/END come from
Silero over the candidate audio (``min_speech_duration=0.25``, as in the worker); ``agent_speaking`` comes from the
``--agent`` wav (and, in observe sessions, the ``--interviewer`` wavs): 100 ms windows above -45 dBFS = speaking, and
that audio is the AI's (or the interviewers') reference voice, as live. The quiet check runs too (its regions are
``quiet`` segments). Output is numbers only: session seconds (wav seconds + ``--offset``), level, similarity, counts.
No text, no vectors.

Run from ai-services/:
  .venv/bin/python evaluation/voice_check/replay.py --candidate /tmp/v2check/rec-x/candidate.wav \
      --agent /tmp/v2check/rec-x/agent.wav --model $PROCTOR_VOICE_MODEL [--offset 14.866] [--events .../events.jsonl] \
      [--mark-sim 0.35 --strong-sim 0.2 --agent-sim 0.5 --cluster-sim 0.5 --min-segment-s 1 --min-enroll-s 10] \
      [--labels labels.json] [--sweep]

``--labels``: a JSON list of ``{"start_s", "end_s", "who": "candidate" | "other"}`` windows (session seconds, written by
hand while listening); then hits (an ``other`` window overlapped by a mark), misses and false marks (a mark overlapping no
``other`` window) are counted. ``--sweep``: re-judges the same embedded segments over a grid of mark_sim x agent_sim and
prints the signals per kind (no new embedding: fast).
"""
import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from livekit import rtc

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.agents.interview.v2.proctor_v2 import LocalProctorFeed  # noqa: E402
from app.agents.interview.voice.quiet_check import QuietCheck  # noqa: E402
from app.agents.interview.voice.voice_tap import VAD_END_SILENCE_S, VoiceTap  # noqa: E402
from app.proctor.voice import SegmentKind, VoiceSegment, VoiceSensor, VoiceSignal  # noqa: E402
from app.proctor.voice_embed import VoiceEmbedder, cosine  # noqa: E402
from evaluation.quiet_check.replay import (  # noqa: E402
    AGENT_WINDOW_S,
    FRAME_S,
    agent_windows,
    read_wav,
    to_frames,
    vad_events,
)

DEFAULT_SWEEP_MARK = (0.25, 0.30, 0.35, 0.40, 0.45, 0.50)
DEFAULT_SWEEP_AGENT = (0.40, 0.45, 0.50, 0.55)
_KINDS = (SegmentKind.answer, SegmentKind.agent_speaking, SegmentKind.quiet)


class RecordingSensor(VoiceSensor):
    """A ``VoiceSensor`` that also keeps what it was given (AI references and segments, in order), so the same embedded
    material can be judged again with other thresholds. Memory only."""

    def __init__(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        super().__init__(*args, **kwargs)
        self.log: list[tuple[str, object]] = []

    def add_agent(self, vector: np.ndarray) -> None:
        self.log.append(("agent", vector))
        super().add_agent(vector)

    def add(self, seg: VoiceSegment) -> list[VoiceSignal]:
        self.log.append(("seg", seg))
        return super().add(seg)


@dataclass
class Mark:
    """One signal with its segment: session start (s), speech duration (s), kind, level, cosine to the candidate."""

    ts: float
    duration_s: float
    kind: str
    level: str
    similarity: float


@dataclass
class Judged:
    """One judged segment, marked or not: session start (s), duration (s), kind, cosine to the candidate, best cosine to
    any AI reference (None: no reference yet / not an ``agent_speaking`` segment)."""

    ts: float
    duration_s: float
    kind: str
    similarity: float
    agent_similarity: float | None


@dataclass
class Result:
    marks: list[Mark]
    stats: dict[str, int]
    judged: list[Judged]
    log: list[tuple[str, object]] = field(repr=False)


class _DetailSensor(VoiceSensor):
    """A ``VoiceSensor`` that notes every judgement (numbers only), for calibration."""

    def __init__(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        super().__init__(*args, **kwargs)
        self.judged: list[Judged] = []

    def _judge(self, seg: VoiceSegment) -> VoiceSignal | None:
        vec = seg.vector / (float(np.linalg.norm(seg.vector)) or 1.0)
        kind = SegmentKind(seg.kind)
        agent = None
        if kind == SegmentKind.agent_speaking and self._agent_refs:
            agent = max(cosine(vec, ref) for ref in self._agent_refs)
        self.judged.append(Judged(seg.start_ts, seg.duration_s, kind.value, cosine(vec, self._candidate), agent))
        return super()._judge(seg)


def judge_log(log: list[tuple[str, object]], **params: float) -> tuple[list[Mark], dict[str, int], list[Judged]]:
    """Feed a recorded log to a fresh sensor (``params`` as its thresholds): its marks, stats and every judgement."""
    sensor = _DetailSensor(**params)
    segs: dict[float, VoiceSegment] = {}
    marks: list[Mark] = []
    for what, item in log:
        if what == "agent":
            sensor.add_agent(item)
            continue
        segs[item.start_ts] = item
        for sig in sensor.add(item):
            seg = segs.get(sig.ts, item)
            marks.append(Mark(sig.ts, seg.duration_s, SegmentKind(seg.kind).value, sig.level, sig.similarity))
    return marks, sensor.stats(), sensor.judged


class _CachingEmbedder:
    """Keeps the vectors of audio already embedded (a re-run of the same wavs costs no new embedding). Memory only."""

    def __init__(self, inner) -> None:  # noqa: ANN001
        self._inner = inner
        self._cache: dict[tuple[int, int], np.ndarray] = {}

    def embed(self, pcm: np.ndarray, sample_rate: int) -> np.ndarray:
        key = (len(pcm), hash(pcm.tobytes()))
        if key not in self._cache:
            self._cache[key] = self._inner.embed(pcm, sample_rate)
        return self._cache[key]


def record_starts(path: Path) -> dict[str, float]:
    """``who -> t0`` from the recorder's ``events.jsonl`` ``record_start`` lines."""
    out: dict[str, float] = {}
    for line in Path(path).read_text().splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("ev") == "record_start" and "who" in ev and "t0" in ev:
            out[str(ev["who"])] = float(ev["t0"])
    return out


def shift_pcm(pcm: np.ndarray, sr: int, delta_s: float) -> np.ndarray:
    """A wav that started ``delta_s`` after the reference: silence in front (negative: its head is cut)."""
    n = int(round(abs(delta_s) * sr))
    if delta_s >= 0:
        return np.concatenate([np.zeros(n, dtype=pcm.dtype), pcm])
    return pcm[n:]


def load_labels(path: Path) -> list[dict]:
    """The hand-written windows, validated."""
    data = json.loads(Path(path).read_text())
    if not isinstance(data, list):
        raise SystemExit("labels: expected a JSON list")
    out = []
    for item in data:
        who = item.get("who") if isinstance(item, dict) else None
        if who not in ("candidate", "other"):
            raise SystemExit('labels: each item needs "who": "candidate" | "other"')
        out.append({"start_s": float(item["start_s"]), "end_s": float(item["end_s"]), "who": who})
    return out


def score_labels(marks: list[Mark], labels: list[dict]) -> dict:
    """Hits (``other`` windows overlapped by a mark), misses (not overlapped), false marks (overlap no ``other`` window)."""
    others = [w for w in labels if w["who"] == "other"]

    def overlaps(mark: Mark, win: dict) -> bool:
        return mark.ts < win["end_s"] and mark.ts + mark.duration_s > win["start_s"]

    hits = [w for w in others if any(overlaps(m, w) for m in marks)]
    misses = [w for w in others if w not in hits]
    false_marks = [m for m in marks if not any(overlaps(m, w) for w in others)]
    return {"others": len(others), "hits": len(hits), "misses": misses, "false_marks": false_marks}


@dataclass
class Source:
    """One reference-voice source: its frames and which 100 ms windows are audible."""

    key: object  # None: the AI's TTS; else an interviewer's name
    frames: list[rtc.AudioFrame]
    active: list[bool]

    def speaking_at(self, t: float) -> bool:
        w = int(max(0.0, t - FRAME_S) / AGENT_WINDOW_S)
        return w < len(self.active) and self.active[w]


def make_source(key: object, pcm: np.ndarray, sr: int) -> Source:
    return Source(key, to_frames(pcm, sr), agent_windows(pcm, sr))


async def run_replay(
    cand_pcm: np.ndarray,
    sr: int,
    sources: list[Source],
    embedder,  # noqa: ANN001
    events: list[tuple[float, str]],
    *,
    offset: float = 0.0,
    **params: float,
) -> Result:
    """Replay the candidate audio through the real tap + sensor with simulated time (session = wav + ``offset``)."""
    frames = to_frames(cand_pcm, sr)
    sensor = RecordingSensor(**params)
    feed = LocalProctorFeed()
    feed.attach(lambda kind, ts, level: None)  # the marks are read from the sensor, with their similarity
    now = [0.0]
    state = {"agent": False}
    tap = VoiceTap(embedder, sensor, feed, agent_speaking=lambda: state["agent"], clock=lambda: now[0] + offset,
                   max_queue=100_000, vad_tail_s=VAD_END_SILENCE_S, expects_agent_refs=any(s.key is None for s in sources))
    quiet = QuietCheck(sample_rate_hint=sr)
    pending = sorted(events)
    t = 0.0
    for i, frame in enumerate(frames):
        t += FRAME_S
        now[0] = t
        speaking = False
        for src in sources:
            if src.speaking_at(t):
                speaking = True
                if i < len(src.frames):
                    tap.agent_frame(src.frames[i], src.key)
        state["agent"] = speaking
        quiet.agent_speaking(speaking, t)
        tap.push(frame, t)
        while pending and pending[0][0] <= t:
            _, kind = pending.pop(0)
            if kind == "start":
                quiet.speech_started()
                tap.speech_started(t)
            else:
                quiet.speech_ended()
                tap.speech_ended(t)
        region = quiet.push(frame, t)
        if region is not None:
            tap.quiet_region(region, None, t)
        task = tap._task  # noqa: SLF001 - dev tool: wait for the embedding, so the replay is deterministic
        if task is not None and not task.done():
            await task
    tap.speech_ended(t)
    task = tap._task  # noqa: SLF001
    if task is not None and not task.done():
        await task
    result_marks, stats, judged = judge_log(sensor.log, **params)
    await tap.aclose()
    return Result(result_marks, stats, judged, sensor.log)


def format_marks(marks: list[Mark]) -> list[str]:
    return [f"signal {i}: session {m.ts:8.2f}s  segment {m.duration_s:5.2f}s  kind={m.kind}  level={m.level}  "
            f"sim={m.similarity:.3f}" for i, m in enumerate(marks, 1)]


def format_judged(judged: list[Judged]) -> list[str]:
    return [f"judged {i}: session {j.ts:8.2f}s  segment {j.duration_s:5.2f}s  kind={j.kind}  sim={j.similarity:.3f}"
            + ("" if j.agent_similarity is None else f"  agent_sim={j.agent_similarity:.3f}")
            for i, j in enumerate(judged, 1)]


def format_labels(score: dict) -> list[str]:
    lines = [f"labels: other_windows={score['others']} hits={score['hits']} misses={len(score['misses'])} "
             f"false_marks={len(score['false_marks'])}"]
    lines += [f"miss  {w['start_s']:.2f}-{w['end_s']:.2f}s" for w in score["misses"]]
    lines += [f"false_mark  session {m.ts:.2f}s  segment {m.duration_s:.2f}s  kind={m.kind}  level={m.level}  "
              f"sim={m.similarity:.3f}" for m in score["false_marks"]]
    return lines


def sweep_table(log: list[tuple[str, object]], marks_grid: list[float], agent_grid: list[float], base: dict[str, float],
                labels: list[dict] | None) -> list[str]:
    head = "sweep mark_sim agent_sim " + " ".join(k.value for k in _KINDS) + " total"
    if labels is not None:
        head += " hits misses false_marks"
    lines = [head]
    for mark in marks_grid:
        for agent in agent_grid:
            marks, stats, _ = judge_log(log, **{**base, "mark_sim": mark, "agent_sim": agent})
            row = f"sweep {mark:8.2f} {agent:9.2f} " + " ".join(
                str(stats.get(f"signals_{k.value}", 0)) for k in _KINDS) + f" {stats['signals']}"
            if labels is not None:
                sc = score_labels(marks, labels)
                row += f" {sc['hits']} {len(sc['misses'])} {len(sc['false_marks'])}"
            lines.append(row)
    return lines


def _floats(text: str) -> list[float]:
    return [float(x) for x in text.split(",") if x.strip()]


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--candidate", type=Path, required=True)
    ap.add_argument("--agent", type=Path, help="the AI's wav (its speaking windows + its reference voice)")
    ap.add_argument("--interviewer", type=Path, action="append", default=[],
                    help="observe sessions: an interviewer's wav (iv.wav / hr.wav); repeat for each")
    ap.add_argument("--model", required=True, help="the speaker-embedding ONNX file")
    ap.add_argument("--offset", type=float, default=0.0, help="seconds added to wav time to get session time")
    ap.add_argument("--events", type=Path, help="the recorder's events.jsonl: aligns the wavs by their record_start t0")
    ap.add_argument("--labels", type=Path, help="JSON list of {start_s, end_s, who} windows (session seconds)")
    ap.add_argument("--all-judged", action="store_true",
                    help="also list every judged segment with its cosine to the candidate (and to the AI) - numbers only")
    ap.add_argument("--sweep", action="store_true", help="table of signals per kind over a mark_sim x agent_sim grid")
    ap.add_argument("--sweep-mark", type=_floats, default=list(DEFAULT_SWEEP_MARK))
    ap.add_argument("--sweep-agent", type=_floats, default=list(DEFAULT_SWEEP_AGENT))
    defaults = VoiceSensor()
    for name in ("mark_sim", "strong_sim", "agent_sim", "cluster_sim", "min_segment_s", "min_enroll_s"):
        ap.add_argument("--" + name.replace("_", "-"), type=float, default=getattr(defaults, name),
                        help=f"sensor {name} (default {getattr(defaults, name)})")
    return ap


async def amain(args: argparse.Namespace) -> int:
    inner = VoiceEmbedder.load(str(args.model))
    if inner is None:
        print("model not loaded", file=sys.stderr)
        return 1
    embedder = _CachingEmbedder(inner)
    params = {n: getattr(args, n) for n in
              ("mark_sim", "strong_sim", "agent_sim", "cluster_sim", "min_segment_s", "min_enroll_s")}
    wavs: list[tuple[object, str, Path]] = [(None, "agent", args.agent)] if args.agent else []
    wavs += [(p.stem, p.stem, p) for p in args.interviewer]
    pcm, sr = read_wav(args.candidate)
    starts = record_starts(args.events) if args.events else {}
    sources = []
    for key, who, path in wavs:
        apcm, asr = read_wav(path)
        if args.events and "candidate" in starts and who in starts:
            apcm = shift_pcm(apcm, asr, starts[who] - starts["candidate"])
        sources.append(make_source(key, apcm, asr))
    events = await vad_events(to_frames(pcm, sr))
    print(f"candidate {len(pcm) / sr:.1f}s @ {sr} Hz, VAD segments: {sum(1 for _, k in events if k == 'start')}, "
          f"reference sources: {len(sources)}, offset {args.offset:.2f}s")
    result = await run_replay(pcm, sr, sources, embedder, events, offset=args.offset, **params)
    print(f"signals: {len(result.marks)}")
    for line in format_marks(result.marks):
        print(line)
    if args.all_judged:
        for line in format_judged(result.judged):
            print(line)
    print("stats: " + " ".join(f"{k}={v}" for k, v in result.stats.items()))
    labels = load_labels(args.labels) if args.labels else None
    if labels is not None:
        for line in format_labels(score_labels(result.marks, labels)):
            print(line)
    if args.sweep:
        for line in sweep_table(result.log, args.sweep_mark, args.sweep_agent, params, labels):
            print(line)
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(amain(build_parser().parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
