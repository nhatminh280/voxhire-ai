"""People and the three phases of a case (SOW-13 §5.1, §5.6, slice ``people``).

* Candidate identity (B1, P11): an email is kept lower-cased and trimmed, a
  phone as its digits with ``+84…`` written ``0…``, so an earlier case of the
  same person is found company-wide by an exact match on either.
* The three phases (P1): phase 1 = the case's OA session, 2 = its screening,
  3 = its technical interview (the first session of each type, by order).
  ``ensure_phases`` creates what is missing; the case's still-blank first
  session becomes the OA.
* Interviewers (P2) have no account: ``session_participants`` rows with role
  ``interviewer``. HR invites them by email (``email`` + ``invited_at``);
  whoever opens the session's interviewer link types a name
  (``display_name`` + ``livekit_identity`` + ``joined_at``).
* The overview (§5.6): what the setup screen shows, read-only.
"""

from __future__ import annotations

import logging
import re
import secrets
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from email_validator import EmailNotValidError, validate_email
from livekit import api
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import (
    InterviewStatus,
    ParticipantRole,
    SessionMode,
    SessionType,
    is_allowed_session_mode,
)
from app.config import settings
from app.models.interview import Interview
from app.models.session import InterviewSession, SessionParticipant
from app.schemas.session import UNTIMED_AI_KINDS
from app.services import (
    auth_service,
    case_sources,
    integrity_service,
    livekit_service,
    mail_service,
    recording_parts,
    snapshot_service,
    tts_cache,
)

logger = logging.getLogger(__name__)

# ----- candidate identity (B1, P11) ----------------------------------------------

PHONE_MIN_DIGITS = 9
PHONE_MAX_DIGITS = 15
LOOKUP_LIMIT = 20
_NOT_DIGIT = re.compile(r"[^0-9]")
# Enough of an address to look it up (the full check is ``parse_email``).
_EMAIL_SHAPE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def normalize_email(raw: str | None) -> str | None:
    """The email lower-cased and trimmed; None when empty."""
    value = (raw or "").strip().lower()
    return value or None


def normalize_phone(raw: str | None) -> str | None:
    """Digits only; a Vietnamese number written internationally (``+84…`` or
    ``84…``, 11+ digits) becomes its national form ``0…``. None without digits."""
    digits = _NOT_DIGIT.sub("", raw or "")
    if not digits:
        return None
    if digits.startswith("84") and len(digits) >= 11:
        national = digits[2:]
        digits = national if national.startswith("0") else "0" + national
    return digits


def is_phone(normalized: str | None) -> bool:
    """A normalised phone long enough to be a whole number (9-15 digits)."""
    return bool(normalized) and PHONE_MIN_DIGITS <= len(normalized) <= PHONE_MAX_DIGITS


def parse_phone(raw: str) -> str:
    """The normalised phone; ValueError when it is not a whole number."""
    phone = normalize_phone(raw)
    if not is_phone(phone):
        raise ValueError(
            f"Invalid phone number {raw!r}: use {PHONE_MIN_DIGITS}-{PHONE_MAX_DIGITS} digits"
        )
    return phone


def parse_email(raw: str) -> str:
    """The address checked (email-validator) and normalised; ValueError when invalid."""
    try:
        checked = validate_email(raw.strip(), check_deliverability=False)
    except EmailNotValidError as exc:
        raise ValueError(f"Invalid email {raw!r}: {exc}") from exc
    return checked.normalized.lower()


def _case_status(interview: Interview) -> str:
    """The case's status as the HR list shows it: its first session's.

    Read from the loaded sessions, never ``primary_session`` (which creates a
    session when there is none; these are read-only paths)."""
    sessions = sorted(interview.sessions, key=lambda s: s.order)
    return str(sessions[0].status) if sessions else str(InterviewStatus.DRAFT)


