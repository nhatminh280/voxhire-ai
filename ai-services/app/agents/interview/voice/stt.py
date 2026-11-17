"""ASR builders of the Orchestrator voice session: the fixer, the dual-prompt STT and the vocabulary hook."""
from app.asr_fix.dual_stt import DEFAULT_SILENCE_THRESHOLD_S, DualPromptSTT
from app.asr_fix.fixer import AsrFixer
from app.asr_fix.llm_fix import LlmCorrector, build_llm_client
from app.asr_fix.prompt import build_whisper_prompt
from app.config import settings
from app.infra.stt import build_stt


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
    """Layer 1: the session's STT as two Groq requests per segment (plain + vocabulary prompt). Only with a fixer (flag on,
    Vietnamese) and a prompt style other than "off"; otherwise None and the STT is built exactly as before.
    ``silence_threshold_s``: the session's end-of-turn silence, which sets how long the dual waits for its slower request."""
    if fixer is None or settings.asr_fix_whisper_prompt == "off":
        return None
    return DualPromptSTT(build_stt(settings, language), build_stt(settings, language),
                         silence_threshold_s=silence_threshold_s)


def _vocabulary_handler(fixer: AsrFixer, dual: DualPromptSTT | None):
    """``on_vocabulary`` of the driver: the fixer's vocabulary, and (layer 1 on) the prompt built from the same terms."""
    if dual is None:
        return fixer.set_vocabulary
    style = settings.asr_fix_whisper_prompt

    async def on_vocabulary(terms: list[str]) -> None:
        await fixer.set_vocabulary(terms)
        dual.set_prompt(build_whisper_prompt(terms, style))

    return on_vocabulary
