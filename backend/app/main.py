import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import auth, banks, candidates, health, interviews, tickets
from app.common.idempotency import IdempotencyMiddleware
from app.common.log_setup import InterviewContextMiddleware, configure_logging
from app.config import settings
from app.databases.clickhouse import close_clickhouse, init_clickhouse
from app.databases.minio_client import init_minio
from app.databases.session import init_db

# One JSON log format for every VoxHire service (app/common/log_setup.py).
configure_logging("backend")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    # Object storage is optional in dev — boot even if MinIO is unreachable so
    # the rest of the API still works (recording upload will 503 until it's up).
    try:
        init_minio()
    except Exception as exc:  # noqa: BLE001
        logger.warning("MinIO unavailable, recordings disabled: %s", exc)
    # ClickHouse holds system/runtime/timing logs; also optional in dev.
    try:
        init_clickhouse()
    except Exception as exc:  # noqa: BLE001
        logger.warning("ClickHouse unavailable, system logs disabled: %s", exc)
    yield
    close_clickhouse()


app = FastAPI(
    title="VoxHire Backend API",
    description=(
        "Backend for the VoxHire agentic interview platform. Generates "
        "interview links from a CV + JD, hosts LiveKit interview rooms, and "
        "produces evaluation reports."
    ),
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

# Innermost: a resent mutation (X-Event-Id) is applied once (SOW-08); the
# replayed answer still goes through the log context and CORS below.
app.add_middleware(IdempotencyMiddleware)
app.add_middleware(InterviewContextMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router, prefix=settings.api_prefix)
app.include_router(auth.router, prefix=settings.api_prefix)
app.include_router(interviews.router, prefix=settings.api_prefix)
app.include_router(candidates.router, prefix=settings.api_prefix)
app.include_router(banks.router, prefix=settings.api_prefix)
app.include_router(tickets.router, prefix=settings.api_prefix)


@app.get("/", include_in_schema=False)
async def root() -> dict:
    return {
        "service": settings.app_name,
        "docs": "/docs",
        "health": f"{settings.api_prefix}/health",
    }


@app.get("/health", include_in_schema=False)
async def health_root() -> dict:
    # Top-level liveness probe for container platforms and compose healthchecks.
    # Intentionally dependency-free — deeper checks live at {api_prefix}/health.
    return {"status": "ok", "service": settings.app_name}


def run() -> None:
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.app_env == "development",
    )


if __name__ == "__main__":
    run()
