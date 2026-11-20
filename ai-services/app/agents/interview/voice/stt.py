"""ASR builders of the Orchestrator voice session: the fixer, the whole-turn STT (dual prompt), the vocabulary hook."""
import logging

from app.agents.interview.voice.turn_stt import TurnTranscriber
from app.asr_fix.dual_stt import DEFAULT_SILENCE_THRESHOLD_S, DualPromptSTT
from app.asr_fix.fixer import AsrFixer
from app.asr_fix.llm_fix import LlmCorrector, build_llm_client
from app.asr_fix.prompt import build_whisper_prompt
from app.config import settings
from app.infra.stt import build_stt

logger = logging.getLogger("interview-agent")


def _build_asr_fixer(language: str | None) -> AsrFixer | None:
    """The ASR fixer of a session: only with the flag on and a Vietnamese session (same test as ``build_stt``,
    where ``"vi-VN"`` does not get the Vietnamese STT either). Layer 3 (a small LLM) joins only when ``asr_fix_llm_model`` is set."""
    if not settings.asr_fix_enabled or (language or "").strip().lower() != "vi":
        return None
    client = build_llm_client(settings)  # layer 3: None unless asr_fix_llm_model is set
    if client is None:
        return AsrFixer()
    return AsrFixer(corrector=LlmCorrector(client, vi_fixes=settings.asr_fix_vi_fixes),
                    llm_timeout_s=settings.asr_fix_llm_timeout_s)


def _build_dual_stt(language: str | None, fixer: AsrFixer | None,
                    silence_threshold_s: float = DEFAULT_SILENCE_THRESHOLD_S) -> DualPromptSTT | None:
    """Layer 1: an STT as two Groq requests per call (plain + vocabulary prompt), since 20/11 for the whole turn only.
    Only with a fixer (flag on, Vietnamese) and a prompt style other than "off"; otherwise None (a plain STT).
    ``silence_threshold_s``: the session's end-of-turn silence, which sets how long the dual waits for its slower request."""
    if fixer is None or settings.asr_fix_whisper_prompt == "off":
        return None
    return DualPromptSTT(build_stt(settings, language), build_stt(settings, language),
                         silence_threshold_s=silence_threshold_s)


def _build_turn_stt(language: str | None, fixer: AsrFixer | None,
                    silence_threshold_s: float = DEFAULT_SILENCE_THRESHOLD_S) -> TurnTranscriber | None:
    """The whole-turn re-transcription of a session (``stt_whole_turn``; None when off). Its STT is its own, never the
    session's (so it never counts as a segment in flight, and its errors never reach the session's STT error count):
    the dual (prompt + guard) when layer 1 is on, else the plain STT. No language is passed per request: the STT's own
    one is used, as for the segments (the session's StreamAdapter passes none either)."""
    if not settings.stt_whole_turn:
        return None
    dual = _build_dual_stt(language, fixer, silence_threshold_s)
    return TurnTranscriber(dual if dual is not None else build_stt(settings, language), language=None)


def _whole_turn_dual(turn_stt: TurnTranscriber | None) -> DualPromptSTT | None:
    """The dual STT of the whole-turn re-transcription, if it has one: where the vocabulary prompt goes."""
    inner = turn_stt.stt if turn_stt is not None else None
    return inner if isinstance(inner, DualPromptSTT) else None


async def _close_turn_stt(turn_stt: TurnTranscriber | None) -> None:
    """The session is over: cancel the whole-turn run (awaited, no "never retrieved") and close the STT it owns."""
    if turn_stt is None:
        return
    try:
        await turn_stt.aclose()
        await turn_stt.stt.aclose()
    except Exception as exc:  # noqa: BLE001 - closing must not mask what ended the session
        logger.warning("turn stt close failed: %s", type(exc).__name__)


def _vocabulary_handler(fixer: AsrFixer, dual: DualPromptSTT | None):
    """``on_vocabulary`` of the driver: the fixer's vocabulary, and (layer 1 on) the prompt built from the same terms,
    set on the whole-turn dual (the segments get no prompt)."""
    if dual is None:
        return fixer.set_vocabulary
    style = settings.asr_fix_whisper_prompt

    async def on_vocabulary(terms: list[str]) -> None:
        await fixer.set_vocabulary(terms)
        dual.set_prompt(build_whisper_prompt(terms, style))

    return on_vocabulary
