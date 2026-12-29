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
import json
import logging
import os
import secrets
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import delete, event, select, text
from sqlalchemy.orm import Session

from . import bank, config, evaluator, events, mail, media_store, runner, security
from .db import db_session
from .entities import (Answer, Case, IntegrityEvent, Note, Participant, PhaseSession, RecordingPart,
                     RescheduleRequest, Scorecard, Segment, TranscriptLine, log, now)

logger = logging.getLogger("services")

PHASE_NAMES = {
    "en": {"oa": "Online assessment", "screening": "Screening interview", "interview": "Technical interview"},
    "vi": {"oa": "Bài đánh giá trực tuyến", "screening": "Phỏng vấn sơ loại", "interview": "Phỏng vấn kỹ thuật"},
}
# Phases 1 and 3 are proctored with the strict rules of 30/11 - 01/12: one tab switch, one other face or one second
# screen is a high finding, and the second-screen check needs Chrome or Edge on a computer (the lobby blocks the others)
PREPARE = {
    "en": {"oa": "Chrome or Edge on a computer, camera, microphone, a quiet room where you are alone; unplug any second screen",
           "screening": "a camera, a microphone and a quiet room",
           "interview": "Chrome or Edge on a computer, camera, microphone, a quiet room where you are alone; unplug any "
                        "second screen"},
    "vi": {"oa": "Chrome hoặc Edge trên máy tính, camera, micro, phòng yên tĩnh chỉ có mình bạn; rút màn hình phụ nếu có",
           "screening": "camera, micro và phòng yên tĩnh",
           "interview": "Chrome hoặc Edge trên máy tính, camera, micro, phòng yên tĩnh chỉ có mình bạn; rút màn hình phụ "
                        "nếu có"},
}
JOIN_EARLY = timedelta(minutes=15)
OA_WINDOW = timedelta(hours=24)
LINK_GRACE = timedelta(days=1)  # a candidate link outlives its phase by this: late uploads, the closing page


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


# Kinds listed in Phase 2 but never counted: people look away to think while they talk, and the look-away thresholds were
# tuned on exam video (OEP); the worker's other-voice mark is listed only, as the server's own (option A).
P2_INFO_KINDS = ("gaze_away", "gaze_down", "gaze_down_sustained", "other_voice")


def proctoring_allowed(s: PhaseSession) -> bool:
    """The phase may be proctored at all: Phase 1/3 always, Phase 2 while config.P2_PROCTORING is on (SOW Q2 changed on
    29/11, #28). HR picks the profile (standard / strict / off) of such a phase."""
    return s.type in ("oa", "interview") or (s.type == "screening" and config.P2_PROCTORING)


def proctored(s: PhaseSession) -> bool:
    """THE test of "this phase is proctored": allowed, profile not "off", and for Phase 2 a consent that said so. A Phase 2
    consent given before the change (it asked for the recording only: no live["consent_proctored"]) keeps that phase
    unproctored, as it was: no detector, no server check, no proctoring block."""
    if not proctoring_allowed(s) or (s.structure or {}).get("proctoring", "standard") == "off":
        return False
    return s.type != "screening" or s.consent_at is None or bool((s.live or {}).get("consent_proctored"))


def integrity_shown(s: PhaseSession) -> bool:
    """The phase has an integrity part (counts, report block): Phase 1/3 always, as before (with zeros when off); Phase 2
    when proctored and either consented or not started yet (a Phase 2 skipped, canceled or ended with no consent was never
    watched: no empty block, the roll-up keeps saying it was not proctored)."""
    if s.type != "screening":
        return True
    return proctored(s) and (s.consent_at is not None or s.status in ("draft", "invited"))


def counted_kind(s: PhaseSession, kind: str, details: dict | None = None) -> bool:
    """A mark of this kind counts in this phase. Phase 2 lists P2_INFO_KINDS only, except the browser's "no face in view"
    (a gaze_away with reason no_face): leaving the camera is not looking away to think, so it counts as in Phase 3.
    The browser's eyes-only look-away (gaze_away with reason "eyes": head in range, eyes off) is listed in every phase,
    never counted, until it is measured on real sessions (OEP measure 04/12)."""
    if kind == "gaze_away" and (details or {}).get("reason") == "eyes":
        return False
    if s.type != "screening" or kind not in P2_INFO_KINDS:
        return True
    return kind == "gaze_away" and (details or {}).get("reason") == "no_face"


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
    return bool(s.scheduled_at) and now() > window_end(s)


def window_end(s: PhaseSession) -> datetime:
    return aware(s.scheduled_at) + (OA_WINDOW if s.type == "oa" else timedelta(minutes=s.duration_min + 60))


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


def _candidate_token(s: PhaseSession) -> str:
    """Ends after the phase could (a start at the window's last minute) plus LINK_GRACE; no time yet = the default."""
    if not s.scheduled_at:
        return security.candidate_token(s.id, s.case_id, s.link_version)
    left = window_end(s) + timedelta(minutes=s.duration_min) + LINK_GRACE - now()
    return security.candidate_token(s.id, s.case_id, s.link_version, int(left.total_seconds() // 60))


def candidate_url(s: PhaseSession) -> str:
    return f"{config.PUBLIC_URL}/interview/{s.id}?t={_candidate_token(s)}"


def reschedule_url(s: PhaseSession) -> str:
    return f"{config.PUBLIC_URL}/interview/{s.id}/reschedule?t={_candidate_token(s)}"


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
            "review_note": e.review_note, "reviewed_at": iso(e.reviewed_at),
            "reviewed_by": (e.details or {}).get("reviewed_by"), "session_id": e.session_id}


def _counts_of(evs: list) -> dict:
    # a stale server event is not counted (it can be confirmed), nor a browser event the server took back (as the report)
    live = [e for e in evs if not (e.details or {}).get("stale") and not evaluator.server_rejected(e.kind, e.details)]
    return {"total": sum(1 for e in live if e.review_status != "dismissed"),
            "confirmed": sum(1 for e in evs if e.review_status == "confirmed"),
            "unreviewed": sum(1 for e in live if e.review_status == "unreviewed")}


def integrity_counts(db, sid: str) -> dict:
    return _counts_of(db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid,
                                                              IntegrityEvent.counted.is_(True))).all())


def integrity_counts_many(db, sids: list[str]) -> dict[str, dict]:
    """integrity_counts for many sessions in one query (the counting needs each event's details, so it is
    summed in Python rather than by GROUP BY). Every id in `sids` has an entry."""
    by: dict[str, list] = {sid: [] for sid in sids}
    if sids:
        for e in db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id.in_(sids),
                                                         IntegrityEvent.counted.is_(True))):
            by[e.session_id].append(e)
    return {sid: _counts_of(evs) for sid, evs in by.items()}


def open_requests_many(db, sids: list[str]) -> dict[str, RescheduleRequest]:
    """open_request for many sessions in one query (the first row per session, as open_request returns)."""
    out: dict[str, RescheduleRequest] = {}
    if sids:
        for r in db.scalars(select(RescheduleRequest).where(RescheduleRequest.session_id.in_(sids),
                                                            RescheduleRequest.status == "open")):
            out.setdefault(r.session_id, r)
    return out


def last_decisions_many(db, cids: list[str]) -> dict:
    """The latest CaseDecision of each case, in one query."""
    from .entities import CaseDecision
    out: dict = {}
    if cids:
        for d in db.scalars(select(CaseDecision).where(CaseDecision.case_id.in_(cids))
                            .order_by(CaseDecision.decided_at.desc())):
            out.setdefault(d.case_id, d)
    return out


_FETCH = object()  # "look it up": the default of the optional pre-fetched arguments below


def session_dict(db, s: PhaseSession, full: bool = True, *, req=_FETCH, counts=_FETCH) -> dict:
    """`req` (the open reschedule request) and `counts` (integrity counts) may be handed in pre-fetched by a
    list caller; left out, they are queried here."""
    if req is _FETCH:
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
    d["proctoring_allowed"], d["proctored"] = proctoring_allowed(s), proctored(s)
    d["risk_alert"] = risk_alert(s)  # live HR alert of a running phase 1/3 (HR views only: never sent to the candidate)
    if full:
        d["structure"] = s.structure or {}
        d["integrity"] = (integrity_counts(db, s.id) if counts is _FETCH else counts) if integrity_shown(s) else None
        d["report_ready"] = s.report is not None
        if s.type == "oa" and s.oa_state:
            st = s.oa_state
            d["oa"] = {"started_at": st.get("started_at"), "deadline": st.get("deadline"),
                       "submitted_at": st.get("submitted_at"), "auto": st.get("auto"),
                       "result": st.get("result")}
    return d


def case_dict(db, c: Case, full: bool = True, *, pre: dict | None = None) -> dict:
    """`pre` = {"requests", "counts", "decisions"} from the *_many helpers (case_dicts does it for a list)."""
    pre = pre or {}
    sessions = [session_dict(db, s, full, **({"req": pre["requests"].get(s.id)} if "requests" in pre else {}),
                             **({"counts": pre["counts"].get(s.id)} if "counts" in pre else {})) for s in c.sessions]
    current = next((s for s in sessions if s["state"] not in ("done", "skipped") or s["hr_decision"] in (None, "hold")), sessions[-1])
    integ = {"confirmed": 0, "unreviewed": 0}
    for s in c.sessions:
        if integrity_shown(s):
            ic = pre["counts"][s.id] if "counts" in pre else integrity_counts(db, s.id)
            integ["confirmed"] += ic["confirmed"]
            integ["unreviewed"] += ic["unreviewed"]
    last = pre["decisions"].get(c.id) if "decisions" in pre else db.scalars(select_decisions(c.id)).first()
    return {"id": c.id, "candidate_id": c.candidate_id, "candidate_name": c.candidate_name,
            "candidate_email": c.candidate_email, "candidate_phone": c.candidate_phone, "position": c.position,
            "language": c.language, "jd_text": c.jd_text if full else None, "cv_text": c.cv_text if full else None,
            "final_decision": c.final_decision, "final_note": c.final_note, "decided_at": iso(c.decided_at),
            "completed_at": iso(c.completed_at), "created_at": iso(c.created_at), "legal_hold": c.legal_hold,
            "rollup_status": c.rollup_status, "integrity": integ, "sessions": sessions,
            "current_order": current["order"], "outcome_mail_status": last.mail_status if last else None,
            "needs_action": needs_action(c, sessions, last), "deletable": deletable(c)}


def case_dicts(db, cases: list[Case], full: bool = False) -> list[dict]:
    """case_dict for a list with a fixed number of queries: sessions and interviewers must be loaded already
    (selectinload); the rest is one query per kind instead of one per case or phase."""
    sess = [s for c in cases for s in c.sessions]
    pre = {"requests": open_requests_many(db, [s.id for s in sess]),
           "counts": integrity_counts_many(db, [s.id for s in sess if integrity_shown(s)]),
           "decisions": last_decisions_many(db, [c.id for c in cases])}
    return [case_dict(db, c, full, pre=pre) for c in cases]


def deletable(c: Case) -> bool:
    """A case nothing has reached anyone for: no decision, and every phase a draft (or skipped before any invite),
    never mailed, never started, no interviewer mailed. Only such a case can be deleted (DELETE /cases/{cid})."""
    if c.final_decision or c.completed_at or c.legal_hold or not c.sessions:
        return False
    for s in c.sessions:
        if s.status not in ("draft", "skipped") or s.candidate_mail_at or s.started_at:
            return False
        if any(p.last_mail_at or p.joined_at for p in s.participants):
            return False
    return True


def delete_case(db, c: Case):
    """Remove a deletable case: its phases and their interviewers, any row a draft phase may hold (notes, a
    reschedule request…), and the candidate when no other case is theirs. The activity log keeps the case id."""
    from .entities import CaseDecision

    ids = [s.id for s in c.sessions]
    for model in (Answer, Note, Scorecard, Segment, TranscriptLine, IntegrityEvent, RecordingPart, RescheduleRequest):
        db.execute(delete(model).where(model.session_id.in_(ids)))
    db.execute(delete(CaseDecision).where(CaseDecision.case_id == c.id))
    cand = c.candidate
    db.delete(c)
    db.flush()
    if cand is not None and db.scalar(select(Case.id).where(Case.candidate_id == cand.id).limit(1)) is None:
        db.delete(cand)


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


