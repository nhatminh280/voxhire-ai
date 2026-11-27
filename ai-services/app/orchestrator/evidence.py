"""Flag competencies whose evidence was given while a cheating episode overlapped.

Decision #14, option 2: computed deterministically AFTER the Inspector (which
never sees proctoring data). The score is not changed; HR sees the flag next to it.
"""

from __future__ import annotations

import re

from app.contracts import EvidenceFlag, ProctorEpisode, ScoreCard, TranscriptContract, post_session_text


def _norm(text: str) -> str:
    """Same tolerant matching as ``evaluation/corpus.py``."""
    return re.sub(r"[\W_]+", " ", text.lower()).strip()


_SEGMENT_SPLIT = re.compile(r"\s/\s|\.{3,}|\u2026")  # same separators as the Inspector's fragment rule


def _holds(quote: str, content: str) -> bool:
    """True when the candidate turn ``content`` holds ``quote``.

    A single-span quote matches as before. A quote the Inspector verified across fragments ("A / B", "A ... B")
    is located by its longest fragment, checked the way ``verified_quote`` checks text.
    """
    if _norm(quote) in _norm(content):
        return True
    segments = [s for s in _SEGMENT_SPLIT.split(quote) if _norm(s)]
    if len(segments) < 2:
        return False
    from app.agents.inspector.domain.rules import verified_quote  # rules imports _norm from here
    longest = max(segments, key=lambda s: len(_norm(s).split()))
    return verified_quote(longest, [content]) is not None


def answer_window(transcript: TranscriptContract, turn_index: int) -> tuple[float, float]:
    """From the start of the agent question before this answer to the end of the answer."""
    turns = transcript.turns
    end = turns[turn_index].ts or 0.0
    for prev in reversed(turns[:turn_index]):
        if prev.role == "agent":
            return (prev.ts if prev.ts is not None else end), end
    return end, end


def evidence_flags(transcript: TranscriptContract, scorecard: ScoreCard,
                   episodes: list[ProctorEpisode], report_texts: dict[str, str] | None = None) -> list[EvidenceFlag]:
    """``report_texts``: the re-transcribed pieces; a quote is located in the post-session text the Inspector read."""
    flags: list[EvidenceFlag] = []
    for comp in scorecard.competencies:
        quote = comp.evidence or ""
        if not _norm(quote):
            continue
        idx = next((i for i, t in enumerate(transcript.turns)
                    if t.role == "candidate" and _holds(quote, post_session_text(t, report_texts or {}))), None)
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
