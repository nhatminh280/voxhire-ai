"""HR routes: candidates, cases, phases, people, reschedule answers, evaluation, review, bank.

Tables: candidates (rw) · cases (rw) · sessions (rw) · participants (rw) · reschedule_requests (rw)
        integrity_events (rw review) · problems (rw) · question_sets (r) · activity_log (w)

  POST /cases ─▶ candidates (dedup by email_norm | phone_norm) + cases + 3 sessions   (one transaction)
  PUT structure ─▶ POST invite (gate: prev phase pass | skipped | override) ─▶ mails + .ics
  PUT schedule (Change timeline) ─▶ link_version + 1 ─▶ mails ─▶ request accepted
"""
import asyncio
import logging
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from .. import bank, case_files, config, entry_code, evaluator, events, media_store, normalize, security
from .. import orchestrator as orch
from .. import services as sv
from ..db import get_db
from ..entities import (Activity, Candidate, Case, IntegrityEvent, Participant, PhaseSession, Problem,
                      QuestionSet, RescheduleRequest, User, log, now)
from ..security import Actor, require_hr

logger = logging.getLogger("hr")
router = APIRouter(prefix="/api", tags=["hr"], dependencies=[Depends(require_hr)])
DEFAULT_MINUTES = {"oa": 60, "screening": 30, "interview": 60}
INTRO_SET = {"en": "00000000-0000-4000-8000-000000034001", "vi": "00000000-0000-4000-8000-000000034002"}


def get_case(db, cid: str) -> Case:
    c = db.get(Case, cid)
    if not c:
        raise HTTPException(404, "case_not_found")
    return c


def get_session(db, sid: str, lock: bool = False, case: bool = True) -> PhaseSession:
    s = sv.lock_session(db, sid, case=case) if lock else db.get(PhaseSession, sid)
    if not s:
        raise HTTPException(404, "session_not_found")
    return s


# ─── candidates + duplicate check (SOW-01 §4) ────────────────────────────────

@router.get("/candidates/lookup")
def lookup(email: str = "", phone: str = "", exclude_case: str = "", db=Depends(get_db)):
    e, p = normalize.email(email), normalize.phone(phone, strict=False)
    if not e and not p:
        return {"flagged": False, "signals": False, "candidates": []}
    conds = []
    if e:
        conds.append(Candidate.email_norm == e)
    if p:
        conds.append(Candidate.phone_norm == p)
    out, flagged, signals = [], False, False
    for cand in db.scalars(select(Candidate).where(or_(*conds))):
        cases = []
        for c in db.scalars(select(Case).where(Case.candidate_id == cand.id, Case.id != (exclude_case or ""))
                            .order_by(Case.created_at.desc())):
            conf = unrev = 0
            kinds: dict[str, int] = {}
            for s in c.sessions:
                for ev in db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == s.id, IntegrityEvent.counted.is_(True))):
                    if ev.review_status == "dismissed":
                        continue
                    conf += ev.review_status == "confirmed"
                    unrev += ev.review_status == "unreviewed"
                    kinds[ev.kind] = kinds.get(ev.kind, 0) + 1
            reached = max([s.order for s in c.sessions if s.status not in ("draft", "canceled", "skipped")] or [0])
            last_fail = next((s.order for s in c.sessions if s.hr_decision == "fail"), None)
            status = "completed" if c.completed_at else (f"phase {last_fail} failed" if last_fail else "open")
            cases.append({"interview_id": c.id, "position": c.position, "created_month": c.created_at.strftime("%Y-%m"),
                          "status": status, "phase_reached": reached, "final_decision": c.final_decision,
                          "integrity": {"confirmed": conf, "unreviewed": unrev, "kinds": kinds},
                          "confirmed_at": None})
            flagged |= conf > 0
            signals |= unrev > 0
        if not cases:
            continue
        match = [m for m, ok in (("email", e and cand.email_norm == e), ("phone", p and cand.phone_norm == p)) if ok]
        out.append({"id": cand.id, "match": match, "full_name": cand.full_name, "cases": cases})
    if out:
        log(db, "candidate_lookup", detail_email=e, detail_phone=p, matches=[c["id"] for c in out])
        db.commit()
    return {"flagged": flagged, "signals": signals and not flagged or signals, "candidates": out}


# ─── cases (SOW-01 §6, SOW-08) ───────────────────────────────────────────────

class CandidateIn(BaseModel):
    name: str
    email: str | None = None
    phone: str | None = None


class CaseIn(BaseModel):
    candidate: CandidateIn | None = None
    candidate_id: str | None = None
    override_reason: str | None = None  # "different person" from the modal
    position: str
    language: str = "en"
    jd_text: str | None = None
    cv_text: str | None = None


def default_screening(db, lang: str) -> dict:
    qs = db.get(QuestionSet, INTRO_SET.get(lang, INTRO_SET["en"]))
    return {"questions": list(qs.questions) if qs else [], "followups_max": 3, "source_set": qs.id if qs else None}