RUNNER_RETRY_DELAYS = (1, 2, 4, 8)  # seconds between tries while the code runner is busy (429) or unreachable (503)


def _runner_busy(e: HTTPException) -> bool:
    """A runner error that passes (busy, or unreachable for now); not a setup one such as code_runner_not_configured."""
    return e.status_code == 429 or (e.status_code == 503 and str(e.detail).startswith("code_runner_unreachable"))


def _runner_grade(t: dict, lang: str, code: str, delays: tuple = RUNNER_RETRY_DELAYS) -> dict | None:
    """runner.grade, tried again after each delay while the runner is busy or unreachable; None when it still is after
    the last one. Any other runner error (422 language_unavailable, 503 code_runner_not_configured...) raises at once."""
    for delay in (*delays, None):
        try:
            return runner.grade(t, lang, code)
        except HTTPException as e:
            if not _runner_busy(e):
                raise
        if delay is not None:
            _sleep(delay)
    return None


def oa_grade(db, s: PhaseSession, delays: tuple = RUNNER_RETRY_DELAYS) -> dict:
    """The OA result. A coding task the runner could not take (still busy after the retries) is `pending`, not scored 0:
    the result is then `incomplete` (its score is over what was graded, provisional) and the sweeper grades it again
    (oa_regrade) before the post-session job runs."""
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
                g = _runner_grade(t, lang, code, delays)
                if g is None:
                    item["pending"] = True
                else:
                    item.update(passed=g["passed"], total=g["total"], ratio=g["ratio"], compiled=g["compile"]["ok"],
                                compile_error=None if g["compile"]["ok"] else g["compile"]["stderr"][:2000])
            except HTTPException as e:
                item["error"] = str(e.detail)
        coding.append(item)
    quiz_pct = round(100 * sum(q["correct"] for q in quiz) / len(quiz)) if quiz else None
    graded = [c for c in coding if not c.get("pending")]
    coding_pct = round(100 * sum(c["ratio"] for c in graded) / len(graded)) if graded else None
    w = snap["weights"]
    parts = [(w.get("quiz", 40), quiz_pct), (w.get("coding", 60), coding_pct)]
    parts = [(wt, v) for wt, v in parts if v is not None]
    score = round(sum(wt * v for wt, v in parts) / sum(wt for wt, _ in parts)) if parts and sum(wt for wt, _ in parts) else 0
    return {"score": score, "quiz_pct": quiz_pct, "coding_pct": coding_pct, "quiz": quiz, "coding": coding,
            "incomplete": len(graded) < len(coding)}


OA_GRACE = timedelta(seconds=30)  # the sweeper submits this long after the deadline (a late save is still accepted)


def oa_overdue(st: dict) -> bool:
    dl = (st or {}).get("deadline")
    return bool(dl) and now() > datetime.fromisoformat(dl) + OA_GRACE


def oa_submit(db, s: PhaseSession, auto: bool, if_overdue: bool = False):
    """Grade and submit the OA. if_overdue (the sweeper): only while the deadline read under the lock is still passed, so
    an HR extend committed while it graded wins (#24); the candidate's submit and HR's finalize always submit."""
    st = dict(s.oa_state or {})
    if st.get("submitted_at"):
        return
    result = oa_grade(db, s)  # the code runner, before any row lock (it can take seconds)
    s = lock_session(db, s.id)  # case row, then session row (see SESSION_LOCK)
    fresh = s.oa_state or {}
    if fresh.get("submitted_at") or (if_overdue and not oa_overdue(fresh)):
        # submitted meanwhile (the candidate and the sweeper at once), or extended meanwhile
        db.commit()  # nothing to write: let the locks go
        return
    graded = {k: st[k] for k in ("answers", "drafts", "language") if k in st}  # the answers that were graded
    # merged into oa_state as it is under the lock: a Run counted or an extend committed meanwhile is kept
    result = _with_runs(result, s.oa_state)
    st = {**(s.oa_state or {}), **graded, "submitted_at": now().isoformat(), "auto": auto, "result": result}
    s.oa_state = st
    s.status, s.ended_at = "evaluating", now()
    touch(s.case)
    log(db, "oa_submitted", s.case_id, s.id, actor="system" if auto else "candidate", auto=auto, score=st["result"]["score"])
    db.commit()
    events.publish("oa_submitted", case_id=s.case_id, session_id=s.id)
    if not result["incomplete"]:  # else the sweeper grades the pending tasks again first (oa_regrade)
        start_post_session(s.id)


def oa_grading_pending(s: PhaseSession) -> bool:
    """An OA submitted with a coding task the code runner has not graded yet (its result is provisional)."""
    return s.type == "oa" and bool(((s.oa_state or {}).get("result") or {}).get("incomplete"))


def _with_runs(result: dict, st: dict | None) -> dict:
    """The result counting each task's Runs as read under the lock (a Run counted while it graded too)."""
    runs = (st or {}).get("runs") or {}
    return {**result, "coding": [{**c, "runs": runs.get(c["task_id"], c["runs"])} for c in result["coding"]]}


def oa_regrade(sid: str) -> bool:
    """Grade again a submitted OA whose result is incomplete (the code runner was busy), from the stored answers, drafts
    and languages; the sweeper's single try per pass is the retry. Same protocol as oa_submit: the runner before any
    row lock, then the result written only while the stored one is still incomplete (another regrade or an HR action
    may have won meanwhile). Starts the post-session job and returns True when it wrote a complete result."""
    with db_session() as db:
        s = db.get(PhaseSession, sid)
        if s is None or not ((s.oa_state or {}).get("result") or {}).get("incomplete"):
            return False
        result = oa_grade(db, s, delays=())  # the code runner, before any row lock
        if result["incomplete"]:
            return False  # still busy: the next sweep tries again
        s = lock_session(db, sid)  # case row, then session row (see SESSION_LOCK)
        fresh = (s.oa_state or {}) if s else {}
        if not (fresh.get("result") or {}).get("incomplete"):
            db.commit()  # nothing to write: let the locks go
            return False
        s.oa_state = {**fresh, "result": _with_runs(result, fresh)}
        touch(s.case)
        log(db, "oa_regraded", s.case_id, s.id, actor="system", score=result["score"])
        db.commit()
    start_post_session(sid)
    return True


def regrade_incomplete_oas() -> int:
    """oa_regrade for every submitted OA still waiting for a busy code runner. Returns how many were completed."""
    with db_session() as db:
        ids = [s.id for s in db.scalars(select(PhaseSession).where(PhaseSession.type == "oa",
                                                                  PhaseSession.status == "evaluating"))
               if ((s.oa_state or {}).get("result") or {}).get("incomplete")]
    n = 0
    for sid in ids:
        try:  # one failing grade (a runner 500) never stops the others or the rest of the sweep
            n += oa_regrade(sid)
        except Exception:  # noqa: BLE001
            logger.exception("OA regrade failed for session %s", sid)
    return n


# ─── post-session + roll-up jobs (threads; POC stand-in for a queue) ─────────
# A restart drops the jobs in flight (daemon threads): the sweeper starts again the ones whose mark is not set here. The
# backend is one process (one uvicorn worker), so these sets know every running job.

_JOBS_LOCK = threading.Lock()
_PS_ACTIVE: set[str] = set()      # sessions whose post-session job is running (or about to) in this process
_ROLLUP_ACTIVE: set[str] = set()  # cases whose roll-up job is running (or about to)
_ROLLUP_AGAIN: set[str] = set()   # a roll-up was asked while it ran: its job makes one more pass
POST_SESSION_STUCK_S = 600        # an `evaluating` phase ended longer ago than this, with no job here, lost its job
# after this many failed runs of a session's job the sweeper stops resuming it (each run is a paid LLM call); a start
# from a route (HR's re-evaluate) still runs it, and a written report clears the count
POST_SESSION_MAX_RESUMES = 3
_PS_FAILS: dict[str, int] = {}    # failed runs per session since its last written report
_PS_LOGGED: set[tuple[str, str]] = set()  # (session, reason) already logged as not resumed: once, not every sweep


def _segments(db, sid: str) -> list[Segment]:
    return list(db.scalars(select(Segment).where(Segment.session_id == sid).order_by(Segment.order)))


def evidence_ctx(db, s: PhaseSession) -> dict:
    evs = [event_dict(e) for e in db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == s.id))]
    for e in evs:
        e["counted"] = e["counted"]
    lines = [{"speaker": l.speaker, "role": l.role, "text": l.text, "t": l.t}
             for l in db.scalars(select(TranscriptLine).where(TranscriptLine.session_id == s.id).order_by(TranscriptLine.t))]
    ctx = {"type": s.type, "mode": s.mode, "language": s.case.language, "position": s.case.position,
           "events": evs, "transcript": lines, "proctored": integrity_shown(s),  # never sent to a grader (evaluator)
           "server_checking": bool((s.live or {}).get("server_checking")),
           "server_not_checked": list(((s.live or {}).get("server_proctor") or {}).get("not_checked") or [])}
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
    """Grade the phase and write its report. Two short transactions with no lock across the LLM call; each run takes the
    next grading generation (live["grading_gen"]) in the first, and the second writes only while it is still the latest
    (#23): a run that started earlier, on older evidence, never overwrites a later one's report. A scorecard sent while
    the phase is being graded sets live["regrade_pending"] (room.put_scorecard): the run that writes grades once more.
    Marked in _PS_ACTIVE while it runs, so the sweeper (restart_stuck_post_sessions) never starts it a second time."""
    with _JOBS_LOCK:
        _PS_ACTIVE.add(sid)
    again = False
    try:
        again = _post_session(sid, wait_s)
    finally:
        with _JOBS_LOCK:
            if not again:  # else the next run keeps the mark: no sweep slips in between the two
                _PS_ACTIVE.discard(sid)
    if again:
        start_post_session(sid)


def _post_session(sid: str, wait_s: float) -> bool:
    """run_post_session's work. → True when a scorecard came while it graded (one more run is needed)."""
    if wait_s:
        time.sleep(wait_s)  # let the last transcript lines / chunks arrive
    again = superseded = review = False
    try:
        with db_session() as db:
            s = lock_session(db, sid)  # case row, then session row (see SESSION_LOCK); held for a few ms
            if s is None:
                return False
            if oa_grading_pending(s):  # only oa_regrade moves it on, once the runner graded every task
                logger.warning("post-session: OA %s still waits for the code runner; no report written", sid)
                return False
            # once per session: a re-evaluate or another scorecard keeps the earlier check (late parts go through
            # finalize_part), and a check that is running now is not started a second time
            checking = server_proctor_enabled(s)
            live = s.live or {}
            if checking:
                checking = "server_proctor" not in live and not live.get("server_checking")
            gen = int(live.get("grading_gen") or 0) + 1  # this run's generation; the evidence is read after it
            live = {**live, "grading_gen": gen, "regrade_pending": False}
            if checking:  # the report says "server check running" from its first moment
                live = _checking_live(live)
            s.live = live
            db.commit()  # before the LLM call: the flag is visible at once, and no row lock is held while it runs
            from . import orchestrator as orch
            rep = None
            if not orch.state_of(s).get("report_v2"):  # a voice phase with the Inspector's report is never re-graded
                try:
                    ctx = evidence_ctx(db, s)
                    rep = evaluator.evaluate({**ctx, "session_id": s.id, "jd_text": s.case.jd_text}) if ai_assist(s) else evaluator.manual(ctx)
                except Exception as e:  # noqa: BLE001 — fallback report
                    logger.exception("evaluator failed")
                    score = ((s.oa_state or {}).get("result") or {}).get("score") if s.type == "oa" else None
                    rep = {"version": 2, "session_type": s.type, "mode": s.mode, "source": "fallback", "score": score,
                           "overall_score": score, "summary": f"AI evaluation unavailable ({e}).", "items": [],
                           "strengths": [], "concerns": [], "integrity": None, "integrity_note": ""}
            # the write locks again, in the same order: it waits for a review / the check's finish in flight and sees
            # what they committed during the LLM call; the integrity part is computed again from the rows as they are
            # now, not from the events read before the call
            s = lock_session(db, sid)
            if s is None:
                return False
            from_v2 = bool(orch.state_of(s).get("report_v2"))
            if from_v2:
                # the Inspector's report came through the Orchestrator (#17): rebuilt from it (as it is now, under the
                # lock), never re-graded here; its integrity part (a proctored Phase 2) is added below
                rep = orch.team_report(s)
            live = s.live or {}
            if int(live.get("grading_gen") or 0) != gen:  # a later run started meanwhile, on newer evidence: it writes
                logger.info("post-session: grading %d of session %s superseded; nothing written", gen, sid)
                superseded = True
            elif rep is None:  # report_v2 was there at the first lock (so no grading) and is gone now: nothing to write
                logger.warning("post-session: report_v2 gone at the write for session %s; nothing written", sid)
            else:
                reviewed = evaluator.code_review_of(s.report), evaluator.code_reviews_in(s.report)  # the old report's
                s.report = rep
                if rep.get("integrity") is not None or from_v2:  # the fallback report keeps None
                    _refresh_from_live(db, s)
                review = _keep_code_reviews(s, *reviewed)  # the Inspector's code review (#78) follows when needed
                again = bool(live.get("regrade_pending"))  # a scorecard came while this run graded: once more
                if again:
                    s.live = {**live, "regrade_pending": False}
                if s.status == "evaluating":
                    s.status = "done"
                touch(s.case)
            case_id = s.case_id
        if not (superseded or rep is None):  # the report is written: the failures before it no longer count
            with _JOBS_LOCK:
                _PS_FAILS.pop(sid, None)
                _PS_LOGGED.discard((sid, "gave_up"))
        if checking and (superseded or rep is None):  # the later run found the flag set: the check is still this run's
            start_server_proctor(sid)
        if superseded or rep is None:
            return False
        events.publish("report_ready", case_id=case_id, session_id=sid)
        if checking:  # a separate job, after the report is out: it never delays it
            start_server_proctor(sid)
        if review:  # also a separate job after the report: it never delays it, and adds no score
            start_code_review(sid)
        schedule_rollup(case_id)
        return again
    except Exception:  # noqa: BLE001
        logger.exception("post-session job failed for %s", sid)
        with _JOBS_LOCK:  # counted for the sweeper's resume only: a start from a route always runs
            _PS_FAILS[sid] = _PS_FAILS.get(sid, 0) + 1
        return False


