"""One HR account (SOW-02 §2.1). No registration route exists."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from ..db import get_db
from ..entities import User
from ..security import Actor, hash_password, hr_token, require_hr, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


class Login(BaseModel):
    email: str
    password: str


class Password(BaseModel):
    current: str
    new: str


@router.post("/login")
def login(body: Login, db=Depends(get_db)):
    email = body.email.strip().lower()
    u = db.scalars(select(User).where(User.email == email)).first()
    if not u or not verify_password(body.password, u.password_hash):
        raise HTTPException(401, "invalid_credentials")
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