@router.post("/cases")
def create_case(body: CaseIn, a: Actor = Depends(require_hr), db=Depends(get_db)):
    if body.candidate_id:
        cand = db.get(Candidate, body.candidate_id)
        if not cand:
            raise HTTPException(404, "candidate_not_found")
        name = normalize.name(body.candidate.name) if body.candidate else cand.full_name
        email = body.candidate.email if body.candidate else cand.email_norm
        phone = body.candidate.phone if body.candidate else cand.phone_norm
        cand.full_name = name
    else:
        if not body.candidate or not body.candidate.name.strip():
            raise HTTPException(422, "candidate_required")
        name, email, phone = normalize.name(body.candidate.name), body.candidate.email, body.candidate.phone
        e, p = normalize.email(email), normalize.phone(phone)
        if not e and not p:
            raise HTTPException(422, "email_or_phone_required")
        clash = db.scalars(select(Candidate).where(or_(Candidate.email_norm == e if e else False,
                                                       Candidate.phone_norm == p if p else False))).first()
        if clash and not body.override_reason:
            raise HTTPException(409, "candidate_exists")
        # A "different person" keeps the values on the case; the unique key stays with the first person.
        cand = Candidate(full_name=name, email_norm=None if clash else e, phone_norm=None if clash else p)
        db.add(cand)
        db.flush()
    if not body.position.strip():
        raise HTTPException(422, "position_required")
    c = Case(candidate_id=cand.id, candidate_name=name, candidate_email=normalize.email(email),
             candidate_phone=normalize.phone(phone, strict=False), position=body.position.strip(),
             language=body.language if body.language in ("en", "vi") else "en", jd_text=body.jd_text,
             cv_text=body.cv_text, override_reason=body.override_reason)
    db.add(c)
    db.flush()
    db.add(PhaseSession(id=c.id, case_id=c.id, order=1, type="oa", mode="proctored", duration_min=60,
                        structure={"oa": {"quiz": [], "coding": [], "quiz_minutes": 15, "coding_minutes": 45,
                                          "weights": {"quiz": 40, "coding": 60},
                                          "languages": ["python", "javascript", "java", "cpp"]},
                                   "proctoring": "standard"}))
    db.add(PhaseSession(case_id=c.id, order=2, type="screening", mode="ai_led", duration_min=30,
                        structure={"screening": default_screening(db, c.language)}))
    db.add(PhaseSession(case_id=c.id, order=3, type="interview", mode="human_led", duration_min=60,
                        structure={"proctoring": "standard"}))
    log(db, "case_created", c.id, override_reason=body.override_reason, candidate_id=cand.id)
    db.commit()
    db.refresh(c)
    return sv.case_dict(db, c)


@router.get("/cases")
def list_cases(q: str = "", db=Depends(get_db)):
    stmt = select(Case).order_by(Case.created_at.desc())
    if q.strip():
        like = f"%{q.strip().lower()}%"
        stmt = stmt.where(or_(func.lower(Case.candidate_name).like(like), func.lower(Case.candidate_email).like(like),
                              Case.candidate_phone.like(f"%{normalize.phone(q, strict=False) or q.strip()}%"),
                              func.lower(Case.position).like(like)))
    out = []
    cases = list(db.scalars(stmt.options(selectinload(Case.sessions).selectinload(PhaseSession.participants))))
    for d in sv.case_dicts(db, cases):
        nxt = [s["scheduled_at"] for s in d["sessions"] if s["state"] == "invited" and s["scheduled_at"]]
        d["next_event"] = min(nxt) if nxt else None
        out.append(d)
    return out


@router.get("/cases/{cid}")
def get_case_route(cid: str, db=Depends(get_db)):
    c = get_case(db, cid)
    d = sv.case_dict(db, c)
    for s in c.sessions:
        sd = next(x for x in d["sessions"] if x["id"] == s.id)
        sd["links"] = links_dict(s)
    return d


@router.delete("/cases/{cid}")
def delete_case(cid: str, db=Depends(get_db)):
    """Delete a case nothing was sent for yet (services.deletable): a draft HR no longer wants. 409 case_not_draft
    otherwise: a phase was sent, ran or was decided, so the case stays on record. The case row is locked first, as
    every invite does (SESSION_LOCK), so an invite sent at the same moment lands before (409) or finds no case."""
    first = db.scalar(select(PhaseSession.id).where(PhaseSession.case_id == cid).order_by(PhaseSession.order).limit(1))
    if first:
        sv.lock_session(db, first)
    c = get_case(db, cid)
    if not sv.deletable(c):
        raise HTTPException(409, "case_not_draft")
    name, position = c.candidate_name, c.position
    sv.delete_case(db, c)
    log(db, "case_deleted", cid, candidate=name, position=position)
    db.commit()
    try:  # after the commit: a file left behind is only storage, a case left behind would not be deleted
        case_files.remove(cid)
    except media_store.StoreError:
        logger.warning("delete case %s: its JD / CV files stay in the bucket", cid, exc_info=True)
    events.publish("phase_changed", case_id=cid)
    return {"deleted": cid}


class CaseUpdate(BaseModel):
    name: str | None = None
    email: str | None = None
    phone: str | None = None
    position: str | None = None
    language: str | None = None
    jd_text: str | None = None
    cv_text: str | None = None
    relink_candidate_id: str | None = None  # "same person" after an edited email / phone


@router.put("/cases/{cid}")
def update_case(cid: str, body: CaseUpdate, db=Depends(get_db)):
    c = get_case(db, cid)
    if body.name is not None:
        c.candidate_name = normalize.name(body.name)
    if body.email is not None:
        c.candidate_email = normalize.email(body.email)
    if body.phone is not None:
        c.candidate_phone = normalize.phone(body.phone) if body.phone.strip() else None
    for f in ("position", "jd_text", "cv_text"):
        v = getattr(body, f)
        if v is not None:
            setattr(c, f, v)
    if body.language in ("en", "vi"):
        c.language = body.language
    if body.relink_candidate_id:
        c.candidate_id = body.relink_candidate_id
        log(db, "candidate_relinked", c.id, candidate_id=body.relink_candidate_id)
    else:
        cand = c.candidate
        cand.full_name = c.candidate_name
        others = db.scalars(select(Candidate).where(Candidate.id != cand.id, or_(
            Candidate.email_norm == c.candidate_email if c.candidate_email else False,
            Candidate.phone_norm == c.candidate_phone if c.candidate_phone else False))).first()
        if not others:
            cand.email_norm, cand.phone_norm = c.candidate_email or cand.email_norm, c.candidate_phone or cand.phone_norm
    db.commit()
    return get_case_route(cid, db)