# ─── OA code review (#78; ai-services /bridge/code-review, after the report) ─────────────────────────────────────────
#   post-session writes the OA report ─▶ _keep_code_reviews: the old report's reviews are for this very code
#     (oa.code_review_of = code_review_key) ─ yes ─▶ copied into the new report, no job │ no ─▶ start_code_review(sid)
#   start_code_review: one job per session (a call while it runs makes it run once more) ─▶ thread run_code_review
#     read (no lock): code_review_request(s), already reviewed? ─ yes ─▶ stop
#       ─▶ at most CODE_REVIEW_SLOTS at once ─▶ evaluator.code_reviews (bridge)
#       ─ reviews ─▶ lock the session row alone ─▶ the request again: same? ─ yes ─▶ report.oa.coding[i].ai_review
#                                                                         ─ no (re-graded / changed) ─▶ nothing written
#       ─ none (off / 204 / error / timeout) ─▶ nothing written
#     ─▶ SSE code_review_ready (the HR report reloads quietly; report_ready would toast a second time)
#   The review is descriptive: the score, verdict hint, items and competencies are never touched (the runner's score
#   stays the number of record), and the roll-up does not read it.

CODE_REVIEW_MAX_CODE = 100_000      # the bridge refuses longer code (422); a draft this long is cut, not dropped
CODE_REVIEW_MAX_STATEMENT = 20_000
CODE_REVIEW_SLOTS = 2               # review jobs calling the bridge at once: a burst of auto-submitted OAs waits here
_CR_SLOTS = threading.BoundedSemaphore(CODE_REVIEW_SLOTS)
_CR_LOCK = threading.Lock()
_CR_ACTIVE: set[str] = set()        # sessions whose review job is running (or about to) in this process
_CR_AGAIN: set[str] = set()         # a review was asked while it ran: its job makes one more pass


def code_review_request(s: PhaseSession | None) -> dict | None:
    """What the bridge reviews for a graded OA with AI assistance: each coding task whose code is not blank and not the
    untouched starter, with its runner result and statement. None when there is nothing to review (not an OA, AI off, no
    report with an oa part, a runner result still pending, no task with code)."""
    if s is None or s.type != "oa" or not ai_assist(s) or not isinstance((s.report or {}).get("oa"), dict):
        return None  # the fallback report (the evaluator failed) has no oa part to hold a review
    st = s.oa_state or {}
    result = st.get("result") or {}
    if result.get("incomplete"):
        return None  # oa_regrade grades the rest, then the post-session job writes a new report and comes back here
    tasks = {t.get("ref"): t for t in (st.get("snapshot") or {}).get("coding", [])}
    problems = []
    for c in result.get("coding") or []:
        code = c.get("code") or ""
        task = tasks.get(c.get("task_id")) or {}
        if not code.strip() or code == (task.get("starter_code") or {}).get(c.get("language")):
            continue
        problems.append({"task_id": str(c.get("task_id")), "title": c.get("title") or "", "language": c.get("language"),
                         "statement": (task.get("statement") or "")[:CODE_REVIEW_MAX_STATEMENT],
                         "code": code[:CODE_REVIEW_MAX_CODE], "passed": c.get("passed"), "total": c.get("total"),
                         "ratio": c.get("ratio"), "compiled": c.get("compiled"), "compile_error": c.get("compile_error"),
                         "pending": bool(c.get("pending")), "error": c.get("error")})
    if not problems:
        return None
    return {"session_id": s.id, "language": s.case.language, "problems": problems}


def code_review_of_now(sid: str) -> str | None:
    """The key of the reviews the session's report holds now (no lock: a plain read)."""
    with db_session() as db:
        s = db.get(PhaseSession, sid)
        return evaluator.code_review_of(s.report) if s is not None and evaluator.code_reviews_in(s.report) else None


def code_review_key(req: dict) -> str:
    """A fingerprint of what a review covers (code, results, statement, language), kept in the report with it."""
    return hashlib.sha256(json.dumps(req, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def _keep_code_reviews(s: PhaseSession, old_key: str | None, old_reviews: dict[str, dict]) -> bool:
    """At a report write (row locks held, ``s.report`` is the new report): when the old report's reviews were written
    for the code there is now, they are copied into the new one (a re-evaluate or a rerun on the same code never loses
    them, not even for a moment, nor pays for them again). → True when a review job must start (start_code_review keeps
    it to one job per session; a pass finds a review already there for this code and calls nothing)."""
    request = code_review_request(s)
    if request is None:
        return False
    key = code_review_key(request)
    if old_reviews and old_key == key:
        s.report = evaluator.with_code_reviews(s.report, old_reviews, key)
        return False
    return True


def start_code_review(sid: str):
    """One review job per session: a call while it runs only makes it run once more (on the code as it is then)."""
    with _CR_LOCK:
        if sid in _CR_ACTIVE:
            _CR_AGAIN.add(sid)
            return
        _CR_ACTIVE.add(sid)
    try:
        threading.Thread(target=run_code_review, args=(sid,), daemon=True).start()
    except BaseException:
        with _CR_LOCK:
            _CR_ACTIVE.discard(sid)
        raise


def run_code_review(sid: str) -> None:
    """The review job (see above): one pass, and one more for each start_code_review call made while it ran."""
    try:
        while True:
            _code_review_pass(sid)
            with _CR_LOCK:
                if sid not in _CR_AGAIN:
                    _CR_ACTIVE.discard(sid)
                    return
                _CR_AGAIN.discard(sid)
    except BaseException:
        with _CR_LOCK:
            _CR_ACTIVE.discard(sid)
            _CR_AGAIN.discard(sid)
        raise


def _code_review_pass(sid: str) -> None:
    """Ask the Inspector to review the OA's code and store each review next to its task in the report."""
    try:
        with db_session() as db:
            req = code_review_request(db.get(PhaseSession, sid))
        if req is None or code_review_of_now(sid) == code_review_key(req):
            return  # nothing to review, or already reviewed (kept from the report before, or an earlier pass)
        with _CR_SLOTS:
            reviews = evaluator.code_reviews(req)
        if not reviews:
            return
        case_id = None
        with db_session() as db:
            s = lock_session(db, sid, case=False)  # writes the report only: the session row alone (SESSION_LOCK)
            if s is not None and code_review_request(s) == req:
                s.report = evaluator.with_code_reviews(s.report, reviews, code_review_key(req))
                case_id = s.case_id
        if case_id is None:
            logger.info("code review: session %s changed meanwhile; nothing written", sid)
            return
        logger.info("code review: session %s reviewed=%d", sid, len(reviews))
        events.publish("code_review_ready", case_id=case_id, session_id=sid)
    except Exception as e:  # noqa: BLE001 — the report stays without a review
        logger.warning("code review failed for %s: %s", sid, type(e).__name__)


def voice_report_integrity(db, s: PhaseSession) -> bool:
    """Phase 2 by voice, at a report write from the Orchestrator (row locks held): the Inspector's report
    (orchestrator.team_report) has no integrity part; a proctored phase gets it here, and its server check is flagged to
    start, once per session as in run_post_session. → True when the caller starts the check after its commit."""
    if not proctored(s):
        return False
    live = s.live or {}
    start = server_proctor_enabled(s) and "server_proctor" not in live and not live.get("server_checking")
    if start:
        s.live = _checking_live(live)
    _refresh_from_live(db, s)
    return start


# ─── server video check (after the report; ai-services /bridge/proctor/analyze) ──────────────────────────────────────

SERVER_PROCTOR_POLL_S = 10   # seconds between looks at the parts' status
SERVER_PROCTOR_WAIT_S = 180  # give up waiting for a part to be `ready` after this long
SERVER_THUMBS = 3            # thumbnails per server event
SERVER_PROCTOR_RETRY_S = (120, 600)  # after a 503 "busy" / "timeout": try again after 120 s, then after 600 s more
# (a "too_slow" analysis, one that ran out of time with the worker free, is not retried: it ends "not checked" at once)
SERVER_DEDUP_KINDS = ("gaze_away", "face_absent", "multiple_faces")  # kinds the browser also reports
SERVER_DEDUP_OVERLAP = 0.5   # a server event overlapping a browser twin by this share of the shorter one is the same moment
SERVER_DEDUP_PAD_S = 2.0     # or, with a counted twin, either one starting inside the other or this long after its end
# (the same as ai-services check_pad_s)
_sleep = time.sleep          # replaced in tests
_SP_LOCK = threading.Lock()
_SP_ACTIVE: set[str] = set()  # sessions whose job is running in this process
_SP_AGAIN: set[str] = set()   # a late part arrived while the job was running: one more pass


SERVER_PROCTOR_STUCK_S = 25 * 60  # a `server_checking` flag older than this, with no job running here, is a dead job


def server_proctor_enabled(s: PhaseSession) -> bool:
    """Proctored (Phase 2 only with a consent that said so: `proctored`), AI assistance on, consent given, bridge
    configured. Phase 2 is sent as phase "screening": its look-aways come back listed, never counted."""
    return (proctored(s) and ai_assist(s) and s.consent_at is not None
            and bool(config.AI_SERVICES_URL and config.AI_BRIDGE_KEY))


def _checking_live(live: dict) -> dict:
    return {**live, "server_checking": True, "server_checking_since": time.time()}


def restart_stuck_server_proctors() -> int:
    """Start again the job of every session whose flag says "checking" but whose job is gone (the backend restarted while
    it ran). The backend is one process, so `_SP_ACTIVE` knows every running job. Returns how many were restarted."""
    with db_session() as db:
        ids = [s.id for s in db.scalars(select(PhaseSession).where(PhaseSession.type.in_(("oa", "screening", "interview")),
                                                                  PhaseSession.status.in_(("evaluating", "done"))))
               if (s.live or {}).get("server_checking")
               and time.time() - float((s.live or {}).get("server_checking_since") or 0) > SERVER_PROCTOR_STUCK_S]
    n = 0
    for sid in ids:
        if not _server_proctor_running(sid):
            start_server_proctor(sid)
            n += 1
    return n


def _server_proctor_running(sid: str) -> bool:
    with _SP_LOCK:
        return sid in _SP_ACTIVE


def start_server_proctor(sid: str):
    threading.Thread(target=run_server_proctor, args=(sid,), daemon=True).start()


def run_server_proctor(sid: str, poll_s: float = SERVER_PROCTOR_POLL_S, wait_s: float = SERVER_PROCTOR_WAIT_S) -> None:
    """Ask ai-services to re-check the phase's recorded video; store the server events and checks, make thumbnails, refresh
    the report's integrity part. One job per session at a time: a second call while it runs only queues one more pass."""
    with _SP_LOCK:
        if sid in _SP_ACTIVE:
            _SP_AGAIN.add(sid)
            return
        _SP_ACTIVE.add(sid)
    try:
        while True:
            _server_proctor_pass(sid, poll_s, wait_s)
            with _SP_LOCK:
                if sid not in _SP_AGAIN:
                    _SP_ACTIVE.discard(sid)
                    return
                _SP_AGAIN.discard(sid)
    except BaseException:
        with _SP_LOCK:
            _SP_ACTIVE.discard(sid)
            _SP_AGAIN.discard(sid)
        raise


def _part_view(p: RecordingPart) -> dict:
    end = p.ended_at or p.last_chunk_at
    return {"id": p.id, "path": f"{p.session_id}/rec/{p.id}.webm", "started_at": ts(p.started_at), "ended_at": ts(end)}


def _server_proctor_pass(sid: str, poll_s: float, wait_s: float) -> None:
    with db_session() as db:
        s = lock_session(db, sid, case=False)  # `live` is rewritten whole below: no other writer in between
        if s is None:
            return
        if not server_proctor_enabled(s):
            stuck = bool((s.live or {}).get("server_checking"))  # a flag left by a job that can no longer run
            if not stuck:
                return
            prev = (s.live or {}).get("server_proctor")  # an earlier pass's stored result (a late-part re-run was left)
        else:
            stuck = False
            s.live = _checking_live(s.live or {})
    if stuck:  # clear it the same way a finished check does: report block recomputed, integrity_updated published
        if isinstance(prev, dict) and isinstance(prev.get("not_checked"), list):  # its events are stored and shown
            _server_proctor_finish(sid, [str(x) for x in prev["not_checked"]],
                                   {k: prev.get(k) for k in ("video_s", "analyzed_s")})
        else:
            _server_proctor_finish(sid, ["server_video"], {})
        return
    not_checked: list[str] = ["server_video"]
    coverage: dict = {}
    try:
        waited = 0.0
        while True:
            with db_session() as db:
                parts = [p for p in db.scalars(select(RecordingPart).where(RecordingPart.session_id == sid)
                                               .order_by(RecordingPart.started_at)) if p.status != "deleted"]
                busy = any(p.status in ("recording", "processing") for p in parts)  # `failed` is final
            if not busy or waited >= wait_s:
                break
            _sleep(poll_s)
            waited += poll_s
        with _SP_LOCK:
            _SP_AGAIN.discard(sid)  # a part that finished before this point is in the request below
        with db_session() as db:
            s = db.get(PhaseSession, sid)
            ready = [_part_view(p) for p in db.scalars(select(RecordingPart).where(
                RecordingPart.session_id == sid, RecordingPart.status == "ready").order_by(RecordingPart.started_at))]
            browser = [e for e in db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid))
                       if (e.details or {}).get("source") != "server"]
            payload = {"session_id": sid, "phase": s.type,
                       "started_at": ts(s.started_at) if s.started_at else (ready[0]["started_at"] if ready else ts(now())),
                       "ended_at": ts(s.ended_at) if s.ended_at else (max([p["ended_at"] for p in ready], default=ts(now()))),
                       "parts": [{k: p[k] for k in ("path", "started_at", "ended_at")} for p in ready],
                       "browser_events": [{"id": e.id, "kind": e.kind, "started_at": ts(e.started_at),
                                           "ended_at": ts(e.ended_at or e.started_at)} for e in browser]}
        data = None
        if ready:
            budget = evaluator.proctor_budget_s(sum(max(0.0, p["ended_at"] - p["started_at"]) for p in ready))
            payload["budget_s"] = budget  # the route uses the same budget, so both sides agree
            detail = ""
            for wait in (0, *SERVER_PROCTOR_RETRY_S):  # one analysis at a time there: "busy" / "timeout" get a retry
                if wait:
                    logger.info("server proctor: analysis %s, retry in %d s", detail, wait)
                    _sleep(wait)
                data, _, detail = evaluator._bridge_detail("/proctor/analyze", payload,
                                                           budget + evaluator.PROCTOR_TIMEOUT_EXTRA_S)
                if data is not None or detail not in evaluator.PROCTOR_RETRY_DETAILS:
                    break
        if data is not None:
            try:
                coverage = data.get("coverage") or {}
                not_checked = [str(x) for x in coverage.get("not_checked") or []]
                thumbs = _store_server_result(sid, data)
            except Exception as e:  # noqa: BLE001 — the message may hold candidate data
                logger.warning("server proctor: storing the result failed: %s", type(e).__name__)
                not_checked = sorted({*not_checked, "server_video"})
                thumbs = []
            try:  # a thumbnail never turns a stored check into "not checked"
                _server_thumbnails(sid, thumbs, ready)
            except Exception as e:  # noqa: BLE001
                logger.warning("server proctor: thumbnails failed: %s", type(e).__name__)
            logger.info("server proctor: events=%d checks=%d not_checked=%s", len(data.get("new_events") or []),
                        len(data.get("checks") or []), not_checked)
        else:
            logger.info("server proctor: no result (parts=%d)", len(ready))
    except Exception as e:  # noqa: BLE001
        logger.warning("server proctor failed: %s", type(e).__name__)
        not_checked = ["server_video"]
    _server_proctor_finish(sid, not_checked, coverage)


