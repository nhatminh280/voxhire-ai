"""Interviews API — one router assembled from focused submodules.

The historical ~1.4k-line ``app/api/interviews.py`` (the 3-person merge-collision
hotspot) was split into this package as a PURE MOVE (P5 of the refactor plan):
route paths, methods, response models, and behavior are byte-identical to the
pre-split module. ``app.main`` keeps ``from app.api import ... interviews`` and
``interviews.router`` unchanged.

Layout:
- ``_shared``    — 404 lookup, ClickHouse best-effort loggers, the SSE
                   subscriber registry (ONE module-level singleton), and the
                   background Inspector evaluation + Planning/Assignment tasks.
- ``generation`` — slots, the deprecated create-link alias, draft (review-
                   before-link), plan refine, approve, resend invite.
- ``hr``         — HR-facing reads (list, detail); HR endpoints land here.
- ``session``    — join token, chat, transcript, sync, recordings, room
                   control, proctoring, end, SSE events.
- ``assignment`` — run code, coding assistant, assignment generate/submit.
- ``reports``    — report fetch + PDF download.
- ``control``    — AI-led answers; HR resume / reschedule / cancel (SOW-08).
- ``tickets``    — a session's support tickets (SOW-05).
- ``integrity``  — integrity frames, the integrity timeline and the recording
                   parts of a session (SOW-13 §5.3; /sessions/… paths only).
- ``oa``         — the OA test page under /sessions/{id}/oa (SOW-13 §5.2).
- ``live``       — the human-led call (SOW-13 §5.4): notepad, interviewer
                   notes, bank picker, the interviewer's end. Per session
                   only (``/sessions/{id}/…``).
- ``reports_v2`` — the AI roll-up over a case's phases (SOW-13 §5.5).

Include order preserves the pre-split registration order where it matters for
path matching: ``/slots`` (generation) must be registered before the
single-parameter ``GET /{interview_id}`` (hr), or ``GET /interviews/slots``
would match the UUID route and 422.

Each submodule keeps the original ``APIRouter(prefix="/interviews",
tags=["interviews"])`` construction line verbatim — FastAPI forbids an empty
path (the list route's ``""``) on a router assembled via include-time prefix,
so the prefix must live at decoration time as it did pre-split. This module is
a bare container that mounts them all as ONE router.
"""

from fastapi import APIRouter
from fastapi.routing import APIRoute

from app.api.interviews import (
    assignment,
    control,
    generation,
    hr,
    integrity,
    live,
    oa,
    people,
    reports,
    reports_v2,
    rounds,
    session,
    tickets,
)

router = APIRouter()
router.include_router(generation.router)
router.include_router(hr.router)
router.include_router(session.router)
router.include_router(assignment.router)
router.include_router(reports.router)
router.include_router(rounds.router)
router.include_router(control.router)
router.include_router(tickets.router)
# SOW-13 §5.1/§5.6 (people slice): full paths under /candidates, /interviews
# and /sessions; none of them is a _LIVE_SUFFIXES remount.
router.include_router(people.router)
# SOW-13 §5.3 (integrity slice): frames, the integrity timeline, recordings.
router.include_router(integrity.router)
# SOW-13 §5.2 (oa slice): the OA test under /sessions/{id}/oa.
router.include_router(oa.router)
# Before the generated /sessions/{id}/… copies below: live's own
# POST /sessions/{id}/end (interviewer or HR) must match first.
router.include_router(live.router)
router.include_router(reports_v2.router)  # POST /interviews/{id}/rollup (SOW-13 §5.5)


# /sessions/{id}/... (SOW-01 §6, task 2.5): the LIVE routes again, for any
# session of a case. The handlers are shared: their lookup resolves an
# interview id (= its first session) or a session id and binds the live
# fields to that session. Case-level routes (draft, plan, approve, assignment
# generation, detail, list) stay under /interviews only.
_LIVE_SUFFIXES = {
    # session
    "candidate-view", "join-token", "candidate-session", "candidate-session/heartbeat",
    "candidate-session/release", "end", "transcript", "transcript/append", "sync-code",
    "sync-sandbox", "sync-answers", "recording/chunk", "recording", "switch-mode",
    "ui-command", "send-agent-message", "proctor-event", "events",
    # hr (live observer)
    "hr/control", "hr/questions/transcribe", "hr/questions/polish", "hr/questions",
    # assignment (live work)
    "run-code", "code-assist", "set-assistant", "coding-assistant", "submit-assignment",
    # reports
    "report", "report.pdf",
    # generation: approve / re-invite one session (task 2.6)
    "approve", "resend-invite",
    # control: answers + HR resume / reschedule / cancel (task 3.13)
    "answers", "resume", "reschedule", "cancel",
    # control: pre-synthesised question audio (task 3.14)
    "audio", "audio-file",
    # tickets (SOW-05, task 5.1)
    "tickets",
}
_CASE_PREFIX = "/interviews/{interview_id}/"


def _session_routes() -> APIRouter:
    sessions = APIRouter(tags=["sessions"])
    for module in (generation, hr, session, assignment, reports, control, tickets):
        for route in module.router.routes:
            if not isinstance(route, APIRoute) or not route.path.startswith(_CASE_PREFIX):
                continue
            if route.path.removeprefix(_CASE_PREFIX) not in _LIVE_SUFFIXES:
                continue
            sessions.add_api_route(
                "/sessions/{interview_id}/" + route.path.removeprefix(_CASE_PREFIX),
                route.endpoint,
                methods=list(route.methods),
                response_model=route.response_model,
                status_code=route.status_code,
                summary=route.summary,
                description=route.description,
                response_class=route.response_class,
                dependencies=list(route.dependencies),
                name=f"session_{route.name}",
            )
    return sessions


router.include_router(_session_routes())
