"""One HR account (SOW-02 §2.1). No registration route exists."""
import ipaddress

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select

from ..db import get_db
from ..entities import User
from ..ratelimit import LOGIN, LoginLimiter
from ..security import Actor, hash_password, hr_token, require_hr, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Many addresses guessing one account: new addresses are blocked, those HR has signed in from are not, so a stranger who
# knows the email cannot lock HR out.
EMAIL_MAX_FAILS = 30
EMAIL = LoginLimiter(max_fails=EMAIL_MAX_FAILS)
_known: set[tuple[str, str]] = set()  # (email, address) of successful logins; a restart clears it


class Login(BaseModel):
    email: str
    password: str


class Password(BaseModel):
    current: str
    new: str


def _client_ip(request: Request) -> str:
    """First X-Forwarded-For hop (the Funnel/proxy sets it), else the socket peer."""
    fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    ip = fwd or (request.client.host if request.client else "unknown")
    try:
        if ipaddress.ip_address(ip).version == 6:  # one client owns a whole /64
            return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    except ValueError:
        pass
    return ip


@router.post("/login")
def login(body: Login, request: Request, db=Depends(get_db)):
    email = body.email.strip().lower()
    ip = _client_ip(request)
    if LOGIN.blocked(ip) or ((email, ip) not in _known and EMAIL.blocked(email)):  # before PBKDF2: a blocked client costs no CPU
        raise HTTPException(429, "too_many_attempts")
    u = db.scalars(select(User).where(User.email == email)).first()
    if not u or not verify_password(body.password, u.password_hash):
        LOGIN.fail(ip)
        EMAIL.fail(email)
        raise HTTPException(401, "invalid_credentials")
    EMAIL.reset(email)
    _known.add((email, ip))
    return {"token": hr_token(u.id, u.password_hash), "user": {"id": u.id, "email": u.email, "name": u.name}}


@router.get("/me")
def me(a: Actor = Depends(require_hr), db=Depends(get_db)):
    u = db.get(User, a.sub)
    if not u:
        raise HTTPException(401, "unknown_user")
    return {"id": u.id, "email": u.email, "name": u.name}


@router.put("/password")
def change_password(body: Password, a: Actor = Depends(require_hr), db=Depends(get_db)):
    u = db.get(User, a.sub)
    if not verify_password(body.current, u.password_hash):
        raise HTTPException(403, "wrong_password")
    if len(body.new) < 8:
        raise HTTPException(422, "password_too_short")
    u.password_hash = hash_password(body.new)
    db.commit()
    return {"ok": True, "token": hr_token(u.id, u.password_hash)}  # the old token is now revoked
