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

from app.api.interviews import (
    assignment,
    generation,
    hr,
    reports,
    session,
)

router = APIRouter()
router.include_router(generation.router)
router.include_router(hr.router)
router.include_router(session.router)
router.include_router(assignment.router)
router.include_router(reports.router)
