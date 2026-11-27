"""Domain logic shared by the routes: phase state, links, mails, OA grading, background jobs.

Tables:  sessions (rw) · cases (rw) · participants (rw) · reschedule_requests (r) · integrity_events (r)
         recording_parts (rw) · answers · transcript_lines · segments · session_notes · session_scorecards (r)

  phase state (SOW-08 §3, derived, not stored)
  ─────────────────────────────────────────────
  draft ─content?─▶ not_set_up | ready ─invite─▶ invited ─start─▶ in_progress ─end/submit/sweeper─▶ evaluating ─job─▶ done
                                         │  └─ window passed ─▶ expired
                                         └─ cancel ─▶ canceled          skip (any time before start) ─▶ skipped

  post-session job:  evidence_ctx(sessions + evidence tables) ─▶ evaluator.evaluate | manual (ai_assist off)
                     ─▶ sessions.report ─▶ SSE report_ready ─▶ schedule_rollup ─▶ cases.rollup ─▶ SSE rollup_ready
"""
import hashlib
import hmac
import logging
import os
import secrets
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select, text

from . import bank, config, evaluator, events, mail, runner, security
from .db import db_session
from .entities import (Answer, Case, IntegrityEvent, Note, Participant, PhaseSession, RecordingPart,
                     RescheduleRequest, Scorecard, Segment, TranscriptLine, log, now)

logger = logging.getLogger("services")

PHASE_NAMES = {
    "en": {"oa": "Online assessment", "screening": "Screening interview", "interview": "Technical interview"},
    "vi": {"oa": "Bài đánh giá trực tuyến", "screening": "Phỏng vấn sơ loại", "interview": "Phỏng vấn kỹ thuật"},
}
PREPARE = {
    "en": {"oa": "a desktop browser (Chrome), camera, microphone, a quiet room",
           "screening": "a camera, a microphone and a quiet room",
           "interview": "a desktop browser, camera, microphone, a quiet room"},
    "vi": {"oa": "trình duyệt máy tính (Chrome), camera, micro, phòng yên tĩnh",
           "screening": "camera, micro và phòng yên tĩnh",
           "interview": "trình duyệt máy tính, camera, micro, phòng yên tĩnh"},
}
JOIN_EARLY = timedelta(minutes=15)
OA_WINDOW = timedelta(hours=24)


# ─── time helpers ────────────────────────────────────────────────────────────

def aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return aware(dt).isoformat() if dt else None


def ts(dt: datetime | None) -> float | None:
    return aware(dt).timestamp() if dt else None


# ─── phase state (SOW-08 §3) ─────────────────────────────────────────────────

def ai_assist(s: PhaseSession) -> bool:
    """Per-phase AI assistance switch (evaluation report + AI vision detectors).
    Phase 2 AI-led is always on: the AI is the interviewer there."""
    if s.type == "screening" and s.mode == "ai_led":
        return True
    return bool((s.structure or {}).get("ai_assist", True))


def content_ready(s: PhaseSession) -> bool:
    st = s.structure or {}
    if s.type == "oa":
        oa = st.get("oa") or {}
        return bool(oa.get("quiz") or oa.get("coding"))
    if s.type == "screening":
        return bool((st.get("screening") or {}).get("questions"))
    return True  # Phase 3: no setup beforehand


def open_request(db, sid: str) -> RescheduleRequest | None:
    return db.scalars(select(RescheduleRequest).where(RescheduleRequest.session_id == sid,
                                                      RescheduleRequest.status == "open")).first()


def window_closed(s: PhaseSession) -> bool:
    if not s.scheduled_at:
        return False
    end = aware(s.scheduled_at) + (OA_WINDOW if s.type == "oa" else timedelta(minutes=s.duration_min + 60))
    return now() > end


def phase_state(db, s: PhaseSession) -> str:
    if s.status == "skipped":
        return "skipped"
    if s.status in ("canceled", "in_progress", "evaluating", "done"):
        return s.status
    if s.status == "invited":
        return "expired" if window_closed(s) else "invited"
    return "ready" if content_ready(s) else "not_set_up"


def prev_phase(s: PhaseSession) -> PhaseSession | None:
    return next((p for p in s.case.sessions if p.order == s.order - 1), None)


def next_phase(s: PhaseSession) -> PhaseSession | None:
    return next((p for p in s.case.sessions if p.order == s.order + 1), None)


