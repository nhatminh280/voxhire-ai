"""Inside a phase: interviewer join, LiveKit tokens, stations, notes, scorecards, transcript,
proctoring events + frames, recording parts (SOW-02 §2.2, SOW-04, SOW-06).

Tables: participants (rw join) · segments (rw) · session_notes (rw) · session_scorecards (rw)
        transcript_lines (w) · integrity_events (w) · recording_parts (rw) · sessions (rw live/status)

  interviewer: /join/:sid?i=token ─▶ POST join (limit 4 visible / 2 hidden) ─▶ interviewer JWT
  in the call: segments (stations) · notes · scorecard · transcript lines · end
  candidate:   proctor-event (409 when the phase is not proctored) · frames · recording parts (10 s chunks → ffmpeg remux)
"""
import json
import logging
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from .. import bank, config, entry_code, events, livekit, media_store, security
from .. import orchestrator as orch
from .. import services as sv
from ..db import get_db
from ..entities import (IntegrityEvent, Note, Participant, PhaseSession, RecordingPart, Scorecard, Segment,
                      TranscriptLine, log, now)
from ..security import Actor, actor

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/room", tags=["room"])
# the colour of each row's pill only (the risk brain never reads it); tab_switch and secondary_monitor are high since the
# strict rules of 30/11 - 01/12 (one is enough for a high finding in phases 1 and 3); rows stored before keep theirs
SEVERITY = {"gaze_away": "high", "multiple_faces": "high", "phone_detected": "high", "tab_switch": "high",
            "secondary_monitor": "high", "device_change": "medium", "key_shortcut": "low", "paste_large": "medium",
            "detection_unsupported": "low", "code_paste": "medium",
            # found by the server video check (services.run_server_proctor); other_voice is medium on purpose (the
            # design's severity for the server's voice check), not main's "high"
            "video_frozen": "high", "face_absent": "medium", "recording_gap": "medium", "speech_during_oa": "medium",
            "other_voice": "medium", "gaze_down_sustained": "medium", "gaze_down": "low", "low_light": "low"}
FRAME_KINDS = ("gaze_away", "multiple_faces", "phone_detected")


def load(sid: str, a: Actor, db, allow=("hr", "interviewer", "candidate")) -> PhaseSession:
    security.session_member(sid, a, allow)
    s = db.get(PhaseSession, sid)
    if not s:
        raise HTTPException(404, "not_found")
    if a.scope == "candidate" and a.claims.get("v") != s.link_version:
        raise HTTPException(410, "link_replaced")
    if a.scope == "candidate":
        entry_code.require(s, entry_code.CANDIDATE, s.case.candidate_email, a.claims.get("d"))
    if a.scope == "interviewer":
        p = db.get(Participant, a.claims.get("pid"))
        if not p or p.revoked_at:
            raise HTTPException(403, "link_revoked")
        entry_code.require(s, p.id, p.email, a.claims.get("d"))
    return s


def who(a: Actor, db) -> tuple[str, str, str]:
    """→ (participant id, display name, role)."""
    if a.scope == "candidate":
        s = db.get(PhaseSession, a.sub)
        return "candidate", s.case.candidate_name, "candidate"
    if a.scope == "interviewer":
        return a.claims["pid"], a.claims.get("name", "Interviewer"), "interviewer"
    return "hr", "HR", "interviewer"


# ─── interviewer join (per-invite token) ─────────────────────────────────────

class JoinPreview(BaseModel):
    invite_token: str | None = None
    device: str | None = None  # the secret /verify/check gave this browser (LINK_OTP)


@router.post("/{sid}/invite-info")
def invite_info(sid: str, body: JoinPreview, db=Depends(get_db)):
    p = _invite_row(sid, body.invite_token, db)
    s = db.get(PhaseSession, sid)
    if entry_code.applies(p.email) and not entry_code.verified(s, p.id, p.email, body.device):
        return {"verify_required": True, "email": entry_code.mask(p.email)}
    return {"email": p.email, "label": p.label, "hidden": p.hidden, "last_name": p.display_name,
            "candidate_name": s.case.candidate_name, "position": s.case.position, "type": s.type, "mode": s.mode,
            "scheduled_at": sv.iso(s.scheduled_at), "status": s.status}


@router.post("/{sid}/verify/send")
def verify_send(sid: str, body: JoinPreview, db=Depends(get_db)):
    p = _invite_row(sid, body.invite_token, db)
    return entry_code.send(db, db.get(PhaseSession, sid), p.id, p.email, p.display_name or p.email)


