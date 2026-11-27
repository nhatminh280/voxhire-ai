"""Decision logic of the other_voice sensor: learn the candidate's voice, flag segments that sound like someone else.

Pure: no I/O, no clocks (times come in), no embedding (L2-normalised vectors come in). Vectors are biometric data:
they live in memory only and are never logged; `stats()` returns counts only.

Rules (thresholds are constructor parameters; the defaults are provisional until calibrated on recordings):
- Only `answer` segments of at least `min_segment_s` feed enrolment. The candidate's voice is the duration-weighted
  centroid of the largest voice cluster (greedy clustering at `cluster_sim`), recomputed on each new answer segment
  once that largest cluster holds `min_enroll_s` of speech (so a prompter who talks first, but less than the candidate,
  is not learned as the candidate). Quiet-check and agent-speaking segments never teach it.
- Before enrolment, segments of at least `min_segment_s` wait in a bounded pending list (oldest dropped past
  `max_pending`) and are judged once, when enrolment completes.
- A judged segment is a signal when its cosine to the candidate is below `mark_sim` AND, for `agent_speaking`
  segments only (the AI's voice can only leak into the mic while it plays), its best cosine to any agent (TTS)
  reference is below `agent_sim` (no agent references: the second test passes). The level is "cao" below
  `strong_sim`, otherwise "vua". The caller tags a segment `agent_speaking` when it overlaps AI playback or starts
  shortly after it.
"""
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Literal

import numpy as np

from app.proctor.voice_embed import cosine

_MAX_AGENT_REFS = 256  # safety cap: one reference per AI utterance; the oldest fall out
_MAX_CLUSTERS = 64  # safety cap on answer-voice clusters; past it the lightest (not the largest) is dropped


class SegmentKind(str, Enum):
    answer = "answer"  # candidate speech while the AI is silent
    agent_speaking = "agent_speaking"  # candidate-track speech while the AI speaks
    quiet = "quiet"  # a quiet-check region


@dataclass(frozen=True, eq=False)  # eq=False: an ndarray field makes generated __eq__/__hash__ a trap
class VoiceSegment:
    start_ts: float
    duration_s: float
    kind: SegmentKind
    vector: np.ndarray


@dataclass(frozen=True)
class VoiceSignal:
    ts: float
    level: Literal["cao", "vua"]
    similarity: float  # cosine to the candidate's voice


class _Cluster:
    """Running duration-weighted sum of unit vectors; its direction is the centroid."""

    def __init__(self, vector: np.ndarray, weight: float) -> None:
        self.total = vector.astype(np.float64) * weight
        self.weight = weight

    def add(self, vector: np.ndarray, weight: float) -> None:
        self.total += vector.astype(np.float64) * weight
        self.weight += weight


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v if n == 0.0 else v / n


class VoiceSensor:
    """Learns the candidate's voice from answer speech and flags segments that sound like someone else."""

    def __init__(
        self,
        min_segment_s: float = 1.0,
        min_enroll_s: float = 10.0,
        cluster_sim: float = 0.5,
        mark_sim: float = 0.35,
        strong_sim: float = 0.2,
        agent_sim: float = 0.5,
        max_pending: int = 200,
    ) -> None:
        self.min_segment_s = min_segment_s
        self.min_enroll_s = min_enroll_s
        self.cluster_sim = cluster_sim
        self.mark_sim = mark_sim
        self.strong_sim = strong_sim
        self.agent_sim = agent_sim
        self.max_pending = max_pending
        self._clusters: list[_Cluster] = []
        self._candidate: np.ndarray | None = None
        self._pending: deque[VoiceSegment] = deque(maxlen=max(1, max_pending))
        self._agent_refs: deque[np.ndarray] = deque(maxlen=_MAX_AGENT_REFS)
        self._seen = 0
        self._short = 0
        self._pending_dropped = 0
        self._flips = 0
        self._largest: _Cluster | None = None
        self._judged = 0
        self._signals = {kind: 0 for kind in SegmentKind}

    @property
    def enrolled(self) -> bool:
        return self._candidate is not None

    def add_agent(self, vector: np.ndarray) -> None:
        """Remember a voice reference of the AI's own TTS so its echo in the candidate's mic is not a stranger."""
        self._agent_refs.append(_unit(vector))

    def add(self, seg: VoiceSegment) -> list[VoiceSignal]:
        """Take one segment; return the signals it (or, at enrolment, the waiting segments) produced."""
        self._seen += 1
        if seg.duration_s < self.min_segment_s:
            self._short += 1
            return []
        kind = SegmentKind(seg.kind)  # accepts the raw string too
        learns = kind == SegmentKind.answer
        if self.enrolled:
            signals = self._judge_all([seg])  # judged against the voice as it was before this segment
            if learns:
                self._learn(seg)
            return signals
        if learns:
            self._learn(seg)
        # At enrolment the waiting segments (this one included) are judged against a voice that already includes
        # them ("learn, then judge"); later ones are "judge, then learn". The first is the conservative one.
        if len(self._pending) == self._pending.maxlen:
            self._pending_dropped += 1
        self._pending.append(seg)
        if not self.enrolled:
            return []
        waiting = list(self._pending)
        self._pending.clear()
        return self._judge_all(waiting)

    def stats(self) -> dict[str, int]:
        """Counts only: no vectors, no similarities, no times."""
        return {
            "segments": self._seen,
            "short_ignored": self._short,
            "judged": self._judged,
            "signals": sum(self._signals.values()),
            **{f"signals_{kind.value}": n for kind, n in self._signals.items()},
            "pending": len(self._pending),
            "pending_dropped": self._pending_dropped,
            "answer_clusters": len(self._clusters),
            "candidate_flips": self._flips,
            "agent_refs": len(self._agent_refs),
            "enrolled": int(self.enrolled),
        }

    def _learn(self, seg: VoiceSegment) -> None:
        vec = _unit(seg.vector)
        best, best_sim = None, self.cluster_sim
        for cluster in self._clusters:
            sim = cosine(vec, cluster.total)
            if sim >= best_sim:
                best, best_sim = cluster, sim
        if best is None:
            self._clusters.append(_Cluster(vec, seg.duration_s))
        else:
            best.add(vec, seg.duration_s)
        largest = max(self._clusters, key=lambda c: c.weight)
        if self.enrolled and self._largest is not None and largest is not self._largest:
            self._flips += 1  # the largest voice changed after enrolment: the candidate's voice may have been misread
        self._largest = largest
        if len(self._clusters) > _MAX_CLUSTERS:  # drop the lightest (oldest on a tie), never the largest
            lightest = min((c for c in self._clusters if c is not largest), key=lambda c: c.weight)
            self._clusters.remove(lightest)
        if largest.weight >= self.min_enroll_s:
            self._candidate = _unit(largest.total)

    def _judge_all(self, segs: list[VoiceSegment]) -> list[VoiceSignal]:
        out = []
        for s in segs:
            sig = self._judge(s)
            if sig is not None:
                out.append(sig)
        return out

    def _judge(self, seg: VoiceSegment) -> VoiceSignal | None:
        self._judged += 1
        vec = _unit(seg.vector)
        sim = cosine(vec, self._candidate)
        if sim >= self.mark_sim:
            return None
        kind = SegmentKind(seg.kind)
        if (
            kind == SegmentKind.agent_speaking
            and self._agent_refs
            and max(cosine(vec, ref) for ref in self._agent_refs) >= self.agent_sim
        ):
            return None
        self._signals[kind] += 1
        return VoiceSignal(ts=seg.start_ts, level="cao" if sim < self.strong_sim else "vua", similarity=sim)
