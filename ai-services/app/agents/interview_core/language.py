"""Interview session language (``vi`` | ``en``), read from the session spec."""
from typing import Literal

from app.contracts.effects import InterviewContext

Lang = Literal["vi", "en"]


def session_language(ctx: InterviewContext) -> Lang:
    """The session's language; a v1 session (no spec) is Vietnamese."""
    return ctx.spec.language if ctx.spec is not None else "vi"
