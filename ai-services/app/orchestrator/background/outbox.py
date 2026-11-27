"""Webhook outbox and dead-letter (spec 5.3): messages wait here until the sender delivers them to the BE.

Delivery is in order per session: ``due`` gives only the lowest-``seq`` pending row of each session, so a row that
waits for a retry holds back its own session and no other. A row that gave up moves to the dead-letter table and
the next ``seq`` of that session becomes due. Sent and dead rows stay (``high_water`` needs them); deleting old
ones is a later job; ``purge`` deletes every row of one session (its ``DELETE`` or its retention, plan đợt 3 Task 9).
``next_attempt_at`` and ``now`` are epoch seconds on the app's clock (never the database clock).
Inserting the same ``(session_id, seq)`` twice is a no-op, so the store may copy the same message again after a crash.
All methods are synchronous; callers use ``asyncio.to_thread``. Webhook bodies are plain JSON envelopes.
"""

from __future__ import annotations

import copy
import threading
from typing import TYPE_CHECKING, NamedTuple, Protocol

from app.orchestrator.store.jsonb import jsonb_dumps, jsonb_safe

if TYPE_CHECKING:
    from psycopg_pool import ConnectionPool

_SCHEMA = "orchestrator"
TO_DEAD_SQL = (
    f"WITH moved AS (DELETE FROM {_SCHEMA}.webhook_outbox WHERE session_id = %s AND seq = %s AND status = 'pending' "
    "RETURNING session_id, seq, event_id, type, body, attempts) "
    f"INSERT INTO {_SCHEMA}.webhook_dead (session_id, seq, event_id, type, body, reason, attempts, failed_at) "
    "SELECT session_id, seq, event_id, type, body, %s, attempts, %s FROM moved ON CONFLICT (session_id, seq) DO NOTHING"
)


class WebhookRow(NamedTuple):
    """One queued (or dead) webhook; ``body`` is the whole envelope that is sent."""

    session_id: str
    seq: int
    event_id: str
    type: str
    body: dict
    attempts: int = 0
    next_attempt_at: float = 0.0
    first_attempt_at: float | None = None


class Outbox(Protocol):
    """Pending webhooks and the dead-letter."""

    def enqueue(self, hooks: list[dict], now: float) -> int:
        """Add the hooks as pending; return how many were new. A ``(session_id, seq)`` already in the outbox
        (pending, sent) or in the dead-letter is skipped."""
        ...

    def high_water(self, session_id: str) -> int:
        """Highest ``seq`` in the outbox (any status) or the dead-letter; 0 when the session has none."""
        ...

    def due(self, now: float, limit: int = 100) -> list[WebhookRow]:
        """Per session only the pending row with the lowest ``seq``, and only when ``next_attempt_at <= now``;
        ascending by ``next_attempt_at``."""
        ...

    def mark_sent(self, session_id: str, seq: int, now: float) -> None: ...

    def mark_retry(
        self, session_id: str, seq: int, attempts: int, next_attempt_at: float, first_attempt_at: float
    ) -> None: ...

    def to_dead(self, session_id: str, seq: int, reason: str, now: float) -> None:
        """Move a pending row to the dead-letter and remove it from the outbox, as one step."""
        ...

    def dead(self, session_id: str) -> list[WebhookRow]:
        """The session's dead rows, ascending by ``seq``."""
        ...

    def pending_count(self) -> int: ...

    def purge(self, session_id: str) -> int:
        """Delete every row of the session, outbox (any status) and dead-letter; how many went. A sender still
        holding one of them finds it gone: its ``mark_*`` / ``to_dead`` calls do nothing."""
        ...