def _overlap_share(a0: float, a1: float, b0: float, b1: float) -> float:
    """Overlap of [a0, a1] and [b0, b1] as a share of the shorter one (a point inside the other is 1.0)."""
    shorter = min(a1 - a0, b1 - b0)
    inter = min(a1, b1) - max(a0, b0)
    if shorter <= 0:
        return 1.0 if inter >= 0 else 0.0
    return max(0.0, inter) / shorter


def _twin_kind(kind: str, b: IntegrityEvent) -> bool:
    """The browser event `b` can repeat a server event of `kind`: the same kind, or a server face_absent against a
    browser gaze_away with reason "no_face" (the browser's own no-face look-away)."""
    if kind not in SERVER_DEDUP_KINDS or b.started_at is None:
        return False
    return b.kind == kind or (kind == "face_absent" and b.kind == "gaze_away"
                              and (b.details or {}).get("reason") == "no_face")


def _browser_twin(ne: dict, browser: list[IntegrityEvent]) -> IntegrityEvent | None:
    """The browser event that already covers this server event's moment, or None.

    A `_twin_kind` browser event overlapping by at least SERVER_DEDUP_OVERLAP of the shorter event, or, for a counted
    one, either event starting inside the other or within SERVER_DEDUP_PAD_S after the other's end (one side closed its
    episode early, the other kept its own open); the largest overlap wins, a tie goes to the earlier start (then the
    smaller id), whatever the order of `browser`. A browser event HR dismissed, or an eyes-only one (listed, not counted),
    never absorbs one (the server row counts and HR reviews it). Used by the job and again after every HR review (`recheck_server_duplicates`)."""
    kind = ne.get("kind")
    if kind not in SERVER_DEDUP_KINDS:
        return None
    s0, s1 = float(ne["start_ts"]), float(ne["end_ts"])
    best, best_share = None, -1.0
    for b in sorted((b for b in browser if _twin_kind(kind, b)), key=lambda b: (ts(b.started_at), str(b.id or ""))):
        if b.review_status == "dismissed" or (b.details or {}).get("reason") == "eyes":
            continue  # an uncounted eyes-only browser mark never hides a server mark: the server's check decides
        b0 = ts(b.started_at)
        b1 = ts(b.ended_at) if b.ended_at else b0
        share = _overlap_share(s0, s1, b0, b1)
        starts_in = bool(b.counted) and (b0 - 1e-9 <= s0 <= b1 + SERVER_DEDUP_PAD_S + 1e-9
                                         or s0 - 1e-9 <= b0 <= s1 + SERVER_DEDUP_PAD_S + 1e-9)
        if (share >= SERVER_DEDUP_OVERLAP - 1e-9 or starts_in) and share > best_share:
            best, best_share = b, share
    return best


def _upsert_server_event(db, sid: str, ne: dict, existing: dict, severity: dict) -> IntegrityEvent:
    """Insert, or update by episode_id: the review fields of an existing event are never touched."""
    details = {**(ne.get("details") or {}), "source": "server", "confidence": ne.get("confidence")}
    start = datetime.fromtimestamp(float(ne["start_ts"]), tz=timezone.utc)
    end = datetime.fromtimestamp(float(ne["end_ts"]), tz=timezone.utc)
    e = existing.get(ne["episode_id"])
    if e is None:
        e = IntegrityEvent(session_id=sid, episode_id=ne["episode_id"], kind=ne["kind"],
                           severity=severity.get(ne["kind"], "medium"), counted=bool(ne["counted"]),
                           started_at=start, ended_at=end, details=details)
        db.add(e)
    else:
        e.kind, e.severity, e.counted = ne["kind"], severity.get(ne["kind"], "medium"), bool(ne["counted"])
        kept = {"reviewed_by": e.details["reviewed_by"]} if (e.details or {}).get("reviewed_by") else {}
        e.started_at, e.ended_at, e.details = start, end, {**details, **kept}  # the reviewer is a review field too
    return e


def _store_server_result(sid: str, data: dict) -> list[tuple[str, list[float]]]:
    """Write the result: upsert server events (one that repeats a browser event's moment is stored uncounted with
    details.duplicate_of, see `_browser_twin`), drop or mark stale the ones the new result lacks, write the checks on
    browser events. Returns (event id, thumb_ts) for each server event."""
    from .routes.room import SEVERITY  # late: routes import services
    out: list[tuple[str, list[float]]] = []
    with db_session() as db:
        lock_session(db, sid)  # first, before any event row (SESSION_LOCK): a review waits for the store, no cycle
        rows = list(db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid)))
        existing = {e.episode_id: e for e in rows if (e.details or {}).get("source") == "server"}
        new_ids = {ne["episode_id"] for ne in data.get("new_events") or []}
        browser = [e for e in rows if (e.details or {}).get("source") != "server"]
        for ne in data.get("new_events") or []:
            # server_counted: the detector's own value, kept so a review can restore it (`recheck_server_duplicates`)
            ne = {**ne, "details": {**(ne.get("details") or {}), "server_counted": bool(ne["counted"])}}
            twin = _browser_twin(ne, browser)
            if twin is not None:  # the browser event counts this moment (its server_check carries the confirmation)
                ne = {**ne, "counted": False, "details": {**ne["details"], "duplicate_of": twin.id}}
            e = _upsert_server_event(db, sid, ne, existing, SEVERITY)
            db.flush()
            existing[ne["episode_id"]] = e
            out.append((e.id, [float(x) for x in ne.get("thumb_ts") or []][:SERVER_THUMBS]))
        gone: list[str] = []
        for eid, e in list(existing.items()):
            if eid in new_ids:
                continue
            deleted = 0
            if e.review_status == "unreviewed":  # conditional: HR may have reviewed it since this transaction started
                deleted = db.execute(delete(IntegrityEvent).where(
                    IntegrityEvent.id == e.id, IntegrityEvent.review_status == "unreviewed"),
                    execution_options={"synchronize_session": False}).rowcount
            if deleted:
                gone.append(e.id)
            else:
                db.refresh(e)
                e.details = {**(e.details or {}), "stale": True}
        by_id = {e.id: e for e in rows}
        for c in data.get("checks") or []:
            e = by_id.get(str(c.get("event_id")))
            if e is not None and (e.details or {}).get("source") != "server":
                d = {k: v for k, v in (e.details or {}).items() if k != "server_static"}
                d.update(server_check=c.get("server_check"), server_confidence=c.get("confidence"))
                if (c.get("details") or {}).get("static"):  # seen, but the only extra face was a still picture
                    d["server_static"] = True
                e.details = d
    for eid in gone:  # only after the commit
        shutil.rmtree(os.path.join(config.MEDIA_DIR, sid, "integrity", eid), ignore_errors=True)
    return out


