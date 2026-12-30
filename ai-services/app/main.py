"""
AI Services entrypoint — serves the FastAPI (REST) bridge for the backend.

Port 8001:
  /api/v1/bridge/*       ← REST, called by the backend (follow-ups, grading, suggestions, proctoring)
"""

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.bridge_router import close_analyze_pool, router as bridge_router
from app.config import settings
from app.orchestrator.config import check_code_review_env
from app.observability import setup_observability

# Enable OpenTelemetry → Phoenix (no-op when OTEL_ENABLED=false). Called before
# any agent is created so every LLM/tool call is traced.
setup_observability()

@asynccontextmanager
async def lifespan(_: FastAPI):
    """At start, refuse a bad ``ORCH_CODE_REVIEW`` / ``ORCH_CODE_REVIEW_BUDGET_S`` (``/bridge/code-review`` reads them),
    as the Orchestrator does; on shutdown stop the proctor-analyze worker process so the stop does not wait for it."""
    check_code_review_env(os.environ)
    yield
    close_analyze_pool()


app = FastAPI(
    lifespan=lifespan,
    title="VoxHire AI Services",
    description="The backend's AI bridge (REST)",
    version="0.1.0",
)

# REST endpoints for the backend
app.include_router(bridge_router)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "service": "ai-services"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host=settings.mcp_host,
        port=settings.mcp_port,
        reload=True,
    )