class MemoryOutbox:
    """In-process outbox (tests, dev without a DSN). Lost on restart."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[tuple[str, int], WebhookRow] = {}
        self._status: dict[tuple[str, int], str] = {}
        self._dead: dict[tuple[str, int], WebhookRow] = {}

    def enqueue(self, hooks: list[dict], now: float) -> int:
        added = 0
        with self._lock:
            for hook in hooks:
                key = (hook["session_id"], hook["seq"])
                if key in self._rows or key in self._dead:
                    continue
                self._rows[key] = WebhookRow(
                    hook["session_id"], hook["seq"], hook["event_id"], hook["type"], jsonb_safe(hook),
                    0, now, None)
                self._status[key] = "pending"
                added += 1
        return added

    def high_water(self, session_id: str) -> int:
        with self._lock:
            seqs = [s for (sid, s) in (*self._rows, *self._dead) if sid == session_id]
        return max(seqs, default=0)

    def due(self, now: float, limit: int = 100) -> list[WebhookRow]:
        with self._lock:
            lowest: dict[str, WebhookRow] = {}
            for key, row in self._rows.items():
                if self._status[key] != "pending":
                    continue
                best = lowest.get(row.session_id)
                if best is None or row.seq < best.seq:
                    lowest[row.session_id] = row
            rows = [r for r in lowest.values() if r.next_attempt_at <= now]
        rows.sort(key=lambda r: (r.next_attempt_at, r.session_id))
        return [r._replace(body=copy.deepcopy(r.body)) for r in rows[:limit]]

    def mark_sent(self, session_id: str, seq: int, now: float) -> None:
        with self._lock:
            if (session_id, seq) in self._rows:
                self._status[(session_id, seq)] = "sent"

    def mark_retry(
        self, session_id: str, seq: int, attempts: int, next_attempt_at: float, first_attempt_at: float
    ) -> None:
        key = (session_id, seq)
        with self._lock:
            row = self._rows.get(key)
            if row is not None and self._status[key] == "pending":
                self._rows[key] = row._replace(
                    attempts=attempts, next_attempt_at=next_attempt_at, first_attempt_at=first_attempt_at)

    def to_dead(self, session_id: str, seq: int, reason: str, now: float) -> None:
        key = (session_id, seq)
        with self._lock:
            row = self._rows.get(key)
            if row is None or self._status[key] != "pending":
                return
            self._dead[key] = row._replace(next_attempt_at=0.0, first_attempt_at=None)
            del self._rows[key]
            del self._status[key]

    def dead(self, session_id: str) -> list[WebhookRow]:
        with self._lock:
            rows = [r for r in self._dead.values() if r.session_id == session_id]
        return [r._replace(body=copy.deepcopy(r.body)) for r in sorted(rows, key=lambda r: r.seq)]

    def pending_count(self) -> int:
        with self._lock:
            return sum(1 for s in self._status.values() if s == "pending")

    def purge(self, session_id: str) -> int:
        with self._lock:
            keys = [k for k in (*self._rows, *self._dead) if k[0] == session_id]
            for key in keys:
                self._rows.pop(key, None)
                self._status.pop(key, None)
                self._dead.pop(key, None)
        return len(keys)


class PostgresOutbox:
    """Outbox in schema ``orchestrator``; ``pool`` comes from ``postgres_checkpointer`` (autocommit, dict rows)."""

    def __init__(self, pool: "ConnectionPool") -> None:
        self._pool = pool

    def setup(self) -> None:
        """Create the tables if missing; safe to call repeatedly."""
        with self._pool.connection() as conn:
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {_SCHEMA}")
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {_SCHEMA}.webhook_outbox ("
                "session_id text NOT NULL, seq integer NOT NULL, event_id text NOT NULL, type text NOT NULL, "
                "body jsonb NOT NULL, status text NOT NULL DEFAULT 'pending', attempts integer NOT NULL DEFAULT 0, "
                "next_attempt_at double precision NOT NULL, first_attempt_at double precision, "
                "created_at double precision NOT NULL, sent_at double precision, PRIMARY KEY (session_id, seq))"
            )
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS webhook_outbox_pending ON {_SCHEMA}.webhook_outbox (session_id, seq) "
                "WHERE status = 'pending'"
            )
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {_SCHEMA}.webhook_dead ("
                "session_id text NOT NULL, seq integer NOT NULL, event_id text NOT NULL, type text NOT NULL, "
                "body jsonb NOT NULL, reason text NOT NULL, attempts integer NOT NULL, "
                "failed_at double precision NOT NULL, PRIMARY KEY (session_id, seq))"
            )

    def enqueue(self, hooks: list[dict], now: float) -> int:
        added = 0
        with self._pool.connection() as conn, conn.transaction():
            for hook in hooks:
                cur = conn.execute(
                    f"INSERT INTO {_SCHEMA}.webhook_outbox "
                    "(session_id, seq, event_id, type, body, next_attempt_at, created_at) "
                    "SELECT %s, %s, %s, %s, %s::jsonb, %s, %s WHERE NOT EXISTS "
                    f"(SELECT 1 FROM {_SCHEMA}.webhook_dead WHERE session_id = %s AND seq = %s) "
                    "ON CONFLICT (session_id, seq) DO NOTHING",
                    (hook["session_id"], hook["seq"], hook["event_id"], hook["type"], jsonb_dumps(hook), now, now,
                     hook["session_id"], hook["seq"]),
                )
                added += cur.rowcount
        return added

    def high_water(self, session_id: str) -> int:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT GREATEST("
                f"(SELECT COALESCE(MAX(seq), 0) FROM {_SCHEMA}.webhook_outbox WHERE session_id = %s), "
                f"(SELECT COALESCE(MAX(seq), 0) FROM {_SCHEMA}.webhook_dead WHERE session_id = %s)) AS hw",
                (session_id, session_id),
            ).fetchone()
        return int(row["hw"])

    def due(self, now: float, limit: int = 100) -> list[WebhookRow]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM ("
                "SELECT DISTINCT ON (session_id) session_id, seq, event_id, type, body, attempts, "
                "next_attempt_at, first_attempt_at "
                f"FROM {_SCHEMA}.webhook_outbox WHERE status = 'pending' ORDER BY session_id, seq"
                ") AS lowest WHERE next_attempt_at <= %s ORDER BY next_attempt_at, session_id LIMIT %s",
                (now, limit),
            ).fetchall()
        return [_row(r) for r in rows]

    def mark_sent(self, session_id: str, seq: int, now: float) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                f"UPDATE {_SCHEMA}.webhook_outbox SET status = 'sent', sent_at = %s WHERE session_id = %s AND seq = %s",
                (now, session_id, seq),
            )

    def mark_retry(
        self, session_id: str, seq: int, attempts: int, next_attempt_at: float, first_attempt_at: float
    ) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                f"UPDATE {_SCHEMA}.webhook_outbox SET attempts = %s, next_attempt_at = %s, first_attempt_at = %s "
                "WHERE session_id = %s AND seq = %s AND status = 'pending'",
                (attempts, next_attempt_at, first_attempt_at, session_id, seq),
            )

    def to_dead(self, session_id: str, seq: int, reason: str, now: float) -> None:
        # One statement: the DELETE locks the pending row first, so a ``purge`` of the session waits for it and then
        # sees (and deletes) the dead row, or finds the row gone first and nothing is moved.
        with self._pool.connection() as conn:
            conn.execute(TO_DEAD_SQL, (session_id, seq, reason, now))

    def dead(self, session_id: str) -> list[WebhookRow]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT session_id, seq, event_id, type, body, attempts, 0.0 AS next_attempt_at, "
                f"NULL::double precision AS first_attempt_at FROM {_SCHEMA}.webhook_dead "
                "WHERE session_id = %s ORDER BY seq",
                (session_id,),
            ).fetchall()
        return [_row(r) for r in rows]

    def pending_count(self) -> int:
        with self._pool.connection() as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS n FROM {_SCHEMA}.webhook_outbox WHERE status = 'pending'"
            ).fetchone()
        return int(row["n"])

    def purge(self, session_id: str) -> int:
        rows = 0
        with self._pool.connection() as conn, conn.transaction():
            for table in ("webhook_outbox", "webhook_dead"):
                rows += conn.execute(f"DELETE FROM {_SCHEMA}.{table} WHERE session_id = %s", (session_id,)).rowcount
        return rows


def _row(r: dict) -> WebhookRow:
    return WebhookRow(r["session_id"], r["seq"], r["event_id"], r["type"], r["body"], r["attempts"],
                      r["next_attempt_at"], r["first_attempt_at"])