# ─── JD / CV files (case_files.py): kept as HR attached them; the AI reads jd_text / cv_text ───

def _file_item(cid: str, kind: str, f: dict | None) -> dict | None:
    if f is None:
        return None
    return {**f, "url": f"/api/media/case-files/{cid}/{kind}?token={security.media_token('doc', f'{cid}/{kind}')}"}


def _kind(kind: str) -> str:
    if kind not in case_files.KINDS:
        raise HTTPException(404, "not_found")
    return kind


@router.get("/cases/{cid}/files")
def list_case_files(cid: str, db=Depends(get_db)):
    get_case(db, cid)
    try:
        found = case_files.listing(cid)
    except media_store.StoreError:
        logger.warning("case %s: the bucket did not list its files", cid, exc_info=True)
        raise HTTPException(503, "files_unavailable") from None
    return {k: _file_item(cid, k, found[k]) for k in case_files.KINDS}


@router.put("/cases/{cid}/files/{kind}")
def put_case_file(cid: str, kind: str, file: UploadFile = File(...), db=Depends(get_db)):
    _kind(kind)
    get_case(db, cid)
    data = file.file.read(case_files.MAX_BYTES + 1)
    try:
        saved = case_files.save(cid, kind, file.filename or "", data)
    except case_files.FileRejected as e:
        raise HTTPException(413 if e.code == "file_too_large" else 415, e.code) from None
    except media_store.StoreError:
        logger.warning("case %s: the bucket refused its %s file", cid, kind, exc_info=True)
        raise HTTPException(503, "files_unavailable") from None
    log(db, "case_file_added", cid, kind=kind, name=saved["name"], size=saved["size"])
    db.commit()
    return _file_item(cid, kind, saved)


@router.delete("/cases/{cid}/files/{kind}")
def delete_case_file(cid: str, kind: str, db=Depends(get_db)):
    _kind(kind)
    get_case(db, cid)
    try:
        old = case_files.listing(cid)[kind]
        case_files.remove(cid, kind)
    except media_store.StoreError:
        logger.warning("case %s: the bucket did not remove its %s file", cid, kind, exc_info=True)
        raise HTTPException(503, "files_unavailable") from None
    if old:
        log(db, "case_file_removed", cid, kind=kind, name=old["name"])
        db.commit()
    return {"removed": kind}


# ─── phase content ───────────────────────────────────────────────────────────

class StructureIn(BaseModel):
    structure: dict
    duration_min: int | None = None


@router.put("/sessions/{sid}/structure")
def put_structure(sid: str, body: StructureIn, db=Depends(get_db)):
    s = get_session(db, sid)
    sv.ensure_case_open(s.case)
    if s.status not in ("draft", "canceled") and sv.phase_state(db, s) != "expired":
        raise HTTPException(409, "content_locked")
    st = dict(body.structure)
    if s.type == "screening":
        sc = st.get("screening") or {}
        sc["followups_max"] = max(0, min(5, int(sc.get("followups_max", 3))))
        sc["closing_facts"] = orch.closing_facts(sc.get("closing_facts"))  # #70 B2: answers in the closing part
        for i, q in enumerate(sc.get("questions", [])):
            q.setdefault("id", f"q{i + 1}")
            q["followup"] = q.get("followup") if q.get("followup") in ("auto", "off") else "auto"
            q["tag"] = q.get("tag") if q.get("tag") in ("qa", "behavioral") else "qa"
            if q.get("competency") not in orch.COLUMNS:
                q.pop("competency", None)  # only the 5 scored columns; the grader falls back to the tag's default
        st["screening"] = sc
        if s.mode == "ai_led":
            st["ai_assist"] = True  # the AI is the interviewer: cannot be switched off
    if not sv.proctoring_allowed(s):
        st.pop("proctoring", None)  # Phase 2 with P2_PROCTORING off: never proctored (Q2 before 29/11)
    elif st.get("proctoring") not in ("standard", "strict", "off"):
        st["proctoring"] = "standard"
    s.structure = st
    if s.type == "oa":
        s.duration_min = sv.oa_minutes(s)
    elif body.duration_min:
        s.duration_min = body.duration_min
    log(db, "structure_saved", s.case_id, s.id)
    db.commit()
    return sv.session_dict(db, s)


SUGGEST_BRIDGE_TIMEOUT = 40  # seconds: above the AI route's own 35 s cap, so the route answers 503 before this gives up
SUGGEST_MAX_QUESTIONS = 5    # 3 technical + 2 behavioral; the AI never sends more
SUGGEST_LIMITS = {"position": 200, "jd": 100000, "cv": 100000, "session_id": 100, "existing": 40, "existing_text": 1000}


def _suggest_payload(s: PhaseSession, existing: list[str] | None = None) -> dict:
    """The AI route's body, cut to its limits (a longer value would make it answer 422). `existing` is the editor's current
    list when it sent one (also when empty), else the saved questions. `level` is the one the live interview uses
    (`orch._level(position)`), so the questions come at the depth the candidate will be asked at."""
    case, lim = s.case, SUGGEST_LIMITS
    if existing is None:
        existing = [q.get("text") for q in ((s.structure or {}).get("screening") or {}).get("questions") or []
                    if isinstance(q, dict)]
    texts = []
    for text in existing:
        if isinstance(text, str) and text.strip():
            texts.append(text.strip()[:lim["existing_text"]])
            if len(texts) == lim["existing"]:
                break
    return {"session_id": s.id[:lim["session_id"]], "position": (case.position or "")[:lim["position"]],
            "jd": (case.jd_text or "")[:lim["jd"]], "cv": (case.cv_text or "")[:lim["cv"]],
            "language": "vi" if case.language == "vi" else "en", "level": orch._level(case.position or ""), "existing": texts}