class CodeCheckIn(BaseModel):
    invite_token: str
    code: str = Field(pattern=r"^\d{6}$")


@router.post("/{sid}/verify/check")
def verify_check(sid: str, body: CodeCheckIn, db=Depends(get_db)):
    p = _invite_row(sid, body.invite_token, db)
    return {"device": entry_code.check(db, sid, p.id, p.email, body.code)}


def _invite_row(sid: str, token: str | None, db) -> Participant:
    if not token:
        raise HTTPException(401, "missing_invite")
    p = db.scalars(select(Participant).where(Participant.token_hash == security.sha256(token))).first()
    if not p or p.session_id != sid:
        raise HTTPException(403, "invalid_invite")
    if p.revoked_at:
        raise HTTPException(403, "link_revoked")
    if p.invite_expires_at and now() > sv.aware(p.invite_expires_at):
        raise HTTPException(410, "link_expired")
    return p


class JoinIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    invite_token: str | None = None
    device: str | None = None
    hidden: bool = False  # HR only


@router.post("/{sid}/join")
def join(sid: str, body: JoinIn, request: Request, db=Depends(get_db)):
    s = db.get(PhaseSession, sid)
    if not s:
        raise HTTPException(404, "not_found")
    auth = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if body.invite_token:
        p = _invite_row(sid, body.invite_token, db)
        if entry_code.applies(p.email) and not entry_code.verified(s, p.id, p.email, body.device):
            raise HTTPException(403, "verify_required")
    elif auth and security.decode(auth).get("scope") == "hr":
        hidden = body.hidden or s.type == "oa" or s.mode == "ai_led"
        p = next((x for x in s.participants if x.is_hr and x.hidden == hidden and not x.revoked_at), None)
        if not p:
            p = Participant(session_id=sid, is_hr=True, hidden=hidden, label="HR")
            db.add(p)
            db.flush()
            s.participants.append(p)
    else:
        raise HTTPException(401, "missing_invite")
    if s.status in ("done", "canceled", "skipped"):
        raise HTTPException(409, f"phase_{s.status}")
    joined = [x for x in s.participants if x.joined_at and not x.revoked_at and x.hidden == p.hidden and x.id != p.id]
    limit = config.MAX_OBSERVERS if p.hidden else config.MAX_INTERVIEWERS
    if not p.joined_at and len(joined) >= limit:
        raise HTTPException(409, "room_full")
    p.display_name = " ".join(body.name.split())
    p.joined_at = p.joined_at or now()
    log(db, "interviewer_joined", s.case_id, sid, actor=p.display_name, participant=p.id, email=p.email)
    db.commit()
    return {"token": security.interviewer_token(sid, p.id, p.display_name, body.device), "participant_id": p.id,
            "hidden": p.hidden, "name": p.display_name}


@router.get("/{sid}")
def room_info(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    s = load(sid, a, db, ("hr", "interviewer"))
    c = s.case
    pid, name, _ = who(a, db)
    sc = (s.structure or {}).get("screening") or {}
    return {"session": sv.session_dict(db, s), "candidate_name": c.candidate_name, "position": c.position,
            "language": c.language, "me": {"id": pid, "name": name, "hidden": a.scope == "interviewer" and db.get(Participant, pid).hidden},
            "questions": sc.get("questions", []) if s.type == "screening" else [],
            "asked": (s.live or {}).get("asked", {}),
            "segments": [seg_dict(g, db) for g in sv._segments(db, sid)],
            "events": [sv.event_dict(e) for e in events_of(db, sid)],
            "proctored": sv.integrity_shown(s),
            "voice": orch.hr_view(s) if a.scope == "hr" or _is_hr(a, db) else None,
            "notes": notes_of(db, sid), "my_scorecard": my_scorecard(db, sid, pid)}


def events_of(db, sid):
    """The integrity rows HR sees: a checkpoint merged into another one (superseded_by, #18) is left out."""
    rows = db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid).order_by(IntegrityEvent.started_at)).all()
    return [e for e in rows if not (e.details or {}).get("superseded_by")]


def _is_hr(a: Actor, db) -> bool:
    """The HR account, directly or through its own room participant (HR joins rooms via /join)."""
    if a.scope == "hr":
        return True
    if a.scope == "interviewer":
        p = db.get(Participant, a.claims.get("pid"))
        return bool(p and p.is_hr)
    return False


