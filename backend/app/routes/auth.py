"""One HR account (SOW-02 §2.1). No registration route exists."""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select

from ..db import get_db
from ..entities import User
from ..ratelimit import LOGIN
from ..security import Actor, hash_password, hr_token, require_hr, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


class Login(BaseModel):
    email: str
    password: str


class Password(BaseModel):
    current: str
    new: str


def _client_ip(request: Request) -> str:
    """First X-Forwarded-For hop (the Funnel/proxy sets it), else the socket peer."""
    fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return fwd or (request.client.host if request.client else "unknown")


@router.post("/login")
def login(body: Login, request: Request, db=Depends(get_db)):
    email = body.email.strip().lower()
    keys = (f"ip:{_client_ip(request)}", f"email:{email}")
    if LOGIN.blocked(*keys):  # before PBKDF2: a blocked client costs no CPU
        raise HTTPException(429, "too_many_attempts")
    u = db.scalars(select(User).where(User.email == email)).first()
    if not u or not verify_password(body.password, u.password_hash):
        LOGIN.fail(*keys)
        raise HTTPException(401, "invalid_credentials")
    LOGIN.reset(keys[1])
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
