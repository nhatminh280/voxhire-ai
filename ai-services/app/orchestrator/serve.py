"""HTTP server of the Orchestrator, following the v2 API contract (hop-dong-api.md, sections 2-3).

``build_app`` wraps a ``SessionStore`` in FastAPI and mounts the routes of ``serve_v2`` (service keys,
``X-Contract-Version``); ``main`` wires the real pieces from env vars. Nothing is opened at import time.
Errors: unknown session -> 404, bad body / bad or internal event -> 422, a failure after an event was applied -> 500,
plus 400/401/403/409 (see ``serve_v2``). The v1 API (no keys, ``interview_id``) is gone.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from langgraph.checkpoint.base import BaseCheckpointSaver

from app.orchestrator.api.auth import ServiceKeys
from app.orchestrator.config import (SAVER_SHARDS, TimingRules, check_code_review_env, cv_analysis_enabled,
                                     evaluation_waits, grader_settings, job_settings, retention_days, saver_shards)
from app.orchestrator.api.errors import FAILED_AFTER_APPLY, safe_errors  # noqa: F401  (FAILED_AFTER_APPLY: re-exported)
from app.orchestrator.background.grading import GraderLoop, GradingQueue, MemoryGradingQueue, PostgresGradingQueue
from app.orchestrator.background.outbox import MemoryOutbox, Outbox, PostgresOutbox
from app.orchestrator.store.registry import MemoryRegistry, PostgresRegistry, Registry
from app.orchestrator.store.saver import ShardedSaver
from app.orchestrator.store.sessions import CvAnalyzer, SessionStore
from app.orchestrator.background.sweeper import log_failure_count
from app.orchestrator.background.webhook_sender import WebhookConfig, WebhookSender

if TYPE_CHECKING:  # runtime imports stay lazy (psycopg is only needed with a DSN)
    from psycopg_pool import ConnectionPool

logger = logging.getLogger(__name__)

_SCHEMA = "orchestrator"  # own schema in VoxHire's Postgres; backend tables stay untouched
SWEEP_S = 5.0  # C1 / X3 (spec 3.6): how often the server ticks the sessions that are due, worker or not
RETENTION_SWEEP_S = 3600.0  # spec 1: how often the sweeper looks for finished sessions older than ORCH_RETENTION_DAYS
DELIVER_S = 1.0  # spec 5.3: the longest the webhook sender waits before it looks at the outbox (a copy wakes it sooner)


async def _sweeper(store: SessionStore, sweep_s: float | None = None, retention_s: float | None = None,
                   clock: Callable[[], float] = time.monotonic) -> None:
    """C1 / X3: read the open rows (``reopen``), then tick what is due every ``sweep_s`` until cancelled; about every
    ``retention_s`` (first round included) it also deletes the finished sessions past their retention (``clock``: the
    sweeper's own, apart from the store's). The periods default to ``SWEEP_S`` / ``RETENTION_SWEEP_S``, read when it starts.

    ``reopen`` seeds the repair sets and the room watches, so it is tried again every round until it works once
    (T10): one failure at startup must not leave a restarted session without a watch or its webhooks uncopied.
    A failing step is logged (class name only) and the loop goes on; INFO only when a round did something."""
    sweep_s = SWEEP_S if sweep_s is None else sweep_s
    retention_s = RETENTION_SWEEP_S if retention_s is None else retention_s
    opened = False
    failures = 0
    next_retention = float("-inf")
    while True:
        if not opened:
            try:
                reopened = await store.reopen()
                opened = True
                if reopened:
                    logger.info("sweep: %d open session(s) at startup", reopened)
            except Exception as exc:  # tried again next round; the ticks below still run for what is known
                failures += 1
                if log_failure_count(failures):
                    logger.error("sweep: reading the open sessions failed (%s), %d in a row", type(exc).__name__,
                                 failures)
        await asyncio.sleep(sweep_s)
        try:
            result = await store.sweep_due()
            if result.ticked or result.worker_lost:
                logger.info("sweep: ticked %d session(s), worker lost in %d", result.ticked, result.worker_lost)
        except Exception as exc:
            logger.error("sweep failed (%s)", type(exc).__name__)
        if clock() >= next_retention:
            next_retention = clock() + retention_s  # a failing round is tried again in an hour, not every round
            try:
                await store.sweep_retention()
            except Exception as exc:
                logger.error("retention sweep failed (%s)", type(exc).__name__)


async def _deliverer(sender: WebhookSender, store: SessionStore) -> None:
    """Send the due webhooks until cancelled: wait for ``store.webhook_wake`` (at most ``DELIVER_S``), then run
    ``deliver_once`` again and again while a pass sent or dead-lettered something (F20), then wait again.

    A failing pass is logged (class name only) and the loop goes on; the wait keeps it from spinning."""
    wake = store.webhook_wake = asyncio.Event()  # fresh at every start: an Event binds to the loop that runs it
    while True:
        try:
            await asyncio.wait_for(wake.wait(), DELIVER_S)
        except asyncio.TimeoutError:
            pass
        wake.clear()
        try:
            while True:
                result = await sender.deliver_once()
                if not (result.sent or result.dead):
                    break
        except Exception as exc:
            logger.error("webhook delivery failed (%s)", type(exc).__name__)


def build_app(store: SessionStore, *, keys: ServiceKeys, asr_log_route: bool = False,
              on_shutdown: Callable[[], None] | None = None, sweep: bool = True,
              sender: WebhookSender | None = None, grader: GraderLoop | None = None) -> FastAPI:
    """The v2 endpoints (``serve_v2``) over ``store``; ``on_shutdown`` (e.g. pool.close) runs at app shutdown.

    ``sweep`` runs the background sweeper (C1): it ticks the sessions that are due although no worker is left to tick
    them. Cancelled at shutdown, before ``on_shutdown``. ``sender`` runs the webhook delivery loop (``_deliverer``)
    the same way; without it webhooks are queued and not sent. ``grader`` runs the grading loop (``GraderLoop``)
    the same way; without it grading jobs wait in ``store.grading``. At shutdown, after the loops and before
    ``on_shutdown``, the grader hands its running jobs back to the queue, and the store's AI-turn jobs
    (``store.jobs``) are cancelled; both thread pools are stopped.

    ``keys`` are the two service keys the routes authenticate with. ``asr_log_route`` registers the dev-only
    ``GET /sessions/{id}/asr-log`` (raw candidate text: off by default)."""

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        tasks = [asyncio.create_task(_sweeper(store))] if sweep else []
        if sender is not None:
            tasks.append(asyncio.create_task(_deliverer(sender, store)))
        if grader is not None:
            tasks.append(asyncio.create_task(grader.run()))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if grader is not None:
                await grader.close()  # its running jobs go back to the queue, for the next process
            try:
                await store.jobs.close()  # a job still out stays pending in its ctx
            finally:
                await store.close_cv()  # a CV analysis still out is dropped; its session just has no plan
        if on_shutdown is not None:
            await asyncio.to_thread(on_shutdown)

    # No interactive docs: the schema is for the callers' team, not for whoever finds the port.
    app = FastAPI(title="Orchestrator", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        body_field = getattr(request.scope.get("route"), "body_field", None)  # the model the route validates
        root = getattr(getattr(body_field, "field_info", None), "annotation", None)
        return JSONResponse({"detail": safe_errors(exc, root)}, status_code=422)  # never the ``input``

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "orchestrator"}

    from app.orchestrator.api.serve_v2 import add_v2_routes
    add_v2_routes(app, store, keys, asr_log_route=asr_log_route)
    return app


def postgres_checkpointer(dsn: str, shards: int = SAVER_SHARDS) -> tuple[BaseCheckpointSaver, "ConnectionPool"]:
    """Saver on Postgres in schema ``orchestrator``; returns it with its pool (close the pool at shutdown).

    ``shards`` (``ORCH_SAVER_SHARDS``) ``PostgresSaver``s share the pool, each with its own lock, a session's calls on
    one of them (``ShardedSaver``): one saver's lock would make every session's checkpoint I/O wait in one line. The pool holds at least one connection per shard (4 at least, the library's default); with one
    shard it is the plain ``PostgresSaver``."""
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    with psycopg.connect(dsn, autocommit=True) as conn:  # schema first: the pool's search_path needs it
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {_SCHEMA}")
    pool = ConnectionPool(
        dsn, open=True, min_size=4, max_size=max(4, shards),
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row,
                "options": f"-c search_path={_SCHEMA}"},
    )
    try:
        pool.wait(timeout=10)  # unreachable database: fail here, not at the first request
        savers = [PostgresSaver(pool) for _ in range(shards)]
        savers[0].setup()  # one set of tables for all of them
    except Exception:
        pool.close()
        raise
    return (savers[0] if shards == 1 else ShardedSaver(savers)), pool


VOICE_QA_SILENCE_S = 30  # R6: thesis 20 s + slack, counted from the end of playout (agent_spoke)


def _server_config(env: Mapping[str, str]) -> tuple[str, int, str, TimingRules]:
    """(host, port, dsn, rules) from env; empty or blank values fall back to the defaults.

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
            get("ORCHESTRATOR_DSN"), TimingRules(qa_silence_s=qa_silence_s))