@router.post("/{sid}/livekit")
def livekit_token(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    s = load(sid, a, db)
    if orch.is_voice(s):
        return _voice_token(s, a, db)
    if s.type == "oa" or (s.type == "screening" and s.mode == "ai_led"):
        raise HTTPException(409, "no_call_for_this_phase")
    pid, name, role = who(a, db)
    if a.scope == "candidate":
        if s.status == "invited":  # a plain read; the start re-reads under the lock: a cancel / reschedule that
            from .candidate import lock_start  # commits first is seen and refused, never overwritten (#25)
            s = lock_start(db, sid, a)
        if s.consent_at is None:
            raise HTTPException(409, "consent_required")
        if s.status == "invited":
            from .candidate import window
            if not window(s)["open"]:
                raise HTTPException(409, "window_not_open")
            s.status, s.started_at = "in_progress", now()
            log(db, "call_started", s.case_id, s.id, actor="candidate")
            db.commit()
            events.publish("phase_changed", case_id=s.case_id, session_id=s.id)
        elif s.status != "in_progress":
            raise HTTPException(409, f"phase_{s.status}")
        return livekit.token(f"vx-{sid}", "candidate", name, metadata='{"role":"candidate"}')
    hidden = a.scope == "interviewer" and db.get(Participant, pid).hidden or (a.scope == "hr")
    return livekit.token(f"vx-{sid}", f"iv-{pid[:8]}", name, publish=not hidden, hidden=hidden,
                         metadata='{"role":"interviewer"}')


def _voice_token(s: PhaseSession, a: Actor, db) -> dict:
    """Phase 2 AI-led by voice (#15/#16). Candidate: creates the Orchestrator session on first use, (re)dispatches the
    worker, joins as candidate-<sid>. HR: a hidden listener hr-<sid>-<n> (gets the HR-only data messages). Nobody else.
    One Orchestrator writer of the phase at a time (orch.phase_guard); the session row alone is locked (services.
    SESSION_LOCK), never across the Orchestrator / LiveKit calls (orch.outside_row_lock)."""
    with orch.phase_guard(s.id):
        return _voice_token_guarded(s.id, a, db)


def _voice_token_guarded(sid: str, a: Actor, db) -> dict:
    s = sv.lock_session(db, sid, case=False)
    if s is None:
        raise HTTPException(404, "not_found")
    if a.scope == "candidate":
        from .candidate import check_link
        check_link(a, s)  # a reschedule committed before the lock replaced this link (#25)
        if s.consent_at is None:
            raise HTTPException(409, "consent_required")
        if s.status == "invited":
            from .candidate import window
            if not window(s)["open"]:
                raise HTTPException(409, "window_not_open")
        elif s.status != "in_progress":
            raise HTTPException(409, f"phase_{s.status}")
        if orch.state_of(s).get("state") in orch.ENDED:
            raise HTTPException(409, f"phase_{s.status}")

        def calls(s):
            osid = orch.ensure_session(s)
            orch.rejoin_started(s)
            orch.dispatch_worker(s)
            return osid
        try:  # keep_on_error: the stored body / attempt are kept, so the retry resends the same session
            osid = orch.outside_row_lock(db, s, calls, keep_on_error=True)
        except orch.OrchError as e:
            db.commit()
            raise orch.unavailable(e)
        if s.status == "invited":
            s.status, s.started_at = "in_progress", now()
            log(db, "screening_started", s.case_id, s.id, actor="candidate", voice=True)
        db.commit()
        events.publish("phase_changed", case_id=s.case_id, session_id=s.id)
        return livekit.token(orch.room_name(osid), f"candidate-{osid}", s.case.candidate_name,
                             metadata=json.dumps({"role": "candidate"}))
    if not orch.state_of(s).get("sid"):
        raise HTTPException(409, "not_started")
    osid = orch.state_of(s)["sid"]
    if _is_hr(a, db):
        ident, name, role = orch.hr_identity(s), "HR", "hr"
    else:  # an invited observer listens too, but never on the HR-only channel (iv-*, contract 6.2)
        pid, name, _ = who(a, db)
        ident, role = f"iv-{osid}-{pid[:8]}", "interviewer"
    db.commit()
    return livekit.token(orch.room_name(osid), ident, name, publish=False, hidden=True, metadata=json.dumps({"role": role}))


class HrQuestionIn(BaseModel):
    text: str = Field(min_length=3, max_length=500)


@router.post("/{sid}/hr-questions")
def hr_question(sid: str, body: HrQuestionIn, a: Actor = Depends(actor), db=Depends(get_db)):
    """HR adds a question to a running AI screening (≤ 5; the AI asks it when the current one ends)."""
    s = load(sid, a, db, ("hr", "interviewer"))
    if not _is_hr(a, db):
        raise HTTPException(403, "hr_only")
    if not orch.is_voice(s) or not orch.state_of(s).get("sid"):
        raise HTTPException(409, "not_voice_screening")
    with orch.phase_guard(sid):  # one Orchestrator writer of the phase; no row lock across the call
        sv.lock_session(db, sid, case=False)
        text, by = " ".join(body.text.split()), a.sub if a.scope == "hr" else "hr"
        try:
            r = orch.outside_row_lock(db, s, lambda s: orch.add_hr_question(s, text, by))
        except orch.OrchError as e:
            raise orch.unavailable(e)
        if r["ok"]:
            log(db, "hr_question_added", s.case_id, sid, actor="HR")
        db.commit()
    if not r["ok"]:
        raise HTTPException(409, {"reason": "rejected", "rejected": r["rejected"]})
    return r


@router.post("/{sid}/end")
def end_call(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    load(sid, a, db, ("hr", "interviewer"))
    s = sv.lock_session(db, sid)  # a concurrent end is seen below, and only one of two ends starts the post-session job
    if s.mode != "human_led":  # an OA or an AI screening is ended by its own flow, not by an HR click
        raise HTTPException(409, "wrong_phase_type")
    if s.status != "in_progress":
        raise HTTPException(409, "not_running")
    open_seg = db.scalars(select(Segment).where(Segment.session_id == sid, Segment.ended_at.is_(None))).first()
    if open_seg:
        open_seg.ended_at = now()
    s.status, s.ended_at = "evaluating", now()
    log(db, "call_ended", s.case_id, sid, actor=who(a, db)[1])
    db.commit()
    events.publish("phase_changed", case_id=s.case_id, session_id=s.id)
    sv.start_post_session(sid, wait_s=4)
    return {"ok": True}


# ─── human-mode checklist (SOW-05 §4) ────────────────────────────────────────

class AskedIn(BaseModel):
    asked: bool = True


@router.put("/{sid}/questions/{qid}/asked")
def asked(sid: str, qid: str, body: AskedIn, a: Actor = Depends(actor), db=Depends(get_db)):
    load(sid, a, db, ("hr", "interviewer"))
    s = sv.lock_session(db, sid, case=False)  # `live` is rewritten whole: re-read under the lock (the check's flag)
    live = dict(s.live or {})
    am = dict(live.get("asked", {}))
    if body.asked:
        am.setdefault(qid, now().timestamp())
    else:
        am.pop(qid, None)
    live["asked"] = am
    s.live = live
    db.commit()
    return {"asked": am}


# ─── stations (SOW-06) ───────────────────────────────────────────────────────

def seg_dict(g: Segment, db) -> dict:
    p = bank.resolve(db, g.problem_ref) if g.problem_ref else None
    return {"id": g.id, "order": g.order, "kind": g.kind, "problem_ref": g.problem_ref,
            "problem": bank.public_problem(p) if p else None, "started_at": sv.iso(g.started_at),
            "ended_at": sv.iso(g.ended_at), "opened_by": g.opened_by, "present": g.present,
            "notepad_text": g.notepad_text, "notepad_language": g.notepad_language}


class SegmentIn(BaseModel):
    kind: str = "qa"
    problem_ref: str | None = None
    present: list[str] = []
    reopen: str | None = None
    close_notepad: dict | None = None  # {text, language} of the station being closed


@router.post("/{sid}/segments")
def open_segment(sid: str, body: SegmentIn, a: Actor = Depends(actor), db=Depends(get_db)):
    s = load(sid, a, db, ("hr", "interviewer"))
    if s.type != "interview":
        raise HTTPException(409, "stations_only_in_phase3")
    if s.status != "in_progress":
        raise HTTPException(409, "not_running")
    segs = sv._segments(db, sid)
    cur = next((g for g in segs if g.ended_at is None), None)
    if cur:
        cur.ended_at = now()
        if body.close_notepad:
            cur.notepad_text = body.close_notepad.get("text", cur.notepad_text)
            cur.notepad_language = body.close_notepad.get("language", cur.notepad_language)
        cur.present = sorted(set(cur.present) | set(body.present))
    kind, ref, text, lang = body.kind, body.problem_ref, "", "plaintext"
    if body.reopen:
        old = db.get(Segment, body.reopen)
        if not old or old.session_id != sid:
            raise HTTPException(404, "segment_not_found")
        kind, ref, text, lang = old.kind, old.problem_ref, old.notepad_text, old.notepad_language
    elif ref:
        p = bank.resolve(db, ref)
        if not p or p.status != "approved":
            raise HTTPException(404, "problem_not_found")
        ref, kind, lang = p.pk, "coding", "python"
        text = (p.content.get("starter_code") or {}).get("python", "")
    if kind not in ("qa", "coding"):
        raise HTTPException(422, "bad_kind")
    g = Segment(session_id=sid, order=len(segs) + 1, kind=kind, problem_ref=ref, opened_by=who(a, db)[1],
                present=body.present, notepad_text=text, notepad_language=lang)
    db.add(g)
    db.commit()
    return {"segment": seg_dict(g, db), "segments": [seg_dict(x, db) for x in sv._segments(db, sid)]}


@router.get("/{sid}/segments")
def list_segments(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    load(sid, a, db)
    segs = sv._segments(db, sid)
    if a.scope == "candidate":  # the candidate sees only the open station
        cur = next((g for g in segs if g.ended_at is None), None)
        return {"current": seg_dict(cur, db) if cur else None}
    return {"segments": [seg_dict(g, db) for g in segs],
            "current": next((seg_dict(g, db) for g in segs if g.ended_at is None), None)}


class NotepadIn(BaseModel):
    text: str = Field(max_length=200_000)
    language: str = "plaintext"


@router.put("/{sid}/segments/{seg}/notepad")
def save_notepad(sid: str, seg: str, body: NotepadIn, a: Actor = Depends(actor), db=Depends(get_db)):
    load(sid, a, db, ("hr", "interviewer"))
    g = db.get(Segment, seg)
    if not g or g.session_id != sid:
        raise HTTPException(404, "not_found")
    g.notepad_text, g.notepad_language = body.text, body.language
    db.commit()
    return {"ok": True}


# ─── notes + scorecards (per interviewer) ────────────────────────────────────

def notes_of(db, sid):
    return [{"id": n.id, "segment_id": n.segment_id, "participant_id": n.participant_id, "author": n.author,
             "text": n.text, "updated_at": sv.iso(n.updated_at)}
            for n in db.scalars(select(Note).where(Note.session_id == sid).order_by(Note.updated_at))]


def my_scorecard(db, sid, pid):
    c = db.scalars(select(Scorecard).where(Scorecard.session_id == sid, Scorecard.participant_id == pid)).first()
    return c and {"ratings": c.ratings, "recommendation": c.recommendation, "comment": c.comment}


class NoteIn(BaseModel):
    segment_id: str | None = None
    text: str = Field(max_length=20000)


@router.put("/{sid}/notes")
def put_note(sid: str, body: NoteIn, a: Actor = Depends(actor), db=Depends(get_db)):
    load(sid, a, db, ("hr", "interviewer"))
    pid, name, _ = who(a, db)
    n = db.scalars(select(Note).where(Note.session_id == sid, Note.participant_id == pid,
                                      Note.segment_id == body.segment_id if body.segment_id else Note.segment_id.is_(None))).first()
    if not n:
        n = Note(session_id=sid, segment_id=body.segment_id, participant_id=pid, author=name)
        db.add(n)
    n.text, n.updated_at = body.text, now()
    db.commit()
    return {"ok": True}


@router.get("/{sid}/notes")
def get_notes(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    load(sid, a, db, ("hr", "interviewer"))  # never the candidate
    return notes_of(db, sid)


class ScorecardIn(BaseModel):
    ratings: dict[str, int]
    recommendation: str
    comment: str = ""


@router.put("/{sid}/scorecard")
def put_scorecard(sid: str, body: ScorecardIn, a: Actor = Depends(actor), db=Depends(get_db)):
    load(sid, a, db, ("hr", "interviewer"))
    if body.recommendation not in ("strong_yes", "yes", "no", "strong_no"):
        raise HTTPException(422, "bad_recommendation")
    if any(not 1 <= v <= 5 for v in body.ratings.values()):
        raise HTTPException(422, "ratings_1_to_5")
    pid, name, _ = who(a, db)
    # case row, then session row (SESSION_LOCK): the status is read where the grading writes it, so a scorecard is never
    # missed between "evaluating" and "done" (#23)
    s = sv.lock_session(db, sid)
    c = db.scalars(select(Scorecard).where(Scorecard.session_id == sid, Scorecard.participant_id == pid)).first()
    if not c:
        c = Scorecard(session_id=sid, participant_id=pid, author=name, recommendation=body.recommendation)
        db.add(c)
    c.ratings, c.recommendation, c.comment, c.submitted_at = body.ratings, body.recommendation, body.comment, now()
    sv.touch(s.case)
    graded = s.status == "done"
    if s.status == "evaluating":  # being graded now, maybe on evidence read before this card: the run grades once more
        s.live = {**(s.live or {}), "regrade_pending": True}
    db.commit()
    if graded:
        sv.start_post_session(sid)  # the report shows the new scorecard
    return {"ok": True}


# ─── transcript (browser speech recognition per speaker, server clock) ───────

class LineIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    offset_s: float = 0  # seconds before "now" the utterance started


@router.post("/{sid}/transcript")
def add_line(sid: str, body: LineIn, a: Actor = Depends(actor), db=Depends(get_db)):
    s = load(sid, a, db)
    if s.status not in ("in_progress", "evaluating"):
        raise HTTPException(409, "not_running")
    _, name, role = who(a, db)
    db.add(TranscriptLine(session_id=sid, speaker=name, role=role, text=body.text.strip(),
                          t=now().timestamp() - max(0, min(body.offset_s, 60))))
    db.commit()
    return {"ok": True}


# ─── proctoring (Phase 1 / 3; Phase 2 too while P2_PROCTORING is on — Q2 changed 29/11, #28) ──

class ProctorIn(BaseModel):
    episode_id: str = Field(max_length=64)
    kind: str
    phase: str = "start"  # start | end | instant
    client_now: float  # ms epoch on the client, for the skew
    at: float  # ms epoch on the client when the condition began / ended
    details: dict = {}


# details only the backend writes (server check, review, dedup): a page that sends them is ignored for those keys, so it
# can neither take an event out of the counts nor of the risk brain's findings (#33)
SERVER_OWNED = ("source", "server_check", "server_static", "server_confidence", "server_counted", "stale", "duplicate_of",
                "superseded_by", "provisional", "reviewed_by", "static", "confidence")
# the final reasons the page may send when an eyes-only look-away ends (the head turned / the face left in the episode)
EYES_UPGRADE_REASONS = ("head_turned", "no_face")


@router.post("/{sid}/proctor-event")
def proctor_event(sid: str, body: ProctorIn, a: Actor = Depends(actor), db=Depends(get_db)):
    s = load(sid, a, db, ("candidate",))
    if s.type == "screening" and not sv.proctored(s):  # Phase 1/3 as before (the page runs no detector when off)
        raise HTTPException(409, "not_proctored")
    if s.status != "in_progress" and not (body.phase == "end" and s.status in ("evaluating", "done")):
        raise HTTPException(409, "not_running")  # a late "end" of an open episode is still accepted
    if body.kind not in SEVERITY:
        raise HTTPException(422, "unknown_kind")
    body.details = {k: v for k, v in (body.details or {}).items() if k not in SERVER_OWNED}
    skew = now().timestamp() * 1000 - body.client_now
    when = datetime.fromtimestamp((body.at + skew) / 1000, tz=timezone.utc)
    e = db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid, IntegrityEvent.episode_id == body.episode_id)).first()
    if body.phase in ("start", "instant") and not e:
        e = IntegrityEvent(session_id=sid, episode_id=body.episode_id, kind=body.kind, severity=SEVERITY[body.kind],
                           counted=body.kind != "detection_unsupported" and not body.details.get("inventory")
                           and sv.counted_kind(s, body.kind, body.details),  # Phase 2 lists its look-aways only
                           started_at=when, details=body.details)
        if body.phase == "instant":
            e.ended_at = when
        db.add(e)
    elif e and body.phase == "end":
        # An eyes-only look-away is decided over the whole episode (as the OEP measure did): if the head turned or the
        # face left later in the same episode, the page sends the final reason and the mark may become counted. Only
        # that upgrade: the end can never take a counted mark back to listed, and never rewrites another reason.
        was_eyes = e.kind == "gaze_away" and (e.details or {}).get("reason") == "eyes"
        if not was_eyes or body.details.get("reason") not in EYES_UPGRADE_REASONS:
            body.details.pop("reason", None)
        e.ended_at = when
        e.details = {**(e.details or {}), **body.details}
        if was_eyes and not e.counted and sv.counted_kind(s, e.kind, e.details):
            e.counted = True
    elif not e:
        return {"ignored": True}
    db.commit()
    events.publish("integrity", case_id=s.case_id, session_id=sid, event=sv.event_dict(e))
    if body.phase == "end" and s.report is not None and sv.risk_enabled(s):  # a late end of a graded phase (#33)
        sv.start_risk(sid)
    elif e.counted and sv.live_risk_on(s):  # a counted event began or ended: live HR alert (phases 1 and 3)
        sv.poke_live_risk(sid)
    return sv.event_dict(e)


def _store_frames(sid: str, episode: str, a: Actor, db, blobs: list[bytes]) -> dict:
    """Blocking part of the frame upload (DB + disk); runs in the thread pool."""
    s = load(sid, a, db, ("candidate",))
    e = db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid, IntegrityEvent.episode_id == episode)).first()
    if not e or e.kind not in FRAME_KINDS:
        raise HTTPException(404, "event_not_found")
    d = os.path.join(config.MEDIA_DIR, sid, "integrity", e.id)
    os.makedirs(d, exist_ok=True)
    n = 0
    for i, data in enumerate(blobs):
        if len(data) > 400_000:
            continue
        with open(os.path.join(d, f"{i}.jpg"), "wb") as out:
            out.write(data)
        n += 1
    e.frames = n
    db.commit()
    events.publish("integrity", case_id=s.case_id, session_id=sid, event=sv.event_dict(e))
    return {"frames": n}


