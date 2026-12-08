"""Interview session language (``vi`` | ``en``), read from the session spec."""
from types import ModuleType
from typing import Literal

from app.agents.interview_core import detect, detect_en, lines, lines_en
from app.contracts.effects import InterviewContext

Lang = Literal["vi", "en"]


def session_language(ctx: InterviewContext) -> Lang:
    """The session's language; a v1 session (no spec) is Vietnamese."""
    return ctx.spec.language if ctx.spec is not None else "vi"


def lines_for(lang: Lang) -> ModuleType:
    """The spoken-lines module for ``lang`` (same public names in both)."""
    return lines_en if lang == "en" else lines


def detect_for(lang: Lang) -> ModuleType:
    """The candidate-intent detection module for ``lang`` (same public functions in both)."""
    return detect_en if lang == "en" else detect
