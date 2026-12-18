"""Final report, roll-up, decision history, Complete + outcome mail (SOW-07); media for HR.

Tables: cases (rw) · case_decisions (rw) · sessions (r) · integrity_events (r) · recording_parts (r)
        transcript_lines (r)

  GET report ─▶ phases + reports + integrity strip (jump = t − part.start − 5 s) + transcript (− 2 s)
  decision (Save, no mail) ─▶ Complete (hire|reject, template preview, send) ─▶ case locked ─▶ Reopen
"""
import logging
import os

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select

from .. import case_files, config, mail, media_store, security
from .. import orchestrator as orch
from .. import services as sv
from ..db import get_db
from ..entities import (Case, CaseDecision, IntegrityEvent, RecordingPart, TranscriptLine, log, now)
from ..security import require_hr
from .hr import get_case

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["reports"], dependencies=[Depends(require_hr)])
media = APIRouter(prefix="/api/media", tags=["media"])


def part_for(parts: list[RecordingPart], t: float):
    """The part covering t (latest start ≤ t), as built in the POC."""
    best = None
    for p in parts:
        st = sv.ts(p.started_at)
        en = sv.ts(p.ended_at or p.last_chunk_at) + 15
        if st - 2 <= t <= en and (best is None or st > sv.ts(best.started_at)):
            best = p
    return best


def jump(parts, t: float | None, back: float) -> dict | None:
    if t is None:
        return None
    p = part_for(parts, t)
    if not p:
        return None
    if p.status == "deleted":
        return {"deleted": True}
    return {"recording_id": p.id, "seek_s": round(max(0.0, t - sv.ts(p.started_at) - back), 2),
            "status": p.status, "url": f"/api/media/recordings/{p.id}?token={security.media_token('rec', p.id)}"}


@router.get("/cases/{cid}/report")
def final_report(cid: str, db=Depends(get_db)):
    c = get_case(db, cid)
    phases, strip = [], []
    for s in c.sessions:
        parts = list(db.scalars(select(RecordingPart).where(RecordingPart.session_id == s.id).order_by(RecordingPart.started_at)))
        evs = []
        if sv.integrity_shown(s):  # Phase 1/3, and Phase 2 when proctored (#28)
            for e in db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == s.id).order_by(IntegrityEvent.started_at)):
                if (e.details or {}).get("superseded_by"):
                    continue  # merged into another checkpoint (#18)
                d = sv.event_dict(e)
                d["jump"] = jump(parts, sv.ts(e.started_at), 5)
                d["frame_urls"] = [f"/api/media/frames/{e.id}/{i}?token={security.media_token('frame', e.id)}" for i in range(e.frames)]
                d["phase"] = s.order
                evs.append(d)
                if e.counted:
                    strip.append(d)
        lines = [{"speaker": l.speaker, "role": l.role, "text": l.text, "t": l.t, "jump": jump(parts, l.t, 2)}
                 for l in db.scalars(select(TranscriptLine).where(TranscriptLine.session_id == s.id).order_by(TranscriptLine.t))]
        rep = s.report
        if rep:
            rep = dict(rep)
            items = []
            for it in rep.get("items", []):
                it = dict(it)
                it["evidence"] = [dict(ev, jump=jump(parts, ev.get("t"), 2)) for ev in it.get("evidence", [])]
                items.append(it)
            rep["items"] = items
            rep["criteria"] = [dict(c, evidence=[dict(ev, jump=jump(parts, ev.get("t"), 2)) for ev in c.get("evidence", [])])
                               for c in rep.get("criteria", [])]
            integ = rep.get("integrity")
            if isinstance(integ, dict) and isinstance(integ.get("risk"), dict):  # the brain's findings (#33): ▶ t − 5 s,
                rk = dict(integ["risk"])  # also for a finding with no event (a recording gap computed from the parts)
                rk["findings"] = [dict(f, jump=jump(parts, f.get("t"), 5)) for f in rk.get("findings") or []]
                rep["integrity"] = {**integ, "risk": rk}
        phases.append(sv.session_dict(db, s) | {
            "report": rep, "events": evs, "transcript": lines,
            "candidate_questions": [dict(q, jump=jump(parts, q["t"], 2)) for q in orch.candidate_questions(s)],
            "recordings": [{"id": p.id, "started_at": sv.iso(p.started_at), "ended_at": sv.iso(p.ended_at), "status": p.status,
                            "url": f"/api/media/recordings/{p.id}?token={security.media_token('rec', p.id)}"} for p in parts],
            "oa_detail": (s.oa_state or {}).get("result") if s.type == "oa" else None})
    stale = bool(c.rollup_generated_at and sv.aware(c.changed_at) > sv.aware(c.rollup_generated_at))
    return {"case": sv.case_dict(db, c), "phases": phases, "integrity_strip": sorted(strip, key=lambda e: e["started_at"]),
            "rollup": c.rollup, "rollup_status": c.rollup_status, "rollup_stale": stale,
            "decisions": decisions(cid, db)}


