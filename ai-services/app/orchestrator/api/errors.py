"""Errors the v2 HTTP layer maps to status codes (spec 2): 422, 401, 403, 409.

They carry no candidate text: ``safe_errors`` keeps only where a validation error is and its type.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from types import UnionType
from typing import Annotated, Any, ForwardRef, Protocol, Union, get_args, get_origin

from fastapi import HTTPException
from pydantic import BaseModel, ValidationError

logger = logging.getLogger("app.orchestrator.errors")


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


class NotReady(Exception):
    """The session exists but has no such document yet (404). ``reason`` is a fixed word; ``grading`` is where its
    grading stands for HR (``queued`` | ``running`` | ``failed``), ``None`` when no grading is on the way."""

    def __init__(self, reason: str, grading: str | None = None) -> None:
        super().__init__(reason)
        self.reason, self.grading = reason, grading


class Conflict(Exception):
    """The ``session_id`` exists and the body is not the same one (409)."""


_ROUTE_SEGMENTS = frozenset({"body", "query", "path", "header", "cookie"})  # FastAPI's own first loc part
_KEY = "[key]"


def _flatten(tp: Any) -> list[Any]:
    """The concrete alternatives of an annotation: ``Annotated`` and unions opened, ``None`` and forward refs dropped."""
    origin = get_origin(tp)
    if origin is Annotated:
        return _flatten(get_args(tp)[0])
    if origin is Union or origin is UnionType:
        return [alt for arg in get_args(tp) for alt in _flatten(arg)]
    if tp is None or tp is type(None) or isinstance(tp, (str, ForwardRef)):
        return []
    return [tp]


def _step(types: list[Any], seg: Any) -> tuple[Any, list[Any]]:
    """What ``loc`` segment ``seg`` is under any of ``types``: ``(segment to show, the types below it)``.

    A string that is a model field (or the tag of a union member) is kept; a string under a dict is the client's
    key and becomes ``"[key]"``; so does a string that fits nothing. Ints (list indices, int keys) are kept."""
    found: list[tuple[Any, list[Any]]] = []
    for tp in (alt for t in types for alt in _flatten(t)):
        origin, args = get_origin(tp), get_args(tp)
        if isinstance(tp, type) and issubclass(tp, BaseModel) and isinstance(seg, str):
            field = tp.model_fields.get(seg)
            tag = tp.model_fields.get("type")
            if field is not None:
                found.append((seg, [field.annotation]))
            elif seg == tp.__name__ or (tag is not None and seg in get_args(tag.annotation)):
                found.append((seg, [tp]))  # the tag pydantic puts in ``loc`` for a union member
        elif origin is dict and len(args) == 2:
            found.append((_KEY if isinstance(seg, str) else seg, [args[1]]))
        elif origin in (list, set, frozenset, tuple, Sequence) and isinstance(seg, int):
            found.append((seg, list(args)))
    if not found:
        return (_KEY if isinstance(seg, str) else seg), []
    shown = _KEY if any(f[0] == _KEY for f in found) else found[0][0]
    return shown, [t for f in found if f[0] == shown for t in f[1]]


def _safe_loc(loc: tuple | list, root: Any = None) -> list:
    """``loc`` without anything the client chose.

    Pydantic puts the key of a dict in ``loc`` for an error in the dict's value, and for an error in the key
    itself it adds a ``"[key]"`` marker after it. ``root`` is the type that was validated: its schema is walked
    alongside ``loc`` so a dict key becomes ``"[key]"`` and a marker folds into the segment before it. Without
    ``root`` only FastAPI's own first part (``body``, ``path``...) is kept; any other string is hidden."""
    out: list = []
    types = [root] if root is not None else []
    for i, seg in enumerate(loc):
        if seg == _KEY and out:
            out[-1] = _KEY
        elif i == 0 and seg in _ROUTE_SEGMENTS:
            out.append(seg)
        else:
            shown, types = _step(types, seg)
            out.append(shown)
    return out


def safe_errors(exc: _HasErrors, root: Any = None) -> list[dict]:
    """``[{"loc": [...], "type": "..."}]`` of a pydantic or FastAPI validation error; never the ``input``
    and never a dict key the client sent (``loc`` shows ``"[key]"`` in its place).

    ``root`` is the type that failed validation (a model class or an annotation such as ``Event``); without it
    only FastAPI's first loc part survives (see ``_safe_loc``)."""
    return [{"loc": _safe_loc(e["loc"], root), "type": e["type"]} for e in exc.errors()]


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
    except NotReady as exc:
        raise HTTPException(404, {"reason": exc.reason, "grading": exc.grading}) from exc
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
