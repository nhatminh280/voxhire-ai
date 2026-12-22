import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

_REPO_ROOT = Path(os.environ.get("VOXHIRE_REPO_ROOT", Path(__file__).resolve().parents[2]))
_CONFIG_FILE = _REPO_ROOT / "configs" / "ai-services.yml"
_DOTENV_SECRET_FIELDS = {
    "openai_api_key",
    "livekit_api_key",
    "livekit_api_secret",
    "stt_api_key",
    "stt_vi_api_key",
    "stt_fallback_api_key",
    "stt_vi_fallback_api_key",
    "assemblyai_api_key",
    "elevenlabs_api_key",
    "kokoro_api_key",
    "tts_vi_api_key",
    "internal_service_key",
    "orch_key_worker",
    "ai_bridge_key",
    "tracing_secret_key",
}


def _load_yaml_config() -> dict[str, Any]:
    if not _CONFIG_FILE.exists():
        return {}
    with _CONFIG_FILE.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        return {}
    # Merge interview-agent section into ai-services section.
    # ai-services values take priority over interview-agent defaults.
    merged: dict[str, Any] = {}
    if isinstance(data.get("interview-agent"), dict):
        merged.update(data["interview-agent"])
    if isinstance(data.get("ai-services"), dict):
        merged.update(data["ai-services"])
    return merged


class YamlConfigSource(PydanticBaseSettingsSource):
    """Lowest-priority non-secret defaults from ai-services.yml."""

    def __init__(self, settings_cls):
        super().__init__(settings_cls)
        self._data = _load_yaml_config()

    def get_field_value(self, field, field_name):
        return self._data.get(field_name), field_name, False

    def __call__(self) -> dict[str, Any]:
        return {k: v for k, v in self._data.items() if v is not None}