async def lookup(
    db: AsyncSession,
    *,
    email: str | None,
    phone: str | None,
    exclude: uuid.UUID | None,
    caller_id: uuid.UUID,
) -> dict:
    """Earlier cases of the person with this email or phone, newest first.

    Company-wide (every HR user's cases, P11): another HR user's case shows
    only its position, date, status and integrity counts. ``flagged`` = some
    match recorded at least one integrity event. Empty or unusable inputs
    are ignored (a half-typed address matches nothing)."""
    wanted_email = normalize_email(email)
    wanted_phone = normalize_phone(phone)
    conditions = []
    if wanted_email and _EMAIL_SHAPE.match(wanted_email):
        conditions.append(Interview.candidate_email == wanted_email)
    if is_phone(wanted_phone):
        conditions.append(Interview.candidate_phone == wanted_phone)
    if not conditions:
        return {"flagged": False, "matches": []}
    stmt = select(Interview).where(or_(*conditions))
    if exclude is not None:
        stmt = stmt.where(Interview.id != exclude)
    rows = (await db.scalars(
        stmt.order_by(Interview.created_at.desc()).limit(LOOKUP_LIMIT)
    )).all()
    counts = await integrity_service.counts_by_case(db, [r.id for r in rows])
    matches = []
    for row in rows:
        mine = row.created_by == caller_id
        kinds = counts.get(row.id, {})
        matches.append({
            "interview_id": row.id,
            "candidate_name": row.candidate_name if mine else None,
            "candidate_email": row.candidate_email if mine else None,
            "candidate_phone": row.candidate_phone if mine else None,
            "position": row.position,
            "created_at": row.created_at,
            "status": _case_status(row),
            "final_decision": row.final_decision if mine else None,
            "mine": mine,
            "integrity": {"events": sum(kinds.values()), "kinds": kinds},
        })
    return {"flagged": any(m["integrity"]["events"] for m in matches), "matches": matches}


def apply_candidate_update(
    interview: Interview,
    *,
    name: str | None = None,
    email: str | None = None,
    phone: str | None = None,
) -> None:
    """Edit the candidate card: None leaves a field alone, an empty email or
    phone clears it. ValueError (nothing changed) when a value is invalid."""
    clean_name = " ".join(name.split()) if name is not None else None
    if name is not None and not clean_name:
        raise ValueError("The candidate name cannot be empty")
    new_email = (parse_email(email) if email.strip() else None) if email is not None else None
    new_phone = (parse_phone(phone) if phone.strip() else None) if phone is not None else None
    if name is not None:
        interview.candidate_name = clean_name
    if email is not None:
        interview.candidate_email = new_email
    if phone is not None:
        interview.candidate_phone = new_phone


def case_out(interview: Interview) -> dict:
    """The case block of the overview (§5.6); also the candidate update's answer."""
    return {
        "id": interview.id,
        "candidate_name": interview.candidate_name,
        "candidate_email": interview.candidate_email,
        "candidate_phone": interview.candidate_phone,
        "position": interview.position,
        "language": interview.language or "en",
        "created_at": interview.created_at,
        "final_decision": interview.final_decision,
        "final_note": interview.final_note,
        "decided_at": interview.decided_at,
        "rollup_report": interview.rollup_report,
    }


# ----- the three phases (P1) -----------------------------------------------------

PHASE_TYPES = (SessionType.OA, SessionType.SCREENING, SessionType.TECHNICAL)


class PhaseError(Exception):
    """The case cannot take the three phases without moving its first session."""


def phase_sessions(
    sessions: Iterable[InterviewSession],
) -> list[InterviewSession | None]:
    """``[OA, screening, technical]``: the first session of each type, by order."""
    ordered = sorted(sessions, key=lambda s: s.order)
    return [next((s for s in ordered if s.type == kind), None) for kind in PHASE_TYPES]


def _blank(session: InterviewSession) -> bool:
    """Never approved nor designed: free to become the OA."""
    return (session.status in (InterviewStatus.DRAFT, InterviewStatus.CREATED)
            and not session.room_name and not session.structure)


async def ensure_phases(db: AsyncSession, interview: Interview) -> list[InterviewSession]:
    """The case's three phase sessions, created where missing (idempotent).

    Without an OA, the case's first session becomes it while still blank.
    The OA must BE the first session: its id is the case id, and every
    ``/interviews/{case id}/…`` route acts on the lowest-order session, so it
    can never move down (``PhaseError`` instead). A missing screening is
    added AI-led, a missing technical interview human-led, both DRAFT and
    unscheduled. The phases get the orders 1, 2, 3; any other session keeps
    its relative place after them. The caller commits."""
    interview.primary_session  # noqa: B018 — every case has its first session
    await db.flush()
    sessions = sorted(interview.sessions, key=lambda s: s.order)
    head = sessions[0]
    oa, screening, technical = phase_sessions(sessions)
    if oa is None and _blank(head):
        head.type, head.mode = SessionType.OA, SessionMode.PROCTORED
        oa, screening, technical = phase_sessions(sessions)
    if oa is not head:
        state = "has an OA that is not its first session" if oa else (
            f"first session is already a {head.status} {head.type} session"
        )
        raise PhaseError(
            f"This case {state}; the three phases need it as the OA. "
            "Create a new case for the three-phase flow."
        )
    if screening is None:
        screening = _new_session(db, interview, SessionType.SCREENING, SessionMode.AI_LED)
    if technical is None:
        technical = _new_session(db, interview, SessionType.TECHNICAL, SessionMode.HUMAN_LED)
    phases = [oa, screening, technical]
    others = [s for s in sessions if all(s is not p for p in phases)]
    await _renumber(db, phases + others)
    return phases


