"""Email / phone normalisation (SOW-01 §5). Mirrored in frontend/src/lib/normalize.js."""
import re

from fastapi import HTTPException


def email(v: str | None) -> str | None:
    if not v or not v.strip():
        return None
    v = v.strip().lower()
    if "@" in v:
        local, _, domain = v.rpartition("@")
        try:
            domain = domain.encode("idna").decode()
        except UnicodeError:
            pass
        v = f"{local}@{domain}"
    return v


def phone(v: str | None, strict: bool = True) -> str | None:
    if not v or not v.strip():
        return None
    d = re.sub(r"\D", "", v)
    if d.startswith("84") and len(d) in (11, 12):
        d = "0" + d[2:]
    if len(d) < 9 or len(d) > 15:
        if strict:
            raise HTTPException(422, "invalid_phone")
        return None
    return d


def name(v: str) -> str:
    return " ".join((v or "").split())
