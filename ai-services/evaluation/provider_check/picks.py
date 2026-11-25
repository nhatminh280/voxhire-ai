"""Replay points for the provider check: logged ``interview`` calls, kept with their exact request messages.

Reads the same llm-calls.jsonl files as ``followup_replay`` (its reader, so the Q&A and test-stub filters are the
same) but keeps the system prompt too, and takes the moves a normal turn can end with, not only dig/clarify.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.agents.interview_core.agent import TAIL

from evaluation.followup_replay import judge, points as pts

MOVES = ("dig", "clarify", "next", "lower")


@dataclass
class CheckPoint:
    id: str
    interview_id: str
    ts: float
    human: bool
    messages: list[dict[str, Any]]  # [system, user] exactly as logged
    logged_move: str
    parsed: pts.ParsedContext

    @property
    def user_message(self) -> str:
        return self.messages[1]["content"]

    @property
    def context(self) -> str:
        """The context text without the tail (what the guard sees)."""
        return self.user_message.removesuffix(TAIL)


def pick_points(paths: Iterable[str | Path], count: int,
                human_prefixes: Iterable[str] = pts.HUMAN_PREFIXES) -> list[CheckPoint]:
    """Up to ``count`` logged interview decisions, person sessions first, spread across sessions (one per session
    in turn, oldest first); simulated sessions only fill what person sessions cannot. Identical contexts count once.
    """
    prefixes = tuple(human_prefixes)
    seen: set[str] = set()
    found: list[CheckPoint] = []
    for c in sorted(pts._calls(paths), key=lambda c: c.ts):  # noqa: SLF001 - the shared log reader
        if c.agent != "interview" or c.n_messages != 2 or c.move not in MOVES or not c.question:
            continue
        digest = hashlib.sha1(c.user.encode("utf-8")).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        found.append(CheckPoint(
            id=digest[:10], interview_id=c.interview_id, ts=c.ts, human=pts.is_human(c.interview_id, prefixes),
            messages=[{"role": "system", "content": c.system}, {"role": "user", "content": c.user}],
            logged_move=c.move, parsed=pts.parse_context(c.user.removesuffix(TAIL))))
    return judge.spread(found, count)  # type: ignore[arg-type]  # uses only human / interview_id / ts