def _server_thumbnails(sid: str, items: list[tuple[str, list[float]]], parts: list[dict]) -> None:
    """One ffmpeg still per thumb_ts (at most 3) into MEDIA_DIR/{sid}/integrity/{event id}/{i}.jpg, like browser frames."""
    for event_id, stamps in items:
        if not stamps:
            continue
        d = os.path.join(config.MEDIA_DIR, sid, "integrity", event_id)
        made = 0
        for t in stamps[:SERVER_THUMBS]:
            part = next((p for p in parts if p["started_at"] <= t <= p["ended_at"]), None) \
                or next((p for p in reversed(parts) if p["started_at"] <= t), None)
            if part is None:
                continue
            src = os.path.join(config.MEDIA_DIR, part["path"])
            out = os.path.join(d, f"{made}.jpg")
            try:
                os.makedirs(d, exist_ok=True)
                ok = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{max(0.0, t - part['started_at']):.2f}",
                                     *_input_args(src), "-i", src, "-frames:v", "1", out], capture_output=True, timeout=60).returncode == 0
            except Exception:  # noqa: BLE001 — a failed still is skipped
                ok = False
            if ok and os.path.exists(out) and os.path.getsize(out) > 0:
                made += 1
            elif os.path.exists(out):
                os.remove(out)
        if made:
            with db_session() as db:
                ev = db.get(IntegrityEvent, event_id)
                if ev is not None:  # deleted meanwhile (a later pass dropped it)
                    ev.frames = made


def _server_proctor_finish(sid: str, not_checked: list[str], coverage: dict) -> None:
    """Clear the flag and recompute the report's integrity part in place (also after a failed check)."""
    case_id = None
    try:
        with db_session() as db:
            s = lock_session(db, sid)  # first: case row, session row, then event rows (see SESSION_LOCK)
            if s is None:
                return
            s.live = {**(s.live or {}), "server_checking": False,
                      "server_proctor": {"at": iso(now()), "not_checked": not_checked,
                                         "video_s": coverage.get("video_s"), "analyzed_s": coverage.get("analyzed_s")}}
            # decide the duplicates again against every browser event: a review committed while the store step ran
            # (the store read it unreviewed; its own re-decision did not see the new server rows yet) is honoured
            browser = [e for e in db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid))
                       if (e.details or {}).get("source") != "server"]
            n = recheck_server_duplicates(db, sid, browser)
            if n:
                db.flush()
                logger.info("server proctor: %d server events re-decided at finish", n)
            if _refresh_report_integrity(db, s, server_checking=False, not_checked=not_checked):
                touch(s.case)
            case_id = s.case_id
        events.publish("integrity_updated", case_id=case_id, session_id=sid)
        schedule_rollup(case_id)
    except Exception as e:  # noqa: BLE001
        logger.warning("server proctor: refreshing the report failed: %s", type(e).__name__)


def _refresh_report_integrity(db, s: PhaseSession, server_checking: bool, not_checked: list[str]) -> bool:
    """Recompute the report's integrity part in place from the stored events. False when there is nothing to refresh (no
    report yet, or a Phase 2 that is not proctored)."""
    if s.report is None or not integrity_shown(s):
        return False
    evs = [event_dict(e) for e in db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == s.id))]
    block, note = evaluator.integrity_block(evs, server_checking=server_checking, not_checked=not_checked)
    s.report = {**s.report, "integrity": block, "integrity_note": note}  # no `risk`: it was read off the old evidence
    if risk_enabled(s):  # the brain is asked again after the commit (risk_after_commit), never under these locks
        db.info.setdefault("risk_sids", set()).add(s.id)
    return True


# ─── risk brain (#33): ai-services POST /api/v1/bridge/integrity, after the commit, never under a row lock ────────────
#
#   any integrity refresh (grading write, HR review, server check finish, voice report) ─commit─▶ run_risk(sid) thread
#     read: risk_request(evidence as committed) ─▶ evaluator.risk (3 s) ─▶ lock the session row alone ─▶ same request?
#     ─ yes ─▶ report.integrity.risk + integrity_note = the brain's note ─▶ SSE integrity_updated + roll-up
#     ─ no (newer evidence came in meanwhile) ─▶ ask again with it (RISK_TRIES in all)
#   bridge off / error / timeout / 413 / 422 ─▶ nothing written: the report keeps integrity_block's part and note

RISK_TRIES = 3
RISK_FOCUS_MAX = 500  # OA task switches kept per phase (oa_state["focus"])


def risk_enabled(s: PhaseSession) -> bool:
    """Proctored phase (profile not "off"; Phase 2 with a consent that said so) and the bridge configured."""
    return proctored(s) and bool(config.AI_SERVICES_URL and config.AI_BRIDGE_KEY)


def phase_window(s: PhaseSession, parts: list[dict]) -> tuple[float | None, float | None]:
    """The phase's time frame in epoch seconds, as sent to /proctor/analyze: the session's start / end, else the first /
    last recorded part's. None when neither exists (a phase with no start and no recording has no frame)."""
    start = ts(s.started_at) if s.started_at else (parts[0]["started_at"] if parts else None)
    end = ts(s.ended_at) if s.ended_at else max((p["ended_at"] for p in parts), default=None)
    return start, end


def risk_request(db, s: PhaseSession, live: bool = False) -> dict | None:
    """The brain's input for one phase (contract, Bridge POST /integrity), or None when it is not asked: not proctored,
    no report or no integrity part yet, no time frame. Epoch seconds everywhere; event details cut to RISK_DETAIL_KEYS.
    live=True is the call made DURING the phase (live HR alert, docs/orchestrator/thiet-ke-canh-bao-hr.md): no report
    needed, `ended_at` = now, the server check still to come (server_checking, nothing checked) and the `live` flag, the
    only one that lets an open episode run to "now" and fills the reply's `alert`."""
    if not proctored(s) or (not live and not isinstance((s.report or {}).get("integrity"), dict)):
        return None
    # every part, also those deleted after RETENTION_DAYS: the video is gone but it was recorded (no "no recording" later)
    parts = [p for p in (_part_view(r) for r in db.scalars(select(RecordingPart).where(RecordingPart.session_id == s.id)
                                                           .order_by(RecordingPart.started_at)))
             if p["started_at"] is not None and p["ended_at"] is not None]
    start, end = phase_window(s, parts)
    if live:
        end = ts(now())
    if start is None or end is None:
        return None
    end = max(start, end)
    sp = (s.live or {}).get("server_proctor")
    sp_not_checked = [str(x) for x in (sp.get("not_checked") or [])] if isinstance(sp, dict) else []
    evs = []
    for e in db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == s.id).order_by(IntegrityEvent.started_at,
                                                                                             IntegrityEvent.id)):
        d = e.details or {}
        evs.append({"id": e.id, "kind": e.kind, "source": d.get("source") or "browser", "severity": e.severity or "",
                    "counted": bool(e.counted), "review_status": e.review_status, "started_at": ts(e.started_at),
                    "ended_at": ts(e.ended_at), "details": {k: d[k] for k in evaluator.RISK_DETAIL_KEYS if k in d}})
    req = {"phase": s.type, "language": "vi" if (s.case.language or "").lower().startswith("vi") else "en",
           "started_at": start, "ended_at": end, "ai_assist": ai_assist(s),
           "server_checking": live or bool((s.live or {}).get("server_checking")),
           "server_checked": not live and isinstance(sp, dict) and "server_video" not in sp_not_checked,
           "not_checked": [] if live else sp_not_checked, "events": evs,
           "recording_parts": [{"started_at": p["started_at"], "ended_at": p["ended_at"]} for p in parts]}
    if live:
        req["live"] = True
    if s.type == "interview":
        req["stations"] = [{"t0": ts(g.started_at), "t1": ts(g.ended_at) if g.ended_at else end, "kind": g.kind}
                           for g in _segments(db, s.id) if g.started_at is not None]
    elif s.type == "oa":
        st = s.oa_state or {}
        req["focus"] = [{"task_id": str(m["task_id"]), "at": float(m["at"])} for m in st.get("focus") or []
                        if isinstance(m, dict) and m.get("task_id") and isinstance(m.get("at"), (int, float))]
        if live or not (st.get("result") or {}).get("coding"):  # during the test: the last Run of each task (visible tests)
            req["task_results"] = [{"task_id": str(k), "all_passed": bool(v)} for k, v in sorted((st.get("run_passed") or {}).items())]
        else:
            req["task_results"] = [{"task_id": str(c["task_id"]), "all_passed": bool(c.get("total")) and c.get("passed") == c.get("total")}
                                   for c in (st.get("result") or {}).get("coding") or [] if c.get("task_id")]
    elif s.type == "screening":  # AI-led by voice: the Orchestrator's answers, relative to its time zero (orch.t0)
        from . import orchestrator as orch
        o = orch.state_of(s)
        t0 = float(o.get("t0") or 0)
        rel = lambda x: t0 + float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None  # noqa: E731
        req["answer_windows"] = [{"question_id": str(q), "asked_at": rel(a.get("asked_at_s")), "start": rel(a.get("answer_start_s")),
                                  "end": rel(a.get("answer_end_s"))}
                                 for q, a in sorted((o.get("answers") or {}).items())
                                 if t0 and isinstance(a, dict) and rel(a.get("asked_at_s")) is not None]
    return req


def start_risk(sid: str):
    threading.Thread(target=run_risk, args=(sid,), daemon=True).start()


def run_risk(sid: str) -> None:
    """Ask the brain for one phase and store its verdict in the report's integrity part (see the diagram above)."""
    try:
        with db_session() as db:
            s = db.get(PhaseSession, sid)
            req = risk_request(db, s) if s is not None else None
        for _ in range(RISK_TRIES):
            if req is None:
                return
            res = evaluator.risk(req)
            if res is None:
                return  # the report keeps integrity_block's part
            case_id, mail_ctx = None, None
            with db_session() as db:
                s = lock_session(db, sid, case=False)  # writes the report only: the session row alone (SESSION_LOCK)
                now_req = risk_request(db, s) if s is not None else None
                if now_req is not None and now_req == req:
                    note = res.pop("note")
                    res.pop("alert", None)  # live calls only
                    s.report = {**s.report, "integrity": {**s.report["integrity"], "risk": res}, "integrity_note": note}
                    case_id = s.case_id
                    mail_ctx = _risk_mail_due(s, res)  # marked here, under the lock: two close runs send one mail
            if case_id is not None:
                logger.info("risk: session %s level=%s findings=%d", sid, res["level"], len(res["findings"]))
                events.publish("integrity_updated", case_id=case_id, session_id=sid)
                schedule_rollup(case_id)
                if mail_ctx:
                    _send_risk_mail(sid, mail_ctx)
                return
            req = now_req  # newer evidence came in while the brain answered: ask again with it
        if req is not None:  # still moving after RISK_TRIES: the next refresh (or finalize_part) asks again
            logger.warning("risk: session %s evidence kept changing; nothing written", sid)
    except Exception as e:  # noqa: BLE001 — the report keeps its old integrity part
        logger.warning("risk failed for %s: %s", sid, type(e).__name__)


@event.listens_for(Session, "after_commit")
def _risk_after_commit(db):
    for sid in db.info.pop("risk_sids", ()):
        start_risk(sid)


@event.listens_for(Session, "after_rollback")
def _risk_after_rollback(db):
    db.info.pop("risk_sids", None)


RISK_MAIL_WITHIN = timedelta(hours=24)  # the summary mail follows the OA's end; a verdict that turns high later is not mailed


