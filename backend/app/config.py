"""THE single place that reads environment variables.

Rule: no other module calls os.environ / os.getenv. Everything is loaded once here at
import time into a frozen Settings object; other modules use `from . import config` and read
`config.X` (module-level aliases of `settings`). Docker compose feeds the values from the root .env.
"""
import os
from dataclasses import dataclass, fields


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    # core
    DATABASE_URL: str = _env("DATABASE_URL", "postgresql+psycopg://voxhire:voxhire@postgres:5432/voxhire")
    JWT_SECRET: str = _env("JWT_SECRET", "dev-secret-change-me")
    PUBLIC_URL: str = _env("PUBLIC_URL", "http://localhost:5180").rstrip("/")
    TZ_DISPLAY: str = _env("TZ_DISPLAY", "Asia/Ho_Chi_Minh")
    # the one HR account (SOW-02 §2.1), created on start-up if missing
    HR_EMAIL: str = _env("HR_EMAIL", "hr@voxhire.local")
    HR_PASSWORD: str = _env("HR_PASSWORD", "voxhire123")
    HR_NAME: str = _env("HR_NAME", "VoxHire HR")
    # services
    CODE_RUNNER_URL: str = _env("CODE_RUNNER_URL", "http://code-runner:8080")
    SMTP_HOST: str = _env("SMTP_HOST", "mailpit")
    SMTP_PORT: int = int(_env("SMTP_PORT", "1025"))
    # A real mail server (the home server: Gmail): login when SMTP_USER is set; SMTP_SECURITY starttls | ssl | none,
    # empty = by port (465 ssl, 587 starttls, else none — mailpit's 1025 is plain)
    SMTP_USER: str = _env("SMTP_USER", "")
    SMTP_PASSWORD: str = _env("SMTP_PASSWORD", "")
    SMTP_SECURITY: str = _env("SMTP_SECURITY", "").strip().lower()
    MAIL_FROM: str = _env("MAIL_FROM", "VoxHire HR <hr@voxhire.local>")
    COMPANY_NAME: str = _env("COMPANY_NAME", "VoxHire")
    # LiveKit (calls of Phase 2 human mode / Phase 3)
    LIVEKIT_URL: str = _env("LIVEKIT_URL", "")
    LIVEKIT_API_KEY: str = _env("LIVEKIT_API_KEY", "")
    LIVEKIT_API_SECRET: str = _env("LIVEKIT_API_SECRET", "")
    # LLM: OpenAI-compatible /chat/completions; empty base URL = deterministic mock
    LLM_BASE_URL: str = _env("LLM_BASE_URL", "")
    LLM_API_KEY: str = _env("LLM_API_KEY", "")
    LLM_MODEL: str = _env("LLM_MODEL", "")
    # AI bridge (ai-services /api/v1/bridge/*: follow-ups and the screening grade). Off unless BOTH are set.
    AI_SERVICES_URL: str = _env("AI_SERVICES_URL", "")
    AI_BRIDGE_KEY: str = _env("AI_BRIDGE_KEY", "")
    # Phase 2 AI-led by voice through the Orchestrator v2 + the LiveKit worker (#15/#16). Off unless VOICE_SCREENING=1 AND
    # every value below (and LiveKit) is set; off = the browser Web Speech flow.
    VOICE_SCREENING: bool = _env("VOICE_SCREENING", "0") == "1"
    ORCHESTRATOR_URL: str = _env("ORCHESTRATOR_URL", "")
    ORCH_KEY_BACKEND: str = _env("ORCH_KEY_BACKEND", "")
    BACKEND_WEBHOOK_KEY: str = _env("BACKEND_WEBHOOK_KEY", "")  # the Orchestrator signs its webhooks with it
    AGENT_NAME: str = _env("AGENT_NAME", "")  # the voice worker's LiveKit agent_name (explicit dispatch)
    # Phase 2 (screening) is proctored like Phase 1/3 (browser detectors, server video check, the worker's marks): SOW Q2
    # changed on 29/11 (#28). 0 = Phase 2 is never proctored, as before. services.proctored() is the one reader.
    P2_PROCTORING: bool = _env("P2_PROCTORING", "1") == "1"
    # 1 = a mailed link asks for a one-time code sent to the same address before it opens anything (entry_code.py)
    LINK_OTP: bool = _env("LINK_OTP", "0") == "1"
    # storage + bank
    MEDIA_DIR: str = _env("MEDIA_DIR", "/data/media")
    # recordings in an S3-compatible bucket (Backblaze B2, Cloudflare R2, MinIO): the browser uploads and HR's player
    # downloads straight from it (media_store.py). Off unless the endpoint, bucket and both keys are set.
    MEDIA_S3_ENDPOINT: str = _env("MEDIA_S3_ENDPOINT", "")  # B2: https://s3.<region>.backblazeb2.com
    MEDIA_S3_BUCKET: str = _env("MEDIA_S3_BUCKET", "")
    MEDIA_S3_ACCESS_KEY: str = _env("MEDIA_S3_ACCESS_KEY", "")
    MEDIA_S3_SECRET_KEY: str = _env("MEDIA_S3_SECRET_KEY", "")
    MEDIA_S3_REGION: str = _env("MEDIA_S3_REGION", "auto")  # B2: the endpoint's region (us-west-004…); R2: auto
    BANK_DIR: str = _env("BANK_DIR", "/app/data/bank")
    BANK_SYNC_ON_STARTUP: bool = _env("BANK_SYNC_ON_STARTUP", "1") == "1"
    # policy
    MAX_INTERVIEWERS: int = min(int(_env("MAX_INTERVIEWERS_PER_SESSION", "4")), 6)
    MAX_OBSERVERS: int = 2
    RETENTION_DAYS: int = int(_env("RETENTION_DAYS", "90"))
    SWEEP_SECONDS: int = int(_env("SWEEP_SECONDS", "30"))
    # lock_session refuses a db session with pending or already flushed changes instead of only logging it (the tests
    # turn it on; STRICT_LOCKS=1 in .env does it in dev): such a change is written before the locks, out of the one
    # lock order (SESSION_LOCK)
    STRICT_LOCKS: bool = _env("STRICT_LOCKS", "") == "1"