def _suggested(data: dict | None) -> list[dict]:
    """The AI reply as question dicts the editor can append: known keys only, the same coercions as `put_structure`,
    `competency` kept only when it is one of the 5 columns. Items without text are skipped; no `id` (the editor adds it)."""
    raw = (data or {}).get("questions")
    out = []
    for q in raw if isinstance(raw, list) else []:
        text = q.get("text") if isinstance(q, dict) else None
        if not isinstance(text, str) or not text.strip():
            continue
        item = {"text": text.strip()[:1000],
                "tag": q.get("tag") if q.get("tag") in ("qa", "behavioral") else "qa",
                "expected": q.get("expected").strip()[:2000] if isinstance(q.get("expected"), str) else "",
                "must_ask": q.get("must_ask") is True,
                "followup": q.get("followup") if q.get("followup") in ("auto", "off") else "auto",
                "est_minutes": q["est_minutes"] if type(q.get("est_minutes")) is int and 1 <= q["est_minutes"] <= 60 else 3}
        if q.get("competency") in orch.COLUMNS:
            item["competency"] = q["competency"]
        out.append(item)
        if len(out) == SUGGEST_MAX_QUESTIONS:
            break
    return out


class SuggestIn(BaseModel):
    existing: list[str] | None = None  # the editor's current question texts (saved or not); none: the saved questions


@router.post("/sessions/{sid}/suggest-questions")
def suggest_questions(sid: str, body: SuggestIn | None = None, db=Depends(get_db)):
    """The "AI suggest" button of the Phase 2 editor: up to 3 technical + 2 behavioral questions from the case's JD / CV.
    Same lock rule as `put_structure`. A case with neither a JD nor a CV (both empty or only whitespace) answers 422
    `need_jd_or_cv` and the AI is not called. The suggestions come as sent by the AI (`must_ask` false: HR ticks the
    ones that must be asked); nothing is changed here. Optional body `{existing: [text]}`: the editor's current list, which may hold
    unsaved questions (default: the saved ones). Nothing is written: the editor appends the questions and HR saves them."""
    s = get_session(db, sid)
    if s.type != "screening":
        raise HTTPException(422, "not_screening")
    sv.ensure_case_open(s.case)
    if s.status not in ("draft", "canceled") and sv.phase_state(db, s) != "expired":
        raise HTTPException(409, "content_locked")
    payload = _suggest_payload(s, body.existing if body else None)
    if not (payload["jd"].strip() or payload["cv"].strip()):  # user decision 03/12: nothing to ground on, no paid call
        logger.info("suggest-questions session=%s no jd or cv", sid)
        raise HTTPException(422, "need_jd_or_cv")
    db.rollback()  # a read only: hand the connection back before the wait (up to 40 s)
    data, _ = evaluator._bridge("/suggest-questions", payload, SUGGEST_BRIDGE_TIMEOUT)
    questions = _suggested(data)
    logger.info("suggest-questions session=%s existing=%d suggested=%d", sid, len(payload["existing"]), len(questions))
    if not questions:
        raise HTTPException(503, "ai_unavailable")
    return {"questions": questions}


class ModeIn(BaseModel):
    mode: str


@router.put("/sessions/{sid}/mode")
def put_mode(sid: str, body: ModeIn, db=Depends(get_db)):
    s = get_session(db, sid)
    if s.type != "screening" or body.mode not in ("ai_led", "human_led"):
        raise HTTPException(422, "mode_not_switchable")
    if s.status not in ("draft", "canceled"):
        raise HTTPException(409, "already_scheduled")
    s.mode = body.mode
    if body.mode == "ai_led":
        s.structure = {**(s.structure or {}), "ai_assist": True}
    for p in s.participants:  # AI mode: interviewers become hidden observers
        p.hidden = body.mode == "ai_led"
    db.commit()
    return sv.session_dict(db, s)


# ─── invite / timeline / cancel / skip (SOW-08 §3) ───────────────────────────

class InviteIn(BaseModel):
    scheduled_at: datetime
    duration_min: int | None = None
    override_gate: bool = False


@router.post("/sessions/{sid}/invite")
def invite(sid: str, body: InviteIn, db=Depends(get_db)):
    s = get_session(db, sid, lock=True)  # it writes the case row and the session row: locked first, in order
    sv.ensure_case_open(s.case)
    state = sv.phase_state(db, s)
    if state not in ("ready", "not_set_up", "canceled", "expired"):
        raise HTTPException(409, f"cannot_invite_from_{state}")
    if not sv.content_ready(s):
        raise HTTPException(422, "content_missing")
    if not sv.gate_open(s):
        if not body.override_gate:
            raise HTTPException(409, "gate_closed")
        s.gate_override = True
        log(db, "gate_override", s.case_id, s.id)
    s.scheduled_at = sv.aware(body.scheduled_at)
    if body.duration_min and s.type != "oa":
        s.duration_min = body.duration_min
    if s.status in ("canceled", "invited"):
        s.link_version += 1
    s.status = "invited"
    for p in s.participants:
        if not p.revoked_at:
            sv.rotate_invite(p, s) if not p.token_nonce else None
    sv.touch(s.case)
    log(db, "invited", s.case_id, s.id, scheduled_at=s.scheduled_at.isoformat())
    db.commit()  # status, link version and tokens; the locks go before SMTP (10 s per mail when it is slow)
    with db.no_autoflush:  # no row written (locked) while the mails go out: the statuses are flushed at the commit
        sv.mail_everyone(db, s, "phase_invite")
    db.commit()  # the session's and participants' mail status (session-only: no case lock needed)
    events.publish("phase_changed", case_id=s.case_id, session_id=s.id)
    return sv.session_dict(db, s) | {"links": links_dict(s)}


class TimelineIn(BaseModel):
    scheduled_at: datetime
    reason: str | None = None
    notify: bool = True
    request_id: str | None = None


