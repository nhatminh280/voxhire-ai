"""The checkpoint book: high-severity browser signals grouped into HR checkpoints.

Silent proctoring: the worker never reacts to a cheating signal, it only notes
where HR should look on the recording. Pure and I/O free: signals go in, the
checkpoints that changed come out (``take_dirty``) for the caller to push.
Episodes follow ``merge_signals`` (same kind, gap <= ``gap_s``).
"""

from __future__ import annotations

import math

from app.contracts import ProctorCheckpoint, ProctorEpisode, ProctorSignal, Severity, SignalRecord
from app.proctor.episodes import EPISODE_GAP_S, merge_signals

# Epoch seconds outside (0, MAX_TS) are not a real browser clock (Claude chose; 1e11 s ≈ year 5000): a forged
# huge value would make an over-long checkpoint_id the backend rejects on every push.
MAX_TS = 1e11

# Labels of the browser's ``kind`` strings (frontend/src/hooks/useProctoring.js) and of the kinds that start in the
# worker itself (``other_voice``); any other kind gets the generic label in ``note_for``.
_LABELS: dict[str, str] = {
    "tab_switch": "Chuyển tab",
    "gaze_away": "Nhìn ra ngoài màn hình",
    "secondary_monitor": "Phát hiện nhiều màn hình",
    "multiple_faces": "Phát hiện nhiều khuôn mặt",
    "phone_detected": "Phát hiện điện thoại",
    "detection_unsupported": "Trình duyệt không hỗ trợ giám sát",
    "other_voice": "Giọng người khác",
}


def note_for(kind: str, n_signals: int, duration_s: float) -> str:
    """Fixed Vietnamese note for a checkpoint (kind, counts and time only)."""
    label = _LABELS.get(kind) or f"Tín hiệu giám sát: {kind}"
    if n_signals <= 1:
        return f"{label} (1 tín hiệu)"
    return f"{label} ({n_signals} tín hiệu trong khoảng {round(duration_s)} giây)"


class CheckpointBook:
    """Stores the high signals of one interview and rebuilds its checkpoints."""

    def __init__(self, interview_id: str, t0: float, gap_s: float = EPISODE_GAP_S) -> None:
        self._interview_id = interview_id
        self._t0 = t0
        self._gap_s = gap_s
        self._records: list[SignalRecord] = []
        self._checkpoints: list[ProctorCheckpoint] = []
        self._dirty: dict[str, ProctorCheckpoint] = {}

    def add(
        self, kind: str, severity: str, ts: float | None, now: float
    ) -> ProctorCheckpoint | None:
        """Record a signal; the checkpoint it opened or extended, None if not high."""
        if severity != Severity.high.value:
            return None
        # missing / NaN / absurd browser time: use when it arrived
        if ts is None or not math.isfinite(ts) or not 0 < ts < MAX_TS:
            ts = now
        self._records.append(
            SignalRecord(signal=ProctorSignal(kind=kind, severity=Severity.high, ts=ts))
        )
        # Relay reorder: merge_signals wants time order (stable for equal ts).
        self._records.sort(key=lambda r: r.signal.ts)
        before = {c.checkpoint_id: c for c in self._checkpoints}
        self._checkpoints = [self._build(e) for e in merge_signals(self._records, self._gap_s)]
        for cp in self._checkpoints:
            old = before.get(cp.checkpoint_id)
            if old is None or old != cp:
                self._dirty[cp.checkpoint_id] = cp
        return next(
            cp for cp in self._checkpoints
            if cp.kind == kind and cp.start_ts <= ts <= cp.end_ts
        )

    def all(self) -> list[ProctorCheckpoint]:
        return list(self._checkpoints)

    def count(self) -> int:
        return len(self._checkpoints)

    def take_dirty(self) -> list[ProctorCheckpoint]:
        """Checkpoints changed since the last take (latest state), then clear."""
        latest = {c.checkpoint_id: c for c in self._checkpoints}
        # an id a reordered signal merged away is not pushed (it never was, or the backend keeps the old row)
        out = [latest[cid] for cid in self._dirty if cid in latest]
        self._dirty = {}
        return out

    def put_back(self, cps: list[ProctorCheckpoint]) -> None:
        """Mark checkpoints dirty again (their push failed)."""
        for cp in cps:
            self._dirty.setdefault(cp.checkpoint_id, cp)  # take_dirty sends the latest state anyway

    def _build(self, ep: ProctorEpisode) -> ProctorCheckpoint:
        start_s = max(0.0, round(ep.start_ts - self._t0, 1))
        end_s = max(0.0, round(ep.end_ts - self._t0, 1))
        return ProctorCheckpoint(
            checkpoint_id=f"{self._interview_id}:{ep.kind}:{ep.start_ts:.3f}",
            kind=ep.kind,
            start_ts=ep.start_ts,
            end_ts=ep.end_ts,
            start_s=start_s,
            end_s=end_s,
            n_signals=ep.n_signals,
            note=note_for(ep.kind, ep.n_signals, ep.end_ts - ep.start_ts),
        )