def _asr_log_route(env: Mapping[str, str]) -> bool:
    """Dev-only asr-log route: on only when ORCHESTRATOR_ASR_LOG_ROUTE is exactly ``1`` (kept out of
    ``_server_config`` so its pinned tuple stays as is)."""
    return env.get("ORCHESTRATOR_ASR_LOG_ROUTE", "").strip() == "1"


def _contract_config(env: Mapping[str, str]) -> ServiceKeys:
    """The service keys from env, after checking ``ORCHESTRATOR_CONTRACT``: unset or empty means v2, and v2 is the only
    value (``v1`` is gone: ``ValueError``). ``ORCH_KEY_BACKEND`` and ``ORCH_KEY_WORKER`` must both be non-empty and
    different after ``strip()``, else ``ValueError``. The messages name the variables only, never a value."""
    raw = env.get("ORCHESTRATOR_CONTRACT", "").strip()
    if raw not in ("", "v2"):
        raise ValueError("ORCHESTRATOR_CONTRACT must be unset or 'v2' (the v1 API was removed)")
    backend = env.get("ORCH_KEY_BACKEND", "").strip()
    worker = env.get("ORCH_KEY_WORKER", "").strip()
    for name, key in (("ORCH_KEY_BACKEND", backend), ("ORCH_KEY_WORKER", worker)):
        if not key:
            raise ValueError(f"{name} must be set")
    if backend == worker:
        raise ValueError("ORCH_KEY_BACKEND and ORCH_KEY_WORKER must be different")
    return ServiceKeys(backend=backend, worker=worker)