def _new_session(
    db: AsyncSession, interview: Interview, kind: SessionType, mode: SessionMode
) -> InterviewSession:
    created = InterviewSession(
        id=uuid.uuid4(), interview_id=interview.id, type=kind, mode=mode,
        status=InterviewStatus.DRAFT, assignment_finished=False, assistant_enabled=True,
    )
    db.add(created)
    return created


def reads_case_plan(target: InterviewSession) -> bool:
    """Whether running ``target`` needs the case's plan (and its test).

    The old single-session flow does: a screening without a structure (it
    is split from the plan at approval, task 3.17a), or one built from the
    plan's questions. An OA, a technical interview, or a screening on bank
    question sets (the three phases, SOW-13 P1) reads neither, so its
    approval never waits for the background planning."""
    if target.type in (SessionType.OA, SessionType.TECHNICAL):
        return False
    refs = [p.get("refs") or {} for p in (target.structure or {}).get("phases") or []]
    if any(r.get("from_case") == case_sources.PLAN_QUESTIONS for r in refs):
        return True
    return not any(r.get("question_set") for r in refs)


class ModeError(Exception):
    """The session's mode cannot change (HTTP 409)."""


_UNSCHEDULED = (InterviewStatus.DRAFT, InterviewStatus.CREATED)


def change_mode(target: InterviewSession, mode: str) -> None:
    """Switch a screening between AI-led and human-led until it is scheduled.

    ModeError for another session type or a session already scheduled (its
    link and the invites name the mode); ValueError for a pair the enums do
    not allow, or an AI-led structure with timed voice phases (D11)."""
    if target.type != SessionType.SCREENING:
        raise ModeError(
            f"Only a screening session can switch between AI-led and human-led "
            f"(this one is {target.type})"
        )
    if target.status not in _UNSCHEDULED or target.meeting_url:
        raise ModeError(
            f"The mode is fixed once the session is scheduled (it is {target.status})"
        )
    if not is_allowed_session_mode(target.type, mode):
        raise ValueError(f"A {target.type} session cannot be {mode}")
    if mode == SessionMode.AI_LED:
        timed = [
            str(p.get("id")) for p in (target.structure or {}).get("phases") or []
            if p.get("kind") in UNTIMED_AI_KINDS and p.get("minutes")
        ]
        if timed:
            raise ValueError(
                f"AI-led voice phases are untimed (D11); remove minutes from: {', '.join(timed)}"
            )
    target.mode = mode


async def _renumber(db: AsyncSession, ordered: list[InterviewSession]) -> None:
    """Orders 1..n for ``ordered`` without ever breaking the unique (case, order).

    Every session that must move (and every new one) first parks on its own
    negative order — a slot no row holds — then all take their final order."""
    if all(s.order == i for i, s in enumerate(ordered, start=1)):
        return
    for i, s in enumerate(ordered, start=1):
        if s.order != i:
            s.order = -i
    await db.flush()
    for i, s in enumerate(ordered, start=1):
        s.order = i
    await db.flush()


# ----- links and interviewers (P2) -----------------------------------------------

# A session HR may still mail interviewers about: approved and not over.
_LIVE = (InterviewStatus.SCHEDULED, InterviewStatus.IN_PROGRESS)
_INTERVIEWED = (SessionType.SCREENING, SessionType.TECHNICAL)
IDENTITY_PREFIX = "iv-"
NAME_MAX = 60


def interviewer_url(target: InterviewSession) -> str | None:
    """The session's interviewer link (screening / technical, once approved)."""
    if target.type not in _INTERVIEWED or not target.meeting_url:
        return None
    token = auth_service.create_interviewer_token(target.id, target.scheduled_at)
    return f"{settings.frontend_url.rstrip('/')}/join/{target.id}?t={token}"


