"""Registry of open sessions (read by the sweeper), of replies by ``event_id`` (read by ``send``) and of finished ones.

Deviation from spec §2 (F17): replies live in ``orchestrator.event_replies``, not in the checkpoint.
Spec §3.6: a row of ``open_sessions`` is dropped when the session completes or is canceled.
``finished_sessions`` (v2, plan đợt 3 Task 9) remembers when a session reached ``completed`` / ``canceled`` / ``failed``,
so the retention sweep can find it after its open row is gone; ``purge`` removes every row of one session.
``next_due_at`` is epoch seconds on the app's clock, compared with the caller's ``now`` (never the database clock).
All methods are synchronous; callers use ``asyncio.to_thread``.
"""

from __future__ import annotations

import copy
import threading
import time
from typing import TYPE_CHECKING, NamedTuple, Protocol

from app.orchestrator.store.jsonb import jsonb_dumps, jsonb_safe

if TYPE_CHECKING:
    from psycopg_pool import ConnectionPool

_SCHEMA = "orchestrator"


class OpenRow(NamedTuple):
    """One open session. ``session_type`` is None for v1 sessions."""

    session_id: str
    state: str
    next_due_at: float | None
    session_type: str | None = None


class Registry(Protocol):
    """Open sessions and stored replies."""

    def upsert_open(
        self, session_id: str, state: str, next_due_at: float | None, session_type: str | None = None
    ) -> None: ...

    def drop_open(self, session_id: str) -> None: ...

    def due(self, now: float) -> list[str]:
        """Ids with ``next_due_at <= now``, ascending by ``next_due_at``."""
        ...

    def open_rows(self) -> list[OpenRow]: ...

    def save_reply(self, session_id: str, event_id: str, reply: dict) -> None:
        """Store the reply; storing again for the same (session, event) overwrites."""
        ...

    def get_reply(self, session_id: str, event_id: str) -> dict | None: ...

    def mark_finished(self, session_id: str, state: str, at: float) -> None:
        """Remember that the session finished in ``state`` at ``at``. Again with the same state: the first time stays
        (a later call does not postpone its deletion); with another finished state it is a new finish."""
        ...

    def clear_finished(self, session_id: str) -> None:
        """Forget the mark (the session is not finished any more, e.g. HR rescored a failed one); no mark is fine."""
        ...

    def finished_before(self, cutoff: float, limit: int = 100) -> list[str]:
        """Ids marked finished at or before ``cutoff``, oldest first, at most ``limit``."""
        ...

    def purge(self, session_id: str) -> int:
        """Delete the session's open row, replies and finished mark; how many rows went (0: nothing was there)."""
        ...


