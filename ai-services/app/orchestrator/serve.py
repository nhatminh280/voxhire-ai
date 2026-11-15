"""HTTP server of the Orchestrator, following the API contract (hop-dong-api.md, sections 2-3).

``build_app`` wraps a ``SessionStore`` in FastAPI; ``main`` wires the real pieces from env vars.
Nothing is opened at import time. Errors: unknown session -> 404, bad body / bad or internal
event -> 422, a failure after an event was applied -> 500.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Body, FastAPI, HTTPException
from langgraph.checkpoint.base import BaseCheckpointSaver
from pydantic import BaseModel

from app.contracts import InterviewRequest
from app.orchestrator.config import TimingRules
from app.orchestrator.sessions import SessionStore, SessionView

if TYPE_CHECKING:  # runtime imports stay lazy (psycopg is only needed with a DSN)
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg_pool import ConnectionPool

logger = logging.getLogger(__name__)

GLUE_OFF_MESSAGE = "voxhire_detail chỉ nhận khi ORCHESTRATOR_VOXHIRE_GLUE=1"
_SCHEMA = "orchestrator"  # own schema in VoxHire's Postgres; backend tables stay untouched


class CreateBody(BaseModel):
    """``POST /sessions``: the contract body (``request``) or, with the glue on, a VoxHire detail."""

    interview_id: str
    request: dict[str, Any] | None = None
    voxhire_detail: dict[str, Any] | None = None
    default_level: Literal["intern", "junior", "mid", "senior"] = "junior"  # glue only: VoxHire has no level yet


class ResumeBody(BaseModel):
    by: Literal["system", "candidate", "hr"] = "system"


def build_app(store: SessionStore, *, glue: bool = False,
              on_shutdown: Callable[[], None] | None = None) -> FastAPI:
    """The contract endpoints over ``store``; ``on_shutdown`` (e.g. pool.close) runs at app shutdown."""

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        if on_shutdown is not None:
            await asyncio.to_thread(on_shutdown)

    app = FastAPI(title="Orchestrator", lifespan=lifespan)
    from app.log_setup import InterviewContextMiddleware
    app.add_middleware(InterviewContextMiddleware)  # /sessions/{id} -> interview_id on log lines
    app.state.store = store
    voxhire: Any = None  # the glue module, only with glue=True
    hooks: dict[str, Any] = {}
    if glue:
        from app.orchestrator.adapters import voxhire  # temporary glue: imported only here (K1-K4)
        hooks = {"follow_up": voxhire.follow_up, "action_filter": voxhire.action_filter}

    async def call(coro) -> SessionView:
        """Map store errors to HTTP codes (RuntimeError = event applied, then failed: not the caller's fault)."""
        try:
            return await coro
        except KeyError as exc:
            raise HTTPException(404, f"unknown session: {exc.args[0] if exc.args else ''}") from exc
        except ValueError as exc:  # includes pydantic's ValidationError
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            logger.error("Session event failed after it was applied: %s", exc, exc_info=exc)
            raise HTTPException(500, str(exc)) from exc

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "orchestrator"}

    @app.post("/sessions")
    async def create_session(body: CreateBody) -> SessionView:
        if (body.request is None) == (body.voxhire_detail is None):
            raise HTTPException(422, "send exactly one of 'request' or 'voxhire_detail'")

        async def create() -> SessionView:
            if body.voxhire_detail is not None:
                if not glue:
                    raise HTTPException(422, GLUE_OFF_MESSAGE)
                return await voxhire.create_from_detail(store, body.interview_id, body.voxhire_detail,
                                                        body.default_level)
            else:
                # scheduled_at is the server's: store.create overwrites it with the clock (#19).
                request = InterviewRequest(**{**body.request, "scheduled_at": 0})
            return await store.create(body.interview_id, request)

        return await call(create())

    @app.post("/sessions/{interview_id}/events")
    async def send_event(interview_id: str, event: dict[str, Any] = Body(...)) -> SessionView:
        return await call(store.send(interview_id, event, **hooks))

    @app.post("/sessions/{interview_id}/resume")
    async def resume_session(interview_id: str, body: ResumeBody | None = None) -> SessionView:
        """Leave ``paused`` (SOW-08): recovery, the candidate's "continue", or HR."""
        by = body.by if body else "system"
        return await call(store.send(interview_id, {"type": "resume", "by": by}, **hooks))

    @app.get("/sessions/{interview_id}")
    async def get_session(interview_id: str) -> SessionView:
        return await call(store.get(interview_id))

    return app


def postgres_checkpointer(dsn: str) -> tuple["PostgresSaver", "ConnectionPool"]:
    """Saver on Postgres in schema ``orchestrator``; returns it with its pool (close the pool at shutdown)."""
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    with psycopg.connect(dsn, autocommit=True) as conn:  # schema first: the pool's search_path needs it
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {_SCHEMA}")
    pool = ConnectionPool(
        dsn, open=True,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row,
                "options": f"-c search_path={_SCHEMA}"},
    )
    try:
        pool.wait(timeout=10)  # unreachable database: fail here, not at the first request
        saver = PostgresSaver(pool)
        saver.setup()
    except Exception:
        pool.close()
        raise
    return saver, pool


VOICE_QA_SILENCE_S = 30  # R6 (Claude chọn): thesis 20 s + slack, counted from the end of playout (agent_spoke)


def _server_config(env: Mapping[str, str]) -> tuple[str, int, str, bool, TimingRules]:
    """(host, port, dsn, glue, rules) from env; empty or blank values fall back to the defaults.

    ``rules`` is this server's timing: the thesis ``TimingRules`` with only ``qa_silence_s`` raised for voice."""
    def get(name: str, default: str = "") -> str:
        return env.get(name, "").strip() or default

    raw_silence = get("ORCHESTRATOR_QA_SILENCE_S", str(VOICE_QA_SILENCE_S))
    try:
        qa_silence_s = int(raw_silence)
        if qa_silence_s <= 0:
            raise ValueError
    except ValueError:
        raise ValueError(
            f"ORCHESTRATOR_QA_SILENCE_S must be a positive whole number of seconds, got {raw_silence!r}"
        ) from None
    return (get("ORCHESTRATOR_HOST", "0.0.0.0"), int(get("ORCHESTRATOR_PORT", "8002")),
            get("ORCHESTRATOR_DSN"), get("ORCHESTRATOR_VOXHIRE_GLUE") == "1",
            TimingRules(qa_silence_s=qa_silence_s))


def main() -> None:
    """Run the server; settings come from ORCHESTRATOR_* env vars (the DSN is never logged)."""
    import uvicorn
    from dotenv import load_dotenv

    from app.log_setup import configure_logging
    from app.orchestrator.adapters.live.session_ports import live_session_ports

    load_dotenv()  # DSN or LLM key may live in .env (git-ignored)
    configure_logging("orchestrator")
    host, port, dsn, glue, rules = _server_config(os.environ)
    on_shutdown: Callable[[], None] | None = None
    saver: BaseCheckpointSaver
    if dsn:
        saver, pool = postgres_checkpointer(dsn)
        on_shutdown = pool.close
    else:
        from langgraph.checkpoint.memory import MemorySaver
        logger.warning("ORCHESTRATOR_DSN is empty: sessions live in memory and are lost on restart")
        saver = MemorySaver()
    store = SessionStore(live_session_ports, saver, rules=rules)
    app = build_app(store, glue=glue, on_shutdown=on_shutdown)
    uvicorn.run(app, host=host, port=port, log_config=None)  # keep the JSON format


if __name__ == "__main__":
    main()