@router.post("/cases/{cid}/rollup", status_code=202)
def refresh_rollup(cid: str, db=Depends(get_db)):
    get_case(db, cid)
    sv.schedule_rollup(cid)
    return {"status": "pending"}


@router.get("/cases/{cid}/decisions")
def decisions(cid: str, db=Depends(get_db)):
    return [{"id": d.id, "decision": d.decision, "note": d.note, "decided_at": sv.iso(d.decided_at),
             "completed": d.completed, "mail_template": d.mail_template, "mail_subject": d.mail_subject,
             "mail_status": d.mail_status, "mail_sent_at": sv.iso(d.mail_sent_at)}
            for d in db.scalars(sv.select_decisions(cid))]


class DecisionIn(BaseModel):
    decision: str
    note: str | None = None


def _check_decision(body: DecisionIn):
    if body.decision not in ("hire", "reject", "hold"):
        raise HTTPException(422, "bad_decision")
    if body.decision == "reject" and not (body.note or "").strip():
        raise HTTPException(422, "note_required_for_reject")


@router.post("/cases/{cid}/decision")
def save_decision(cid: str, body: DecisionIn, db=Depends(get_db)):
    """Save = a draft for HR: no mail, case stays open."""
    c = get_case(db, cid)
    sv.ensure_case_open(c)
    _check_decision(body)
    c.final_decision, c.final_note, c.decided_at = body.decision, body.note, now()
    db.add(CaseDecision(case_id=cid, decision=body.decision, note=body.note))
    log(db, "decision_saved", cid, decision=body.decision)
    db.commit()
    return decisions(cid, db)


def outcome(c: Case, decision: str) -> dict:
    tpl = f"outcome_{decision}"
    subject, body = mail.render(tpl, c.language, candidate_name=c.candidate_name, position=c.position)
    return {"template": f"{tpl}.{c.language}", "to": c.candidate_email, "subject": subject, "body": body}


@router.get("/cases/{cid}/outcome-mail")
def outcome_preview(cid: str, decision: str, db=Depends(get_db)):
    if decision not in ("hire", "reject"):
        raise HTTPException(422, "hire_or_reject")
    c = get_case(db, cid)
    prev = db.scalars(select(CaseDecision).where(CaseDecision.case_id == cid, CaseDecision.mail_status == "sent")
                      .order_by(CaseDecision.decided_at.desc())).first()
    return outcome(c, decision) | {"already_sent_at": sv.iso(prev.mail_sent_at) if prev else None}


class CompleteIn(BaseModel):
    decision: str
    note: str | None = None
    send_mail: bool = True
    subject: str | None = None
    body: str | None = None


@router.post("/cases/{cid}/complete")
def complete(cid: str, body: CompleteIn, db=Depends(get_db)):
    c = sv.lock_case(db, cid)  # first: a double click / second tab waits here and sees completed_at, so one mail only
    if not c:
        raise HTTPException(404, "case_not_found")
    if c.completed_at:
        raise HTTPException(409, "already_completed")
    if body.decision not in ("hire", "reject"):
        raise HTTPException(422, "hold_cannot_complete")
    _check_decision(DecisionIn(decision=body.decision, note=body.note))
    m = outcome(c, body.decision)
    subject, text = (body.subject or m["subject"]).strip(), (body.body or m["body"])
    d = CaseDecision(case_id=cid, decision=body.decision, note=body.note, completed=True,
                     mail_template=m["template"], mail_subject=subject, mail_body=text)
    d.mail_status = "sending" if body.send_mail else "not sent (HR informed the candidate otherwise)"
    db.add(d)
    c.final_decision, c.final_note, c.decided_at, c.completed_at = body.decision, body.note, now(), now()
    log(db, "case_completed", cid, decision=body.decision, mail=d.mail_status)
    to = c.candidate_email
    db.commit()  # releases the case lock and shows the completion: a racing second call now gets 409 and sends nothing
    if body.send_mail:
        did = d.id
        status = mail.send(to, subject, text)  # outside any lock (SMTP can be slow)
        d = db.get(CaseDecision, did)
        d.mail_status = status
        d.mail_sent_at = now() if status == "sent" else None
        db.commit()
    return {"mail_status": d.mail_status, "decisions": decisions(cid, db)}


