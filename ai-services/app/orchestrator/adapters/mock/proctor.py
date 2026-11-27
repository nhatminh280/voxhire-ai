"""Mock Proctor: REAL episode merging (P1) + a PLACEHOLDER risk formula.

The formula is not method B (P2): every episode adds the same evidence, so
score = 1 - 0.7**n. It keeps the contract identity
score == 1 - exp(-sum(contributions)) so the report code is exercised.
"""

from __future__ import annotations

import math
from collections import Counter

from app.contracts import ProctorEpisode, RiskLevel, RiskScore, Severity, SignalRecord
from app.proctor.episodes import merge_signals, opened_by_last

_PER_EPISODE = -math.log(0.7)


class MockProctor:
    def __init__(self, gap_s: float) -> None:  # from TimingRules.episode_gap_s (#25)
        self.gap_s = gap_s

    def opened_episodes(self, signals: list[SignalRecord]) -> list[ProctorEpisode]:
        return opened_by_last(signals, self.gap_s)

    def assess(self, signals: list[SignalRecord]) -> RiskScore:
        episodes = merge_signals(signals, self.gap_s)
        contributions = {k: _PER_EPISODE * n for k, n in Counter(e.kind for e in episodes).items()}
        score = 1 - math.exp(-sum(contributions.values()))
        if not episodes:
            level = RiskLevel.clean
        elif score < 0.4:
            level = RiskLevel.low
        elif score < 0.7:
            level = RiskLevel.medium
        else:
            level = RiskLevel.high
        return RiskScore(
            score=score, level=level,
            counts_by_kind=dict(Counter(r.signal.kind for r in signals)),
            total_signals=len(signals),
            high_severity_count=sum(r.signal.severity == Severity.high for r in signals),
            episodes=episodes, contributions=contributions,
            note="TẠM: công thức giữ chỗ, không phải cách B",
        )