@router.put("/sessions/{sid}/schedule")
def change_timeline(sid: str, body: TimelineIn, db=Depends(get_db)):
    # the session row alone, re-read under its lock: a candidate start (or another HR action) that commits first is
    # seen, and refused below like any running phase
    s = get_session(db, sid, lock=True, case=False)
    sv.ensure_case_open(s.case)
    if s.status != "invited":
        raise HTTPException(409, "not_invited")
    s.scheduled_at = sv.aware(body.scheduled_at)
    s.link_version += 1
    if body.request_id:
        r = db.get(RescheduleRequest, body.request_id)
        if r and r.session_id == s.id and r.status == "open":
            r.status, r.resolved_at = "accepted", now()
    log(db, "timeline_changed", s.case_id, s.id, scheduled_at=s.scheduled_at.isoformat(), reason=body.reason)
    db.commit()  # time, link version and request first (as invite): no row is locked while the mails go out
    if body.notify:
        with db.no_autoflush:
            sv.mail_everyone(db, s, "reschedule", reason=body.reason or "")
        db.commit()  # the session's and participants' mail status
    events.publish("phase_changed", case_id=s.case_id, session_id=s.id)
    overlap = [n.order for n in s.case.sessions if n.order > s.order and n.scheduled_at and sv.aware(n.scheduled_at) <= s.scheduled_at]
    return sv.session_dict(db, s) | {"links": links_dict(s), "overlap_warning": overlap}


@router.post("/sessions/{sid}/cancel")
def cancel(sid: str, db=Depends(get_db)):
    s = get_session(db, sid, lock=True, case=False)  # as in change_timeline
    if s.status != "invited":
        raise HTTPException(409, "not_invited")
    s.status = "canceled"
    for r in db.scalars(select(RescheduleRequest).where(RescheduleRequest.session_id == sid, RescheduleRequest.status == "open")):
        r.status, r.resolved_at = "declined", now()
    log(db, "canceled", s.case_id, s.id)
    db.commit()  # as invite: the cancel first, no row locked while the mails go out
    with db.no_autoflush:
        sv.mail_everyone(db, s, "cancel")
    db.commit()  # the session's and participants' mail status
    events.publish("phase_changed", case_id=s.case_id, session_id=s.id)
    return sv.session_dict(db, s)


class SkipIn(BaseModel):
    reason: str = Field(min_length=3)


@router.post("/sessions/{sid}/skip")
def skip(sid: str, body: SkipIn, db=Depends(get_db)):
    s = get_session(db, sid, lock=True)  # as in invite
    sv.ensure_case_open(s.case)
    if s.status in ("in_progress", "evaluating", "done"):
        raise HTTPException(409, "already_run")
    s.status, s.skipped_reason = "skipped", body.reason
    sv.touch(s.case)
    log(db, "skipped", s.case_id, s.id, reason=body.reason)
    db.commit()
    sv.schedule_rollup(s.case_id)
    return sv.session_dict(db, s)


@router.delete("/sessions/{sid}/skip")
def unskip(sid: str, db=Depends(get_db)):
    s = get_session(db, sid)
    if s.status != "skipped":
        raise HTTPException(409, "not_skipped")
    n = sv.next_phase(s)
    if n and n.status in ("in_progress", "evaluating", "done"):
        raise HTTPException(409, "next_phase_started")
    s.status, s.skipped_reason = "draft", None
    log(db, "unskipped", s.case_id, s.id)
    db.commit()
    return sv.session_dict(db, s)


class ExtendIn(BaseModel):
    minutes: int = Field(ge=1, le=120)


@router.post("/sessions/{sid}/oa/extend")
def extend(sid: str, body: ExtendIn, db=Depends(get_db)):
    # the session row alone (SESSION_LOCK), oa_state re-read under it: an extend never erases a submit committed meanwhile
    s = sv.lock_session(db, sid, case=False)
    if not s:
        raise HTTPException(404, "session_not_found")
    st = dict(s.oa_state or {})
    if s.status != "in_progress" or not st.get("deadline") or st.get("submitted_at"):
        raise HTTPException(409, "not_running")
    st["deadline"] = (datetime.fromisoformat(st["deadline"]) + timedelta(minutes=body.minutes)).isoformat()
    s.oa_state = st
    log(db, "oa_extended", s.case_id, s.id, minutes=body.minutes)
    db.commit()
    return {"deadline": st["deadline"]}


@router.post("/sessions/{sid}/oa/finalize")
def finalize(sid: str, db=Depends(get_db)):
    s = get_session(db, sid)
    if s.status != "in_progress":
        raise HTTPException(409, "not_running")
    sv.oa_submit(db, s, auto=True)
    return sv.session_dict(db, s)


@router.post("/sessions/{sid}/end")
def hr_end(sid: str, a: Actor = Depends(require_hr), db=Depends(get_db)):
    s = get_session(db, sid)
    if s.status not in ("in_progress", "invited"):
        raise HTTPException(409, "not_running")
    if orch.state_of(s).get("sid"):
        # an AI screening by voice runs to its end; only a paused one (awaiting HR) can be graded as it is (D15)
        options = (orch.state_of(s).get("hr_decision") or {}).get("options") or []
        if "score_partial" not in options:
            raise HTTPException(409, "ai_screening_runs_to_the_end")
        return ai_decision(sid, AiDecisionIn(choice="score_partial"), a, db)
    if s.type == "oa":
        return finalize(sid, db)
    s.status, s.ended_at = "evaluating", now()
    db.commit()
    sv.start_post_session(s.id, wait_s=3)
    return sv.session_dict(db, s)


