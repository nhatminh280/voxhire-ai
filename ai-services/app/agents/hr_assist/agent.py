"""Turn the HR observer's draft (typed, or a speech transcript) into one clean
interview question in the SESSION language.

The session language is fixed by HR on the create form; the observer may type
or speak in either language, and the question that reaches the candidate is
always in the session language. On any LLM failure the HR's own text comes
back unchanged (``polished=False``) — the observer still sees and confirms it
before it is queued, so nothing unreviewed is ever asked.
"""

import json
import logging
import re

from openai import AsyncOpenAI

from app.config import settings
from app.infra.llm import (
    get_chat_options,
    get_model_id,
    get_raw_async_client,
    postprocess_response,
)
from app.schemas.hr_assist import PolishRequest, PolishResponse, session_language

logger = logging.getLogger(__name__)

_PURPOSE = "hr_assist"
_LANG_NAME = {"en": "English", "vi": "Vietnamese"}
_MAX_WORDS = 45

_PROMPT = """You help an HR interviewer add ONE question to a live job interview.

The HR draft below may be a speech transcript (filler words, broken
sentences) and may be in English or Vietnamese. Rewrite it into one clear,
concise interview question:
- written ONLY in {language}, whatever language the draft is in;
- spoken style, at most {max_words} words, ending with a question mark;
- keep the HR's intent; do not add topics, do not answer it, no preamble.

Then compare it with the numbered existing questions of this interview. If
one of them asks essentially the same thing, set "duplicate_of" to its
number, otherwise null.

Interview part: {phase}

Existing questions:
{existing}

HR draft:
\"\"\"{draft}\"\"\"

Reply with JSON only: {{"question": "...", "duplicate_of": null}}"""


def _key(text: str) -> str:
    return " ".join(text.casefold().split())


def _clean(text: str) -> str:
    return " ".join(str(text or "").split())


def _exact_duplicate(question: str, existing: list[str]) -> int | None:
    key = _key(question)
    return next((i + 1 for i, q in enumerate(existing) if _key(q) == key), None)


def _parse(raw: str) -> dict:
    raw = (raw or "").strip()
    fenced = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    return json.loads(fenced.group(0) if fenced else raw)


async def polish_question(req: PolishRequest) -> PolishResponse:
    draft = _clean(req.text)
    existing = [_clean(q) for q in req.existing if _clean(q)]
    lang = session_language(req.language)
    fallback = PolishResponse(
        original=draft, question=draft, language=lang,
        duplicate_of=_exact_duplicate(draft, existing), polished=False,
    )
    numbered = "\n".join(f"{i + 1}. {q}" for i, q in enumerate(existing)) or "(none)"
    prompt = _PROMPT.format(
        language=_LANG_NAME[lang], max_words=_MAX_WORDS, phase=req.phase_kind,
        existing=numbered, draft=draft,
    )
    try:
        client = get_raw_async_client(_PURPOSE)
        response = await client.chat.completions.create(
            model=get_model_id(_PURPOSE),
            messages=[{"role": "user", "content": prompt}],
            **get_chat_options(_PURPOSE),
        )
        response = postprocess_response(_PURPOSE, response)
        data = _parse(response.choices[0].message.content or "")
    except Exception as exc:  # noqa: BLE001 - the HR's own text is a safe answer
        logger.warning("hr question polish unavailable: %s", str(exc)[:160])
        return fallback

    question = _clean(data.get("question") if isinstance(data, dict) else "")
    if not question:
        return fallback
    dup = data.get("duplicate_of") if isinstance(data, dict) else None
    if not (isinstance(dup, int) and 1 <= dup <= len(existing)):
        dup = _exact_duplicate(question, existing)
    return PolishResponse(
        original=draft, question=question[:500], language=lang,
        duplicate_of=dup, polished=True,
    )


def _stt_target(lang: str) -> tuple[str, str, str]:
    """(base_url, api_key, model) of the session language's STT endpoint."""
    if lang == "vi":
        return (settings.stt_vi_base_url, settings.stt_vi_api_key or "local",
                settings.stt_vi_model)
    return settings.stt_base_url, settings.stt_api_key or "local", settings.stt_model


async def transcribe(audio: bytes, filename: str, content_type: str, language: object) -> str:
    """Speech-to-text of the HR's dictated question, through the same
    self-hosted Whisper the interview uses (the audio never leaves the stack).
    The session language is passed as the hint; the polish step then rewrites
    the text into that language anyway."""
    lang = session_language(language)
    base_url, api_key, model = _stt_target(lang)
    if not base_url:
        raise RuntimeError("no STT endpoint is configured")
    client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=60.0)
    result = await client.audio.transcriptions.create(
        model=model,
        file=(filename or "question.webm", audio, content_type or "audio/webm"),
        language=lang,
    )
    return _clean(getattr(result, "text", "") or "")
