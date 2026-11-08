"""One candidate session per interview at a time (the session lease).

The meeting link carries a candidate token that any number of tabs or devices
can present. Two live sessions fight over the same LiveKit identity (each new
join kicks the other), both record, both sync code and both report tab
switches — so the room takes exactly one holder:

* the candidate page acquires the lease with a random per-page session id
  before it joins, renews it every ~15 s, and releases it on page hide (a
  reload therefore re-acquires at once);
* a second page is refused (409 ``session_active``) and may TAKE OVER on the
  candidate's explicit request: the old holder is kicked from the room and
  every later write it sends is refused (409 ``session_superseded``);
* a lease not renewed for ``LEASE_TTL_S`` is free again (crash, lost network).

Staff and the service key never hold or need the lease.
"""

from datetime import datetime, timedelta, timezone

from app.models.interview import Interview

LEASE_TTL_S = 45
SESSION_HEADER = "X-Candidate-Session"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def live_holder(interview: Interview, now: datetime | None = None) -> str | None:
    """The session id holding a live lease, or None (no lease / expired)."""
    seen = _aware(interview.candidate_session_seen_at)
    if not interview.candidate_session_id or seen is None:
        return None
    if (now or _now()) - seen > timedelta(seconds=LEASE_TTL_S):
        return None
    return interview.candidate_session_id


def acquire(interview: Interview, session_id: str, *, takeover: bool) -> dict:
    """Take the lease for ``session_id``. Returns ``{"acquired": True,
    "took_over": <previous holder or None>}`` or ``{"acquired": False}``
    when another live session holds it and ``takeover`` is False."""
    holder = live_holder(interview)
    if holder is not None and holder != session_id and not takeover:
        return {"acquired": False}
    interview.candidate_session_id = session_id
    interview.candidate_session_seen_at = _now()
    took_over = holder if holder is not None and holder != session_id else None
    return {"acquired": True, "took_over": took_over}


def renew(interview: Interview, session_id: str) -> bool:
    """Heartbeat: True while ``session_id`` holds (or can re-take a free) lease."""
    holder = live_holder(interview)
    if holder is not None and holder != session_id:
        return False
    interview.candidate_session_id = session_id
    interview.candidate_session_seen_at = _now()
    return True


def release(interview: Interview, session_id: str) -> bool:
    """Drop the lease if ``session_id`` holds it (page hide / end)."""
    if interview.candidate_session_id != session_id:
        return False
    interview.candidate_session_id = None
    interview.candidate_session_seen_at = None
    return True


def may_write(interview: Interview, session_id: str | None) -> bool:
    """A candidate write is allowed unless another session holds a live lease."""
    holder = live_holder(interview)
    return holder is None or holder == session_id
