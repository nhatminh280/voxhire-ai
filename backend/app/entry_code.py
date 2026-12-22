"""One-time code before a mailed link opens anything (LINK_OTP): whoever holds the link must also read the mailbox.

State: sessions.live["verify"][who], who = "candidate" or a participant id:
  {link, codes: {mail|hr: {hash, exp, tries}}, sent: [epoch…], mails, device, devices}
  link = the address and link version it belongs to (either changes → start over)
  codes = what may be typed now; HR's has its own slot, so the link's holder cannot replace it
  device = hash of the one device let in · devices = how many so far

  send ─▶ code by mail (or HR reads one out: entry-code) ─▶ check ─▶ device secret, kept in the token as claim `d`
A new device needs a new code and takes the place of the old one, whose calls get 409 device_replaced.
"""
import hashlib
import hmac
import secrets
import time

from fastapi import HTTPException

from . import config, events, mail, security
from . import services as sv
from .entities import PhaseSession, log

CANDIDATE = "candidate"
TTL_S = 600
TRIES = {"mail": 5, "hr": 20}  # HR's lasts longer: wrong guesses by someone else with the link must not end it
RESEND_S = 60
MAX_PER_HOUR = 5
MAX_PER_LINK = 30
OPEN = ("invited", "in_progress")


def applies(email: str | None) -> bool:
    """An open link (no address) has nowhere to send a code: it works as before."""
    return bool(config.LINK_OTP and email)


def _link(s: PhaseSession, who: str, email: str) -> str:
    return security.sha256(f"{s.link_version if who == CANDIDATE else 0}:{email}")


def state(s: PhaseSession, who: str, email: str) -> dict:
    st = ((s.live or {}).get("verify") or {}).get(who) or {}
    link = _link(s, who, email)
    return dict(st) if st.get("link") == link else {"link": link}


def verified(s: PhaseSession, who: str, email: str, device: str | None) -> bool:
    known = state(s, who, email).get("device")
    return bool(known and device) and hmac.compare_digest(known, security.sha256(device))


def require(s: PhaseSession, who: str, email: str | None, device: str | None):
    if applies(email) and not verified(s, who, email, device):
        raise HTTPException(409, "device_replaced") if device else HTTPException(403, "verify_required")


def mask(email: str) -> str:
    name, _, domain = email.partition("@")
    return f"{name[:1]}***@{domain}"


def _digest(sid: str, who: str, code: str) -> str:
    return hmac.new(config.JWT_SECRET.encode(), f"{sid}:{who}:{code}".encode(), hashlib.sha256).hexdigest()


def _open_session(db, sid: str, who: str) -> PhaseSession:
    s = sv.lock_session(db, sid, case=False)
    if s is None:
        raise HTTPException(404, "not_found")
    if s.status not in OPEN and not (who != CANDIDATE and s.status == "evaluating"):  # scorecards come after the call
        raise HTTPException(409, f"phase_{s.status}")
    return s


def _save(s: PhaseSession, who: str, st: dict):
    live = dict(s.live or {})
    live["verify"] = {**(live.get("verify") or {}), who: st}
    s.live = live


def new_code(db, sid: str, who: str, email: str, *, by_hr: bool = False) -> str:
    s = _open_session(db, sid, who)
    st, t = state(s, who, email), time.time()
    if by_hr:
        log(db, "entry_code", s.case_id, s.id, who=who)
    else:
        sent = [x for x in st.get("sent", []) if t - x < 3600]
        if sent and t - sent[-1] < RESEND_S:
            raise HTTPException(429, "code_wait")
        if len(sent) >= MAX_PER_HOUR or st.get("mails", 0) >= MAX_PER_LINK:
            raise HTTPException(429, "code_limit")
        st |= {"sent": [*sent, t], "mails": st.get("mails", 0) + 1}
    code = f"{secrets.randbelow(10**6):06d}"
    slot = {"hash": _digest(sid, who, code), "exp": t + TTL_S, "tries": 0}
    st["codes"] = {**st.get("codes", {}), "hr" if by_hr else "mail": slot}
    _save(s, who, st)
    db.commit()
    return code


def _unsend(db, sid: str, who: str, email: str):
    """The mail did not go out: it uses up no wait and no limit."""
    s = _open_session(db, sid, who)
    st = state(s, who, email)
    if st.get("sent"):
        _save(s, who, {**st, "sent": st["sent"][:-1], "mails": st["mails"] - 1})
    db.commit()


def send(db, s: PhaseSession, who: str, email: str | None, name: str) -> dict:
    if not applies(email):
        raise HTTPException(409, "verify_off")
    code = new_code(db, s.id, who, email)  # committed: no row is locked while the mail goes out
    c = s.case
    subject, body = mail.render("entry_code", c.language, name=name, code=code, position=c.position, minutes=TTL_S // 60)
    if mail.send(email, subject, body) != "sent":
        _unsend(db, s.id, who, email)
        raise HTTPException(503, "code_mail_failed")
    return {"ok": True, "resend_s": RESEND_S}


def check(db, sid: str, who: str, email: str | None, code: str) -> str:
    """→ the secret of the device now let in."""
    if not applies(email):
        raise HTTPException(409, "verify_off")
    s = _open_session(db, sid, who)
    st, t = state(s, who, email), time.time()
    codes = {k: dict(c) for k, c in st.get("codes", {}).items() if t <= c["exp"] and c["tries"] < TRIES[k]}
    if not codes:
        raise HTTPException(410, "code_expired")
    typed = _digest(sid, who, code)
    if not any(hmac.compare_digest(c["hash"], typed) for c in codes.values()):
        for c in codes.values():
            c["tries"] += 1
        _save(s, who, {**st, "codes": codes})
        db.commit()
        raise HTTPException(422, "code_wrong")
    device = secrets.token_urlsafe(24)
    n = st.get("devices", 0) + 1
    _save(s, who, {**st, "codes": {}, "device": security.sha256(device), "devices": n})
    log(db, "device_verified", s.case_id, s.id, who=who, device=n, during=s.status)
    db.commit()
    if n > 1:
        events.publish("phase_changed", case_id=s.case_id, session_id=s.id)
    return device


def entry_dict(s: PhaseSession, who: str, email: str | None) -> dict | None:
    """For HR's link list; None = this link needs no code."""
    if not applies(email):
        return None
    st = state(s, who, email)
    return {"verified": bool(st.get("device")), "devices": st.get("devices", 0)}