def gate_open(s: PhaseSession) -> bool:
    p = prev_phase(s)
    return p is None or p.status == "skipped" or (p.status == "done" and p.hr_decision == "pass")


def ensure_case_open(case: Case):
    if case.completed_at:
        raise HTTPException(409, "case_completed")


def touch(case: Case):
    case.changed_at = now()


# ─── links ───────────────────────────────────────────────────────────────────

def invite_token(p: Participant) -> str:
    return hmac.new(config.JWT_SECRET.encode(), f"{p.id}:{p.token_nonce}".encode(), hashlib.sha256).hexdigest()


def rotate_invite(p: Participant, s: PhaseSession):
    p.token_nonce = secrets.token_hex(16)
    p.token_hash = security.sha256(invite_token(p))
    end = aware(s.scheduled_at) if s.scheduled_at else now() + timedelta(days=30)
    p.invite_expires_at = end + timedelta(minutes=s.duration_min) + timedelta(days=1)


def interviewer_url(p: Participant) -> str:
    return f"{config.PUBLIC_URL}/join/{p.session_id}?i={invite_token(p)}"


def candidate_url(s: PhaseSession) -> str:
    return f"{config.PUBLIC_URL}/interview/{s.id}?t={security.candidate_token(s.id, s.case_id, s.link_version)}"


def reschedule_url(s: PhaseSession) -> str:
    return f"{config.PUBLIC_URL}/interview/{s.id}/reschedule?t={security.candidate_token(s.id, s.case_id, s.link_version)}"


def visible_interviewers(s: PhaseSession) -> list[Participant]:
    return [p for p in s.participants if not p.revoked_at and not p.hidden]


def hidden_observers(s: PhaseSession) -> list[Participant]:
    return [p for p in s.participants if not p.revoked_at and p.hidden]


# ─── mails ───────────────────────────────────────────────────────────────────

def _ctx(s: PhaseSession) -> dict:
    c = s.case
    lang = c.language
    return {"name": c.candidate_name, "candidate": c.candidate_name, "position": c.position,
            "phase_name": PHASE_NAMES[lang if lang in PHASE_NAMES else "en"][s.type], "when": mail.local_time(s.scheduled_at),
            "minutes": s.duration_min, "mode": s.mode.replace("_", " ")}


def _ics_for(s: PhaseSession, method="REQUEST", to: str | None = None) -> str | None:
    if not s.scheduled_at:
        return None
    c = _ctx(s)
    return mail.ics(s.id, s.link_version, aware(s.scheduled_at), s.duration_min,
                    f"{c['phase_name']} — {c['position']}", f"{c['phase_name']} with {config.COMPANY_NAME}",
                    [to] if to else [], method)


def mail_candidate(db, s: PhaseSession, event: str, **extra) -> str:
    c = s.case
    ctx = _ctx(s) | extra
    subject, body = mail.render(event, c.language, **ctx)
    method = "CANCEL" if event == "cancel" else "REQUEST"
    with_ics = event in ("phase_invite", "reschedule", "cancel")
    status = mail.send(c.candidate_email, subject, body, _ics_for(s, method, c.candidate_email) if with_ics else None, method)
    s.candidate_mail_status, s.candidate_mail_at = status, now()
    log(db, f"mail_{event}", c.id, s.id, to=c.candidate_email, status=status)
    return status


def mail_interviewer(db, s: PhaseSession, p: Participant, event: str, **extra) -> str:
    if not p.email:
        p.last_mail_status = "skipped: open link"
        return p.last_mail_status
    ctx = _ctx(s) | {"name": p.display_name or p.email, "link": interviewer_url(p), "hidden": p.hidden} | extra
    tpl = "interviewer_invite" if event == "invite" else event
    if tpl in ("reschedule", "cancel"):
        ctx.setdefault("link", interviewer_url(p))
    subject, body = mail.render(tpl, s.case.language, **ctx)
    method = "CANCEL" if event == "cancel" else "REQUEST"
    status = mail.send(p.email, subject, body, _ics_for(s, method, p.email), method)
    p.last_mail_status, p.last_mail_at = status, now()
    return status


def mail_everyone(db, s: PhaseSession, event: str, **extra):
    if event == "phase_invite":
        mail_candidate(db, s, "phase_invite", link=candidate_url(s), reschedule_link=reschedule_url(s),
                       prepare=PREPARE.get(s.case.language, PREPARE["en"])[s.type])
        for p in s.participants:
            if not p.revoked_at:
                mail_interviewer(db, s, p, "invite")
    else:
        mail_candidate(db, s, event, **({"link": candidate_url(s)} if event == "reschedule" else {}), **extra)
        for p in s.participants:
            if not p.revoked_at:
                mail_interviewer(db, s, p, event, **extra)