def links(target: InterviewSession) -> dict:
    """``{candidate_url, interviewer_url}``; both null before the approval."""
    return {"candidate_url": target.meeting_url, "interviewer_url": interviewer_url(target)}


async def list_interviewers(db: AsyncSession, session_id: uuid.UUID) -> list[SessionParticipant]:
    """The session's interviewer rows: invited ones and those who joined."""
    return list((await db.scalars(
        select(SessionParticipant)
        .where(
            SessionParticipant.session_id == session_id,
            SessionParticipant.role == ParticipantRole.INTERVIEWER,
        )
        .order_by(
            SessionParticipant.created_at,
            SessionParticipant.email,
            SessionParticipant.display_name,
        )
    )).all())


def interviewer_out(row: SessionParticipant) -> dict:
    return {
        "id": row.id,
        "email": row.email,
        "display_name": row.display_name,
        "invited_at": row.invited_at,
        "joined_at": row.joined_at,
    }


async def add_interviewers(
    db: AsyncSession, target: InterviewSession, emails: list[str]
) -> list[SessionParticipant]:
    """Invite rows for the addresses not invited yet (in order, no repeats).

    ValueError naming every invalid address (nothing is added then). The
    caller commits, then mails them (``mail_interviewers``)."""
    valid: list[str] = []
    invalid: list[str] = []
    for raw in emails:
        try:
            valid.append(parse_email(raw))
        except ValueError:
            invalid.append(raw)
    if invalid:
        raise ValueError(f"Invalid email address: {', '.join(invalid)}")
    known = {p.email for p in await list_interviewers(db, target.id) if p.email}
    added = []
    for email in dict.fromkeys(valid):
        if email in known:
            continue
        row = SessionParticipant(
            session_id=target.id, role=ParticipantRole.INTERVIEWER, email=email
        )
        db.add(row)
        added.append(row)
    await db.flush()
    return added


async def mail_interviewers(
    db: AsyncSession,
    interview: Interview,
    target: InterviewSession,
    rows: list[SessionParticipant] | None = None,
) -> int:
    """Mail the interviewer link to the session's invited interviewers (or ``rows``).

    Only once the session is approved and not over; best-effort like every
    invite (``send_interviewer_invite`` never raises). ``invited_at`` marks
    each mail actually sent. Returns how many were sent.

    Always ends with a commit, even with nothing to save: the read must not
    leave the caller's session holding a transaction open behind a route
    that already committed (a background job may be writing meanwhile)."""
    url = interviewer_url(target)
    if url is None or target.status not in _LIVE:
        return 0
    if rows is None:
        rows = await list_interviewers(db, target.id)
    sent = 0
    for row in rows:
        if not row.email:
            continue
        result = await mail_service.send_interviewer_invite(
            interview, target, to=row.email, url=url
        )
        if result.sent:
            row.invited_at = datetime.now(UTC)
            sent += 1
    await db.commit()
    return sent


# ----- the interviewer link page -------------------------------------------------


async def interviewer_questions(db: AsyncSession, interview: Interview) -> list[dict]:
    """The questions of the bound screening session, ``[{id, text}]``.

    From the snapshot once taken, else resolved from the structure as the
    snapshot would be (nothing is stored). Ids number them as the
    Orchestrator does: ``"<phase id>:<index>"`` over the spoken phases.
    Any other session type has none."""
    target = interview.active_session
    if target.type != SessionType.SCREENING:
        return []
    snapshot = target.snapshot or await snapshot_service.build_snapshot(db, interview)
    out: list[dict] = []
    for phase in snapshot.get("phases") or []:
        if phase.get("kind") not in tts_cache.VOICE_KINDS:
            continue
        qset = (phase.get("resolved") or {}).get("question_set")
        if not isinstance(qset, dict):
            continue
        texts = [q.get("text") for q in qset.get("questions") or [] if q.get("text")]
        out += [{"id": f"{phase.get('id')}:{i}", "text": t} for i, t in enumerate(texts)]
    return out


def join_name(raw: str | None, default: str | None) -> str:
    """The name shown in the call: trimmed, 1-60 characters.

    ``default`` (the HR user's login) stands in for an empty name; a link
    holder has none. ValueError when there is no usable name."""
    name = " ".join((raw or "").split())
    if not name and default:
        name = " ".join(default.split())[:NAME_MAX]
    if not name:
        raise ValueError("Enter your name to join")
    if len(name) > NAME_MAX:
        raise ValueError(f"The name is too long (at most {NAME_MAX} characters)")
    return name


