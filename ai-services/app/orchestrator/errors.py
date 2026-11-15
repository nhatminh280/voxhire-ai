"""Errors the v2 HTTP layer maps to status codes (spec 2): 422, 401, 403, 409.

They carry no candidate text: ``safe_errors`` keeps only where a validation error is and its type.
"""

from __future__ import annotations

from typing import Any, Protocol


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


def safe_errors(exc: _HasErrors) -> list[dict]:
    """``[{"loc": [...], "type": "..."}]`` of a pydantic or FastAPI validation error; never the ``input``."""
    return [{"loc": list(e["loc"]), "type": e["type"]} for e in exc.errors()]