class MemoryRegistry:
    """In-process registry (tests, dev without a DSN). Lost on restart."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: dict[str, OpenRow] = {}
        self._replies: dict[tuple[str, str], dict] = {}
        self._finished: dict[str, tuple[str, float]] = {}

    def upsert_open(
        self, session_id: str, state: str, next_due_at: float | None, session_type: str | None = None
    ) -> None:
        with self._lock:
            self._open[session_id] = OpenRow(session_id, state, next_due_at, session_type)

    def drop_open(self, session_id: str) -> None:
        with self._lock:
            self._open.pop(session_id, None)

    def due(self, now: float) -> list[str]:
        with self._lock:
            rows = [r for r in self._open.values() if r.next_due_at is not None and r.next_due_at <= now]
        return [r.session_id for r in sorted(rows, key=lambda r: (r.next_due_at, r.session_id))]

    def open_rows(self) -> list[OpenRow]:
        with self._lock:
            return list(self._open.values())

    def save_reply(self, session_id: str, event_id: str, reply: dict) -> None:
        with self._lock:
            self._replies[(session_id, event_id)] = jsonb_safe(reply)

    def get_reply(self, session_id: str, event_id: str) -> dict | None:
        with self._lock:
            reply = self._replies.get((session_id, event_id))
        return copy.deepcopy(reply) if reply is not None else None

    def mark_finished(self, session_id: str, state: str, at: float) -> None:
        with self._lock:
            known = self._finished.get(session_id)
            if known is None or known[0] != state:
                self._finished[session_id] = (state, at)

    def clear_finished(self, session_id: str) -> None:
        with self._lock:
            self._finished.pop(session_id, None)

    def finished_before(self, cutoff: float, limit: int = 100) -> list[str]:
        with self._lock:
            rows = [(at, sid) for sid, (_, at) in self._finished.items() if at <= cutoff]
        return [sid for _, sid in sorted(rows)[:max(limit, 0)]]

    def purge(self, session_id: str) -> int:
        with self._lock:
            rows = int(self._open.pop(session_id, None) is not None) + int(
                self._finished.pop(session_id, None) is not None)
            for key in [k for k in self._replies if k[0] == session_id]:
                del self._replies[key]
                rows += 1
        return rows


class PostgresRegistry:
    """Registry in schema ``orchestrator``; ``pool`` comes from ``postgres_checkpointer`` (autocommit, dict rows)."""

    def __init__(self, pool: "ConnectionPool") -> None:
        self._pool = pool

    def setup(self) -> None:
        """Create the tables if missing; safe to call repeatedly."""
        with self._pool.connection() as conn:
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {_SCHEMA}")
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {_SCHEMA}.open_sessions ("
                "session_id text PRIMARY KEY, state text NOT NULL, next_due_at double precision, "
                "session_type text, updated_at double precision NOT NULL)"
            )
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS open_sessions_due ON {_SCHEMA}.open_sessions (next_due_at) "
                "WHERE next_due_at IS NOT NULL"
            )
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {_SCHEMA}.event_replies ("
                "session_id text NOT NULL, event_id text NOT NULL, reply jsonb NOT NULL, "
                "created_at double precision NOT NULL, PRIMARY KEY (session_id, event_id))"
            )
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {_SCHEMA}.finished_sessions ("
                "session_id text PRIMARY KEY, state text NOT NULL, finished_at double precision NOT NULL)"
            )
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS finished_sessions_at ON {_SCHEMA}.finished_sessions (finished_at)"
            )

    def upsert_open(
        self, session_id: str, state: str, next_due_at: float | None, session_type: str | None = None
    ) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                f"INSERT INTO {_SCHEMA}.open_sessions (session_id, state, next_due_at, session_type, updated_at) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (session_id) DO UPDATE SET "
                "state = EXCLUDED.state, next_due_at = EXCLUDED.next_due_at, "
                "session_type = EXCLUDED.session_type, updated_at = EXCLUDED.updated_at",
                (session_id, state, next_due_at, session_type, time.time()),
            )

    def drop_open(self, session_id: str) -> None:
        with self._pool.connection() as conn:
            conn.execute(f"DELETE FROM {_SCHEMA}.open_sessions WHERE session_id = %s", (session_id,))

    def due(self, now: float) -> list[str]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"SELECT session_id FROM {_SCHEMA}.open_sessions "
                "WHERE next_due_at IS NOT NULL AND next_due_at <= %s ORDER BY next_due_at, session_id",
                (now,),
            ).fetchall()
        return [r["session_id"] for r in rows]

    def open_rows(self) -> list[OpenRow]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"SELECT session_id, state, next_due_at, session_type FROM {_SCHEMA}.open_sessions"
            ).fetchall()
        return [OpenRow(r["session_id"], r["state"], r["next_due_at"], r["session_type"]) for r in rows]

    def save_reply(self, session_id: str, event_id: str, reply: dict) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                f"INSERT INTO {_SCHEMA}.event_replies (session_id, event_id, reply, created_at) "
                "VALUES (%s, %s, %s::jsonb, %s) ON CONFLICT (session_id, event_id) DO UPDATE SET "
                "reply = EXCLUDED.reply, created_at = EXCLUDED.created_at",
                (session_id, event_id, jsonb_dumps(reply), time.time()),
            )

    def get_reply(self, session_id: str, event_id: str) -> dict | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                f"SELECT reply FROM {_SCHEMA}.event_replies WHERE session_id = %s AND event_id = %s",
                (session_id, event_id),
            ).fetchone()
        return row["reply"] if row else None

    def mark_finished(self, session_id: str, state: str, at: float) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                f"INSERT INTO {_SCHEMA}.finished_sessions (session_id, state, finished_at) VALUES (%s, %s, %s) "
                "ON CONFLICT (session_id) DO UPDATE SET state = EXCLUDED.state, finished_at = EXCLUDED.finished_at "
                "WHERE finished_sessions.state <> EXCLUDED.state",
                (session_id, state, at),
            )

    def clear_finished(self, session_id: str) -> None:
        with self._pool.connection() as conn:
            conn.execute(f"DELETE FROM {_SCHEMA}.finished_sessions WHERE session_id = %s", (session_id,))

    def finished_before(self, cutoff: float, limit: int = 100) -> list[str]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"SELECT session_id FROM {_SCHEMA}.finished_sessions WHERE finished_at <= %s "
                "ORDER BY finished_at, session_id LIMIT %s",
                (cutoff, max(limit, 0)),
            ).fetchall()
        return [r["session_id"] for r in rows]

    def purge(self, session_id: str) -> int:
        rows = 0
        with self._pool.connection() as conn, conn.transaction():
            for table in ("open_sessions", "event_replies", "finished_sessions"):
                rows += conn.execute(f"DELETE FROM {_SCHEMA}.{table} WHERE session_id = %s", (session_id,)).rowcount
        return rows