@router.post("/cases/{cid}/complete/resend")
def resend_outcome(cid: str, db=Depends(get_db)):
    c = get_case(db, cid)
    d = db.scalars(select(CaseDecision).where(CaseDecision.case_id == cid, CaseDecision.completed.is_(True))
                   .order_by(CaseDecision.decided_at.desc())).first()
    if not c.completed_at or not d or not d.mail_subject:
        raise HTTPException(409, "nothing_to_resend")
    d.mail_status = mail.send(c.candidate_email, d.mail_subject, d.mail_body or "")
    d.mail_sent_at = now() if d.mail_status == "sent" else d.mail_sent_at
    db.commit()
    return {"mail_status": d.mail_status}


class ReopenIn(BaseModel):
    reason: str


@router.post("/cases/{cid}/reopen")
def reopen(cid: str, body: ReopenIn, db=Depends(get_db)):
    c = get_case(db, cid)
    if not c.completed_at:
        raise HTTPException(409, "not_completed")
    c.completed_at = None
    log(db, "case_reopened", cid, reason=body.reason)
    db.commit()
    return sv.case_dict(db, c)


class HoldIn(BaseModel):
    legal_hold: bool


@router.put("/cases/{cid}/legal-hold")
def legal_hold(cid: str, body: HoldIn, db=Depends(get_db)):
    c = get_case(db, cid)
    c.legal_hold = body.legal_hold
    db.commit()
    return {"legal_hold": c.legal_hold}


# ─── media (presigned-style media tokens; HR only — candidates never read recordings) ───

def _media_claim(token: str, kind: str, ref: str):
    c = security.decode(token)
    if c.get("scope") != "media" or c.get("kind") != kind or c.get("ref") != ref:
        raise HTTPException(403, "bad_media_token")


@media.get("/recordings/{rid}")
def recording_file(rid: str, token: str, db=Depends(get_db)):
    _media_claim(token, "rec", rid)
    p = db.get(RecordingPart, rid)
    if not p:
        raise HTTPException(404, "not_found")
    if p.status == "deleted":
        raise HTTPException(410, f"deleted after {config.RETENTION_DAYS} days")
    if media_store.enabled():  # the player downloads from the bucket, not through this server
        try:
            if media_store.exists(p.session_id, rid):
                return RedirectResponse(media_store.view_url(p.session_id, rid), status_code=307)
        except media_store.StoreError:
            logger.warning("media: bucket unreachable for part %s; serving the copy on disk", rid, exc_info=True)
    path = os.path.join(sv.part_dir(p.session_id), f"{rid}.webm")
    if not os.path.exists(path):
        raise HTTPException(425, "video_processing")
    return FileResponse(path, media_type="video/webm")


@media.get("/frames/{eid}/{i}")
def frame_file(eid: str, i: int, token: str, db=Depends(get_db)):
    _media_claim(token, "frame", eid)
    e = db.get(IntegrityEvent, eid)
    if not e:
        raise HTTPException(404, "not_found")
    path = os.path.join(config.MEDIA_DIR, e.session_id, "integrity", eid, f"{i}.jpg")
    if not os.path.exists(path):
        raise HTTPException(404, "not_found")
    return FileResponse(path, media_type="image/jpeg")


@media.get("/case-files/{cid}/{kind}")
def case_file(cid: str, kind: str, token: str):
    """A JD / CV file HR attached (link from GET /cases/{cid}/files): the bucket's presigned GET, or the copy on disk."""
    _media_claim(token, "doc", f"{cid}/{kind}")
    try:
        t = case_files.open_target(cid, kind) if kind in case_files.KINDS else None
    except media_store.StoreError:
        logger.warning("media: bucket unreachable for the %s file of case %s", kind, cid, exc_info=True)
        raise HTTPException(503, "files_unavailable") from None
    if t is None:
        raise HTTPException(404, "not_found")
    if "url" in t:
        return RedirectResponse(t["url"], status_code=307)
    inline = t["ctype"].startswith(("application/pdf", "text/plain"))
    return FileResponse(t["path"], media_type=t["ctype"],
                        headers={"Content-Disposition": media_store.content_disposition(t["name"], inline)})