def _webhook_config(env: Mapping[str, str]) -> WebhookConfig | None:
    """Where the webhooks go, from ``BACKEND_WEBHOOK_URL`` / ``BACKEND_WEBHOOK_KEY`` (spec 5.3).

    No URL means ``None``: webhooks are queued and not sent. A URL with no key (blank after ``strip()``) is a
    ``ValueError`` that names the variable only, never a value."""
    url = env.get("BACKEND_WEBHOOK_URL", "").strip()
    if not url:
        return None
    key = env.get("BACKEND_WEBHOOK_KEY", "").strip()
    if not key:
        raise ValueError("BACKEND_WEBHOOK_KEY must be set when BACKEND_WEBHOOK_URL is")
    return WebhookConfig(url=url, key=key)


def _cv_analyzer_for(env: Mapping[str, str]) -> CvAnalyzer | None:
    """The CV analyzer the store gets: the live one while ``ORCH_CV_ANALYSIS`` is on (the default), else ``None``.
    A bad flag value is a ``ValueError`` (``main`` calls this before it opens any connection, so the server refuses
    to start)."""
    from app.orchestrator.adapters.live.cv_analysis import make_cv_analyzer

    return make_cv_analyzer() if cv_analysis_enabled(env) else None


def main() -> None:
    """Run the server; settings come from ORCHESTRATOR_* env vars (the DSN is never logged)."""
    import uvicorn
    from dotenv import load_dotenv

    from app.orchestrator.adapters.live.inspector import inspector_for_grading
    from app.orchestrator.adapters.live.session_ports import live_session_ports

    load_dotenv()  # DSN or LLM key may live in .env (git-ignored)
    logging.basicConfig(level=logging.INFO)
    for name in ("httpx", "httpcore"):  # they log "POST <url>" at INFO; the webhook URL must not reach the logs
        logging.getLogger(name).setLevel(logging.WARNING)
    host, port, dsn, rules = _server_config(os.environ)
    keys = _contract_config(os.environ)  # a contract other than v2, or a missing / equal key: refuse to start
    jobs = job_settings(os.environ)  # ORCH_LLM_WORKERS / ORCH_REPLY_WAIT_S; a bad value: refuse to start
    cv_analyzer = _cv_analyzer_for(os.environ)  # ORCH_CV_ANALYSIS; a bad value: refuse too
    check_code_review_env(os.environ)  # ORCH_CODE_REVIEW / _BUDGET_S (read again at each OA); a bad value: refuse too
    rules = evaluation_waits(os.environ, rules)  # ORCH_EVIDENCE_WAIT_S / ORCH_JUDGE_WAIT_S; a bad value: refuse too
    grading = grader_settings(os.environ)  # GRADER_*; a bad value: refuse too
    retention = retention_days(os.environ)  # ORCH_RETENTION_DAYS; a bad value: refuse too
    shards = saver_shards(os.environ)  # ORCH_SAVER_SHARDS; a bad value: refuse too
    webhook_config = _webhook_config(os.environ)  # a URL without a key: refuse too
    on_shutdown: Callable[[], None] | None = None
    saver: BaseCheckpointSaver
    registry: Registry
    outbox: Outbox
    queue: GradingQueue
    if dsn:
        saver, pool = postgres_checkpointer(dsn, shards)
        on_shutdown = pool.close
        registry = PostgresRegistry(pool)
        registry.setup()
        outbox = PostgresOutbox(pool)
        outbox.setup()
        queue = PostgresGradingQueue(pool, lease_s=grading.lease_s)
        queue.setup()
    else:
        from langgraph.checkpoint.memory import MemorySaver
        logging.warning("ORCHESTRATOR_DSN is empty: sessions live in memory and are lost on restart")
        saver = MemorySaver()
        registry = MemoryRegistry()
        outbox = MemoryOutbox()
        queue = MemoryGradingQueue(lease_s=grading.lease_s)
    sender: WebhookSender | None = None
    if webhook_config is None:
        logging.warning("BACKEND_WEBHOOK_URL is empty: webhooks are queued, not sent")
    else:
        sender = WebhookSender(outbox, webhook_config)
    store = SessionStore(live_session_ports, saver, rules=rules, registry=registry, outbox=outbox, jobs=jobs,
                         grading=queue, retention_days=retention,
                         cv_analyzer=cv_analyzer)
    # The Inspector is made per job, so each grading has its own budget
    grader = GraderLoop(queue, store, inspector_for_grading(lambda: store.ports_factory()), grading)
    app = build_app(store, keys=keys, asr_log_route=_asr_log_route(os.environ), on_shutdown=on_shutdown,
                    sender=sender, grader=grader)
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
