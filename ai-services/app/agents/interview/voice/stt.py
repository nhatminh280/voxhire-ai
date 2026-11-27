"""ASR builders of the Orchestrator voice session: the fixer, the whole-turn STT (one prompted request), the vocabulary
hook."""
import logging

from app.agents.interview.voice.quiet_stt import QuietTranscriber
from app.agents.interview.voice.report_stt import ReportTranscriber
from app.agents.interview.voice.turn_client import WholeTurnClient, build_whole_turn_client
from app.agents.interview.voice.turn_stt import TurnTranscriber
from app.asr_fix.fixer import AsrFixer
from app.asr_fix.llm_fix import LlmCorrector, build_llm_client
from app.asr_fix.prompt import build_whisper_prompt
from app.config import settings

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


def _build_turn_stt(language: str | None) -> TurnTranscriber | None:
    """The whole-turn re-transcription of a session (``stt_whole_turn``; None when off). Its client is its own, never
    the session's STT (so it never counts as a segment in flight, and its errors never reach the session's STT error
    count), on the same endpoint, model and language. The vocabulary prompt reaches it through ``_vocabulary_handler``
    (layer 1: a fixer and a prompt style other than "off"); otherwise it sends none."""
    if not settings.stt_whole_turn:
        return None
    return TurnTranscriber(build_whole_turn_client(settings, language))


def _whole_turn_client(turn_stt: TurnTranscriber | None) -> WholeTurnClient | None:
    """The whole-turn client where the vocabulary prompt goes (layer 1 on), or None."""
    if turn_stt is None or settings.asr_fix_whisper_prompt == "off":
        return None
    return turn_stt.client


async def _close_turn_stt(turn_stt: TurnTranscriber | None) -> None:
    """The session is over: cancel the whole-turn run (awaited, no "never retrieved") and close the client it owns."""
    if turn_stt is None:
        return
    try:
        await turn_stt.aclose()
        await turn_stt.client.aclose()
    except Exception as exc:  # noqa: BLE001 - closing must not mask what ended the session
        logger.warning("turn stt close failed: %s", type(exc).__name__)


def _build_quiet_stt(language: str | None) -> QuietTranscriber | None:
    """The quiet check's transcriber of a session (``orchestrator_quiet_check`` and a Vietnamese session; else None): its
    own client on the session STT's endpoint, model and language. Vietnamese only (Claude chọn, controller ruling): the
    accept rule and the filters were measured on Vietnamese; English sessions are as before."""
    if not settings.orchestrator_quiet_check or not (language or "").strip().lower().startswith("vi"):
        return None
    return QuietTranscriber(settings, language)


async def _close_quiet_stt(quiet_stt: QuietTranscriber | None) -> None:
    """The session is over: close the quiet check's client (never raises)."""
    if quiet_stt is None:
        return
    try:
        await quiet_stt.aclose()
    except Exception as exc:  # noqa: BLE001 - closing must not mask what ended the session
        logger.warning("quiet stt close failed: %s", type(exc).__name__)


def _vocabulary_handler(fixer: AsrFixer | None, client: WholeTurnClient | None,
                        report: ReportTranscriber | None = None):
    """``on_vocabulary`` of the driver: the fixer's vocabulary, (layer 1 on) the prompt built from the same terms, set
    on the whole-turn client (the segments get no prompt), and the report STT's keyterms. None when there is nothing to
    feed (no fixer, no report STT): the driver then fetches no vocabulary."""
    if report is None:
        if fixer is None:
            return None
        if client is None:
            return fixer.set_vocabulary
    style = settings.asr_fix_whisper_prompt

    async def on_vocabulary(terms: list[str]) -> None:
        if report is not None:
            report.set_keyterms(terms)  # first: plain code, a failing fixer below must not cost the keyterms
        if fixer is not None:
            await fixer.set_vocabulary(terms)
            if client is not None:
                client.set_prompt(build_whisper_prompt(terms, style))

    return on_vocabulary