@router.post("/sessions/{sid}/reevaluate")
def reevaluate(sid: str, a: Actor = Depends(require_hr), db=Depends(get_db)):
    s = get_session(db, sid)
    if s.status not in ("done", "evaluating"):
        raise HTTPException(409, "not_finished")
    if sv.oa_grading_pending(s):  # the sweeper grades the pending coding tasks first, then writes the report
        raise HTTPException(409, "oa_grading_pending")
    if orch.state_of(s).get("sid"):
        # the Inspector grades it again on the Orchestrator; the new report comes back as report.updated
        if orch.state_of(s).get("state") not in ("completed", "failed"):
            raise HTTPException(409, "ai_not_finished")
        return ai_decision(sid, AiDecisionIn(choice="rescore"), a, db)
    sv.start_post_session(s.id)
    return {"status": "pending"}


# ─── Phase 2 AI-led by voice: HR decisions on the Orchestrator session (#15, contract 5.1 hr_decision) ───

class AiDecisionIn(BaseModel):
    choice: str  # continue | score_partial | cancel | reschedule | rescore
    new_scheduled_at: datetime | None = None


@router.post("/sessions/{sid}/ai-decision")
def ai_decision(sid: str, body: AiDecisionIn, a: Actor = Depends(require_hr), db=Depends(get_db)):
    s = get_session(db, sid)
    if body.choice not in ("continue", "score_partial", "cancel", "reschedule", "rescore"):
        raise HTTPException(422, "bad_choice")
    if not orch.state_of(s).get("sid"):
        raise HTTPException(409, "not_voice_screening")
    when = sv.aware(body.new_scheduled_at).timestamp() if body.new_scheduled_at else None
    if body.choice == "reschedule" and (not when or when <= now().timestamp()):
        raise HTTPException(422, "new_time_required")
    resched = body.choice == "reschedule"
    with orch.phase_guard(sid):  # one Orchestrator writer of the phase; the session row alone, never across the calls
        sv.lock_session(db, sid, case=False)
        try:
            r = orch.outside_row_lock(db, s, lambda s: orch.hr_decision(s, body.choice, a.sub, when))
        except orch.OrchError as e:
            raise orch.unavailable(e)
        if not r["ok"]:
            db.commit()
            raise HTTPException(409, {"reason": "rejected", "rejected": r["rejected"]})
        if resched:  # the candidate has not seen any question yet: same link, new time
            s.scheduled_at = sv.aware(body.new_scheduled_at)
        log(db, "ai_decision", s.case_id, sid, choice=body.choice)
        db.commit()
    if resched:  # after the commit, as invite: no row is written (so none locked) while SMTP runs
        with db.no_autoflush:
            # reschedule.*.txt reads `reason` (StrictUndefined); hr_decision carries none (contract 5.1)
            sv.mail_candidate(db, s, "reschedule", link=sv.candidate_url(s), reason="")
        db.commit()
    events.publish("phase_changed", case_id=s.case_id, session_id=s.id)
    return sv.session_dict(db, s)


class EvaluationIn(BaseModel):
    text: str = ""
    decision: str | None = None  # pass | fail | hold


@router.put("/sessions/{sid}/evaluation")
def evaluation(sid: str, body: EvaluationIn, db=Depends(get_db)):
    s = get_session(db, sid, lock=True)  # as in invite
    sv.ensure_case_open(s.case)
    if body.decision not in (None, "pass", "fail", "hold"):
        raise HTTPException(422, "bad_decision")
    if body.decision in ("pass", "fail") and len(body.text.strip()) < 3:
        raise HTTPException(422, "evaluation_text_required")
    s.hr_evaluation, s.hr_decision, s.hr_decided_at = body.text, body.decision, now()
    sv.touch(s.case)
    log(db, "evaluation", s.case_id, s.id, decision=body.decision)
    db.commit()
    sv.schedule_rollup(s.case_id)
    return sv.session_dict(db, s)


# ─── people + links (SOW-02) ─────────────────────────────────────────────────

def links_dict(s: PhaseSession) -> dict:
    return {"candidate_url": sv.candidate_url(s) if s.status not in ("draft", "skipped") else None,
            "candidate_mail_status": s.candidate_mail_status, "candidate_mail_at": sv.iso(s.candidate_mail_at),
            "candidate_entry": entry_code.entry_dict(s, entry_code.CANDIDATE, s.case.candidate_email),
            "limit": config.MAX_INTERVIEWERS, "observer_limit": config.MAX_OBSERVERS,
            "interviewers": [{"id": p.id, "email": p.email, "label": p.label, "hidden": p.hidden, "is_hr": p.is_hr,
                              "url": sv.interviewer_url(p) if p.token_nonce else None,
                              "display_name": p.display_name, "joined_at": sv.iso(p.joined_at),
                              "last_mail_status": p.last_mail_status, "last_mail_at": sv.iso(p.last_mail_at),
                              "entry": entry_code.entry_dict(s, p.id, p.email)}
                             for p in s.participants if not p.revoked_at and not p.is_hr]}


@router.get("/sessions/{sid}/links")
def get_links(sid: str, db=Depends(get_db)):
    return links_dict(get_session(db, sid))


class EntryCodeIn(BaseModel):
    participant_id: str | None = None  # None = the candidate


