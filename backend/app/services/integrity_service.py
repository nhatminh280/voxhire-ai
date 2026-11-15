"""Integrity events of a session (SOW-13 P7, §5.3).

The candidate's browser opens an event when a detector fires and closes it
when the condition clears (``record``, the write side). Reports, the case
overview and the duplicate-candidate lookup read them through here:

* ``summary`` — how often each thing happened (one row = one occurrence);
* ``events`` — the timeline, each event placed on the candidate's video part
  with ``seek_s`` = a few seconds before it started (P12);
* ``counts_by_case`` — per-case totals for "did this candidate cheat before".

Two kinds of rows are context, not occurrences, and are never counted: a
detector the browser could not run (``detection_unsupported``) and the
device inventory taken when proctoring starts (``device_change`` whose
detail starts with ``initial:``); ``summary`` lists both separately.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Iterable

from sqlalchemy import and_, func, not_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.integrity import IntegrityEvent

# A detector the browser could not run (reported once, so the report can say
# what was NOT checked) — not an occurrence.
UNSUPPORTED = "detection_unsupported"
# Camera / mic / speaker plugged in or out (P8). The first report of a page
# is the inventory ("initial: …"), context for the report.
DEVICE_CHANGE = "device_change"
INVENTORY_PREFIX = "initial:"
# A jump link opens the video this long before the moment (B10: "−5 s").
LEAD_S = 5.0
# An event a little past a part's end still belongs to it (upload rounding).
_END_TOLERANCE_S = 2.0
# Stored severities; the browser's "info" (a capability notice) is kept as low.
_SEVERITIES = frozenset({"low", "medium", "high"})
_MAX_DETAIL = 2000
# A browser time below this is epoch SECONDS (older clients), not ms:
# 1e11 ms is 1973, 1e11 s is year 5138.
_SECONDS_BELOW = 1e11
# A start further from the server clock than this is a broken browser clock
# (no client_now to correct it): the server's now is used instead.
_MAX_PAST_S = 12 * 3600.0
_MAX_FUTURE_S = 60.0


class EventConflict(Exception):
    """The event id is already used by another session."""


def is_inventory(kind: str, detail: str | None) -> bool:
    """Whether a row is the initial device inventory (context, not an occurrence)."""
    return kind == DEVICE_CHANGE and (detail or "").startswith(INVENTORY_PREFIX)


def to_ms(value: float | None) -> float | None:
    """A browser epoch time in milliseconds (epoch seconds from older clients are scaled)."""
    if value is None:
        return None
    return value * 1000.0 if value < _SECONDS_BELOW else value


def _start_s(started_ms: float | None, skew_ms: float, now_s: float) -> float:
    if started_ms is None:
        return now_s
    start = (started_ms + skew_ms) / 1000.0
    if start > now_s + _MAX_FUTURE_S or start < now_s - _MAX_PAST_S:
        return now_s
    return start


async def record(
    db: AsyncSession,
    *,
    case_id: uuid.UUID,
    session_id: uuid.UUID,
    kind: str,
    severity: str = "low",
    detail: str | None = None,
    event_id: uuid.UUID | None = None,
    ts: float | None = None,
    started_ts: float | None = None,
    ended_ts: float | None = None,
    client_now: float | None = None,
    now: float | None = None,
) -> tuple[IntegrityEvent, bool]:
    """Open or close one event (flushed, not committed): ``(row, opened)``.

    Browser times (epoch ms) move onto the server clock by the skew
    ``server now - client_now`` (0 without ``client_now``). An unknown
    ``event_id`` (or none) opens a row whose ``started_at`` is when the
    condition started (``started_ts``, else ``ts``, else now); ``ended_ts``
    may close it in the same call. A known id only closes it: ``ended_at``
    (never before the start) and, when given, the end report's ``detail``.

    Raises ``EventConflict`` when the id belongs to another session.
    """
    now_s = time.time() if now is None else now
    client_ms = to_ms(client_now)
    skew_ms = now_s * 1000.0 - client_ms if client_ms is not None else 0.0
    start_ms = to_ms(started_ts)
    if start_ms is None:
        start_ms = to_ms(ts)
    end_ms = to_ms(ended_ts)
    ended_at = (
        min((end_ms + skew_ms) / 1000.0, now_s + _MAX_FUTURE_S) if end_ms is not None else None
    )
    detail = detail[:_MAX_DETAIL] if detail else None

    row = await db.get(IntegrityEvent, event_id) if event_id is not None else None
    if row is not None:
        if row.session_id != session_id:
            raise EventConflict(str(event_id))
        if ended_at is not None:
            row.ended_at = max(ended_at, row.started_at)
            if detail:
                row.detail = detail
            await db.flush()
        return row, False

    started_at = _start_s(start_ms, skew_ms, now_s)
    row = IntegrityEvent(
        id=event_id or uuid.uuid4(),
        session_id=session_id,
        interview_id=case_id,
        kind=kind,
        severity=severity if severity in _SEVERITIES else "low",
        started_at=started_at,
        ended_at=max(ended_at, started_at) if ended_at is not None else None,
        detail=detail,
    )
    db.add(row)
    await db.flush()
    return row, True


async def summary(db: AsyncSession, session_id: uuid.UUID) -> dict:
    """``{total, counts: {kind: n}, unsupported: [what could not be checked], devices}``.

    ``devices`` is the device inventory the browser saw when proctoring
    started (text after ``initial:``), or None.
    """
    rows = (await db.execute(
        select(IntegrityEvent.kind, IntegrityEvent.detail)
        .where(IntegrityEvent.session_id == session_id)
        .order_by(IntegrityEvent.started_at)
    )).all()
    counts: dict[str, int] = {}
    unsupported: list[str] = []
    devices: str | None = None
    for kind, detail in rows:
        if kind == UNSUPPORTED:
            if detail and detail not in unsupported:
                unsupported.append(detail)
            continue
        if is_inventory(kind, detail):
            if devices is None:
                devices = detail[len(INVENTORY_PREFIX):].strip()
            continue
        counts[kind] = counts.get(kind, 0) + 1
    return {
        "total": sum(counts.values()),
        "counts": counts,
        "unsupported": unsupported,
        "devices": devices,
    }


def _occurrence():
    """SQL filter: rows that count (not a capability notice, not the inventory)."""
    inventory = and_(
        IntegrityEvent.kind == DEVICE_CHANGE,
        func.coalesce(IntegrityEvent.detail, "").like(f"{INVENTORY_PREFIX}%"),
    )
    return and_(IntegrityEvent.kind != UNSUPPORTED, not_(inventory))


async def counts_by_case(
    db: AsyncSession, interview_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, dict[str, int]]:
    """``{case id: {kind: n}}`` over every session of each case (B1 lookup)."""
    ids = list(interview_ids)
    if not ids:
        return {}
    rows = (await db.execute(
        select(IntegrityEvent.interview_id, IntegrityEvent.kind, func.count())
        .where(IntegrityEvent.interview_id.in_(ids), _occurrence())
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
        .where(IntegrityEvent.session_id == session_id, _occurrence())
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