# ─── serialisation ───────────────────────────────────────────────────────────

def event_dict(e: IntegrityEvent) -> dict:
    return {"id": e.id, "episode_id": e.episode_id, "kind": e.kind, "severity": e.severity, "counted": e.counted,
            "started_at": iso(e.started_at), "ended_at": iso(e.ended_at),
            "duration_s": round(ts(e.ended_at) - ts(e.started_at), 1) if e.ended_at else None,
            "details": e.details or {}, "frames": e.frames, "review_status": e.review_status,
            "review_note": e.review_note, "reviewed_at": iso(e.reviewed_at), "session_id": e.session_id}


def integrity_counts(db, sid: str) -> dict:
    evs = db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid, IntegrityEvent.counted.is_(True))).all()
    return {"total": sum(1 for e in evs if e.review_status != "dismissed"),
            "confirmed": sum(1 for e in evs if e.review_status == "confirmed"),
            "unreviewed": sum(1 for e in evs if e.review_status == "unreviewed")}


def session_dict(db, s: PhaseSession, full: bool = True) -> dict:
    req = open_request(db, s.id)
    d = {"id": s.id, "order": s.order, "type": s.type, "mode": s.mode, "status": s.status,
         "state": phase_state(db, s), "skipped_reason": s.skipped_reason, "scheduled_at": iso(s.scheduled_at),
         "duration_min": s.duration_min, "hr_decision": s.hr_decision, "hr_evaluation": s.hr_evaluation,
         "hr_decided_at": iso(s.hr_decided_at), "started_at": iso(s.started_at), "ended_at": iso(s.ended_at),
         "content_ready": content_ready(s), "ai_assist": ai_assist(s),
         "ai_assist_locked": s.type == "screening" and s.mode == "ai_led", "gate_open": gate_open(s), "gate_override": s.gate_override,
         "reschedule_request": req and {"id": req.id, "reason": req.reason, "proposed": req.proposed,
                                        "availability_text": req.availability_text, "created_at": iso(req.created_at)},
         "score": (s.report or {}).get("score"), "verdict_hint": (s.report or {}).get("verdict_hint"),
         "summary": (s.report or {}).get("summary")}
    from . import orchestrator as orch
    d["voice"] = orch.hr_view(s)  # Phase 2 AI-led by voice: the Orchestrator state for HR (None otherwise)
    if full:
        d["structure"] = s.structure or {}
        d["integrity"] = None if s.type == "screening" else integrity_counts(db, s.id)
        d["report_ready"] = s.report is not None
        if s.type == "oa" and s.oa_state:
            st = s.oa_state
            d["oa"] = {"started_at": st.get("started_at"), "deadline": st.get("deadline"),
                       "submitted_at": st.get("submitted_at"), "auto": st.get("auto"),
                       "result": st.get("result")}
    return d


def case_dict(db, c: Case, full: bool = True) -> dict:
    sessions = [session_dict(db, s, full) for s in c.sessions]
    current = next((s for s in sessions if s["state"] not in ("done", "skipped") or s["hr_decision"] in (None, "hold")), sessions[-1])
    integ = {"confirmed": 0, "unreviewed": 0}
    for s in c.sessions:
        if s.type != "screening":
            ic = integrity_counts(db, s.id)
            integ["confirmed"] += ic["confirmed"]
            integ["unreviewed"] += ic["unreviewed"]
    last = db.scalars(select_decisions(c.id)).first()
    return {"id": c.id, "candidate_id": c.candidate_id, "candidate_name": c.candidate_name,
            "candidate_email": c.candidate_email, "candidate_phone": c.candidate_phone, "position": c.position,
            "language": c.language, "jd_text": c.jd_text if full else None, "cv_text": c.cv_text if full else None,
            "final_decision": c.final_decision, "final_note": c.final_note, "decided_at": iso(c.decided_at),
            "completed_at": iso(c.completed_at), "created_at": iso(c.created_at), "legal_hold": c.legal_hold,
            "rollup_status": c.rollup_status, "integrity": integ, "sessions": sessions,
            "current_order": current["order"], "outcome_mail_status": last.mail_status if last else None,
            "needs_action": needs_action(c, sessions, last)}


