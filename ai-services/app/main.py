"""
AI Services entrypoint — serves FastAPI (REST) and FastMCP (MCP/SSE) on one port.

Port 8001:
  /api/v1/planning/plan  ← REST, called by the backend to build an interview plan
  /mcp/*                 ← MCP/SSE, called by the Interview Agent (LLM) during an interview
"""

from fastapi import FastAPI

from app.api.assignment_router import router as assignment_router
from app.api.coding_assistant_router import router as coding_assistant_router
from app.api.hr_assist_router import router as hr_assist_router
from app.api.inspector_router import router as inspector_router
from app.api.media_router import router as media_router
from app.api.planning_router import router as planning_router
from app.api.report_router import router as report_router
from app.api.stt_router import router as stt_router
from app.api.tts_router import router as tts_router
from app.config import settings
from app.log_setup import InterviewContextMiddleware, configure_logging
from app.mcp.assignment_tools import mcp as assignment_mcp
from app.mcp.interview_tools import mcp
from app.observability import setup_observability

# One JSON log format for every VoxHire service (app/log_setup.py).
configure_logging("ai-services")

# Enable OpenTelemetry → Phoenix (no-op when OTEL_ENABLED=false). Called before
# any agent is created so every LLM/tool call is traced.
setup_observability()

app = FastAPI(
    title="VoxHire AI Services",
    description="Planning Agent (REST) + Interview Agent tools (MCP)",
    version="0.1.0",
)

app.add_middleware(InterviewContextMiddleware)

# REST endpoints cho backend
app.include_router(planning_router)
app.include_router(assignment_router)
app.include_router(coding_assistant_router)
app.include_router(inspector_router)
app.include_router(report_router)  # reports v2: /api/v1/reports/session, /rollup (SOW-13)
app.include_router(hr_assist_router)
app.include_router(tts_router)
app.include_router(stt_router)
app.include_router(media_router)

# MCP server mount — the Interview Agent uses the SSE transport at /mcp/sse.
# The child app is already mounted at /mcp, so keep FastMCP's internal mount
# path at root. Passing /mcp here makes the SSE message endpoint /mcp/mcp/messages.
app.mount("/mcp", mcp.sse_app(mount_path="/"))

# Assignment Agent MCP tools (enable/disable the in-machine coding assistant),
# mounted on a separate path so its SSE message endpoint stays /assignment-mcp/messages.
app.mount("/assignment-mcp", assignment_mcp.sse_app(mount_path="/"))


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
        log_config=None,  # keep configure_logging's JSON format
    )
