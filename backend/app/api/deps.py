import uuid
from dataclasses import dataclass
from typing import Callable, Optional

from fastapi import Depends, Header, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.databases.session import get_session
from app.models.interview import Interview
from app.models.user import User
from app.services import candidate_session
from app.services.auth_service import (
    decode_candidate_token,
    decode_interviewer_token,
    decode_token,
)
from app.services.session_service import case_id_of, resolve_interview

_bearer = HTTPBearer()
_bearer_optional = HTTPBearer(auto_error=False)


async def get_current_user(
    creds: HTTPAuthorizationCredentials = Depends(_bearer),
    session: AsyncSession = Depends(get_session),
) -> User:
    try:
        user_id = decode_token(creds.credentials)
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = await session.get(User, uuid.UUID(user_id))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


async def get_current_user_optional(
    creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_optional),
    session: AsyncSession = Depends(get_session),
) -> Optional[User]:
    """The HR user when a valid Bearer token is present, else None.

    Routes that only sometimes require auth (e.g. join-token role=hr) enforce
    the token's PRESENCE themselves — so a missing token is not an error here,
    while an invalid or expired one still is.
    """
    if creds is None:
        return None
    try:
        user_id = decode_token(creds.credentials)
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = await session.get(User, uuid.UUID(user_id))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


@dataclass(frozen=True)
class Principal:
    """Who is calling an interview route: the internal services, the owning
    HR user, the holder of that interview's candidate link token, or the
    holder of one session's interviewer link token (SOW-13 P2)."""

    kind: str  # "service" | "hr" | "candidate" | "interviewer"
    user: Optional[User] = None


async def _hr_user(token: str, session: AsyncSession) -> Optional[User]:
    """The HR user behind a Bearer token, or None when it is not a valid one."""
    try:
        user_id = decode_token(token)
        return await session.get(User, uuid.UUID(user_id))
    except (JWTError, ValueError):
        return None


def interview_access(
    *, candidate: bool, interviewer: bool = False, check_session: bool = True
) -> Callable:
    """Dependency factory guarding one interview's routes.

    Accepts, in order: the internal service key (``X-Service-Key``), the HR
    user who owns the interview (Bearer JWT, or ``access_token`` query for
    EventSource, which cannot send headers), — only when ``candidate`` is
    True — the candidate link token for THIS interview (``X-Candidate-Token``
    header, or ``ct`` query for EventSource), and — only when ``interviewer``
    is True — the interviewer link token for THIS session
    (``X-Interviewer-Token`` header, or ``it`` query; SOW-13 P2).
    Anything else is 401; a valid credential for the wrong interview or a
    staff-only route is 403.

    One candidate session at a time (services/candidate_session.py): a
    candidate WRITE (any non-GET) from a page that does not hold the live
    lease (``X-Candidate-Session``) is 409 ``session_superseded``.
    ``check_session=False`` exempts the lease routes themselves.
    """

    async def _dep(
        request: Request,
        interview_id: uuid.UUID,
        x_service_key: Optional[str] = Header(None, alias="X-Service-Key"),
        x_candidate_token: Optional[str] = Header(None, alias="X-Candidate-Token"),
        x_candidate_session: Optional[str] = Header(None, alias="X-Candidate-Session"),
        x_interviewer_token: Optional[str] = Header(None, alias="X-Interviewer-Token"),
        access_token: Optional[str] = Query(None),
        ct: Optional[str] = Query(None),
        it: Optional[str] = Query(None),
        creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_optional),
        session: AsyncSession = Depends(get_session),
    ) -> Principal:
        if x_service_key is not None:
            return _service_principal(x_service_key)
        bearer = creds.credentials if creds else access_token
        user = await _hr_user(bearer, session) if bearer else None
        if user is not None:
            return await _owner_principal(user, interview_id, session)
        cand = x_candidate_token or ct
        if cand:
            # the link token grants the whole case, so every session of it
            case_id = await case_id_of(session, interview_id)
            principal = _candidate_principal(cand, case_id, allowed=candidate)
            if check_session and request.method not in ("GET", "HEAD", "OPTIONS"):
                await _check_candidate_session(interview_id, x_candidate_session, session)
            return principal
        iv = x_interviewer_token or it
        if iv:
            return _interviewer_principal(iv, interview_id, allowed=interviewer)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return _dep


async def _check_candidate_session(
    interview_id: uuid.UUID, session_id: Optional[str], session: AsyncSession
) -> None:
    interview = await resolve_interview(session, interview_id)
    if interview is not None and not candidate_session.may_write(interview, session_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "session_superseded",
                "message": "This interview is open in another tab or device.",
            },
        )


def _service_principal(key: str) -> Principal:
    expected = settings.internal_service_key
    if expected and key == expected:
        return Principal("service")
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid service key"
    )


async def _owner_principal(
    user: User, interview_id: uuid.UUID, session: AsyncSession
) -> Principal:
    # A missing interview passes through: the route's own lookup 404s it.
    # A session id is checked against the owner of its interview.
    case_id = await case_id_of(session, interview_id)
    owner = await session.scalar(
        select(Interview.created_by).where(Interview.id == case_id)
    )
    if owner is not None and owner != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the HR user who created this interview may access it",
        )
    return Principal("hr", user)


def _candidate_principal(
    token: str, interview_id: uuid.UUID, *, allowed: bool
) -> Principal:
    try:
        granted = decode_candidate_token(token)
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired interview link",
        )
    if not allowed or granted != str(interview_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This interview link does not grant access here",
        )
    return Principal("candidate")


def _interviewer_principal(
    token: str, session_id: uuid.UUID, *, allowed: bool
) -> Principal:
    """The interviewer link grants exactly one session (its ``sub``)."""
    try:
        granted = decode_interviewer_token(token)
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired interviewer link",
        )
    if not allowed or granted != str(session_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This interviewer link does not grant access here",
        )
    return Principal("interviewer")


# Route guards (attach via ``dependencies=[...]`` or as a parameter).
CANDIDATE_OR_STAFF = Depends(interview_access(candidate=True))
STAFF_ONLY = Depends(interview_access(candidate=False))
# SOW-13: routes an interviewer (link token for this session) may call too.
INTERVIEWER_OR_STAFF = Depends(interview_access(candidate=False, interviewer=True))
PARTICIPANT_OR_STAFF = Depends(interview_access(candidate=True, interviewer=True))


async def require_hr_or_service(
    x_service_key: Optional[str] = Header(None, alias="X-Service-Key"),
    creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_optional),
    session: AsyncSession = Depends(get_session),
) -> Optional[User]:
    """Accept either an HR JWT Bearer token or the internal service key.

    Used on endpoints that both HR (browser) and the ai-services layer call.
    Returns the User object for JWT auth, None for service-key auth.
    """
    if x_service_key is not None:
        key = settings.internal_service_key
        if key and x_service_key == key:
            return None
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid service key",
        )
    if creds is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        user_id = decode_token(creds.credentials)
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = await session.get(User, uuid.UUID(user_id))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user
