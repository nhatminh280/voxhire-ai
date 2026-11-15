"""Forward candidate coding events to the AI Orchestrator (B2 — issue #3).

The code APIs (sync-code, sync-sandbox, run-code, submit-assignment) tell the
Orchestrator what happened — ``code_snapshot``, ``code_run``,
``part_submitted`` — via ``POST {ORCHESTRATOR_URL}/sessions/{id}/events``
(docs/orchestrator/hop-dong-api.md §3.2, §4).

Rules (yeu-cau-phan-lam-bai.md §2, §3 B2):

* Never slows or breaks the original API: the POST runs in a background
  task with a short timeout; any failure is only logged. The response's
  ``actions`` are ignored — the Orchestrator queues them for the voice
  worker's next call (its "mailbox").
* Off when ``orchestrator_url`` is empty, and only for sessions the worker
  routes to the Orchestrator (language prefix in ``orchestrator_languages``,
  mirroring the worker's setting) — an English session has no Orchestrator
  session, so its 5 s code syncs must not become a stream of 404s.
* Events of ONE interview are sent in the order the APIs fired (the server
  applies them in arrival order; a part_submitted must not overtake the
  code_snapshot just before it). Each task waits for the previous one.
"""

import asyncio
import logging

import httpx

from app.common.language import normalize_language
from app.config import settings
from app.models.interview import Interview

logger = logging.getLogger(__name__)

# Strong refs: the loop only holds weak refs to tasks (GC mid-flight).
_tasks: set[asyncio.Task] = set()
# Last task per interview — the next one chains after it (ordering above).
_last: dict[str, asyncio.Task] = {}

# Failures shown in code_run: enough for the agent, no payload bloat.
MAX_FAILURES = 3


def enabled_for(interview: Interview) -> bool:
    """True when forwarding is configured and this session is Orchestrator-run."""
    if not settings.orchestrator_url.strip():
        return False
    lang = normalize_language(interview.language)
    return any(
        lang.startswith(p.lower()) for p in settings.orchestrator_languages if p
    )


def forward_event(interview: Interview, event: dict) -> None:
    """Fire-and-forget one event for ``interview`` (no-op when disabled)."""
    if not enabled_for(interview):
        return
    iid = str(interview.active_session.id)  # the Orchestrator keys by session
    prev = _last.get(iid)
    task = asyncio.create_task(_send_after(prev, iid, event))
    _tasks.add(task)
    _last[iid] = task

    def _done(t: asyncio.Task) -> None:
        _tasks.discard(t)
        if _last.get(iid) is t:
            del _last[iid]

    task.add_done_callback(_done)


async def _send_after(prev: asyncio.Task | None, iid: str, event: dict) -> None:
    if prev is not None and not prev.done():
        # Ordering only — the previous send's outcome does not matter.
        await asyncio.wait({prev})
    url = f"{settings.orchestrator_url.rstrip('/')}/sessions/{iid}/events"
    try:
        async with httpx.AsyncClient(timeout=settings.orchestrator_event_timeout) as client:
            resp = await client.post(url, json=event)
            resp.raise_for_status()
    except Exception as exc:  # noqa: BLE001 - forwarding is best-effort, never fatal
        # A timeout does not mean the event was lost: the server applies an
        # event even when the client gave up waiting for its reply.
        logger.warning(
            "orchestrator event %r for interview %s failed: %r",
            event.get("type"), iid, exc,
        )


async def send_event_now(interview: Interview, event: dict) -> dict:
    """POST one event and return the session view (the caller needs the
    answer: e.g. whether an HR question was accepted or ``rejected``).

    Raises on transport/HTTP failure; ordering with the fire-and-forget
    forwards is not needed for the events sent this way (HR actions)."""
    return await _post_now(interview, "events", event)


async def resume_now(interview: Interview, by: str) -> dict:
    """``POST /sessions/{id}/resume {by}`` (SOW-08): leave ``paused``. Raises like
    ``send_event_now``; a session that is not paused comes back ``rejected``."""
    return await _post_now(interview, "resume", {"by": by})


async def _post_now(interview: Interview, path: str, body: dict) -> dict:
    # The Orchestrator keys by session (= the interview id for the first one).
    sid = interview.active_session.id
    url = f"{settings.orchestrator_url.rstrip('/')}/sessions/{sid}/{path}"
    async with httpx.AsyncClient(timeout=settings.orchestrator_event_timeout) as client:
        resp = await client.post(url, json=body)
        resp.raise_for_status()
        return resp.json()


def code_run_event(run: dict, problem_index: int | None) -> dict:
    """``code_run {passed, total, failures}`` from a RunCodeResponse dict."""
    failures = [
        {"input": r.get("input", ""), "expected": r.get("expected", ""), "got": r.get("got", "")}
        for r in (run.get("test_results") or [])
        if not r.get("passed")
    ][:MAX_FAILURES]
    return with_index(
        {
            "type": "code_run",
            "passed": int(run.get("tests_passed") or 0),
            "total": int(run.get("tests_total") or 0),
            "failures": failures,
        },
        problem_index,
    )


def with_index(event: dict, problem_index: int | None) -> dict:
    """Attach ``problem_index`` when known (hop-dong §5: lets the
    Orchestrator reject an event for the wrong problem later; ignored today)."""
    if problem_index is not None:
        return {**event, "problem_index": problem_index}
    return event