class DotenvSecretsSource(PydanticBaseSettingsSource):
    """Read only API keys/secrets from repo-root .env."""

    def __init__(self, settings_cls, source: PydanticBaseSettingsSource):
        super().__init__(settings_cls)
        self._source = source

    def get_field_value(self, field, field_name):
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        data = self._source()
        return {k: v for k, v in data.items() if k in _DOTENV_SECRET_FIELDS}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        env_prefix="",
        case_sensitive=False,
        extra="ignore",
    )

    # MCP server (Interview Agent tools)
    backend_url: str = "http://backend:8000"
    internal_service_key: str = Field("", repr=False)
    # Bridge for the team backend (/api/v1/bridge/*): the same value as the backend's AI_BRIDGE_KEY. Empty: 503.
    ai_bridge_key: str = Field("", repr=False)
    mcp_host: str = "0.0.0.0"
    mcp_port: int = 8001

    # Planning Agent — OpenAI-compatible provider. Non-secret defaults live in
    # configs/ai-services.yml. Secrets (OPENAI_API_KEY) go in repo-root .env.
    openai_api_key: str = Field("", repr=False)
    openai_base_url: str = ""
    # LLM provider seam (P2): which provider the single factory builds clients
    # from. vllm = pass-through of today's args; glm-api (P3) injects the GLM
    # gateway quirks; mock (P4) serves canned agent runners from
    # ai-services/mock/ and builds no LLM clients at all.
    llm_provider: str = "vllm"
    # Extra per-request kwargs handed to the active provider (e.g. glm-api
    # extra_body). The vllm provider ignores them (no extras); the glm-api
    # provider merges them over its own defaults, per top-level key.
    llm_request_extras: dict = {}
    planning_model: str = ""
    planning_temperature: float = 0.4
    planning_max_tokens: int = 8192
    planning_request_timeout: float = 40.0
    # Analyst (grounding) step — routed separately; empty → use planning_model.
    planning_analyst_model: str = ""
    planning_analyst_max_tokens: int = 1100

    # Assignment Agent — dedicated knobs (same provider as planning).
    # Defaults in configs/ai-services.yml.
    assignment_model: str = ""
    assignment_temperature: float = 0.4
    assignment_max_tokens: int = 8192
    coding_assistant_model: str = ""
    coding_assistant_temperature: float = 0.3
    coding_assistant_max_tokens: int = 2048

    # Inspector (Judge) Agent — scoring + report. Empty model → fallback
    # planning_model. Defaults in configs/ai-services.yml.
    inspector_model: str = ""
    inspector_temperature: float = 0.3
    inspector_max_tokens: int = 4096

    # Interview worker — LiveKit connection. Secrets in .env.
    livekit_url: str = ""
    livekit_api_key: str = Field("", repr=False)
    livekit_api_secret: str = Field("", repr=False)

    # Interview worker — LLM. Default in configs/ai-services.yml.
    openai_model: str = ""
    # Keep spoken turns paced while leaving enough room to finish a sentence.
    interview_temperature: float = 0.5
    interview_max_tokens: int = 1000

    # Interview worker — STT (English). Default URL/model in configs/ai-services.yml.
    # STT_API_KEY is env-only.
    stt_base_url: str = ""
    stt_api_key: str = Field("", repr=False)
    stt_model: str = ""

    # Interview worker — STT (Vietnamese). STT_VI_API_KEY is env-only; use
    # "local" for unauthenticated local servers. Defaults to a local Whisper
    # instance until a hosted Vietnamese model is provisioned.
    stt_vi_base_url: str = "http://localhost:9000/v1"
    stt_vi_api_key: str = Field("", repr=False)
    stt_vi_model: str = "whisper-1"

    # Interview worker — STT failover: when the STT above fails a segment (down, error, slower than 8 s), the same audio
    # goes here (e.g. the GPU Whisper first, Groq as failover). Empty base URL: no failover. Keys are env-only.
    stt_fallback_base_url: str = ""
    stt_fallback_api_key: str = Field("", repr=False)
    stt_fallback_model: str = ""
    stt_vi_fallback_base_url: str = ""
    stt_vi_fallback_api_key: str = Field("", repr=False)
    stt_vi_fallback_model: str = ""

    # Vietnamese STT provider: "elevenlabs" makes Scribe the primary (segments and whole turns), the Whisper endpoints
    # above its failover; empty keeps Whisper as before. ELEVENLABS_API_KEY is env-only; without it the provider is off.
    stt_vi_provider: Literal["", "elevenlabs"] = ""
    elevenlabs_api_key: str = Field("", repr=False)
    elevenlabs_stt_model: str = "scribe_v2"

    # Post-session report transcript: each candidate turn's audio is re-transcribed in the background with AssemblyAI
    # (batch). ASSEMBLYAI_API_KEY is env-only. Off by default; the live transcript is used when off or on failure.
    assemblyai_api_key: str = Field("", repr=False)
    stt_report_batch: bool = False
    # AssemblyAI transcript ids the worker could not delete before it stopped (one JSON line per id, ids only), deleted
    # by the next session's sweep; shared by the worker processes (fcntl lock). Empty: not kept (only counted).
    stt_report_pending_path: str = "logs/assemblyai-pending-delete.jsonl"

    # Interview worker — TTS (English kokoro-fastapi). URL/model/voice in
    # configs/ai-services.yml. KOKORO_API_KEY is env-only.
    tts_base_url: str = ""
    kokoro_api_key: str = Field("", repr=False)
    tts_model: str = ""
    tts_voice: str = ""
    tts_response_format: str = "wav"

    # Interview worker — Vietnamese TTS. TTS_VI_API_KEY is env-only.
    tts_vi_base_url: str = ""
    tts_vi_api_key: str = Field("", repr=False)
    tts_vi_model: str = ""
    tts_vi_voice: str = ""
    # Applies to the gTTS engine: it voices <en>...</en> spans.
    tts_vi_en_voice: bool = True
    # VieNeu is bilingual and reads plain text: same flag, for the primary engine.
    tts_vi_primary_en_voice: bool = False
    # When tts_vi_fallback_base_url is set, tts_vi_base_url is the primary (VieNeu)
    # and this is the gTTS fallback; empty keeps a single engine.
    tts_vi_fallback_base_url: str = ""
    tts_vi_fallback_model: str = "tts-1"
    tts_vi_fallback_voice: str = ""

    # Interview worker — MCP toolbox URL and session defaults
    mcp_sse_url: str = "http://localhost:8001/mcp/sse"
    agent_name: str = "interview-agent"
    language: str = "en"
    mock_plan_path: str = ""

    # ========== SESSION TIMING ==========
    # Duration & pacing configuration (defaults in configs/ai-services.yml).
    duration_minutes: int = 15
    grace_minutes: int = 3
    max_silence_end_min: int = 3
    dead_air_prompt_sec: int = 20
    wrap_soon_minutes: int = 3

    # ========== QUESTION ENGINE ==========
    # Strict per-question pacing (design doc F4). Kill switch first: the
    # engine stays off until a verified real session on the GPU server.
    # silence range 5-10s, reprompt once, babble = <2 alphanumeric words.
    question_engine_enabled: bool = False
    per_question_silence_sec: int = 7
    question_reprompt_max: int = 1
    question_babble_min_words: int = 2

    # ========== HR VOICE (tier 2, P14) ==========
    # HR observer speaks in the room: a sidecar STT stream transcribes the
    # observer's mic into the transcript as role "hr" (never into the agent
    # pipeline — that stays candidate-only via the pinned room input). Kill
    # switch like QUESTION_ENGINE_ENABLED: off until a verified real
    # two-human session flips it everywhere at once.
    hr_voice_enabled: bool = False

    # ========== VOICE/DETECTION ==========
    # Voice activity detection and turn-taking (defaults in configs/ai-services.yml).
    silence_threshold_ms: int = 1500
    barge_in: bool = False
    endpointing_mode: str = "turn-detection"

    # ========== PROCTORING ==========
    # Cheating detection settings (defaults in configs/ai-services.yml).
    # Silent proctoring: the four settings below no longer change behaviour (the worker neither speaks, mutes
    # nor ends the interview on a signal; it records HR checkpoints). They stay so team configs that set them
    # keep loading.
    proctoring_cooldown_seconds: int = 15  # no effect (was: seconds between spoken reminders)
    proctoring_max_violations: int = 5  # no effect (was: episodes before the interview ended)
    proctoring_allow_interruptions: bool = False  # no effect (was: candidate could cut a reminder)
    proctoring_tab_return_events: bool = False  # no effect (was: the browser sends tab_return, issue #9)
    # other_voice sensor: marks speech on the candidate's mic that is not the candidate (silent, v2 only). The model
    # file comes from the image build (scripts/fetch_voice_model.py); empty or missing path means the sensor is off.
    proctor_voice_check: bool = True
    proctor_voice_model: str = ""
    # Server-side video review of proctored phases: directory with the MediaPipe model files from the image build
    # (scripts/fetch_vision_models.py). Empty or missing files mean the check is off ("not checked").
    proctor_vision_model_dir: str = ""
    # The team backend's media volume as ai-services sees it (read-only mount); `parts[].path` of the bridge route is
    # relative to it. Empty: the route answers 503.
    proctor_media_root: str = ""

    # ========== ORCHESTRATOR ==========
    # Voice worker -> AI Orchestrator (defaults in configs/ai-services.yml).
    orchestrator_url: str = "http://localhost:8002"
    orchestrator_languages: list[str] = ["vi"]  # language prefixes routed to the Orchestrator
    orchestrator_default_level: str = "junior"
    orchestrator_max_failures: int = 3
    orchestrator_unreachable_s: int = 60
    orchestrator_fallback_legacy: bool = True
    # Contract the worker speaks to the Orchestrator: "" / "v1" = the old one (no headers, no event_id), "v2" = the
    # v2 contract (needs ORCH_KEY_WORKER). Set it in the process env; ORCH_KEY_WORKER is read from .env like other keys.
    orchestrator_contract: Literal["", "v1", "v2"] = ""
    orch_key_worker: str = Field("", repr=False)
    # (Claude chọn) S3: 0,4 s bỏ "Có" (~0,3 s) và làm khoảng ngừng chịu được còn ~1,1 s; 0,25 s theo quyết định 3 (04/11)
    orchestrator_vad_min_speech_s: float = 0.25
    # (Claude chọn 24/11) Quiet check: lời thì thầm mà Silero bỏ sót (không mở đoạn VAD) được tìm bằng năng lượng, nghe lại
    # đúng một lần qua STT (verbose_json) và đưa đi như một lượt khi đủ chắc chắn (``QuietCheck``, ``QuietTranscriber``).
    orchestrator_quiet_check: bool = True
    # Dev only, empty = off (Claude chọn 20/11): save each STT segment (wav) + its result in this dir to replay offline
    # (``ProbedSTT``). Holds the speakers' voices and words: never set it for real candidates.
    stt_audio_dump_dir: str = ""
    # (Claude chọn 20/11) Re-transcribe the candidate's whole turn while LiveKit waits for its end (``TurnTranscriber``,
    # vocabulary prompt there only); used only when already done, never waited for. False: segments only, no prompt
    stt_whole_turn: bool = True
    # Bật từ Task 12 (cổng live qua 13/11, người dùng duyệt "lớp 1 + lớp 2, không lớp 3"): sửa lỗi ASR (thuật ngữ tiếng Anh)
    # trong lời ứng viên tiếng Việt. Buổi tiếng Anh không bị ảnh hưởng (chỉ dựng bộ sửa khi language == "vi")
    asr_fix_enabled: bool = True
    # Bật từ Task 12: lớp 1, prompt từ vựng cho Groq và chặn câu hỏng. Từ 20/11 chỉ cho bản cả lượt (stt_whole_turn): một
    # yêu cầu có prompt, chặn so với chữ các mẩu lúc chốt lượt; mẩu theo VAD không có prompt. Chỉ có tác dụng khi
    # asr_fix_enabled bật và buổi là tiếng Việt
    asr_fix_whisper_prompt: Literal["off", "list", "natural"] = "natural"
    # (Claude chọn) lớp 3: LLM nhỏ đề xuất thay thế từ ngữ cảnh. Tắt khi model rỗng (không dựng corrector); chọn model bằng
    # evaluation/asr_fix/llm_bench.py. Khoá mặc định là khoá Groq đã có (STT_VI_API_KEY, Task 0), nên base_url mặc định là Groq.
    asr_fix_llm_model: str = ""
    asr_fix_llm_base_url: str = "https://api.groq.com/openai/v1"
    asr_fix_llm_api_key_env: str = "STT_VI_API_KEY"  # tên biến môi trường, không phải khoá
    asr_fix_llm_json_mode: Literal["schema", "object"] = "object"
    asr_fix_llm_timeout_s: float = 0.8  # thiết kế: p95 < 0,8 s; quá hạn thì giữ kết quả lớp 2
    asr_fix_llm_price_in_per_m: float = 1.0  # trần USD / 1M token tới khi đo xong
    asr_fix_llm_price_out_per_m: float = 1.0
    asr_fix_llm_budget_usd: float = 0.05  # mỗi buổi
    asr_fix_llm_extra_body: dict[str, Any] = {}  # tham số riêng của model (vd. reasoning_effort); bench in giá trị cần đặt
    asr_fix_vi_fixes: bool = False  # cho lớp 3 sửa cả chữ Việt (chỉ bật khi bench cho thấy WER giảm ≥ 0,5 điểm)

    # Monitoring — OpenTelemetry export to Arize Phoenix UI (local)
    otel_enabled: bool = False                            # turn tracing on/off
    otel_otlp_endpoint: str = "http://localhost:6006/v1/traces"  # Phoenix OTLP HTTP
    otel_console: bool = False                            # in span ra console (debug)
    otel_sensitive: bool = True   # also log prompt/response content (dev only)

    # Tracing of the AI layer to Langfuse over OTLP (app/tracing.py). Off by default; prompts and answers appear in a
    # trace only when the LLM call log keeps them too (LLM_CONFIG log_content).
    tracing_enabled: bool = False
    tracing_endpoint: str = "http://localhost:3000/api/public/otel/v1/traces"
    tracing_public_key: str = Field("", repr=False)
    tracing_secret_key: str = Field("", repr=False)

    @field_validator("orchestrator_languages")
    @classmethod
    def _validate_orchestrator_languages(cls, value: list[str]) -> list[str]:
        # Only the v1 dispatch reads this list, and its glue carries no session
        # language: an "en" entry would start a silent Vietnamese-default v1
        # session for an English case, so it stays a loud startup error (v2
        # sessions ignore the list and follow the session language).
        bad = [lang for lang in value if not str(lang).lower().startswith("vi")]
        if bad:
            raise ValueError(
                "orchestrator_languages may only list Vietnamese tags "
                f"(the Orchestrator speaks Vietnamese only), got {bad!r}"
            )
        return value

    @field_validator("llm_provider")
    @classmethod
    def _validate_llm_provider(cls, value: str) -> str:
        allowed = ("vllm", "glm-api", "mock")
        if value not in allowed:
            raise ValueError(
                f"llm_provider must be one of {allowed}, got {value!r}"
            )
        return value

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
            DotenvSecretsSource(settings_cls, dotenv_settings),
            YamlConfigSource(settings_cls),
            file_secret_settings,
        )


settings = Settings()
