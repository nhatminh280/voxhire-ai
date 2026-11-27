"""The v2 routes of the Orchestrator HTTP server (spec 2, 2.1, 4).

Every route but ``GET /health`` needs ``X-Contract-Version: 2.0`` (else 400) and an ``X-Service-Key`` of a caller the route
allows (missing or wrong key -> 401, another caller's route -> 403). Authentication runs before the body is read, so a caller
without a key learns nothing about the body rules. Errors never carry a key or an input value.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import ValidationError

from app.contracts import SessionCreate
from app.orchestrator.api.auth import Caller, ServiceKeys, caller_for, check_actor, check_event_type
from app.orchestrator.api.errors import BadRequest, Unauthorized, call as _call, safe_errors
from app.orchestrator.store.sessions import SessionStore, SessionView, SessionVocabulary

logger = logging.getLogger("app.orchestrator.serve_v2")

CONTRACT_VERSION = "2.0"


async def call(coro) -> Any:
    """``errors.call`` with the fixed 500 text: a v2 500 never carries the error's message."""
    return await _call(coro, fixed_500=True)


def view_json_v2(view: SessionView) -> dict[str, Any]:
    """The v2 wire form of a view: ``session_id`` replaces ``interview_id`` (spec 2)."""
    return {"session_id": view.interview_id, **view.model_dump(exclude={"interview_id"})}


def _vocabulary_json(vocab: SessionVocabulary) -> dict[str, Any]:
    return {"session_id": vocab.interview_id, "phase": vocab.phase, "terms": vocab.terms}


async def _json_body(request: Request) -> Any:
    """The JSON body, read only after the caller is authenticated; not JSON -> ``BadRequest`` (422)."""
    try:
        return await request.json()
    except ValueError:  # JSONDecodeError and UnicodeDecodeError
        raise BadRequest([{"loc": ["body"], "type": "json_invalid"}], "body is not valid JSON") from None


def add_v2_routes(app: FastAPI, store: SessionStore, keys: ServiceKeys, *, asr_log_route: bool) -> None:
    """Register the v2 routes on ``app`` (``/health`` is registered by ``build_app``: no key, no header)."""

    def require(*callers: Caller) -> Callable[..., Caller]:
        """Dependency: the contract header (400), the key (401), then the caller must be one of ``callers`` (403)."""
        def dependency(x_contract_version: str | None = Header(None), x_service_key: str | None = Header(None)) -> Caller:
            if x_contract_version != CONTRACT_VERSION:
                raise HTTPException(400, f"X-Contract-Version: {CONTRACT_VERSION} is required")
            try:
                caller = caller_for(x_service_key, keys)
            except Unauthorized as exc:
                raise HTTPException(401, str(exc)) from exc
            if caller not in callers:
                raise HTTPException(403, "this caller may not use this route")
            return caller
        return dependency

    backend_only = Depends(require("backend"))
    any_caller = require("backend", "worker")

    @app.post("/sessions")
    async def create_session(request: Request, _: Caller = backend_only) -> dict[str, Any]:
        async def create() -> SessionView:
            try:
                spec = SessionCreate.model_validate(await _json_body(request))
            except ValidationError as exc:  # 422: loc + type, a client dict key shown as "[key]"
                raise BadRequest(safe_errors(exc, SessionCreate), "bad body") from exc
            return await store.create_v2(spec)  # a different body for a known session_id -> Conflict -> 409

        return view_json_v2(await call(create()))

    @app.post("/sessions/{session_id}/events")
    async def send_event(session_id: str, request: Request, caller: Caller = Depends(any_caller)) -> dict[str, Any]:
        async def send() -> SessionView:
            event = await _json_body(request)
            if not isinstance(event, dict):
                raise BadRequest([{"loc": ["body"], "type": "dict_type"}], "an event is a JSON object")
            # Order matters: ``check_actor`` rewrites the actor, so it runs once, after the type is known to be ok.
            check_event_type(caller, event.get("type"))
            if event["type"] != "tick" and event.get("event_id") is None:
                raise BadRequest([{"loc": ["event_id"], "type": "missing"}], "event_id is required")
            event = check_actor(event)
            return await store.send(session_id, event, caller=caller)

        return view_json_v2(await call(send()))

    @app.get("/sessions/{session_id}")
    async def get_session(session_id: str, caller: Caller = Depends(any_caller)) -> dict[str, Any]:
        return view_json_v2(await call(store.get(session_id, caller=caller)))  # a worker GET is a keepalive (3.6)

    @app.get("/sessions/{session_id}/vocabulary")
    async def get_vocabulary(session_id: str, _: Caller = Depends(any_caller)) -> dict[str, Any]:
        """Read-only: the session's technical terms for the worker's ASR correction. No candidate text."""
        vocab = await call(store.vocabulary(session_id))
        logger.info("vocabulary served: %d terms, phase %s", len(vocab.terms), vocab.phase)  # counts only
        return _vocabulary_json(vocab)

    @app.get("/sessions/{session_id}/report")
    async def get_report(session_id: str, _: Caller = backend_only) -> dict[str, Any]:
        """The newest report (the one the ``report.*`` webhooks carry), to pull again after a gap in ``seq``. Backend only:
        it quotes the candidate. No report yet: 404 with ``{"reason", "grading"}`` (``queued`` | ``running`` | ``failed``)."""
        report = await call(store.report(session_id))
        logger.info("report served: evidence_version %d", report.evidence_version)  # ids and counts only
        return report.model_dump(mode="json")

    @app.get("/sessions/{session_id}/evidence")
    async def get_evidence(session_id: str, _: Caller = backend_only) -> dict[str, Any]:
        """The newest evidence pack (what the grader read), for the BE's data pool. No candidate identity; backend only."""
        evidence = await call(store.evidence(session_id))
        logger.info("evidence served: version %d, %d turns", evidence.evidence_version, len(evidence.transcript))
        return evidence.model_dump(mode="json")

    @app.delete("/sessions/{session_id}")
    async def delete_session(session_id: str, _: Caller = backend_only) -> dict[str, Any]:
        """Delete a finished session and all that is stored for it (spec 1, 4); afterwards every call with the id is a
        404. ``409`` while it is not ``completed`` / ``canceled`` / ``failed``. Backend only; the log has counts."""
        await call(store.delete(session_id))
        return {"session_id": session_id, "deleted": True}

    @app.post("/internal/sweep")
    async def sweep_now(_: Caller = backend_only) -> dict[str, int]:
        """Run one sweeper round now (tests, operations); the result is counts only."""
        result = await call(store.sweep_due())
        return {"ticked": result.ticked, "worker_lost": result.worker_lost}

    if asr_log_route:
        @app.get("/sessions/{session_id}/asr-log")
        async def get_asr_log(session_id: str, _: Caller = backend_only) -> dict[str, Any]:
            """Dev only: raw STT segments and replacements per candidate turn. Carries candidate text."""
            log = await call(store.asr_log(session_id))
            logger.info("asr-log served: %d current entries, %d attempts", len(log["current"]), len(log["history"]))
            return {"session_id": log["interview_id"], "current": log["current"], "history": log["history"]}
