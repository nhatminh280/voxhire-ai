"""Integrity events of a session — the read side (SOW-13 P7, §5.3).

The candidate's browser opens an event when a detector fires and closes it
when the condition clears (the `integrity` slice owns those writes). Reports,
the case overview and the duplicate-candidate lookup read them through here:

* ``summary`` — how often each thing happened (one row = one occurrence);
* ``events`` — the timeline, each event placed on the candidate's video part
  with ``seek_s`` = a few seconds before it started (P12);
* ``counts_by_case`` — per-case totals for "did this candidate cheat before".
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.integrity import IntegrityEvent

# A detector the browser could not run (reported once, so the report can say
# what was NOT checked) — not an occurrence.
UNSUPPORTED = "detection_unsupported"
# A jump link opens the video this long before the moment (B10: "−5 s").
LEAD_S = 5.0
# An event a little past a part's end still belongs to it (upload rounding).
_END_TOLERANCE_S = 2.0


async def summary(db: AsyncSession, session_id: uuid.UUID) -> dict:
    """``{total, counts: {kind: n}, unsupported: [what could not be checked]}``."""
    rows = (await db.execute(
        select(IntegrityEvent.kind, IntegrityEvent.detail)
        .where(IntegrityEvent.session_id == session_id)
    )).all()
    counts: dict[str, int] = {}
    unsupported: list[str] = []
    for kind, detail in rows:
        if kind == UNSUPPORTED:
            if detail and detail not in unsupported:
                unsupported.append(detail)
            continue
        counts[kind] = counts.get(kind, 0) + 1
    return {"total": sum(counts.values()), "counts": counts, "unsupported": unsupported}


async def counts_by_case(
    db: AsyncSession, interview_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, dict[str, int]]:
    """``{case id: {kind: n}}`` over every session of each case (B1 lookup)."""
    ids = list(interview_ids)
    if not ids:
        return {}
    rows = (await db.execute(
        select(IntegrityEvent.interview_id, IntegrityEvent.kind, func.count())
        .where(IntegrityEvent.interview_id.in_(ids), IntegrityEvent.kind != UNSUPPORTED)
        .group_by(IntegrityEvent.interview_id, IntegrityEvent.kind)
    )).all()
    out: dict[uuid.UUID, dict[str, int]] = {}
    for case_id, kind, n in rows:
        out.setdefault(case_id, {})[kind] = n
    return out


def place(started_at: float, parts: list[dict]) -> tuple[str | None, float | None]:
    """The candidate video part covering ``started_at`` and the seek offset in it.

    The latest video part that started at or before the moment and had not
    ended yet; ``(None, None)`` when no part covers it (not recorded).
    """
    best: dict | None = None
    for part in parts:
        start = part.get("started_at")
        if part.get("kind") != "video" or start is None or start > started_at:
            continue
        end = part.get("ended_at")
        if end is not None and started_at > end + _END_TOLERANCE_S:
            continue
        if best is None or start > best["started_at"]:
            best = part
    if best is None:
        return None, None
    return str(best["id"]), round(max(0.0, started_at - best["started_at"] - LEAD_S), 1)


async def events(
    db: AsyncSession,
    session_id: uuid.UUID,
    *,
    parts: list[dict] | None = None,
    presign: Callable[[str], str | None] | None = None,
) -> list[dict]:
    """The session's events in time order, placed on ``parts`` (see ``place``)."""
    rows = (await db.scalars(
        select(IntegrityEvent)
        .where(IntegrityEvent.session_id == session_id, IntegrityEvent.kind != UNSUPPORTED)
        .order_by(IntegrityEvent.started_at)
    )).all()
    out = []
    for ev in rows:
        recording_id, seek_s = place(ev.started_at, parts or [])
        frames = [
            {
                "key": f.get("key"),
                "offset_ms": f.get("offset_ms", 0),
                "url": presign(f["key"]) if presign and f.get("key") else None,
            }
            for f in (ev.frames or [])
        ]
        out.append({
            "id": str(ev.id),
            "kind": ev.kind,
            "severity": ev.severity,
            "detail": ev.detail,
            "started_at": ev.started_at,
            "ended_at": ev.ended_at,
            "duration_s": (
                round(ev.ended_at - ev.started_at, 1) if ev.ended_at is not None else None
            ),
            "recording_id": recording_id,
            "seek_s": seek_s,
            "frames": frames,
        })
    return out
