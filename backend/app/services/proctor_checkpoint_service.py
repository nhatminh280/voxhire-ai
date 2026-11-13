"""Store and read silent-proctoring checkpoints (B14)."""

from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.proctor_checkpoint import ProctorCheckpoint
from app.schemas.interview import ProctorCheckpointIn


async def upsert(
    session: AsyncSession,
    interview_id: UUID,
    checkpoints: list[ProctorCheckpointIn],
) -> int:
    """Upsert checkpoints by ``(interview_id, checkpoint_id)``. No commit.

    The same id sent again overwrites ``kind`` / ``start_*`` and, when the
    new copy is at least as far along (``n_signals``), the ``note``. Two
    requests can arrive out of order, so ``end_ts``, ``end_s`` and
    ``n_signals`` only ever grow: a late, older copy never shrinks a
    checkpoint. Returns how many checkpoints the request carried.
    """
    table = ProctorCheckpoint.__table__
    # One lock order for every request: two pushes with the same ids never deadlock.
    for cp in sorted(checkpoints, key=lambda c: c.checkpoint_id):
        stmt = insert(table).values(
            interview_id=interview_id,
            checkpoint_id=cp.checkpoint_id,
            kind=cp.kind,
            start_ts=cp.start_ts,
            end_ts=cp.end_ts,
            start_s=cp.start_s,
            end_s=cp.end_s,
            n_signals=cp.n_signals,
            note=cp.note,
        )
        new = stmt.excluded
        stmt = stmt.on_conflict_do_update(
            index_elements=["interview_id", "checkpoint_id"],
            set_={
                "kind": new.kind,
                "start_ts": new.start_ts,
                "start_s": new.start_s,
                # Keep the note that matches the larger signal count.
                "note": case(
                    (new.n_signals >= table.c.n_signals, new.note),
                    else_=table.c.note,
                ),
                "end_ts": func.greatest(table.c.end_ts, new.end_ts),
                "end_s": func.greatest(table.c.end_s, new.end_s),
                "n_signals": func.greatest(table.c.n_signals, new.n_signals),
                "updated_at": func.now(),
            },
        )
        await session.execute(stmt)
    return len(checkpoints)


async def list_for_interview(
    session: AsyncSession, interview_id: UUID
) -> list[ProctorCheckpoint]:
    """All checkpoints of one interview, ordered by ``start_s``."""
    result = await session.execute(
        select(ProctorCheckpoint)
        .where(ProctorCheckpoint.interview_id == interview_id)
        .order_by(ProctorCheckpoint.start_s, ProctorCheckpoint.checkpoint_id)
    )
    return list(result.scalars().all())