def _risk_mail_due(s: PhaseSession, res: dict) -> dict | None:
    """The OA's one summary mail to HR (thiet-ke-canh-bao-hr.md, "Email tổng hợp cuối OA"): a graded OA whose verdict is
    high and final. A provisional one waits (the server check may still drop a poster); with the server check off or
    failed the verdict is never provisional, so the first one goes. Marks live.risk_mail_sent_at: the caller holds the
    session lock (two close runs mail once) and sends after its commit. None when no mail is due."""
    live = s.live or {}
    if s.type != "oa" or res["level"] != "high" or res["provisional"] or live.get("risk_mail_sent_at"):
        return None
    if s.ended_at is None or now() - aware(s.ended_at) > RISK_MAIL_WITHIN:
        return None  # an OA that ended long ago (graded before this mail existed, or raised by a late review): no mail
    s.live = {**live, "risk_mail_sent_at": iso(now())}
    c = s.case
    return {"case_id": c.id, "lang": c.language, "candidate": c.candidate_name, "position": c.position,
            "reasons": list(res["reasons"]), "link": f"{config.PUBLIC_URL}/interviews/{c.id}/report"}


def _send_risk_mail(sid: str, ctx: dict) -> None:
    subject, body = mail.render("risk_high", ctx["lang"], candidate=ctx["candidate"], position=ctx["position"],
                                reasons=ctx["reasons"], link=ctx["link"])
    status = mail.send(config.HR_EMAIL, subject, body)
    with db_session() as db:
        log(db, "mail_risk_high", ctx["case_id"], sid, actor="system", to=config.HR_EMAIL, status=status)


# ─── live HR alert (phases 1 and 3, docs/orchestrator/thiet-ke-canh-bao-hr.md) ─────────────────────────────────────────
#
#   a counted proctor event starts / ends ─▶ poke_live_risk(sid): at most one brain call per LIVE_RISK_EVERY_S and
#   session; a poke inside that window books one call at its end (a new violation is never dropped)
#     run_live_risk: risk_request(live=True, ended_at = now) ─▶ evaluator.risk (3 s, no lock held) ─▶ alert?
#     ─ yes ─▶ lock the session row alone ─▶ still in_progress ─▶ live.risk_alert = {first_at, at, text} ─commit─▶ SSE
#     ─ "" ─▶ the last sentence stays (an HR dismissal mid-phase leaves the label, not updated)
#   an episode the brain counts as still going on (tab switch, extra faces, second screen: the latest of its kind, open,
#   in the page's current run) and a page heard from in the last 5 min ─▶ poke again: its "going on (40 s)" keeps
#   growing; an unchanged sentence is neither written nor pushed
#   one call, no `now_req == req` loop (ended_at moves every call); never a mail; bridge off / error / 413 ─▶ no alert
#   (logged), the report after the phase as before. Timers live in this process: a restart waits for the next event.

LIVE_RISK_EVERY_S = 30.0
LIVE_RISK_KINDS = ("tab_switch", "multiple_faces", "secondary_monitor")  # the kinds whose open episode keeps running
LIVE_RISK_IDLE_S = 300.0  # no event and no recording chunk for this long: the page is gone, stop asking again
LIVE_RISK_MARKER_SLACK_S = 10.0  # the brain's RUN_MARKER_SLACK_S (ai-services/app/proctor/risk.py)
_live_risk_lock = threading.Lock()
_live_risk: dict[str, dict] = {}  # sid -> {"last": monotonic time of the last call, "timer": the booked call or None}


def _run_marker(e: dict) -> bool:
    """The uncounted event the page sends at the start of every proctor run (the brain's `_is_run_marker`)."""
    d = e["details"]
    return (e["kind"] == "detection_unsupported" and d.get("detector") == "usb") or (
        e["kind"] == "device_change" and bool(d.get("inventory")))


def _going_on(req: dict) -> bool:
    """An episode the brain counts as still going on (its `_running`, live): per kind, the LATEST event of all, open,
    counted, not dismissed, not stale nor a duplicate, started in the page's current run. An older open one lost its end
    (reload, closed tab): it is never followed, so a lost episode does not keep the 30 s calls going."""
    evs = req["events"]
    run_start = max((e["started_at"] for e in evs if _run_marker(e)), default=None)
    for kind in LIVE_RISK_KINDS:
        last = max((e for e in evs if e["kind"] == kind), key=lambda e: (e["started_at"], e["id"]), default=None)
        if last is None or last["ended_at"] is not None or not last["counted"] or last["review_status"] == "dismissed":
            continue
        if last["details"].get("stale") or last["details"].get("duplicate_of"):
            continue
        if run_start is None or last["started_at"] >= run_start - LIVE_RISK_MARKER_SLACK_S:
            return True
    return False


def _page_alive(req: dict) -> bool:
    """Something came from the candidate's page in the last LIVE_RISK_IDLE_S: an event began or ended, or a recording
    chunk arrived (every 10 s while the page records). A phase 3 nobody ends after the page died stops being followed."""
    seen = [x for e in req["events"] for x in (e["started_at"], e["ended_at"]) if x is not None]
    seen += [p["ended_at"] for p in req["recording_parts"]]
    return bool(seen) and req["ended_at"] - max(seen) <= LIVE_RISK_IDLE_S


def live_risk_on(s: PhaseSession | None) -> bool:
    return s is not None and s.type in ("oa", "interview") and s.status == "in_progress" and risk_enabled(s)


def risk_alert(s: PhaseSession) -> dict | None:
    """The latest live HR alert of a running phase ({first_at, at, text}), None otherwise. HR / interviewers only."""
    a = (s.live or {}).get("risk_alert")
    return a if s.status == "in_progress" and isinstance(a, dict) else None


_clock = time.monotonic


def _spawn_live_risk(sid: str) -> None:
    threading.Thread(target=run_live_risk, args=(sid,), daemon=True).start()


def _book_live_risk(wait: float, sid: str) -> threading.Timer:
    t = threading.Timer(wait, _booked_live_risk, args=(sid,))
    t.daemon = True
    t.start()
    return t


def poke_live_risk(sid: str) -> None:
    """Ask the brain for a running phase's live alert, at most once per LIVE_RISK_EVERY_S: now when the window is over,
    else one call booked at its end (later pokes inside the window join it). Sessions quiet for 10 windows are dropped
    from the table (a phase that ended leaves no run to forget it)."""
    with _live_risk_lock:
        t = _clock()
        for old in [k for k, v in _live_risk.items() if v["timer"] is None and v["last"] is not None
                    and t - v["last"] > 10 * LIVE_RISK_EVERY_S]:
            del _live_risk[old]
        st = _live_risk.setdefault(sid, {"last": None, "timer": None})
        if st["timer"] is not None:
            return  # a call is already booked at the end of the window: it reads the evidence as it is then
        wait = 0.0 if st["last"] is None else st["last"] + LIVE_RISK_EVERY_S - _clock()
        if wait <= 0:
            st["last"] = _clock()
            _spawn_live_risk(sid)
        else:
            st["timer"] = _book_live_risk(wait, sid)


def _booked_live_risk(sid: str) -> None:
    with _live_risk_lock:
        st = _live_risk.get(sid)
        if st is None:
            return
        st["timer"], st["last"] = None, _clock()
    run_live_risk(sid)


def _forget_live_risk(sid: str) -> None:
    with _live_risk_lock:
        st = _live_risk.pop(sid, None)
    if st and st["timer"] is not None:
        st["timer"].cancel()


def run_live_risk(sid: str) -> None:
    """One live brain call for a running phase 1/3 (see the diagram above)."""
    try:
        with db_session() as db:
            s = db.get(PhaseSession, sid)
            if not live_risk_on(s):
                _forget_live_risk(sid)
                return
            req = risk_request(db, s, live=True)
        ongoing = req is not None and _going_on(req) and _page_alive(req)
        res = evaluator.risk(req) if req is not None else None
        if req is not None and res is None:
            logger.warning("live risk: session %s: no verdict (bridge off, error or 413)", sid)
        elif res is not None and res["alert"]:
            case_id, alert = None, None
            with db_session() as db:
                s = lock_session(db, sid, case=False)  # writes `live` only: the session row alone (SESSION_LOCK)
                live = (s.live or {}) if s is not None else {}
                if s is not None and s.status == "in_progress" and (live.get("risk_alert") or {}).get("text") != res["alert"]:
                    at = iso(now())
                    alert = {"first_at": (live.get("risk_alert") or {}).get("first_at") or at, "at": at,
                             "text": res["alert"]}
                    s.live = {**live, "risk_alert": alert}  # the whole `live` back, with server_checking & co.
                    case_id = s.case_id
            if case_id is not None:
                events.publish("risk_alert", case_id=case_id, session_id=sid, risk_alert=alert)
        if ongoing:
            poke_live_risk(sid)
    except Exception as e:  # noqa: BLE001 — no alert; the report after the phase is not affected
        logger.warning("live risk failed for %s: %s", sid, type(e).__name__)


def _near(kind: str, s0: float, s1: float, b: IntegrityEvent) -> bool:
    """The browser event could be this server event's twin: a `_twin_kind`, overlapping or within SERVER_DEDUP_PAD_S."""
    if not _twin_kind(kind, b):
        return False
    b0 = ts(b.started_at)
    b1 = ts(b.ended_at) if b.ended_at else b0
    return b0 - SERVER_DEDUP_PAD_S - 1e-9 <= s1 and s0 <= b1 + SERVER_DEDUP_PAD_S + 1e-9


def recheck_server_duplicates(db, sid: str, reviewed: list[IntegrityEvent]) -> int:
    """After HR reviewed events: decide again, with `_browser_twin`, whether each server event that points at, or lies
    near, a reviewed browser event repeats a browser event's moment (dismissing the twin makes the server event count,
    un-dismissing it makes it a duplicate again). Only `counted` (back to details.server_counted, the detector's own
    value, when it is no longer a duplicate) and details.duplicate_of change. Review fields and browser rows are never
    touched; a stale server event, or one stored before server_counted existed, is left as is. Returns how many
    changed."""
    rb = [e for e in reviewed if (e.details or {}).get("source") != "server" and e.started_at is not None]
    if not rb:
        return 0
    rb_ids = {e.id for e in rb}
    rows = list(db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid)))
    browser = [e for e in rows if (e.details or {}).get("source") != "server"]
    n = 0
    for e in rows:
        d = e.details or {}
        if d.get("source") != "server" or d.get("stale") or "server_counted" not in d or e.started_at is None:
            continue
        s0 = ts(e.started_at)
        s1 = ts(e.ended_at) if e.ended_at else s0
        if d.get("duplicate_of") not in rb_ids and not any(_near(e.kind, s0, s1, b) for b in rb):
            continue
        twin = _browser_twin({"kind": e.kind, "start_ts": s0, "end_ts": s1}, browser)
        counted = False if twin is not None else bool(d["server_counted"])
        dup = twin.id if twin is not None else None
        if counted == bool(e.counted) and dup == d.get("duplicate_of"):
            continue
        nd = {k: v for k, v in d.items() if k != "duplicate_of"}
        if dup is not None:
            nd["duplicate_of"] = dup
        e.counted, e.details = counted, nd
        n += 1
    return n


# Row locks (Postgres; SQLite has no FOR UPDATE and ignores them). ONE order everywhere, so no wait cycle can form:
#   1. the case row, 2. the session row, 3. event rows.
# - Every transaction that writes the case row and a session row (HR reviews, the check's finish, the grading's two
#   writes, the evaluation PUT, invite, skip, OA submit), and the check's store step, takes 1 then 2 with `lock_session`
#   as its first locking statement, before any write (plain reads may come first: oa_submit's load, the grading's
#   evidence). It has to be an explicit lock: a flush writes `cases` before `sessions` whatever the order of the
#   assignments, and an autoflush can write `sessions` first, so the flush alone gives no order. lock_session checks
#   that nothing is pending, and that nothing was flushed in the transaction, when it is called (raises with
#   config.STRICT_LOCKS, as in the tests; logs otherwise).
# - Event rows are locked only after that (by a flush: reviews, the finish, the store), or alone, one row and nothing
#   else held (the room's late "end", a thumbnail count).
# - Writers of the session row only (`live`: the room's checklist and scratch, the job's flag; `oa_state`: the OA
#   start, the candidate's answer / code / run saves and HR's extend; `status`: HR's reschedule and cancel) lock it
#   alone (`case=False`), re-read what they check and change under the lock, and never take the case row after it (the
#   risk job's report write, run_risk, is one: it asks the brain with no lock held, then locks the session row alone);
#   writers of the case row only (roll-up, decisions) lock nothing else; the scorecard PUT writes the case row and, while
#   the phase is graded, the session's live["regrade_pending"] (#23): it takes 1 then 2 with lock_session.
# - Phase 2 by voice (orchestrator.py): the webhooks lock the session row alone, or for a report (cases.changed_at)
#   case then session with lock_session; the voice routes and the catch-up lock the session row alone and make their
#   Orchestrator / LiveKit calls with no row lock (orchestrator.outside_row_lock), one writer of a phase at a time
#   under orchestrator.phase_guard (in-process, always taken before any row lock). The AI reschedule mails after commit.
# FOR NO KEY UPDATE, not FOR UPDATE, on both rows: an INSERT that references a row (an integrity event, a scorecard, a
# participant -> the session; a case decision -> the case) takes FOR KEY SHARE on it, which NO KEY UPDATE lets through,
# so the candidate's events never wait for a lock holder. No lock is held across a slow call (LLM, code runner,
# Orchestrator, LiveKit, SMTP): the grading commits its "checking" flag before the LLM call and locks again to write;
# OA submit and the candidate's Run run the code before they lock; the voice routes use outside_row_lock; invite,
# reschedule, cancel, the AI reschedule, the request decline and the interviewer resend commit their change before
# they mail (under no_autoflush), then write the mail statuses (session, participant rows) in a second short
# transaction. The only rows held are ones the transaction just INSERTed (a new interviewer mailed by
# add-interviewers, the candidate's reschedule request) with the FOR KEY
# SHARE that takes on their parent, which no writer here waits for (every row lock is lock_session's NO KEY UPDATE).
SESSION_LOCK = {"key_share": True}


