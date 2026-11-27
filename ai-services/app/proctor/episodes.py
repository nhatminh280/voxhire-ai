"""Merge raw browser signals into episodes, server-side (P1).

The browser re-reports a persisting violation every 0.25–8 s, so one phone held
up for a minute arrives as hundreds of signals. Signals of the same kind closer
than ``gap_s`` belong to one episode (#25: 10 s, to be tuned on the RQ2
recordings). Pure functions over the stored records: the Proctor keeps no state.
"""

from __future__ import annotations

from app.contracts import ProctorEpisode, SignalRecord

# Silence of one kind's signal stream that closes an episode (#25). The single
# source of the number: TimingRules.episode_gap_s and the checkpoint book use it.
EPISODE_GAP_S = 10.0


def merge_signals(records: list[SignalRecord], gap_s: float) -> list[ProctorEpisode]:
    """Episodes in start order. ``records`` are in arrival (time) order."""
    open_by_kind: dict[str, ProctorEpisode] = {}
    episodes: list[ProctorEpisode] = []
    for rec in records:
        s = rec.signal
        cur = open_by_kind.get(s.kind)
        if cur is not None and s.ts - cur.end_ts <= gap_s:
            cur.end_ts = max(cur.end_ts, s.ts)
            cur.n_signals += 1
            continue
        cur = ProctorEpisode(kind=s.kind, start_ts=s.ts, end_ts=s.ts, n_signals=1, phase=rec.phase)
        open_by_kind[s.kind] = cur
        episodes.append(cur)
    return episodes


def opened_by_last(records: list[SignalRecord], gap_s: float) -> list[ProctorEpisode]:
    """Episodes started by the last record (empty when it only extends one)."""
    if not records:
        return []
    last = records[-1].signal
    return [
        e for e in merge_signals(records, gap_s)
        if e.kind == last.kind and e.start_ts == last.ts and e.n_signals == 1
    ]
