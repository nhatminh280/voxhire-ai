"""In-domain transcript buffer.

Records interview turns in order and supports incremental flushing so the
worker can stream turns to the backend (via the append_transcript_turn MCP
tool) and recover idempotently from retries or crashes.
"""

from dataclasses import dataclass

# "hr" (P14 tier 2): the HR observer's spoken turns, transcribed by the
# worker's sidecar STT stream — heard in the room, never fed to the engine.
_VALID_ROLES = {"agent", "candidate", "hr"}
# Turn kinds tagged by the question engine (P10b): which side of a paced
# question a turn belongs to. None = untagged legacy / non-engine turn.
_VALID_KINDS = {"ask", "reprompt", "skip", "answer", "followup"}
# Who issued a skip (P12): the engine's silence auto-skip or the HR observer.
_VALID_BY = {"engine", "hr"}


@dataclass(frozen=True)
class Turn:
    role: str
    content: str
    ts: float
    phase_id: str | None = None
    question_id: str | None = None
    kind: str | None = None
    by: str | None = None


class TranscriptLog:
    def __init__(self) -> None:
        self._turns: list[Turn] = []
        self._flushed = 0

    def append(
        self,
        role: str,
        content: str,
        ts: float,
        *,
        phase_id: str | None = None,
        question_id: str | None = None,
        kind: str | None = None,
        by: str | None = None,
    ) -> Turn:
        if role not in _VALID_ROLES:
            raise ValueError(
                f"role must be one of {sorted(_VALID_ROLES)}, got {role!r}"
            )
        if kind is not None and kind not in _VALID_KINDS:
            raise ValueError(
                f"kind must be one of {sorted(_VALID_KINDS)} or None, got {kind!r}"
            )
        if by is not None and by not in _VALID_BY:
            raise ValueError(
                f"by must be one of {sorted(_VALID_BY)} or None, got {by!r}"
            )
        turn = Turn(
            role=role,
            content=content,
            ts=ts,
            phase_id=phase_id,
            question_id=question_id,
            kind=kind,
            by=by,
        )
        self._turns.append(turn)
        return turn

    def turns(self) -> list[Turn]:
        return list(self._turns)

    def pending(self) -> list[Turn]:
        """Turns appended but not yet confirmed flushed to the backend."""
        return self._turns[self._flushed:]

    def mark_flushed(self, count: int) -> None:
        """Mark the next ``count`` pending turns as successfully flushed."""
        self._flushed = min(self._flushed + count, len(self._turns))
