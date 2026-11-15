from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

import os

REPO_ROOT = Path(os.environ.get("VOXHIRE_REPO_ROOT", Path(__file__).resolve().parents[2]))
CONFIG_FILE = REPO_ROOT / "configs" / "backend-services.yml"


def _load_yaml_config() -> dict[str, Any]:
    if not CONFIG_FILE.exists():
        return {}
    with CONFIG_FILE.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if isinstance(data, dict) and isinstance(data.get("backend"), dict):
        return data["backend"]
    return data if isinstance(data, dict) else {}


class YamlConfigSource(PydanticBaseSettingsSource):
    """Lowest-priority settings source backed by backend-services.yml."""

    def __init__(self, settings_cls):
        super().__init__(settings_cls)
        self._data = _load_yaml_config()

    def get_field_value(self, field, field_name):
        return self._data.get(field_name), field_name, False

    def __call__(self) -> dict[str, Any]:
        return {k: v for k, v in self._data.items() if v is not None}


class Settings(BaseSettings):
    # Non-secret defaults from yaml; secrets from the repo-root .env.
    # Precedence: env > .env > yaml.

    model_config = SettingsConfigDict(
        env_file=str(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        env_prefix="",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Service ---
    app_name: str
    app_env: str
    api_prefix: str
    host: str
    port: int
    cors_origins: str

    # --- Database ---
    database_url: str = ""
    db_echo: bool = False

    # --- AI agents ---
    ai_service_url: str
    planning_endpoint: str
    planning_refine_endpoint: str = "/api/v1/planning/refine"
    assignment_endpoint: str
    coding_assistant_endpoint: str
    inspector_endpoint: str = "/api/v1/inspector/evaluate"
    hr_assist_endpoint: str = "/api/v1/hr-assist"  # transcribe / polish an HR live question
    # TTS pre-synthesis (task 3.14): ai-services speaks a line with the
    # worker's voice; the backend caches it in S3 before the session.
    tts_endpoint: str = "/api/v1/tts"
    tts_request_timeout: float = 60.0
    # One job's retry budget for a failing TTS server (SOW-08: ≤ 10').
    tts_presynth_budget_s: float = 600.0
    # Batch STT (task 3.15): answers whose live transcript was lost are
    # transcribed from the recording after the session.
    stt_ranges_endpoint: str = "/api/v1/stt/ranges"
    stt_batch_timeout: float = 600.0
    # Seekable recordings (SOW-13 P6): an uploaded part is remuxed by
    # ai-services (Cues + Duration, stream copy). Empty endpoint = off.
    media_remux_endpoint: str = "/api/v1/media/remux"
    media_remux_timeout: float = 600.0
    ai_request_timeout: float
    # The inspector runs a multi-turn tool loop on the LLM (each turn re-sends
    # the whole history) — a healthy run legitimately takes minutes, so it gets
    # its own budget wider than the global one.
    inspector_request_timeout: float = 360.0
    # Planning gets its own budget too: on the glm-api branch a full planning
    # brief legitimately runs ~250 s (slow forced-thinking LLM) — past the
    # 120 s global budget, which would silently degrade every slow-but-healthy
    # run to the mock plan. Wider than the ai-services-side bound so the
    # budget actually covers what it is sized for.
    planning_request_timeout: float = 360.0
    # Assignment /generate builds a multi-problem set one problem at a time
    # (one LLM turn each, retried once on bad JSON / duplicate / wrong type):
    # measured 60.6 s for a junior pair, so ≥ 122 s (2× that) is required and
    # a worst-case item can take 4 turns. A timeout silently falls back to the
    # one-problem mock, so the budget is generous (issue #5, D3).
    assignment_request_timeout: float = 180.0

    # --- AI Orchestrator (B2, issue #3) ---
    # Base URL of the Orchestrator service; empty = event forwarding OFF.
    orchestrator_url: str = ""
    # Language prefixes the voice worker routes to the Orchestrator — mirrors
    # ai-services `orchestrator_languages`; only those sessions get events.
    orchestrator_languages: list[str] = ["vi", "en"]
    # Background POST budget; a timeout never fails the original API.
    orchestrator_event_timeout: float = 5.0

    # --- LiveKit ---
    livekit_url: str = ""
    livekit_public_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""
    livekit_token_ttl: int = 14400
    livekit_agent_name: str = "interview-agent"

    # --- Frontend / scheduling / storage ---
    frontend_url: str
    schedule_offset_minutes: int
    storage_dir: str

    # --- Slot / concurrency ---
    max_concurrent_sessions: int = 3
    session_window_minutes: int = 18
    slot_open_buffer_minutes: int = 10

    # --- Question engine (P12) ---
    # Mirrors ai-services QUESTION_ENGINE_ENABLED (default false until one
    # verified real-GPU session). The backend only surfaces it so the HR
    # observer UI knows whether Skip is offered; flipping it changes nothing
    # here — the engine itself runs in the interview worker.
    question_engine_enabled: bool = False

    # --- HR voice (P14 tier 2) ---
    # Mirrors ai-services HR_VOICE_ENABLED (default false until one verified
    # real two-human session). When true the observer join token gains
    # MICROPHONE publish rights (voice only — still no data/camera) and the
    # HR observer UI offers a mic toggle; the sidecar transcription itself
    # runs in the interview worker.
    hr_voice_enabled: bool = False

    # --- Object storage (S3-compatible: RustFS in compose, any S3 in prod) ---
    minio_endpoint: str = "minio:9000"
    minio_public_endpoint: str = "localhost:9000"
    minio_access_key: str = ""
    minio_secret_key: str = ""
    minio_secure: bool = False
    minio_public_secure: bool = False
    minio_region: str = "us-east-1"
    minio_bucket_cvs: str = "cvs"
    minio_bucket_recordings: str = "recordings"
    minio_bucket_reports: str = "reports"
    recording_url_ttl: int = 604800

    # --- JWT auth (jwt_secret: env only) ---
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440  # 24 hours

    # --- Internal service auth ---
    # Shared secret between backend and ai-services for service-to-service calls.
    # Set INTERNAL_SERVICE_KEY in .env. Leave empty to disable service-key auth.
    internal_service_key: str = ""

    # --- ClickHouse ---
    clickhouse_host: str = "localhost"
    clickhouse_port: int = 8123
    clickhouse_user: str = "default"
    clickhouse_password: str = ""
    clickhouse_db: str = "voxhire_logs"
    clickhouse_secure: bool = False

    # --- Email: interview invites (best-effort, never fatal) ---
    # Empty smtp_host → invites are skipped and logged; everything else works.
    # smtp_password is a secret → env only, never in yaml.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = True  # STARTTLS on 587/25; port 465 is implicit TLS
    mail_from: str = ""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            YamlConfigSource(settings_cls),
            file_secret_settings,
        )

    @model_validator(mode="after")
    def _resolve_storage_dir(self) -> "Settings":
        path = Path(self.storage_dir)
        if not path.is_absolute():
            self.storage_dir = str(REPO_ROOT / path)
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        if self.cors_origins.strip() == "*":
            return ["*"]
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def planning_url(self) -> str:
        return f"{self.ai_service_url.rstrip('/')}{self.planning_endpoint}"

    @property
    def planning_refine_url(self) -> str:
        return f"{self.ai_service_url.rstrip('/')}{self.planning_refine_endpoint}"

    @property
    def assignment_url(self) -> str:
        return f"{self.ai_service_url.rstrip('/')}{self.assignment_endpoint}"

    @property
    def coding_assistant_url(self) -> str:
        return f"{self.ai_service_url.rstrip('/')}{self.coding_assistant_endpoint}"

    @property
    def inspector_url(self) -> str:
        return f"{self.ai_service_url.rstrip('/')}{self.inspector_endpoint}"

    @property
    def hr_assist_url(self) -> str:
        return f"{self.ai_service_url.rstrip('/')}{self.hr_assist_endpoint}"

    @property
    def stt_ranges_url(self) -> str:
        return f"{self.ai_service_url.rstrip('/')}{self.stt_ranges_endpoint}"

    @property
    def tts_url(self) -> str:
        return f"{self.ai_service_url.rstrip('/')}{self.tts_endpoint}"

    @property
    def media_remux_url(self) -> str:
        return f"{self.ai_service_url.rstrip('/')}{self.media_remux_endpoint}"


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