@router.post("/{sid}/integrity/{episode}/frames")
async def upload_frames(sid: str, episode: str, files: list[UploadFile] = File(...), a: Actor = Depends(actor), db=Depends(get_db)):
    blobs = [await f.read(400_001) for f in files[:7]]  # one byte over the cap is enough to know it is too big
    return await run_in_threadpool(_store_frames, sid, episode, a, db, blobs)


@router.get("/{sid}/integrity")
def live_integrity(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    s = load(sid, a, db, ("hr", "interviewer"))
    if not sv.integrity_shown(s):
        return {"proctored": False, "events": [], "risk_alert": None}
    return {"proctored": True, "events": [sv.event_dict(e) for e in events_of(db, sid)], "risk_alert": sv.risk_alert(s)}


# ─── recording parts (every phase) ───────────────────────────────────────────

@router.post("/{sid}/recordings")
def start_part(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    s = load(sid, a, db, ("candidate",))
    if s.status != "in_progress":
        raise HTTPException(409, "not_running")
    if s.consent_at is None:
        raise HTTPException(409, "consent_required")
    if db.scalar(select(func.count()).select_from(RecordingPart).where(RecordingPart.session_id == sid)) >= sv.MAX_PARTS_PER_SESSION:
        raise HTTPException(429, "too_many_parts")
    p = RecordingPart(session_id=sid)
    db.add(p)
    db.commit()
    out = {"id": p.id, "started_at": sv.iso(p.started_at)}
    if media_store.enabled() and media_store.uploads_allowed():
        try:  # the browser PUTs fixed-size parts straight to the bucket (media_store); no chunk folder here
            media_store.start_upload(sid, p.id)
            return {**out, "upload": _bucket_part(sid, p.id, 0)}
        except media_store.StoreError:
            logger.warning("recordings: bucket upload for part %s did not start; recording to disk", p.id, exc_info=True)
    os.makedirs(os.path.join(sv.part_dir(sid), p.id), exist_ok=True)
    return out


def _bucket_part(sid: str, rid: str, done: int) -> dict:
    """URLs for the next two parts: the second lets the page send its last bytes on pagehide without asking again."""
    return {"part_bytes": media_store.PART_BYTES, "part": done + 1,
            "urls": [media_store.part_url(sid, rid, done + 1), media_store.part_url(sid, rid, done + 2)]}


class NextPartIn(BaseModel):
    done: int = Field(ge=0)  # parts the page has uploaded so far


@router.post("/{sid}/recordings/{rid}/next-part")
def next_part(sid: str, rid: str, body: NextPartIn, a: Actor = Depends(actor), db=Depends(get_db)):
    """The bucket page's ping (every 10 s): counts its uploaded parts (the idle sweep and the live check read
    `last_chunk_at`, as for a disk chunk) and hands it the URLs of the next parts."""
    load(sid, a, db, ("candidate",))
    p = db.get(RecordingPart, rid)
    if not p or p.session_id != sid or p.status != "recording":
        raise HTTPException(409, "part_closed")
    if not sv.in_bucket(sid, rid):
        raise HTTPException(409, "not_a_bucket_part")
    if body.done + 2 > sv.MAX_CHUNKS_PER_PART:
        raise HTTPException(422, "chunk_index_out_of_range")
    p.chunks = max(p.chunks, body.done)
    p.last_chunk_at = now()
    db.commit()
    if sv.session_media_bytes(sid) + sv.bucket_pending_bytes(db, sid) + media_store.PART_BYTES > sv.MAX_SESSION_MEDIA_BYTES:
        raise HTTPException(413, "session_quota_exceeded")
    try:
        return _bucket_part(sid, rid, body.done)
    except media_store.StoreError:
        raise HTTPException(503, "bucket_unavailable")


def _store_chunk(sid: str, rid: str, n: int, a: Actor, db, data: bytes) -> dict:
    """Blocking part of a chunk upload (DB + disk); runs in the thread pool."""
    load(sid, a, db, ("candidate",))
    p = db.get(RecordingPart, rid)
    # a part still recording keeps its chunks after the phase ended: the last 10 s arrive late
    if not p or p.session_id != sid or p.status != "recording":
        raise HTTPException(409, "part_closed")
    if n < 0 or n >= sv.MAX_CHUNKS_PER_PART:
        raise HTTPException(422, "chunk_index_out_of_range")
    if len(data) > 25_000_000:
        raise HTTPException(413, "chunk_too_large")
    if sv.session_media_bytes(sid) + sv.bucket_pending_bytes(db, sid) + len(data) > sv.MAX_SESSION_MEDIA_BYTES:
        raise HTTPException(413, "session_quota_exceeded")
    with open(os.path.join(sv.part_dir(sid), rid, f"{n:05d}.bin"), "wb") as f:
        f.write(data)
    p.chunks = max(p.chunks, n + 1)
    p.last_chunk_at = now()
    db.commit()
    return {"ok": True}


@router.put("/{sid}/recordings/{rid}/chunks/{n}")
async def put_chunk(sid: str, rid: str, n: int, request: Request, a: Actor = Depends(actor), db=Depends(get_db)):
    # the browser sends a raw Blob (its own content type, maybe none), so read it here; everything blocking goes to a thread
    data = await request.body()
    return await run_in_threadpool(_store_chunk, sid, rid, n, a, db, data)


@router.post("/{sid}/recordings/{rid}/finish")
def finish_part(sid: str, rid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    load(sid, a, db, ("candidate",))
    p = db.get(RecordingPart, rid)
    if not p or p.session_id != sid:
        raise HTTPException(404, "not_found")
    if p.status == "recording":
        p.ended_at = now()
        db.commit()
        import threading
        threading.Thread(target=sv.finalize_part, args=(rid,), daemon=True).start()
    return {"ok": True}


@router.get("/{sid}/bank")
def room_bank(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    """Approved coding problems for the Phase 3 picker (no reference solutions, no hidden tests)."""
    load(sid, a, db, ("hr", "interviewer"))
    return [bank.public_problem(p) for p in bank.latest_approved(db, "dsa")]


# ─── free workspace (Phase 3): an empty shared editor / whiteboard anyone in the call may open ───

class ScratchIn(BaseModel):
    tool: str = "editor"  # editor | whiteboard
    text: str = Field(default="", max_length=200_000)  # editor text, or whiteboard strokes as JSON
    language: str = "plaintext"


@router.put("/{sid}/scratch")
def save_scratch(sid: str, body: ScratchIn, a: Actor = Depends(actor), db=Depends(get_db)):
    """Snapshot of the free workspace (not tied to a station or a bank problem). Candidate may save too."""
    s = load(sid, a, db)
    if s.type == "oa":
        raise HTTPException(409, "no_workspace_in_oa")
    if body.tool not in ("editor", "whiteboard"):
        raise HTTPException(422, "bad_tool")
    s = sv.lock_session(db, sid, case=False)  # as in asked
    live = dict(s.live or {})
    ws = dict(live.get("scratch", {}))
    ws[body.tool] = {"text": body.text, "language": body.language, "by": who(a, db)[1], "at": now().isoformat()}
    live["scratch"] = ws
    s.live = live
    db.commit()
    return {"ok": True}


@router.get("/{sid}/scratch")
def get_scratch(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    s = load(sid, a, db)
    return (s.live or {}).get("scratch", {})