def select_decisions(case_id: str):
    from .entities import CaseDecision
    return select(CaseDecision).where(CaseDecision.case_id == case_id).order_by(CaseDecision.decided_at.desc())


def needs_action(c: Case, sessions: list[dict], last) -> list[str]:
    if c.completed_at:
        return ["outcome_mail_failed"] if last and (last.mail_status or "").startswith("failed") else []
    out = []
    for s in sessions:
        if s["reschedule_request"]:
            out.append("reschedule_requested")
        if s["state"] == "done" and not s["hr_decision"]:
            out.append("evaluation_pending")
        if s["state"] == "expired":
            out.append("expired")
        if (s.get("voice") or {}).get("hr_decision"):
            out.append("ai_needs_hr")  # the AI screening paused (no-show, left, worker lost, failed) — HR chooses
    if any(((s.get("structure") or {}) and False) for s in sessions):
        pass
    if c.rollup_status == "ready" and all(s["state"] in ("done", "skipped") for s in sessions) and not c.final_decision:
        out.append("decision_missing")
    return sorted(set(out))


# ─── OA (SOW-03) ─────────────────────────────────────────────────────────────

def oa_snapshot(db, s: PhaseSession) -> dict:
    oa = (s.structure or {}).get("oa") or {}
    quiz, coding = [], []
    for ref in oa.get("quiz", []):
        p = bank.resolve(db, ref)
        if p:
            quiz.append({"ref": p.pk, "title": p.title, "topic": p.topic, "difficulty": p.difficulty, **p.content})
    for ref in oa.get("coding", []):
        p = bank.resolve(db, ref)
        if p:
            coding.append({"ref": p.pk, "title": p.title, "topic": p.topic, "difficulty": p.difficulty, **p.content})
    langs = oa.get("languages") or ["python", "javascript", "java", "cpp"]
    return {"quiz": quiz, "coding": coding, "languages": langs,
            "weights": oa.get("weights") or {"quiz": 40, "coding": 60}}


def oa_minutes(s: PhaseSession) -> int:
    oa = (s.structure or {}).get("oa") or {}
    return int(oa.get("quiz_minutes", 15) or 0) + int(oa.get("coding_minutes", 45) or 0) if (oa.get("quiz") or oa.get("coding")) else s.duration_min


def oa_grade(db, s: PhaseSession) -> dict:
    st = s.oa_state
    snap = st["snapshot"]
    quiz = []
    for q in snap["quiz"]:
        ans = st.get("answers", {}).get(q["ref"])
        quiz.append({"ref": q["ref"], "topic": q.get("topic", ""), "correct": ans is not None and int(ans) == int(q["answer"]),
                     "answered": ans is not None})
    coding = []
    for t in snap["coding"]:
        lang = st.get("language", {}).get(t["ref"]) or snap["languages"][0]
        code = (st.get("drafts", {}).get(t["ref"]) or {}).get(lang) or ""
        item = {"task_id": t["ref"], "title": t["title"], "language": lang, "runs": st.get("runs", {}).get(t["ref"], 0),
                "code": code, "passed": 0, "total": len(t["tests"]), "ratio": 0.0, "compiled": True}
        if code.strip() and code != (t.get("starter_code") or {}).get(lang):
            try:
                g = runner.grade(t, lang, code)
                item.update(passed=g["passed"], total=g["total"], ratio=g["ratio"], compiled=g["compile"]["ok"],
                            compile_error=None if g["compile"]["ok"] else g["compile"]["stderr"][:2000])
            except HTTPException as e:
                item["error"] = str(e.detail)
        coding.append(item)
    quiz_pct = round(100 * sum(q["correct"] for q in quiz) / len(quiz)) if quiz else None
    coding_pct = round(100 * sum(c["ratio"] for c in coding) / len(coding)) if coding else None
    w = snap["weights"]
    parts = [(w.get("quiz", 40), quiz_pct), (w.get("coding", 60), coding_pct)]
    parts = [(wt, v) for wt, v in parts if v is not None]
    score = round(sum(wt * v for wt, v in parts) / sum(wt for wt, _ in parts)) if parts and sum(wt for wt, _ in parts) else 0
    return {"score": score, "quiz_pct": quiz_pct, "coding_pct": coding_pct, "quiz": quiz, "coding": coding}