settings = Settings()
globals().update({f.name: getattr(settings, f.name) for f in fields(Settings)})


def voice_screening() -> bool:
    """Phase 2 AI-led runs by voice through the Orchestrator (all settings present and the switch on)."""
    g = globals()  # the module-level aliases, so tests can monkeypatch them
    return all(g[k] for k in ("VOICE_SCREENING", "ORCHESTRATOR_URL", "ORCH_KEY_BACKEND", "BACKEND_WEBHOOK_KEY", "AGENT_NAME",
                              "LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"))


def voice_screening_languages() -> set[str]:
    """Case languages that may use voice screening (VOICE_SCREENING_LANGUAGES, comma-separated; default vi,en)."""
    raw = _env("VOICE_SCREENING_LANGUAGES", "") or "vi,en"
    return {p.strip().lower() for p in raw.split(",") if p.strip()}


# HR_PASSWORD only seeds the account once (ensure_hr), so the env value says nothing about the
# password in use: the startup guard checks the stored hash against these instead.
DEFAULT_HR_PASSWORDS = ("voxhire123", "change-me")


def unsafe_public_defaults() -> list[str]:
    """Names of the secrets still at a shipped default while PUBLIC_URL is https (a real deploy)."""
    g = globals()  # module-level aliases, so tests can monkeypatch them
    if not g["PUBLIC_URL"].startswith("https://"):
        return []
    defaults = {"JWT_SECRET": ("dev-secret-change-me", "change-me")}
    return [name for name, bad in defaults.items() if g[name] in bad]


def public() -> dict:
    """Runtime values the browser may know (served by GET /api/config)."""
    return {"company": settings.COMPANY_NAME, "max_interviewers": settings.MAX_INTERVIEWERS,
            "retention_days": settings.RETENTION_DAYS, "livekit": bool(settings.LIVEKIT_URL)}