async def record_join(
    db: AsyncSession,
    target: InterviewSession,
    name: str,
    *,
    user_id: uuid.UUID | None = None,
) -> SessionParticipant:
    """The joined row for ``name``: the existing one with the same name (any
    case) keeps its LiveKit identity, else a new ``iv-<8 hex>`` identity.
    ``joined_at`` = now. The caller commits."""
    key = name.casefold()
    row = next(
        (p for p in await list_interviewers(db, target.id)
         if p.livekit_identity and (p.display_name or "").casefold() == key),
        None,
    )
    if row is None:
        row = SessionParticipant(
            session_id=target.id,
            role=ParticipantRole.INTERVIEWER,
            livekit_identity=f"{IDENTITY_PREFIX}{secrets.token_hex(4)}",
        )
        db.add(row)
    row.display_name = name
    row.joined_at = datetime.now(UTC)
    row.left_at = None
    if user_id is not None:
        row.user_id = user_id
    await db.flush()
    return row


def interviewer_livekit_token(room: str, identity: str, name: str, mode: str) -> str:
    """The interviewer's LiveKit grant (D19).

    Human-led: they ARE the interviewer — visible, camera + microphone, and
    data (the shared notepad, ``ui:mode`` / ``ui:problem``). AI-led or OA:
    they watch hidden and publish nothing. Never an agent dispatch."""
    if mode == SessionMode.HUMAN_LED:
        grants = api.VideoGrants(
            room_join=True, room=room, can_subscribe=True, can_publish=True,
            can_publish_data=True, can_publish_sources=list(livekit_service.CALL_SOURCES),
        )
    else:
        grants = api.VideoGrants(
            room_join=True, room=room, can_subscribe=True, can_publish=False,
            can_publish_data=False, hidden=True,
        )
    token = (
        api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
        .with_identity(identity)
        .with_name(name)
        .with_grants(grants)
        .with_ttl(timedelta(seconds=settings.livekit_token_ttl))
    )
    return token.to_jwt()


# ----- the overview (§5.6) ---------------------------------------------------------

# The recording fields the HR pages get (§5.3): no storage keys.
_RECORDING_FIELDS = (
    "id", "kind", "speaker", "display_name", "url", "started_at", "ended_at",
    "duration_s", "status",
)


def report_brief(report: dict | None) -> dict | None:
    """``{version, score, verdict_hint, summary}`` of a session report.

    Version 2 = the SOW-13 evaluator (score 0-100); an older (v1) report
    gives its ``overall_score`` / ``summary`` when it has them; else None."""
    if not report:
        return None
    if report.get("version") == 2:
        return {
            "version": 2,
            "score": report.get("score"),
            "verdict_hint": report.get("verdict_hint"),
            "summary": report.get("summary"),
        }
    score = report.get("overall_score")
    summary = report.get("summary")
    score = score if isinstance(score, (int, float)) and not isinstance(score, bool) else None
    summary = summary if isinstance(summary, str) and summary else None
    if score is None and summary is None:
        return None
    return {"version": 1, "score": score, "verdict_hint": None, "summary": summary}


async def phase_overview(db: AsyncSession, number: int, target: InterviewSession | None) -> dict:
    """One phase of the overview; a phase without a session has empty parts."""
    if target is None:
        return {"phase": number, "session": None}
    parts = await recording_parts.list_parts(db, target.id)
    return {
        "phase": number,
        "session": {
            "id": target.id,
            "type": str(target.type),
            "mode": str(target.mode),
            "status": str(target.status),
            "scheduled_at": target.scheduled_at,
            "structure": target.structure,
        },
        "links": links(target),
        "interviewers": [interviewer_out(p) for p in await list_interviewers(db, target.id)],
        "report": report_brief(target.report),
        "hr": {
            "evaluation": target.hr_evaluation,
            "decision": target.hr_decision,
            "evaluated_at": target.hr_evaluated_at,
        },
        "integrity": await integrity_service.summary(db, target.id),
        "recordings": [{k: p.get(k) for k in _RECORDING_FIELDS} for p in parts],
    }


async def overview(db: AsyncSession, interview: Interview) -> dict:
    """The setup screen's read model (§5.6). Read-only: a phase without a
    session is listed with ``session: null`` (nothing is created here)."""
    phases = phase_sessions(interview.sessions)
    return {
        "case": case_out(interview),
        "phases": [
            await phase_overview(db, number, target)
            for number, target in enumerate(phases, start=1)
        ],
    }
