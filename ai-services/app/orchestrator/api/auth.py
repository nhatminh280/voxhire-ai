"""Who may call what in v2 (spec 2.1): service keys, event lists per caller, ``actor.kind``, events per session type.

Pure functions; ``send`` (sessions) and the HTTP layer call them. Error messages name event types and fields, never values.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass, field
from typing import Any, Literal

from app.contracts import SessionCreate
from app.orchestrator.api.errors import BadRequest, Forbidden, Unauthorized

Caller = Literal["backend", "worker"]


@dataclass(frozen=True)
class ServiceKeys:
    """``ORCH_KEY_BACKEND`` and ``ORCH_KEY_WORKER``."""

    backend: str = field(repr=False)
    worker: str = field(repr=False)


# 5.1: what the backend may send. 5.2: what the worker may send. Anything else (``evaluation_done``, ``worker_lost``,
# the v1-only ``code_snapshot`` / ``signal_received`` / ``agent_failed``) is internal or retired and never accepted over HTTP.
BACKEND_EVENTS_V2 = frozenset({
    "precheck_result", "quiz_answered", "part_submitted", "code_run", "judge_result", "section_switched",
    "end_requested", "candidate_rejoin_started", "hr_question_added", "hr_decision", "recording_ready",
    "review_submitted",
})
WORKER_EVENTS_V2 = frozenset({
    "candidate_joined", "candidate_left", "candidate_rejoined", "tick", "candidate_spoke", "agent_spoke",
    "candidate_mic", "interviewer_joined", "interviewer_left", "interviewer_spoke", "proctor_checkpoints",
    "worker_closed", "worker_degraded", "transcript_revised",
})

# 2.1: ``actor.kind`` allowed per event type (the BE fills ``actor`` from the authenticated user).
ACTOR_KINDS: dict[str, set[str]] = {
    "hr_decision": {"hr"},
    "review_submitted": {"hr"},
    "hr_question_added": {"hr"},
    "end_requested": {"hr", "interviewer"},
    "section_switched": {"hr", "interviewer"},
}
_ALL_KINDS = frozenset({"hr", "interviewer"})
_ACTOR_FIELDS = frozenset({"kind", "id", "name"})

# 5.1 "Loại buổi" / 5.2 "Mode" columns (spec wins), only for the restricted types: (session_type, mode) pairs; other types: any session.
SESSION_EVENTS: dict[str, frozenset[tuple[str, str | None]]] = {
    "quiz_answered": frozenset({("oa", None)}),
    "part_submitted": frozenset({("oa", None)}),
    "code_run": frozenset({("oa", None), ("human", "quan_sat")}),
    "hr_question_added": frozenset({("screening", "ai")}),
    "agent_spoke": frozenset({("screening", "ai")}),
    "candidate_mic": frozenset({("screening", "ai")}),
    "candidate_spoke": frozenset({("screening", "ai"), ("screening", "quan_sat"), ("human", "quan_sat")}),
    "transcript_revised": frozenset({("screening", "ai")}),
    "judge_result": frozenset({("oa", None), ("human", "quan_sat")}),
    "section_switched": frozenset({("human", "quan_sat")}),
    "end_requested": frozenset({("screening", "quan_sat"), ("human", "quan_sat")}),
    "interviewer_spoke": frozenset({("screening", "quan_sat"), ("human", "quan_sat")}),
}


def _digest_equal(given: str, expected: str) -> bool:
    # Compare as bytes: ``compare_digest`` rejects non-ASCII ``str``. An unset (empty) key matches nothing.
    return bool(expected) and hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


def caller_for(key: str | None, keys: ServiceKeys) -> Caller:
    """The caller the ``X-Service-Key`` belongs to; missing or wrong -> ``Unauthorized``."""
    if not isinstance(key, str):
        raise Unauthorized("missing or wrong service key")
    backend = _digest_equal(key, keys.backend)
    worker = _digest_equal(key, keys.worker)
    if backend:
        return "backend"
    if worker:
        return "worker"
    raise Unauthorized("missing or wrong service key")


def check_event_type(caller: Caller, event_type: object) -> None:
    """In the caller's list: ok. In the other caller's list: ``Forbidden``. Unknown, internal, v1-only or not a str: ``BadRequest``."""
    mine, other = (BACKEND_EVENTS_V2, WORKER_EVENTS_V2) if caller == "backend" else (WORKER_EVENTS_V2, BACKEND_EVENTS_V2)
    if not isinstance(event_type, str):
        raise BadRequest([{"loc": ["type"], "type": "string_type"}], "event type is not a string")
    if event_type in mine:
        return
    if event_type in other:
        raise Forbidden(f"{caller} may not send this event type")
    raise BadRequest([{"loc": ["type"], "type": "value_error"}], "unknown or internal event type")


def _actor_errors(actor: Any) -> list[dict]:
    if not isinstance(actor, dict):
        return [{"loc": ["actor"], "type": "dict_type"}]
    errors: list[dict] = []
    extras = sum(1 for k in actor if k not in _ACTOR_FIELDS)  # one entry per extra key, never its name
    errors.extend({"loc": ["actor", "[key]"], "type": "extra_forbidden"} for _ in range(extras))
    for name in sorted(_ACTOR_FIELDS - actor.keys()):
        errors.append({"loc": ["actor", name], "type": "missing"})
    kind, ident, name = actor.get("kind"), actor.get("id"), actor.get("name")
    if "kind" in actor and kind not in _ALL_KINDS:
        errors.append({"loc": ["actor", "kind"], "type": "enum"})
    if "id" in actor and not (isinstance(ident, str) and 1 <= len(ident) <= 128):
        errors.append({"loc": ["actor", "id"], "type": "string_length"})
    if "name" in actor and not (isinstance(name, str) and len(name) <= 200):
        errors.append({"loc": ["actor", "name"], "type": "string_length"})
    return errors


def check_actor(event: dict) -> dict:
    """Validate ``actor`` for the types that need one and return the event the FSM gets (a copy).

    Wrong shape -> ``BadRequest``; a ``kind`` the type does not allow -> ``Forbidden``. ``hr_decision`` and ``review_submitted`` keep
    the actor as ``"kind:id"`` (their ``actor`` is a str); other types lose the key. Types with no rule pass through unchanged.
    """
    allowed = ACTOR_KINDS.get(event.get("type"))  # type: ignore[arg-type]
    if allowed is None:
        return event
    actor = event.get("actor")
    errors = _actor_errors(actor)
    if errors:
        raise BadRequest(errors, "actor is missing or malformed")
    if actor["kind"] not in allowed:
        raise Forbidden("actor.kind may not send this event type")
    out = {k: v for k, v in event.items() if k != "actor"}
    if event["type"] in ("hr_decision", "review_submitted"):
        out["actor"] = f"{actor['kind']}:{actor['id']}"
    return out


def allowed_for_session(event_type: str, spec: SessionCreate) -> bool:
    """False when this event type is restricted to other session types or modes (5.1 / 5.2)."""
    pairs = SESSION_EVENTS.get(event_type)
    if pairs is None:
        return True
    mode = spec.mode.value if spec.mode is not None else None
    return (spec.session_type.value, mode) in pairs
