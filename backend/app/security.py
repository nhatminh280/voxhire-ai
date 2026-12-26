"""Passwords, JWTs and the three kinds of callers (SOW-02 §2.6)."""
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, Header, HTTPException, Query

from . import config
from .db import get_db
from .entities import User


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000)
    return f"pbkdf2${salt}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000)
    return hmac.compare_digest(dk.hex(), digest)


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def encode(payload: dict, minutes: int) -> str:
    p = dict(payload)
    p["exp"] = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return jwt.encode(p, config.JWT_SECRET, algorithm="HS256")


def decode(token: str) -> dict:
    try:
        return jwt.decode(token, config.JWT_SECRET, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "token_expired")
    except jwt.PyJWTError:
        raise HTTPException(401, "invalid_token")


def pw_fingerprint(password_hash: str) -> str:
    """Short digest of the stored hash: changes with every password change, reveals nothing useful."""
    return sha256(password_hash)[:16]


def hr_token(user_id: str, password_hash: str) -> str:
    return encode({"scope": "hr", "sub": user_id, "pwf": pw_fingerprint(password_hash)}, 60 * 24 * 7)


def events_ticket(user_id: str, password_hash: str) -> str:
    """Opens only the HR live stream; goes in a URL (EventSource cannot send headers), so it is not a login."""
    return encode({"scope": "events", "sub": user_id, "pwf": pw_fingerprint(password_hash)}, 60 * 12)


def candidate_token(session_id: str, case_id: str, version: int, minutes: int = 60 * 24 * 45,
                    device: str | None = None) -> str:
    """With `device`: the token of the device that typed the code (entry_code.py); without: the mailed link."""
    p = {"scope": "candidate", "sub": session_id, "cid": case_id, "v": version}
    return encode(p | ({"d": device} if device else {}), minutes)


def interviewer_token(session_id: str, participant_id: str, name: str, device: str | None = None) -> str:
    p = {"scope": "interviewer", "sub": session_id, "pid": participant_id, "name": name}
    return encode(p | ({"d": device} if device else {}), 60 * 24 * 2)


def media_token(kind: str, ref: str) -> str:
    return encode({"scope": "media", "kind": kind, "ref": ref}, 60 * 24 * 7)


@dataclass
class Actor:
    scope: str  # hr | candidate | interviewer
    sub: str
    claims: dict

    @property
    def session_id(self) -> str:
        return self.sub


def actor(authorization: str = Header(default=""), token: str = Query(default=""), db=Depends(get_db)) -> Actor:
    raw = authorization.removeprefix("Bearer ").strip() or token
    if not raw:
        raise HTTPException(401, "missing_token")
    c = decode(raw)
    if c.get("scope") not in ("hr", "candidate", "interviewer"):
        raise HTTPException(401, "invalid_token")
    if c["scope"] == "hr":  # a password change (or a token minted before pwf existed) revokes the token
        u = db.get(User, c["sub"])
        if not u or c.get("pwf") != pw_fingerprint(u.password_hash):
            raise HTTPException(401, "token_revoked")
    return Actor(c["scope"], c["sub"], c)


def require_hr(a: Actor = Depends(actor)) -> Actor:
    if a.scope != "hr":
        raise HTTPException(403, "hr_only")
    return a


def session_member(sid: str, a: Actor, allow=("hr", "interviewer", "candidate")) -> Actor:
    """HR may touch any session; links only their own session."""
    if a.scope not in allow:
        raise HTTPException(403, "forbidden")
    if a.scope != "hr" and a.sub != sid:
        raise HTTPException(403, "wrong_session")
    return a