@router.post("/sessions/{sid}/entry-code")
def entry_code_for_hr(sid: str, body: EntryCodeIn, db=Depends(get_db)):
    """The mail did not arrive: a code for HR to read out over the phone (shown once, logged)."""
    s = get_session(db, sid)
    who, email = entry_code.CANDIDATE, s.case.candidate_email
    if body.participant_id:
        p = db.get(Participant, body.participant_id)
        if not p or p.session_id != sid or p.revoked_at:
            raise HTTPException(404, "not_found")
        who, email = p.id, p.email
    if not entry_code.applies(email):
        raise HTTPException(409, "verify_off")
    return {"code": entry_code.new_code(db, sid, who, email, by_hr=True), "minutes": entry_code.TTL_S // 60}


class InterviewersIn(BaseModel):
    emails: list[str]


def _add_participants(db, s: PhaseSession, rows: list[dict]):
    hidden = s.type == "oa" or s.mode == "ai_led"
    pool = sv.hidden_observers(s) if hidden else sv.visible_interviewers(s)
    limit = config.MAX_OBSERVERS if hidden else config.MAX_INTERVIEWERS
    if len([p for p in pool if not p.is_hr]) + len(rows) > limit:
        raise HTTPException(422, "interviewer_limit")
    created = []
    for r in rows:
        p = Participant(session_id=s.id, email=r.get("email"), label=r.get("label"), hidden=hidden)
        db.add(p)
        db.flush()
        sv.rotate_invite(p, s)
        s.participants.append(p)
        created.append(p)
        if s.status == "invited" and p.email:
            sv.mail_interviewer(db, s, p, "invite")
    return created


@router.post("/sessions/{sid}/interviewers")
def add_interviewers(sid: str, body: InterviewersIn, db=Depends(get_db)):
    s = get_session(db, sid)
    sv.ensure_case_open(s.case)
    existing = {p.email for p in s.participants if not p.revoked_at}
    emails = []
    for e in body.emails:
        n = normalize.email(e)
        if n and "@" in n and n not in existing and n not in emails:
            emails.append(n)
    if not emails:
        raise HTTPException(422, "no_new_emails")
    _add_participants(db, s, [{"email": e} for e in emails])
    log(db, "interviewers_added", s.case_id, s.id, emails=emails)
    db.commit()
    return links_dict(s)


class OpenLinkIn(BaseModel):
    label: str = Field(min_length=1)


@router.post("/sessions/{sid}/open-links")
def open_link(sid: str, body: OpenLinkIn, db=Depends(get_db)):
    s = get_session(db, sid)
    _add_participants(db, s, [{"label": body.label}])
    db.commit()
    return links_dict(s)


@router.post("/sessions/{sid}/interviewers/{pid}/resend")
def resend(sid: str, pid: str, db=Depends(get_db)):
    s = get_session(db, sid)
    p = db.get(Participant, pid)
    if not p or p.session_id != sid or p.revoked_at:
        raise HTTPException(404, "not_found")
    sv.rotate_invite(p, s)  # old link dies
    db.commit()  # as invite: the new token first, the participant row not locked while the mail goes out
    if s.status == "invited":
        with db.no_autoflush:
            sv.mail_interviewer(db, s, p, "invite")
        db.commit()  # its mail status
    return links_dict(s)


@router.delete("/sessions/{sid}/interviewers/{pid}")
def revoke(sid: str, pid: str, db=Depends(get_db)):
    s = get_session(db, sid)
    p = db.get(Participant, pid)
    if not p or p.session_id != sid:
        raise HTTPException(404, "not_found")
    p.revoked_at = now()
    log(db, "interviewer_revoked", s.case_id, s.id, email=p.email, label=p.label)
    db.commit()
    return links_dict(s)


# ─── reschedule requests: HR side (SOW-02 §2.4) ──────────────────────────────

class DeclineIn(BaseModel):
    note: str | None = None


@router.post("/sessions/{sid}/reschedule-requests/{rid}/decline")
def decline_request(sid: str, rid: str, body: DeclineIn, db=Depends(get_db)):
    s = get_session(db, sid)
    r = db.get(RescheduleRequest, rid)
    if not r or r.session_id != sid or r.status != "open":
        raise HTTPException(404, "not_found")
    r.status, r.resolved_at, r.hr_note = "declined", now(), body.note
    db.commit()  # as invite: the request row is not locked while the mail goes out
    with db.no_autoflush:
        sv.mail_candidate(db, s, "request_declined", note=body.note or "")
    db.commit()  # the session's mail status
    events.publish("phase_changed", case_id=s.case_id, session_id=s.id)
    return sv.session_dict(db, s)


# ─── integrity review (SOW-04 §6) ────────────────────────────────────────────

REVIEW_STATUSES = ("unreviewed", "confirmed", "dismissed")


class ReviewIn(BaseModel):
    review_status: str
    note: str | None = None


def _reviewer(db, a) -> str | None:
    """Who reviewed (the HR account's e-mail), kept in the event's details["reviewed_by"]: create_all adds no column to
    an existing table. None when the route is called without an actor (tests call it directly)."""
    if not isinstance(a, Actor):
        return None
    u = db.get(User, a.sub)
    return u.email if u else None


def _mark_review(e: IntegrityEvent, status: str, note: str | None, by: str | None):
    e.review_status, e.review_note, e.reviewed_at = status, note, now()
    d = {k: v for k, v in (e.details or {}).items() if k != "reviewed_by"}
    e.details = {**d, "reviewed_by": by} if by else d


@router.patch("/sessions/{sid}/integrity/{eid}")
def review_event(sid: str, eid: str, body: ReviewIn, db=Depends(get_db), a: Actor = Depends(require_hr)):
    if body.review_status not in REVIEW_STATUSES:
        raise HTTPException(422, "bad_status")
    s = get_session(db, sid, lock=True)  # case row, session row, then event rows; reviews of a session one at a time
    e = db.get(IntegrityEvent, eid)
    if not e or e.session_id != sid:
        raise HTTPException(404, "not_found")
    _mark_review(e, body.review_status, body.note, _reviewer(db, a))
    sv.after_integrity_review(db, s, [e])  # server duplicates decided again, report integrity recomputed
    sv.touch(s.case)
    log(db, "integrity_review", s.case_id, sid, event=eid, status=body.review_status)
    db.commit()
    events.publish("integrity_updated", case_id=s.case_id, session_id=sid)  # always: the counts / block moved
    sv.schedule_rollup(s.case_id)
    if sv.live_risk_on(s):  # a running phase 1/3: the live alert says "(HR confirmed)" / drops a dismissed episode
        sv.poke_live_risk(sid)
    return sv.event_dict(e)


class BulkReviewIn(BaseModel):
    kind: str
    review_status: str
    note: str | None = None


@router.post("/sessions/{sid}/integrity/review")
def bulk_review(sid: str, body: BulkReviewIn, db=Depends(get_db), a: Actor = Depends(require_hr)):
    """Every row of one kind at once, except the ones HR already confirmed one by one (#33): a bulk dismiss of a noisy
    kind never undoes a confirmation (change a confirmed row with the single review)."""
    if body.review_status not in REVIEW_STATUSES:
        raise HTTPException(422, "bad_status")
    s = get_session(db, sid, lock=True)  # as in review_event
    rows = [e for e in db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid,
                                                               IntegrityEvent.kind == body.kind))
            if e.review_status != "confirmed"]
    by = _reviewer(db, a)
    for e in rows:
        _mark_review(e, body.review_status, body.note, by)
    sv.after_integrity_review(db, s, rows)  # server duplicates decided again, report integrity recomputed
    sv.touch(s.case)
    db.commit()
    events.publish("integrity_updated", case_id=s.case_id, session_id=sid)  # as in review_event
    sv.schedule_rollup(s.case_id)
    if sv.live_risk_on(s):  # as in review_event
        sv.poke_live_risk(sid)
    return {"updated": len(rows)}