# lock_session's guard against a write already flushed before it (an explicit flush, or a query that autoflushed):
# nothing is pending by then, so each db session marks a flush made before its first lock_session, until the
# transaction ends
@event.listens_for(Session, "after_flush")
def _flushed_before_lock(db, _ctx):
    if not db.info.get("locked"):
        db.info["flushed_unlocked"] = True


@event.listens_for(Session, "after_transaction_end")
def _lock_marks_end(db, tx):
    if tx.parent is None:  # the commit / rollback of the whole transaction, not a savepoint
        db.info.pop("locked", None)
        db.info.pop("flushed_unlocked", None)


def lock_session(db, sid: str, case: bool = True) -> PhaseSession | None:
    """The session row, re-read and locked until the commit, with its case row locked (and re-read) first unless
    case=False: one HR review, grading write or check step of a session at a time, each seeing what the one before it
    committed. Call it as the transaction's first locking statement, before any change (see SESSION_LOCK): a pending
    change could be flushed by its first SELECT, before the locks, and one already flushed was written before them.
    Both raise with config.STRICT_LOCKS (the tests) and are only logged otherwise, so a missed caller in production
    keeps today's behaviour instead of failing every call."""
    pending = len(db.new) + len(db.dirty) + len(db.deleted)
    if pending:
        logger.warning("lock_session with %d pending change(s) for session %s", pending, sid)
        if config.STRICT_LOCKS:
            raise RuntimeError("lock_session called with pending changes (see SESSION_LOCK)")
    if db.info.get("flushed_unlocked"):
        logger.warning("lock_session after a write flushed in its transaction for session %s", sid)
        if config.STRICT_LOCKS:
            raise RuntimeError("lock_session called after a write was flushed (see SESSION_LOCK)")
    if case:
        cid = db.scalar(select(PhaseSession.case_id).where(PhaseSession.id == sid))
        if cid is None:
            return None
        db.get(Case, cid, with_for_update=SESSION_LOCK, populate_existing=True)
    s = db.get(PhaseSession, sid, with_for_update=SESSION_LOCK, populate_existing=True)
    db.info["locked"] = True  # a flush from now on follows the order
    return s


def lock_case(db, cid: str) -> Case | None:
    """The case row, re-read and locked until the commit: one completion (or other case-level write) at a time, each
    seeing what the one before it committed. Same protocol as lock_session (see SESSION_LOCK): call it as the
    transaction's first locking statement, before any change; a case-only caller takes no session row, so the order
    case -> session holds. Raises on a pending or already flushed change with config.STRICT_LOCKS, else only logs."""
    pending = len(db.new) + len(db.dirty) + len(db.deleted)
    if pending:
        logger.warning("lock_case with %d pending change(s) for case %s", pending, cid)
        if config.STRICT_LOCKS:
            raise RuntimeError("lock_case called with pending changes (see SESSION_LOCK)")
    if db.info.get("flushed_unlocked"):
        logger.warning("lock_case after a write flushed in its transaction for case %s", cid)
        if config.STRICT_LOCKS:
            raise RuntimeError("lock_case called after a write was flushed (see SESSION_LOCK)")
    c = db.scalars(select(Case).where(Case.id == cid).with_for_update(**SESSION_LOCK)
                   .execution_options(populate_existing=True)).first()
    db.info["locked"] = True  # a flush from now on follows the order
    return c


def _refresh_from_live(db, s: PhaseSession) -> bool:
    """`_refresh_report_integrity` with the server check's own flag and not_checked list from the stored `live`."""
    live = s.live or {}
    return _refresh_report_integrity(db, s, server_checking=bool(live.get("server_checking")),
                                     not_checked=[str(x) for x in (live.get("server_proctor") or {}).get("not_checked")
                                                  or []])


def after_integrity_review(db, s: PhaseSession, reviewed: list[IntegrityEvent]) -> int:
    """What every HR review runs before its commit: the server duplicates are decided again and the report's integrity
    part is recomputed (with the server check's own flag and not_checked list). Returns how many server events changed;
    the caller publishes integrity_updated after the commit (always, so other open HR tabs reload)."""
    db.flush()
    n = recheck_server_duplicates(db, s.id, reviewed)
    if n:
        db.flush()
        logger.info("integrity review: %d server events re-decided", n)
    # the report and live state as committed now, not as loaded: the recompute writes the whole report back. On Postgres
    # this re-read is redundant (the route's lock_session already holds the row, so nothing can have committed since);
    # it is kept for SQLite, which has no row locks, where it is what keeps a re-grade / finish committed meanwhile
    db.refresh(s, ["report", "live"], with_for_update=SESSION_LOCK)
    _refresh_from_live(db, s)
    return n


def start_post_session(sid: str, wait_s: float = 0):
    with _JOBS_LOCK:
        _PS_ACTIVE.add(sid)  # before the thread runs: a sweep meanwhile does not start a second one
    try:
        threading.Thread(target=run_post_session, args=(sid, wait_s), daemon=True).start()
    except BaseException:
        with _JOBS_LOCK:
            _PS_ACTIVE.discard(sid)
        raise


def _first_note(sid: str, reason: str) -> bool:
    """True the first time a session is not resumed for this reason (it is logged then, not at every sweep)."""
    with _JOBS_LOCK:
        if (sid, reason) in _PS_LOGGED:
            return False
        _PS_LOGGED.add((sid, reason))
        return True


def restart_stuck_post_sessions() -> int:
    """Start again the post-session job of every phase left `evaluating` for POST_SESSION_STUCK_S after its end with no
    job running here (the backend restarted while it ran). Not a voice phase (the Orchestrator grades it), an OA still
    waiting for the code runner (oa_regrade starts its job), nor one whose job failed POST_SESSION_MAX_RESUMES times.
    Returns how many were started."""
    from . import orchestrator as orch
    cutoff = now() - timedelta(seconds=POST_SESSION_STUCK_S)
    ids = []
    with db_session() as db:  # a plain read: run_post_session locks the rows itself
        for s in db.scalars(select(PhaseSession).where(PhaseSession.status == "evaluating")):
            try:  # one odd row (unexpected JSON) never stops the others or the rest of the sweep
                if orch.is_voice(s) or oa_grading_pending(s):
                    continue
                if s.ended_at is None:  # every path to `evaluating` sets it: never guess how old this one is
                    if _first_note(s.id, "no_end"):
                        logger.warning("post-session: session %s is evaluating with no end time; not resumed", s.id)
                elif aware(s.ended_at) < cutoff:
                    ids.append(s.id)
            except Exception:  # noqa: BLE001
                if _first_note(s.id, "check_failed"):
                    logger.exception("post-session: resume check failed for session %s", s.id)
    n = 0
    for sid in ids:
        with _JOBS_LOCK:  # checked and marked at once: never a second job beside one a normal start marked
            if sid in _PS_ACTIVE:
                continue
            fails = _PS_FAILS.get(sid, 0)
            if fails < POST_SESSION_MAX_RESUMES:
                _PS_ACTIVE.add(sid)
        if fails >= POST_SESSION_MAX_RESUMES:
            if _first_note(sid, "gave_up"):
                logger.error("post-session: session %s failed %d times; not resumed again (HR can re-evaluate it)",
                             sid, fails)
            continue
        try:  # one failing start never stops the others or the rest of the sweep
            start_post_session(sid)
            n += 1
        except Exception:  # noqa: BLE001
            with _JOBS_LOCK:
                _PS_ACTIVE.discard(sid)
            logger.exception("post-session: resume failed for session %s", sid)
    return n


def risk_summary(db, s: PhaseSession) -> tuple[str | None, int]:
    """(the brain's level, how many distinct events a `high` finding points at are still unreviewed): the review status
    as it is now, not when the brain answered. (None, 0) without a stored verdict."""
    rk = ((s.report or {}).get("integrity") or {}).get("risk") if integrity_shown(s) else None
    if not isinstance(rk, dict):
        return None, 0
    ids = {i for f in rk.get("findings") or [] if f.get("level") == "high" for i in f.get("event_ids") or []}
    n = 0
    if ids:
        n = sum(1 for e in db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == s.id,
                                                                  IntegrityEvent.id.in_(ids)))
                if e.review_status == "unreviewed")
    return rk.get("level"), n


def rollup_input(db, c: Case) -> list[dict]:
    out = []
    for s in c.sessions:
        rep = s.report or {}
        level, high_unreviewed = risk_summary(db, s)
        out.append({"order": s.order, "type": s.type, "mode": s.mode, "status": s.status,
                    "skipped_reason": s.skipped_reason, "score": rep.get("score"), "summary": rep.get("summary"),
                    "verdict_hint": rep.get("verdict_hint"), "hr_evaluation": s.hr_evaluation, "hr_decision": s.hr_decision,
                    "integrity": integrity_counts(db, s.id) if integrity_shown(s) else None,
                    "proctored": integrity_shown(s), "scorecards": rep.get("scorecards"),
                    "risk_level": level, "risk_high_unreviewed": high_unreviewed})
    return out


ROLLUP_TRIES = 3


def run_rollup(case_id: str):
    """Write the case's roll-up. One job per case at a time (_ROLLUP_ACTIVE): a roll-up asked while it runs (an HR
    review, then the risk job that follows it) makes it pass once more, after the write of this pass, so a newer input
    is never missed. Marked while it runs, so the sweeper (restart_pending_rollups) never starts it a second time."""
    with _JOBS_LOCK:
        _ROLLUP_ACTIVE.add(case_id)
    again, passes = True, 0
    while again:
        ok = False
        try:
            if passes:  # shown (and, after a restart, resumed) as pending until this pass writes
                with db_session() as db:
                    db.get(Case, case_id).rollup_status = "pending"
            passes += 1
            _rollup_pass(case_id)
            ok = True
        finally:
            with _JOBS_LOCK:
                again = ok and case_id in _ROLLUP_AGAIN
                _ROLLUP_AGAIN.discard(case_id)
                if not again:
                    _ROLLUP_ACTIVE.discard(case_id)


def _rollup_pass(case_id: str):
    """One roll-up write. The input is read again at the write, and a pass made from an older input does it again
    (ROLLUP_TRIES in all), so the slower LLM call of an older input never overwrites a newer roll-up (#33)."""
    try:
        with db_session() as db:
            c = db.get(Case, case_id)
            data = rollup_input(db, c)
            lang = c.language
        for _ in range(ROLLUP_TRIES):
            result = evaluator.rollup(data, lang)
            with db_session() as db:
                c = db.get(Case, case_id)
                fresh = rollup_input(db, c)
                if fresh == data:
                    c.rollup, c.rollup_status, c.rollup_generated_at = result, "ready", now()
                    break
            data = fresh
        else:
            logger.info("roll-up of case %s: input kept changing; the last run writes", case_id)
            with db_session() as db:
                c = db.get(Case, case_id)
                c.rollup, c.rollup_status, c.rollup_generated_at = evaluator.rollup(rollup_input(db, c), lang), "ready", now()
        events.publish("rollup_ready", case_id=case_id)
    except Exception:  # noqa: BLE001
        logger.exception("roll-up failed")
        with db_session() as db:
            db.get(Case, case_id).rollup_status = "failed"