def oa_submit(db, s: PhaseSession, auto: bool):
    st = dict(s.oa_state or {})
    if st.get("submitted_at"):
        return
    st["submitted_at"], st["auto"] = now().isoformat(), auto
    s.oa_state = st
    st = dict(st)
    st["result"] = oa_grade(db, s)
    s.oa_state = st
    s.status, s.ended_at = "evaluating", now()
    touch(s.case)
    log(db, "oa_submitted", s.case_id, s.id, actor="system" if auto else "candidate", auto=auto, score=st["result"]["score"])
    db.commit()
    events.publish("oa_submitted", case_id=s.case_id, session_id=s.id)
    start_post_session(s.id)


# ─── post-session + roll-up jobs (threads; POC stand-in for a queue) ─────────

def _segments(db, sid: str) -> list[Segment]:
    return list(db.scalars(select(Segment).where(Segment.session_id == sid).order_by(Segment.order)))


def evidence_ctx(db, s: PhaseSession) -> dict:
    evs = [event_dict(e) for e in db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == s.id))]
    for e in evs:
        e["counted"] = e["counted"]
    lines = [{"speaker": l.speaker, "role": l.role, "text": l.text, "t": l.t}
             for l in db.scalars(select(TranscriptLine).where(TranscriptLine.session_id == s.id).order_by(TranscriptLine.t))]
    ctx = {"type": s.type, "mode": s.mode, "language": s.case.language, "position": s.case.position,
           "events": evs, "transcript": lines}
    if s.type == "oa":
        ctx["oa"] = (s.oa_state or {}).get("result")
    elif s.type == "screening":
        ctx["questions"] = (s.structure.get("screening") or {}).get("questions", [])
        ctx["answers"] = [{"question_id": a.question_id, "question_text": a.question_text, "text": a.text, "t": ts(a.started_at)}
                          for a in db.scalars(select(Answer).where(Answer.session_id == s.id).order_by(Answer.created_at))]
        ctx["asked"] = (s.live or {}).get("asked", {})
    else:
        segs = []
        for g in _segments(db, s.id):
            p = bank.resolve(db, g.problem_ref) if g.problem_ref else None
            segs.append({"id": g.id, "order": g.order, "kind": g.kind, "problem_title": p.title if p else None,
                         "present": g.present, "notepad_text": g.notepad_text, "notepad_language": g.notepad_language,
                         "t0": ts(g.started_at), "t1": ts(g.ended_at)})
        ctx["segments"] = segs
        ctx["notes"] = [{"segment_id": n.segment_id, "author": n.author, "text": n.text}
                        for n in db.scalars(select(Note).where(Note.session_id == s.id))]
        ctx["scratch"] = (s.live or {}).get("scratch", {})
        ctx["scorecards"] = [{"author": c.author, "ratings": c.ratings, "recommendation": c.recommendation, "comment": c.comment}
                             for c in db.scalars(select(Scorecard).where(Scorecard.session_id == s.id))]
    return ctx


def run_post_session(sid: str, wait_s: float = 0):
    if wait_s:
        time.sleep(wait_s)  # let the last transcript lines / chunks arrive
    try:
        with db_session() as db:
            s = db.get(PhaseSession, sid)
            if s is None:
                return
            from . import orchestrator as orch
            if orch.state_of(s).get("report_v2"):
                # the Inspector's report came through the Orchestrator (#17): rebuilt from it, never re-graded here
                rep = orch.team_report(s)
            else:
                try:
                    ctx = evidence_ctx(db, s)
                    rep = evaluator.evaluate({**ctx, "session_id": s.id, "jd_text": s.case.jd_text}) if ai_assist(s) else evaluator.manual(ctx)
                except Exception as e:  # noqa: BLE001 — fallback report
                    logger.exception("evaluator failed")
                    score = ((s.oa_state or {}).get("result") or {}).get("score") if s.type == "oa" else None
                    rep = {"version": 2, "session_type": s.type, "mode": s.mode, "source": "fallback", "score": score,
                           "overall_score": score, "summary": f"AI evaluation unavailable ({e}).", "items": [],
                           "strengths": [], "concerns": [], "integrity": None, "integrity_note": ""}
            s.report = rep
            if s.status == "evaluating":
                s.status = "done"
            touch(s.case)
            case_id = s.case_id
        events.publish("report_ready", case_id=case_id, session_id=sid)
        schedule_rollup(case_id)
    except Exception:  # noqa: BLE001
        logger.exception("post-session job failed for %s", sid)


def start_post_session(sid: str, wait_s: float = 0):
    threading.Thread(target=run_post_session, args=(sid, wait_s), daemon=True).start()


