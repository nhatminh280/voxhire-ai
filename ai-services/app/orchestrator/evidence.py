"""Flag competencies whose evidence was given while a cheating episode overlapped.

Decision #14, option 2: computed deterministically AFTER the Inspector (which
never sees proctoring data). The score is not changed; HR sees the flag next to it.
"""

from __future__ import annotations

import re

from app.contracts import EvidenceFlag, ProctorEpisode, ScoreCard, TranscriptContract


def _norm(text: str) -> str:
    """Same tolerant matching as ``evaluation/corpus.py``."""
    return re.sub(r"[\W_]+", " ", text.lower()).strip()


def answer_window(transcript: TranscriptContract, turn_index: int) -> tuple[float, float]:
    """From the start of the agent question before this answer to the end of the answer."""
    turns = transcript.turns
    end = turns[turn_index].ts or 0.0
    for prev in reversed(turns[:turn_index]):
        if prev.role == "agent":
            return (prev.ts if prev.ts is not None else end), end
    return end, end


def evidence_flags(transcript: TranscriptContract, scorecard: ScoreCard,
                   episodes: list[ProctorEpisode]) -> list[EvidenceFlag]:
    flags: list[EvidenceFlag] = []
    for comp in scorecard.competencies:
        quote = _norm(comp.evidence or "")
        if not quote:
            continue
        idx = next((i for i, t in enumerate(transcript.turns)
                    if t.role == "candidate" and quote in _norm(t.content)), None)
        if idx is None:
            continue
        start, end = answer_window(transcript, idx)
        for ep in episodes:
            if ep.start_ts <= end and ep.end_ts >= start:
                flags.append(EvidenceFlag(
                    competency=comp.name, turn_index=idx, episode_kind=ep.kind,
                    overlap_s=min(end, ep.end_ts) - max(start, ep.start_ts),
                ))
    return flags