# ─── bank (SOW-03 §3) ────────────────────────────────────────────────────────

@router.get("/bank/problems")
def bank_list(kind: str = "", topic: str = "", difficulty: str = "", language: str = "", status: str = "approved",
              db=Depends(get_db)):
    stmt = select(Problem)
    if status != "all":
        stmt = stmt.where(Problem.status == status)
    if kind:
        stmt = stmt.where(Problem.kind == kind)
    if topic:
        stmt = stmt.where(Problem.topic == topic)
    if difficulty:
        stmt = stmt.where(Problem.difficulty == difficulty)
    out = [bank.public_problem(p, for_hr=True) for p in db.scalars(stmt.order_by(Problem.kind, Problem.topic, Problem.title))]
    if language:
        out = [p for p in out if p["kind"] == "quiz" and p["language"] == language or language in p.get("languages", [])]
    return out


@router.get("/bank/problems/{ref}")
def bank_get(ref: str, db=Depends(get_db)):
    p = bank.resolve(db, ref)
    if not p:
        raise HTTPException(404, "not_found")
    return bank.public_problem(p, for_hr=True)


class ProblemEdit(BaseModel):
    title: str | None = None
    question: str | None = None
    options: list[str] | None = None
    answer: int | None = None
    statement: str | None = None
    topic: str | None = None
    difficulty: str | None = None


@router.put("/bank/problems/{pid}")
def bank_edit(pid: str, body: ProblemEdit, db=Depends(get_db)):
    """An edit is a new draft version; pickers keep the approved one until HR approves."""
    latest = db.scalars(select(Problem).where(Problem.id == pid).order_by(Problem.version.desc())).first()
    if not latest:
        raise HTTPException(404, "not_found")
    content = dict(latest.content)
    for f in ("question", "options", "answer", "statement", "topic", "difficulty", "title"):
        v = getattr(body, f)
        if v is not None:
            content[f] = v
    v = latest.version + 1
    p = Problem(pk=f"{pid}@{v}", id=pid, version=v, kind=latest.kind, status="draft",
                title=body.title or latest.title, topic=body.topic or latest.topic,
                difficulty=body.difficulty or latest.difficulty, language=latest.language, content=content)
    db.add(p)
    db.commit()
    return bank.public_problem(p, for_hr=True)


@router.post("/bank/problems/{ref}/approve")
def bank_approve(ref: str, db=Depends(get_db)):
    p = db.get(Problem, ref)
    if not p or p.status != "draft":
        raise HTTPException(404, "no_draft")
    for old in db.scalars(select(Problem).where(Problem.id == p.id, Problem.status == "approved")):
        old.status = "retired"
    p.status = "approved"
    db.commit()
    return bank.public_problem(p, for_hr=True)


@router.get("/bank/sets")
def bank_sets(db=Depends(get_db)):
    return [{"id": q.id, "name": q.name, "language": q.language, "questions": q.questions}
            for q in db.scalars(select(QuestionSet).where(QuestionSet.status == "approved").order_by(QuestionSet.name))]


@router.get("/cases/{cid}/activity")
def activity(cid: str, db=Depends(get_db)):
    return [{"action": a.action, "actor": a.actor, "detail": a.detail, "at": sv.iso(a.at)}
            for a in db.scalars(select(Activity).where(Activity.case_id == cid).order_by(Activity.at.desc()).limit(200))]


# ─── live updates (SSE) ──────────────────────────────────────────────────────

sse = APIRouter(prefix="/api", tags=["events"])


@sse.post("/events/ticket")
def events_ticket(a: Actor = Depends(require_hr), db=Depends(get_db)):
    u = db.get(User, a.sub)
    return {"ticket": security.events_ticket(u.id, u.password_hash)}


def _check_events_ticket(ticket: str) -> None:
    c = security.decode(ticket)
    if c.get("scope") != "events":  # an HR login JWT in the URL is refused
        raise HTTPException(403, "events_ticket_only")
    with sv.db_session() as d:
        u = d.get(User, c.get("sub"))
        if not u or c.get("pwf") != security.pw_fingerprint(u.password_hash):
            raise HTTPException(401, "token_revoked")


@sse.get("/events")
async def stream(request: Request, ticket: str):
    await run_in_threadpool(_check_events_ticket, ticket)
    q = events.subscribe()

    async def gen():
        try:
            yield "event: hello\ndata: {}\n\n"
            while not await request.is_disconnected():
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {msg}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            events.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
