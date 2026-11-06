from datetime import datetime, timedelta, timezone

import bcrypt
from jose import JWTError, jwt

from app.config import settings


def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode(), bcrypt.gensalt()).decode()


def verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode(), hashed.encode())


def create_access_token(user_id: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.jwt_expire_minutes)
    payload = {"sub": user_id, "exp": expire}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_token(token: str) -> str:
    """Return the HR user_id (sub) or raise JWTError.

    Scoped tokens (the candidate link token) are refused: they share the
    signing key, and must never authenticate as an HR user.
    """
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except JWTError:
        raise
    if payload.get("scope") is not None:
        raise JWTError("Scoped token is not an HR session")
    sub = payload.get("sub")
    if sub is None:
        raise JWTError("Missing subject in token")
    return sub


# Candidate link token: proves "this browser was handed the invite link of
# interview X". It is NOT an identity — anyone the link is forwarded to holds
# it too — but it separates the candidate (one interview, candidate-facing
# routes only) from HR (JWT) and the internal services (service key).
CANDIDATE_SCOPE = "candidate"
# Valid until a day past the slot: covers a late start, a re-join and the
# session window itself. The routes' status/time gates still apply on top.
_CANDIDATE_TOKEN_GRACE = timedelta(days=1)


def create_candidate_token(interview_id, scheduled_at: datetime | None) -> str:
    """Sign the token embedded in the candidate's meeting link."""
    now = datetime.now(timezone.utc)
    start = scheduled_at or now
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    expire = (
        max(start, now)
        + timedelta(minutes=settings.session_window_minutes)
        + _CANDIDATE_TOKEN_GRACE
    )
    payload = {"sub": str(interview_id), "scope": CANDIDATE_SCOPE, "exp": expire}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_candidate_token(token: str) -> str:
    """Return the interview id a candidate token grants, or raise JWTError."""
    payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    if payload.get("scope") != CANDIDATE_SCOPE:
        raise JWTError("Not a candidate token")
    sub = payload.get("sub")
    if sub is None:
        raise JWTError("Missing subject in token")
    return sub
