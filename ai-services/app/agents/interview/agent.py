import json
import logging
import os

from livekit.agents import JobContext, WorkerOptions, cli

from app.agents.interview.log_redact import install_log_redaction
from app.agents.interview.v2.room_v2 import accept_job
from app.agents.interview.v2.worker_v2 import reject_job_without_session, reject_v2_job, run_v2_session
from app.agents.interview.voice.session import prewarm_voice_embedder
from app.config import settings

logger = logging.getLogger("interview-agent")


async def entrypoint(ctx: JobContext) -> None:
    install_log_redaction()  # LiveKit's records carry candidate words: lengths only (idempotent)
    metadata = json.loads(ctx.job.metadata) if ctx.job.metadata else {}
    if not metadata.get("session_id"):  # the v1 (interview_id) and console paths are gone
        reject_job_without_session(ctx)
        return
    if settings.orchestrator_contract == "v2":
        await run_v2_session(ctx, metadata)
    else:
        reject_v2_job(ctx, metadata)  # F9


def _bridge_livekit_env() -> None:
    """Expose LiveKit credentials to the LiveKit CLI.

    ``config.Settings`` loads the repo-root ``.env`` into our settings object,
    but the LiveKit CLI reads ``LIVEKIT_*`` straight from ``os.environ`` and does
    not load that file. Bridge the values across so a single ``.env`` stays the
    source of truth. ``console`` mode runs fully local (mic/speakers) and never
    dials the server, so fall back to dev placeholders to keep it zero-config.
    """
    os.environ.setdefault(
        "LIVEKIT_URL", settings.livekit_url or "ws://localhost:7880"
    )
    os.environ.setdefault(
        "LIVEKIT_API_KEY", settings.livekit_api_key or "devkey"
    )
    os.environ.setdefault(
        "LIVEKIT_API_SECRET", settings.livekit_api_secret or "devsecret"
    )


def _start_health_server() -> None:
    """Minimal HTTP server on PORT (default 8080) for container liveness probes.

    Container platforms commonly probe GET /health on $PORT before routing
    traffic or marking a service healthy. The LiveKit worker doesn't expose
    HTTP, so we spin up a tiny server in a daemon thread that stays alive for
    the worker's lifetime.
    """
    import http.server
    import json
    import threading

    from app.infra.stt import describe_stt
    from app.infra.tts import describe_tts

    port = int(os.environ.get("PORT", 8080))
    # issue #81: which STT / TTS engines and voices this worker uses, and the LiveKit agent name it takes jobs for
    health = json.dumps({
        "status": "ok",
        "service": "interview-agent",
        "agent_name": settings.agent_name,
        "stt": describe_stt(settings),
        "tts": describe_tts(settings),
    }, ensure_ascii=False).encode()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/health":
                body = health
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *_) -> None:  # suppress per-request stdout noise
            pass

    server = http.server.HTTPServer(("0.0.0.0", port), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info("health server listening on :%d", port)


def build_worker_options() -> WorkerOptions:
    """The worker's options; ``prewarm_fnc`` loads the other_voice model once per worker process (before any job)."""
    return WorkerOptions(
        entrypoint_fnc=entrypoint,
        request_fnc=accept_job,
        agent_name=settings.agent_name,
        prewarm_fnc=prewarm_voice_embedder,
        num_idle_processes=1,  # each idle process holds a full prewarmed runtime; one keeps the first join fast
    )


def _register_turn_detector_runner() -> None:
    """Import the turn-detector plugin in the main worker process, on the main thread.

    Importing it registers its inference runner, and the worker only starts its inference process (which serves
    ``MultilingualModel``) for runners registered before ``run_app``. It also registers the plugin, so on Linux
    (forkserver) the worker preloads it into the forkserver and every job process starts with it loaded; the RAM
    saving is ``num_idle_processes=1`` (``build_worker_options``), not a lazy import.
    """
    import livekit.plugins.turn_detector.multilingual  # noqa: F401


if __name__ == "__main__":
    _bridge_livekit_env()
    _start_health_server()
    _register_turn_detector_runner()
    cli.run_app(build_worker_options())
