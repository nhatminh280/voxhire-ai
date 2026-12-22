"""The whole-turn STT request: ONE prompted ogg/opus upload to the session STT's OpenAI-compatible endpoint, no retry.

Replaces the dual (two wav requests, prompted + plain, the slower one awaited) on the whole-turn path: measured 20/11,
only that fits LiveKit's ~0.95 s wait often enough (see ``turn_audio``). The dual's guard now runs at the commit
against LiveKit's own segment words (``voice/agent.py``), so no second request is needed for it. One
``openai.AsyncClient`` per session keeps its connection alive between turns, like the plugin's.
"""
import httpx
import openai
from livekit.agents import LanguageCode

from app.config import Settings
from app.infra.stt import elevenlabs_on, stt_endpoint
from app.infra.stt.elevenlabs import ElevenLabsTurnClient

# the plugin's per-request timeout with APIConnectOptions(max_retry=0): 30 s overall, connect 10 s
_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class WholeTurnClient:
    """``transcribe(ogg)`` -> the words; errors are raised as the openai SDK's (a 429 carries ``status_code``)."""

    def __init__(self, *, base_url: str, api_key: str, model: str, language: str,
                 http_client: httpx.AsyncClient | None = None) -> None:
        self.model = model
        self.language = LanguageCode(language).language if language else ""
        self._prompt: str | None = None
        self._client = openai.AsyncClient(
            max_retries=0,  # a retry would land after the turn was delivered: useless, one more request
            api_key=api_key,
            base_url=base_url,
            http_client=http_client or httpx.AsyncClient(
                timeout=httpx.Timeout(connect=15.0, read=5.0, write=5.0, pool=5.0),
                follow_redirects=True,
                limits=httpx.Limits(max_connections=50, max_keepalive_connections=50, keepalive_expiry=120),
            ),
        )

    def set_prompt(self, text: str | None) -> None:
        """The vocabulary prompt for the next requests (``None`` or blank: none). A request already sent keeps its own."""
        self._prompt = (text or "").strip() or None

    async def transcribe(self, ogg: bytes) -> str:
        resp = await self._client.audio.transcriptions.create(
            file=("turn.ogg", ogg, "audio/ogg"),
            model=self.model,
            language=self.language or openai.omit,
            prompt=self._prompt or openai.omit,
            response_format="json",
            timeout=_TIMEOUT,
        )
        return resp.text

    async def aclose(self) -> None:
        await self._client.close()


def build_whole_turn_client(settings: Settings, language: str | None) -> "WholeTurnClient | ElevenLabsTurnClient":
    """The whole-turn client of a session: the same endpoint, key, model and language as its segment STT (Scribe when
    it is the session's primary; a failed turn already falls back to the segment words)."""
    if elevenlabs_on(settings, language):
        return ElevenLabsTurnClient(api_key=settings.elevenlabs_api_key, language="vi", model=settings.elevenlabs_stt_model)
    endpoint = stt_endpoint(settings, language)
    return WholeTurnClient(base_url=endpoint.base_url, api_key=endpoint.api_key, model=endpoint.model,
                           language=endpoint.language)