def rollup_input(db, c: Case) -> list[dict]:
    out = []
    for s in c.sessions:
        rep = s.report or {}
        out.append({"order": s.order, "type": s.type, "mode": s.mode, "status": s.status,
                    "skipped_reason": s.skipped_reason, "score": rep.get("score"), "summary": rep.get("summary"),
                    "verdict_hint": rep.get("verdict_hint"), "hr_evaluation": s.hr_evaluation, "hr_decision": s.hr_decision,
                    "integrity": None if s.type == "screening" else integrity_counts(db, s.id),
                    "scorecards": rep.get("scorecards")})
    return out


def run_rollup(case_id: str):
    try:
        with db_session() as db:
            c = db.get(Case, case_id)
            data = rollup_input(db, c)
            lang = c.language
        result = evaluator.rollup(data, lang)
        with db_session() as db:
            c = db.get(Case, case_id)
            c.rollup, c.rollup_status, c.rollup_generated_at = result, "ready", now()
        events.publish("rollup_ready", case_id=case_id)
    except Exception:  # noqa: BLE001
        logger.exception("roll-up failed")
        with db_session() as db:
            db.get(Case, case_id).rollup_status = "failed"


def schedule_rollup(case_id: str):
    with db_session() as db:
        c = db.get(Case, case_id)
        if not any(s.status in ("done", "skipped") for s in c.sessions):
            return
        c.rollup_status = "pending"
    threading.Thread(target=run_rollup, args=(case_id,), daemon=True).start()


# ─── recordings ──────────────────────────────────────────────────────────────

def part_dir(sid: str) -> str:
    return os.path.join(config.MEDIA_DIR, sid, "rec")


def finalize_part(rid: str):
    """Concatenate the chunks and remux with ffmpeg so the video can seek (SOW-04 §7)."""
    with db_session() as db:
        p = db.get(RecordingPart, rid)
        if p is None or p.status not in ("recording", "processing"):
            return
        p.status, p.ended_at = "processing", p.ended_at or p.last_chunk_at
        sid, n = p.session_id, p.chunks
    d = part_dir(sid)
    raw = os.path.join(d, f"{rid}.raw.webm")
    out = os.path.join(d, f"{rid}.webm")
    with open(raw, "wb") as f:
        for i in range(n):
            cp = os.path.join(d, rid, f"{i:05d}.bin")
            if os.path.exists(cp):
                with open(cp, "rb") as c:
                    shutil.copyfileobj(c, f)
    ok = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", raw, "-c", "copy", out],
                        capture_output=True, timeout=600).returncode == 0
    if not ok:
        shutil.copy(raw, out)  # still plays from the start
    os.remove(raw)
    with db_session() as db:
        db.get(RecordingPart, rid).status = "ready"


# ─── background loop: OA sweeper, idle recordings, retention ─────────────────

def sweep_once():
    with db_session() as db:
        if db.bind.dialect.name == "postgresql":
            if not db.execute(text("SELECT pg_try_advisory_xact_lock(424242)")).scalar():
                return
        for s in db.scalars(select(PhaseSession).where(PhaseSession.type == "oa", PhaseSession.status == "in_progress")):
            dl = (s.oa_state or {}).get("deadline")
            if dl and now() > datetime.fromisoformat(dl) + timedelta(seconds=30):
                oa_submit(db, s, auto=True)
        idle = now() - timedelta(seconds=120)
        stale = [p.id for p in db.scalars(select(RecordingPart).where(RecordingPart.status == "recording",
                                                                    RecordingPart.last_chunk_at < idle))]
    for rid in stale:
        finalize_part(rid)
    retention()


def retention():
    cutoff = now() - timedelta(days=config.RETENTION_DAYS)
    with db_session() as db:
        old = db.scalars(select(RecordingPart).where(RecordingPart.status == "ready", RecordingPart.started_at < cutoff)).all()
        for p in old:
            s = db.get(PhaseSession, p.session_id)
            if s and s.case.legal_hold:
                continue
            for f in (os.path.join(part_dir(p.session_id), f"{p.id}.webm"),):
                if os.path.exists(f):
                    os.remove(f)
            shutil.rmtree(os.path.join(part_dir(p.session_id), p.id), ignore_errors=True)
            p.status = "deleted"


def sweeper_loop(stop: threading.Event):
    while not stop.wait(config.SWEEP_SECONDS):
        try:
            sweep_once()
        except Exception:  # noqa: BLE001
            logger.exception("sweep failed")
