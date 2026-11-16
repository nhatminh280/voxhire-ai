"""Errors the v2 HTTP layer maps to status codes (spec 2): 422, 401, 403, 409.

They carry no candidate text: ``safe_errors`` keeps only where a validation error is and its type.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

from fastapi import HTTPException
from pydantic import ValidationError

logger = logging.getLogger(__name__)


class _HasErrors(Protocol):
    def errors(self) -> Any: ...


class BadRequest(ValueError):
    """The body or event is wrong (422). ``errors`` is the ``loc`` + ``type`` list the client gets."""

    def __init__(self, errors: list[dict], message: str = "bad request") -> None:
        super().__init__(message)
        self.errors = errors


class UnsafeId(ValueError):
    """A session id that is not safe as a file or lock name (422). Its message repeats the id (v1 keeps it)."""


class Unauthorized(Exception):
    """Missing or wrong service key (401)."""


class Forbidden(Exception):
    """Right key, but not allowed to call this route, send this event type or act as this ``actor`` (403)."""


class Conflict(Exception):
    """The ``session_id`` exists and the body is not the same one (409)."""


def _safe_loc(loc: tuple | list) -> list:
    """``loc`` without a client-chosen dict key: pydantic marks a bad key with a trailing ``"[key]"``
    segment, and the segment before it is the key itself, so that one becomes ``"[key]"`` and the marker goes."""
    out: list = []
    for part in loc:
        if part == "[key]" and out:
            out[-1] = "[key]"
        else:
            out.append(part)
    return out


def safe_errors(exc: _HasErrors) -> list[dict]:
    """``[{"loc": [...], "type": "..."}]`` of a pydantic or FastAPI validation error; never the ``input``
    and never a dict key the client sent (``loc`` shows ``"[key]"`` in its place)."""
    return [{"loc": _safe_loc(e["loc"]), "type": e["type"]} for e in exc.errors()]


FAILED_AFTER_APPLY = "event applied, call failed: resend the same event_id"


async def call(coro, *, fixed_500: bool = False) -> Any:
    """Map store errors to HTTP codes (RuntimeError = event applied, then failed: not the caller's fault).

    The log line of a 500 names the cause's class only, never its message (it can quote candidate text or row values).
    ``fixed_500`` (v2) answers a fixed text too; v1 keeps the message of the error (pinned by its tests).

    Validation errors (``BadRequest``, pydantic's ``ValidationError``) answer ``loc`` + ``type`` only, never the input."""
    try:
        return await coro
    except KeyError as exc:
        raise HTTPException(404, f"unknown session: {exc.args[0] if exc.args else ''}") from exc
    except BadRequest as exc:
        raise HTTPException(422, exc.errors) from exc
    except ValidationError as exc:
        raise HTTPException(422, safe_errors(exc)) from exc
    except UnsafeId as exc:  # v2 never repeats the id: loc + type, like every other v2 422
        raise HTTPException(422, [{"loc": ["path", "session_id"], "type": "string_pattern_mismatch"}]
                            if fixed_500 else str(exc)) from exc
    except ValueError as exc:  # a fixed message that carries no input (bad id, ...)
        raise HTTPException(422, str(exc)) from exc
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except Unauthorized as exc:
        raise HTTPException(401, str(exc)) from exc
    except Forbidden as exc:
        raise HTTPException(403, str(exc)) from exc
    except RuntimeError as exc:
        cause = exc.__cause__ if exc.__cause__ is not None else exc
        logger.error("event applied, call failed: cause %s", type(cause).__name__)  # no message, no traceback
        raise HTTPException(500, FAILED_AFTER_APPLY if fixed_500 else str(exc)) from exc