def schedule_rollup(case_id: str) -> bool:
    """Mark the case's roll-up pending and start its job; while its job runs, that job passes once more instead (never
    two at once, never a request lost). → False when no phase is graded or skipped yet (nothing to roll up)."""
    with db_session() as db:
        c = db.get(Case, case_id)
        if not any(s.status in ("done", "skipped") for s in c.sessions):
            return False
        c.rollup_status = "pending"
    with _JOBS_LOCK:  # the job's last check of _ROLLUP_AGAIN is under this lock too: it sees this request or has ended
        if case_id in _ROLLUP_ACTIVE:
            _ROLLUP_AGAIN.add(case_id)
            return True
        _ROLLUP_ACTIVE.add(case_id)  # before the thread runs: a sweep meanwhile does not start a second one
    try:
        threading.Thread(target=run_rollup, args=(case_id,), daemon=True).start()
    except BaseException:
        with _JOBS_LOCK:
            _ROLLUP_ACTIVE.discard(case_id)
        raise
    return True


def restart_pending_rollups() -> int:
    """Start again the roll-up of every case still `pending` with no job running here (the backend restarted while it
    ran). Returns how many were started."""
    with db_session() as db:  # a plain read: the job takes no row lock
        ids = list(db.scalars(select(Case.id).where(Case.rollup_status == "pending")))
    n = 0
    for cid in ids:
        with _JOBS_LOCK:
            if cid in _ROLLUP_ACTIVE:
                continue
        try:  # one failing start never stops the others or the rest of the sweep
            n += bool(schedule_rollup(cid))  # a job started between the check and here only gets one more pass
        except Exception:  # noqa: BLE001
            logger.exception("roll-up: resume failed for case %s", cid)
    return n


# ─── recordings ──────────────────────────────────────────────────────────────

MAX_PARTS_PER_SESSION = 50  # a candidate token lives 45 days: bound what one link can write to disk
MAX_CHUNKS_PER_PART = 5000
MAX_SESSION_MEDIA_BYTES = 3_000_000_000
FINALIZE_MAX_FAILS = 3      # merges of a part that time out or hit a disk error before it is given up (`failed`)
PROCESSING_STUCK_S = 900    # a part `processing` this long after its last chunk, with no merge here, lost its merge
_FIN_ACTIVE: set[str] = set()   # parts being merged in this process (guarded by _JOBS_LOCK)
_FIN_FAILS: dict[str, int] = {}  # failed merges per part since its last success


def part_dir(sid: str) -> str:
    return os.path.join(config.MEDIA_DIR, sid, "rec")


def session_media_bytes(sid: str) -> int:
    """Bytes of every file stored for a session (recordings, frames, thumbnails); 0 when nothing was written yet."""
    total = 0
    for root, _dirs, files in os.walk(os.path.join(config.MEDIA_DIR, sid)):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:  # removed while walking
                pass
    return total


def bucket_pending_bytes(db: Session, sid: str) -> int:
    """Bytes of the session's parts still uploading to the bucket (media_store), as whole parts: they are on disk here
    only once merged, so session_media_bytes cannot see them."""
    if not media_store.enabled():
        return 0
    total = 0
    for p in db.scalars(select(RecordingPart).where(RecordingPart.session_id == sid,
                                                   RecordingPart.status.in_(("recording", "processing")))):
        if not os.path.isdir(os.path.join(part_dir(sid), p.id)):  # no chunk folder: the part records to the bucket
            total += p.chunks * media_store.PART_BYTES
    return total


def in_bucket(sid: str, rid: str) -> bool:
    """The part records to the bucket: buckets are on and it has no chunk folder here (start_part makes one only for a
    part recording to disk, and the merge removes it only once the part is `ready`)."""
    return media_store.enabled() and not os.path.isdir(os.path.join(part_dir(sid), rid))


def finalize_part(rid: str):
    """Concatenate the chunks and remux with ffmpeg so the video can seek (SOW-04 §7). A timeout or a disk error sends
    the part back to `recording` (the idle sweep merges it again) until FINALIZE_MAX_FAILS, then `failed`; a merged part
    drops its raw chunks. Marked in _FIN_ACTIVE while it runs: one merge of a part at a time in this process.
    A part recorded to the bucket (in_bucket) is completed there, downloaded, remuxed into MEDIA_DIR like the others
    and uploaded back over its key, so HR's player gets the seekable copy; a bucket error counts as a disk error."""
    with _JOBS_LOCK:
        if rid in _FIN_ACTIVE:  # the finish route and a sweep can both start it
            return
        _FIN_ACTIVE.add(rid)
    try:
        _finalize_part(rid)
    finally:
        with _JOBS_LOCK:
            _FIN_ACTIVE.discard(rid)


def _finalize_part(rid: str):
    with db_session() as db:  # committed before the merge: no lock is held across ffmpeg
        p = db.get(RecordingPart, rid)
        if p is None or p.status not in ("recording", "processing"):
            return
        p.status, p.ended_at = "processing", p.ended_at or p.last_chunk_at
        sid, n = p.session_id, p.chunks
    d = part_dir(sid)
    raw = os.path.join(d, f"{rid}.raw.webm")
    out = os.path.join(d, f"{rid}.webm")
    bucket = in_bucket(sid, rid)
    try:
        if bucket:
            os.makedirs(d, exist_ok=True)
            if not media_store.complete(sid, rid):
                raise media_store.StoreError("nothing_uploaded")  # retried like a disk error, then `failed`
            media_store.download(sid, rid, raw)
        else:
            with open(raw, "wb") as f:
                for i in range(n):
                    cp = os.path.join(d, rid, f"{i:05d}.bin")
                    if os.path.exists(cp):
                        with open(cp, "rb") as c:
                            shutil.copyfileobj(c, f)
        ok = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *_input_args(raw), "-i", raw, "-c", "copy", out],
                            capture_output=True, timeout=600).returncode == 0
        if not ok:
            shutil.copy(raw, out)  # still plays from the start
        if bucket and ok:  # the bucket already holds the plain copy when ffmpeg failed
            media_store.upload(sid, rid, out)
    except NotAVideo:
        _remove_quietly(raw)
        with db_session() as db:
            p = db.get(RecordingPart, rid)
            if p is not None and p.status == "processing":
                p.status = "failed"
        logger.warning("recordings: part %s is not a video; given up", rid)
        return
    except (subprocess.TimeoutExpired, OSError, media_store.StoreError):
        _remove_quietly(raw, out)  # half-written: a retry writes both again from the chunks, which are kept
        with _JOBS_LOCK:
            fails = _FIN_FAILS.get(rid, 0) + 1
            gave_up = fails >= FINALIZE_MAX_FAILS
            if gave_up:
                _FIN_FAILS.pop(rid, None)
            else:
                _FIN_FAILS[rid] = fails
        with db_session() as db:
            p = db.get(RecordingPart, rid)
            if p is not None and p.status == "processing":
                p.status = "failed" if gave_up else "recording"
        if gave_up:  # `failed` is never merged again: logged once
            logger.exception("recordings: merge of part %s failed %d times; given up", rid, fails)
        else:
            logger.warning("recordings: merge of part %s failed (%d); retried by the sweep", rid, fails, exc_info=True)
        return
    _remove_quietly(raw)
    with _JOBS_LOCK:
        _FIN_FAILS.pop(rid, None)
    with db_session() as db:
        db.get(RecordingPart, rid).status = "ready"
        s = db.get(PhaseSession, sid)
        analysed = s is not None and "server_proctor" in (s.live or {})
        risk = s is not None and s.report is not None and risk_enabled(s)
    # only once `ready` is committed: a part left `processing` is merged again from these chunks
    shutil.rmtree(os.path.join(d, rid), ignore_errors=True)
    if analysed or _server_proctor_running(sid):  # a part that came late: the server check runs again
        start_server_proctor(sid)
    elif risk:  # no check to refresh the report: the brain reads the part's final end itself
        start_risk(sid)


class NotAVideo(Exception):
    pass


def _input_args(path: str) -> list[str]:
    """The candidate's browser made this file: ffmpeg gets its format (never guesses a playlist) and may open files only."""
    with open(path, "rb") as f:
        head = f.read(12)
    if head.startswith(b"\x1aE\xdf\xa3"):
        fmt = "matroska"  # webm: Chrome, Edge, Firefox
    elif head[4:8] == b"ftyp":
        fmt = "mov"  # mp4: Safari
    else:
        raise NotAVideo(path)
    return ["-protocol_whitelist", "file", "-f", fmt]


def _remove_quietly(*paths: str):
    for path in paths:
        try:
            os.remove(path)
        except OSError:  # never written, or already gone
            pass


def restart_stuck_parts() -> int:
    """Merge again every part left `processing` PROCESSING_STUCK_S after its last chunk with no merge running here (the
    backend restarted while it merged). Returns how many merges it started."""
    cutoff = now() - timedelta(seconds=PROCESSING_STUCK_S)
    with db_session() as db:
        ids = list(db.scalars(select(RecordingPart.id).where(RecordingPart.status == "processing",
                                                             RecordingPart.last_chunk_at < cutoff)))
    n = 0
    for rid in ids:
        try:  # one failing part never stops the others or the rest of the sweep
            with _JOBS_LOCK:
                if rid in _FIN_ACTIVE:
                    continue
            finalize_part(rid)
            n += 1
        except Exception:  # noqa: BLE001
            logger.exception("recordings: merge resume failed for part %s", rid)
    return n


# ─── background loop: OA sweeper, idle recordings, retention ─────────────────

def sweep_once():
    with db_session() as db:
        if db.bind.dialect.name == "postgresql":
            if not db.execute(text("SELECT pg_try_advisory_xact_lock(424242)")).scalar():
                return
        for s in db.scalars(select(PhaseSession).where(PhaseSession.type == "oa", PhaseSession.status == "in_progress")):
            if oa_overdue(s.oa_state):  # a plain read; oa_submit checks it again under the lock
                oa_submit(db, s, auto=True, if_overdue=True)
        idle = now() - timedelta(seconds=120)
        stale = [p.id for p in db.scalars(select(RecordingPart).where(RecordingPart.status == "recording",
                                                                    RecordingPart.last_chunk_at < idle))]
    for rid in stale:
        try:  # one failing part never stops the others or the rest of the sweep
            finalize_part(rid)
        except Exception:  # noqa: BLE001
            logger.exception("recordings: merge failed for part %s", rid)
    try:
        restart_stuck_parts()
    except Exception:  # noqa: BLE001
        logger.exception("sweep: recording merge resume failed")
    try:  # before the resume: an OA it completes is marked running by its start
        regrade_incomplete_oas()
    except Exception:  # noqa: BLE001
        logger.exception("sweep: OA regrade failed")
    try:  # each resume step on its own: a failure in one never skips the steps after it
        restart_stuck_post_sessions()
    except Exception:  # noqa: BLE001
        logger.exception("sweep: post-session resume failed")
    try:
        restart_pending_rollups()
    except Exception:  # noqa: BLE001
        logger.exception("sweep: roll-up resume failed")
    restart_stuck_server_proctors()
    retention()


def retention():
    cutoff = now() - timedelta(days=config.RETENTION_DAYS)
    with db_session() as db:
        # a `failed` part (merge given up) still holds the candidate's chunks: they go at the same age
        old = db.scalars(select(RecordingPart).where(RecordingPart.status.in_(("ready", "failed")),
                                                     RecordingPart.started_at < cutoff)).all()
        for p in old:
            s = db.get(PhaseSession, p.session_id)
            if s and s.case.legal_hold:
                continue
            if media_store.enabled():
                try:  # a missing key is no error: the part may have recorded to disk
                    media_store.delete(p.session_id, p.id)
                except media_store.StoreError:
                    logger.warning("retention: bucket delete of part %s failed; retried next sweep", p.id, exc_info=True)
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
