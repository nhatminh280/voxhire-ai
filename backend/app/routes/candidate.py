"""Candidate side: one link per phase (SOW-02 §2.3) — entry, consent, OA, AI screening, reschedule.

Tables: sessions (rw: consent, oa_state, live, status) · answers (w) · reschedule_requests (rw)

  /interview/:sid?t=JWT{sub=session, v=link_version} ─▶ GET entry ─▶ consent ─┬▶ OA: start → answers/code/run → submit
                                                                             ├▶ AI screening: start → answer (follow-up budget) → end
                                                                             └▶ call: /api/room/:sid/livekit
"""
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .. import bank, config, entry_code, evaluator, events, runner, security
from .. import orchestrator as orch
from .. import services as sv
from ..db import get_db
from ..entities import Answer, PhaseSession, RescheduleRequest, log, now
from ..security import Actor, actor

router = APIRouter(prefix="/api/c", tags=["candidate"])
_runs: dict[str, deque] = defaultdict(deque)

LINES = {
    "en": {
        "greeting": "Hello {name}, I am the interview assistant of {company} for the {position} position.",
        "format": "I will ask you {n} questions. Take your time; when you finish an answer, press Done or the space bar. You can ask me to repeat a question.",
        "mic_check": "Before we start, please say a short sentence so I can check your microphone.",
        "followup_bridge": "Let me ask a little more about that.",
        "no_company_answers": "HR will answer questions about the company by email.",
        "still_there": "Are you still there? Take your time, and press Done when you finish.",
        "closing": "Thank you, that was the last question. HR will contact you about the next steps. Goodbye!",
    },
    "vi": {
        "greeting": "Xin chào {name}, mình là trợ lý phỏng vấn của {company} cho vị trí {position}.",
        "format": "Mình sẽ hỏi {n} câu. Bạn cứ suy nghĩ thoải mái; trả lời xong thì bấm Xong hoặc phím cách. Bạn có thể nhờ mình đọc lại câu hỏi.",
        "mic_check": "Trước khi bắt đầu, bạn nói thử một câu để mình kiểm tra micro nhé.",
        "followup_bridge": "Mình hỏi thêm một chút nhé.",
        "no_company_answers": "Phòng Nhân sự sẽ trả lời các câu hỏi về công ty qua email.",
        "still_there": "Bạn còn ở đó không? Cứ từ từ, trả lời xong thì bấm Xong nhé.",
        "closing": "Cảm ơn bạn, đó là câu hỏi cuối cùng. Phòng Nhân sự sẽ liên hệ về các bước tiếp theo. Tạm biệt!",
    },
}


def candidate_session(sid: str, a: Actor, db, device: bool = True) -> PhaseSession:
    """device=False: the few routes the mailed link may use before its code was typed (LINK_OTP)."""
    if a.scope != "candidate":
        raise HTTPException(403, "candidate_only")
    s = db.get(PhaseSession, sid)
    if not s:
        raise HTTPException(404, "not_found")
    if a.sub != sid:
        # Case-wide tokens are never issued; a link opens its own phase only (T6).
        raise HTTPException(403, "wrong_phase")
    check_link(a, s, device)
    return s


def check_link(a: Actor, s: PhaseSession, device: bool = True):
    """410 when the link was replaced (a reschedule bumps link_version). Checked again after a start locks the row: a
    reschedule committed in between is seen (#25)."""
    if a.claims.get("v") != s.link_version:
        raise HTTPException(410, "link_replaced")
    if device:
        entry_code.require(s, entry_code.CANDIDATE, s.case.candidate_email, a.claims.get("d"))


def _let_in(a: Actor, s: PhaseSession) -> bool:
    return (not entry_code.applies(s.case.candidate_email)
            or entry_code.verified(s, entry_code.CANDIDATE, s.case.candidate_email, a.claims.get("d")))


def lock_start(db, sid: str, a: Actor) -> PhaseSession:
    """The session row locked alone (services.SESSION_LOCK) and re-read before a start checks the status and writes
    in_progress: an HR cancel / reschedule that commits first is seen and refused, never overwritten (#25)."""
    s = sv.lock_session(db, sid, case=False)
    if s is None:
        raise HTTPException(404, "not_found")
    check_link(a, s)
    return s


def window(s: PhaseSession) -> dict:
    t = now()
    start = sv.aware(s.scheduled_at)
    opens = start - sv.JOIN_EARLY if start else None
    return {"scheduled_at": sv.iso(start), "opens_at": sv.iso(opens),
            "open": bool(start) and t >= opens and not sv.window_closed(s), "closed": sv.window_closed(s)}


@router.get("/{sid}")
def entry(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    s = candidate_session(sid, a, db, device=bool(a.claims.get("d")))
    c = s.case
    if not _let_in(a, s):  # the link alone: no name, no position
        return {"verify_required": s.status in entry_code.OPEN, "email": entry_code.mask(c.candidate_email),
                "status": s.status, "state": sv.phase_state(db, s), "language": c.language, "company": config.COMPANY_NAME,
                "case_completed": bool(c.completed_at)}
    proctoring = (s.structure or {}).get("proctoring", "standard") if sv.proctored(s) else "off"
    return {"session_id": s.id, "type": s.type, "mode": s.mode, "status": s.status, "state": sv.phase_state(db, s),
            "candidate_name": c.candidate_name, "position": c.position, "language": c.language, "company": config.COMPANY_NAME,
            "duration_min": s.duration_min, "window": window(s), "consented": s.consent_at is not None,
            "proctoring": proctoring, "ai_vision": proctoring != "off" and sv.ai_assist(s), "retention_days": config.RETENTION_DAYS,
            "can_reschedule": reschedule_allowed(db, s)[0], "case_completed": bool(c.completed_at),
            "voice": orch.is_voice(s)}


@router.post("/{sid}/verify/send")
def verify_send(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    s = candidate_session(sid, a, db, device=False)
    return entry_code.send(db, s, entry_code.CANDIDATE, s.case.candidate_email, s.case.candidate_name)


class CodeCheckIn(BaseModel):
    code: str = Field(pattern=r"^\d{6}$")


@router.post("/{sid}/verify/check")
def verify_check(sid: str, body: CodeCheckIn, a: Actor = Depends(actor), db=Depends(get_db)):
    s = candidate_session(sid, a, db, device=False)
    device = entry_code.check(db, sid, entry_code.CANDIDATE, s.case.candidate_email, body.code)
    minutes = int((a.claims["exp"] - now().timestamp()) // 60) + 1  # ends with the link
    return {"token": security.candidate_token(sid, s.case_id, a.claims["v"], minutes, device)}


class ConsentIn(BaseModel):
    accepted: bool
    proctoring: str | None = None  # the profile the consent screen showed (entry's `proctoring`); None = an older page


@router.post("/{sid}/consent")
def consent(sid: str, body: ConsentIn, request: Request, a: Actor = Depends(actor), db=Depends(get_db)):
    s = candidate_session(sid, a, db)
    if not body.accepted:
        raise HTTPException(422, "consent_required")
    s = sv.lock_session(db, sid, case=False)  # `live` is rewritten below: re-read under the lock
    # the page showed the proctoring text (it sends the profile it showed) and the candidate agreed to it; a Phase 2
    # consent without this mark (given before Q2 changed, or on a page loaded before) keeps that phase unproctored
    # (services.proctored, #28)
    said_proctored = (s.type == "screening" and sv.proctored(s) and s.consent_at is None
                      and body.proctoring not in (None, "off"))
    s.consent_at, s.consent_ip = now(), request.client.host if request.client else None
    if said_proctored:
        s.live = {**(s.live or {}), "consent_proctored": True}
    log(db, "consent", s.case_id, s.id, actor="candidate")
    db.commit()
    return {"ok": True}


def require_started_ok(s: PhaseSession):
    if s.consent_at is None:
        raise HTTPException(409, "consent_required")
    if s.status not in ("invited", "in_progress"):
        raise HTTPException(409, f"phase_{s.status}")
    if s.status == "invited" and not window(s)["open"]:
        raise HTTPException(409, "window_not_open")


# ─── OA (SOW-03 §4) ──────────────────────────────────────────────────────────

def oa_view(s: PhaseSession) -> dict:
    st = s.oa_state or {}
    snap = st.get("snapshot")
    if not snap:
        return {"started": False, "minutes": s.duration_min}
    quiz = [{"ref": q["ref"], "title": q["title"], "topic": q.get("topic"), "difficulty": q.get("difficulty"),
             "question": q["question"], "options": q["options"]} for q in snap["quiz"]]
    coding = [{"ref": t["ref"], "title": t["title"], "topic": t.get("topic"), "difficulty": t.get("difficulty"),
               "statement": t["statement"],
               "languages": [l for l in snap["languages"] if l in t.get("languages", snap["languages"])],
               "starter_code": t.get("starter_code", {}),
               "samples": [{"stdin": x["stdin"], "stdout": x["stdout"]} for x in t["tests"] if not x.get("hidden")]}
              for t in snap["coding"]]
    return {"started": True, "deadline": st["deadline"], "server_now": now().isoformat(),
            "submitted": bool(st.get("submitted_at")), "quiz": quiz, "coding": coding,
            "answers": st.get("answers", {}), "drafts": st.get("drafts", {}), "language": st.get("language", {})}


@router.get("/{sid}/oa")
def oa_get(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    s = candidate_session(sid, a, db)
    if s.type != "oa":
        raise HTTPException(409, "not_oa")
    return oa_view(s)


@router.post("/{sid}/oa/start")
def oa_start(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    candidate_session(sid, a, db)
    s = lock_start(db, sid, a)  # re-read under the lock: one snapshot even with two tabs, the link still current
    if s.type != "oa":
        raise HTTPException(409, "not_oa")
    if not (s.oa_state or {}).get("snapshot"):
        require_started_ok(s)
        snap = sv.oa_snapshot(db, s)
        st = {"snapshot": snap, "started_at": now().isoformat(),
              "deadline": (now() + timedelta(minutes=sv.oa_minutes(s))).isoformat(),
              "answers": {}, "drafts": {}, "language": {}, "runs": {}}
        s.oa_state, s.status, s.started_at = st, "in_progress", now()
        log(db, "oa_started", s.case_id, s.id, actor="candidate")
        db.commit()
        events.publish("phase_changed", case_id=s.case_id, session_id=s.id)
    return oa_view(s)


def _running(s: PhaseSession) -> dict:
    st = s.oa_state or {}
    if s.status != "in_progress" or st.get("submitted_at"):
        raise HTTPException(409, "not_running")
    if now() > datetime.fromisoformat(st["deadline"]) + timedelta(seconds=30):
        raise HTTPException(409, "time_over")
    return dict(st)


def _locked_running(db, sid: str) -> tuple[PhaseSession, dict]:
    """The session row locked (alone, services.SESSION_LOCK) and oa_state re-read under it, still running: a save that
    lands after a submit is refused (409, as a late save always was) instead of erasing submitted_at and result. The
    caller changes only its own key of the dict returned and writes it back."""
    s = sv.lock_session(db, sid, case=False)
    return s, _running(s)


class AnswerIn(BaseModel):
    ref: str
    answer: int | None


@router.put("/{sid}/oa/answers")
def oa_answer(sid: str, body: AnswerIn, a: Actor = Depends(actor), db=Depends(get_db)):
    candidate_session(sid, a, db)
    s, st = _locked_running(db, sid)
    answers = dict(st.get("answers", {}))
    answers[body.ref] = body.answer
    st["answers"] = answers
    s.oa_state = st
    db.commit()
    return {"ok": True}


class CodeIn(BaseModel):
    ref: str
    language: str
    code: str = Field(max_length=65536)


@router.put("/{sid}/oa/code")
def oa_code(sid: str, body: CodeIn, a: Actor = Depends(actor), db=Depends(get_db)):
    candidate_session(sid, a, db)
    s, st = _locked_running(db, sid)
    drafts = {k: dict(v) for k, v in st.get("drafts", {}).items()}
    drafts.setdefault(body.ref, {})[body.language] = body.code
    lang = dict(st.get("language", {}))
    lang[body.ref] = body.language
    st["drafts"], st["language"] = drafts, lang
    s.oa_state = st
    db.commit()
    return {"ok": True}


@router.post("/{sid}/oa/run")
def oa_run(sid: str, body: CodeIn, a: Actor = Depends(actor), db=Depends(get_db)):
    s = candidate_session(sid, a, db)
    st = _running(s)
    q = _runs[sid]
    t = time.monotonic()
    while q and t - q[0] > 60:
        q.popleft()
    if len(q) >= 10:
        raise HTTPException(429, "run_rate_limited")
    q.append(t)
    task = next((x for x in st["snapshot"]["coding"] if x["ref"] == body.ref), None)
    if not task:
        raise HTTPException(404, "task_not_found")
    if body.language not in st["snapshot"]["languages"]:
        raise HTTPException(422, "language_not_allowed")
    result = runner.grade(task, body.language, body.code, only_visible=True)  # seconds: before the lock
    s, st = _locked_running(db, sid)  # submitted or timed out meanwhile: 409, the run is not counted
    runs = dict(st.get("runs", {}))
    runs[body.ref] = runs.get(body.ref, 0) + 1
    st["runs"] = runs
    # the last Run passed every visible test: the risk brain's R4a (a large paste into a solved task) during the test
    st["run_passed"] = {**(st.get("run_passed") or {}), body.ref: bool(result.get("total")) and result.get("passed") == result.get("total")}
    s.oa_state = st
    db.commit()
    return result


class FocusIn(BaseModel):
    task_id: str = Field(max_length=128)
    at: float  # ms epoch on the client when the candidate opened the task
    client_now: float | None = None  # ms epoch on the client when sent, for the skew (as the proctor events)


@router.post("/{sid}/oa/focus")
def oa_focus(sid: str, body: FocusIn, a: Actor = Depends(actor), db=Depends(get_db)):
    """The candidate opened a task (quiz or coding item) of the test (#33/#34): oa_state["focus"] [{task_id, at}] (at in
    epoch seconds, server clock), the time frames the risk brain reads (a paste placed on the task it was made in)."""
    candidate_session(sid, a, db)
    s, st = _locked_running(db, sid)
    snap = st.get("snapshot") or {}
    if body.task_id not in {x["ref"] for x in (snap.get("quiz") or []) + (snap.get("coding") or [])}:
        raise HTTPException(404, "task_not_found")
    skew = now().timestamp() * 1000 - body.client_now if body.client_now is not None else 0.0
    t_now = now().timestamp()
    at = round(min(t_now, max(t_now - 60, (body.at + skew) / 1000)), 3)  # sent at once: never later than now, ≤ 1 min old
    focus = list(st.get("focus") or [])
    if focus and focus[-1].get("task_id") == body.task_id:
        return {"ok": True}  # still on the same task (a reload, a double send)
    st["focus"] = (focus + [{"task_id": body.task_id, "at": at}])[-sv.RISK_FOCUS_MAX:]
    s.oa_state = st
    db.commit()
    return {"ok": True}


@router.post("/{sid}/oa/submit")
def oa_submit(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    s = candidate_session(sid, a, db)
    if s.status != "in_progress":
        raise HTTPException(409, "not_running")
    sv.oa_submit(db, s, auto=False)
    return {"ok": True}


# ─── Phase 2 AI mode (SOW-05 §3): the browser speaks the script, the server owns the budget ───

@router.post("/{sid}/screening/start")
def screening_start(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    s = candidate_session(sid, a, db)
    if s.type != "screening" or s.mode != "ai_led":
        raise HTTPException(409, "not_ai_screening")
    if orch.is_voice(s):
        raise HTTPException(409, "voice_mode")  # this phase runs in the LiveKit room (ScreeningVoice)
    if s.status == "invited":  # a plain read; the start itself re-reads under the lock
        s = lock_start(db, sid, a)
    if s.status == "invited":
        require_started_ok(s)
        orch.lock_web_speech(s)
        s.status, s.started_at = "in_progress", now()
        log(db, "screening_started", s.case_id, s.id, actor="candidate")
        db.commit()
        events.publish("phase_changed", case_id=s.case_id, session_id=s.id)
    elif s.status != "in_progress":
        raise HTTPException(409, f"phase_{s.status}")
    sc = s.structure.get("screening") or {}
    qs = sc.get("questions", [])
    lang = s.case.language if s.case.language in LINES else "en"
    fill = {"name": s.case.candidate_name.split()[-1] if lang == "vi" else s.case.candidate_name.split()[0],
            "company": config.COMPANY_NAME, "position": s.case.position, "n": len(qs)}
    done = {x.question_id for x in db.scalars(select(Answer).where(Answer.session_id == sid))}
    return {"language": lang, "lines": {k: v.format(**fill) for k, v in LINES[lang].items()},
            "questions": [{"id": q["id"], "text": q["text"], "est_minutes": q.get("est_minutes", 3)} for q in qs],
            "answered": sorted(done), "followups_max": sc.get("followups_max", 3),
            "followups_used": (s.live or {}).get("followups", 0),
            "ends_at": sv.iso(sv.aware(s.started_at) + timedelta(minutes=s.duration_min))}


class ScreeningAnswerIn(BaseModel):
    question_id: str
    text: str = ""
    started_at: datetime | None = None
    ended_at: datetime | None = None
    skipped: bool = False
    timed_out: bool = False


@router.post("/{sid}/screening/answer")
def screening_answer(sid: str, body: ScreeningAnswerIn, a: Actor = Depends(actor), db=Depends(get_db)):
    s = candidate_session(sid, a, db)
    if s.status != "in_progress" or s.mode != "ai_led":
        raise HTTPException(409, "not_running")
    sc = s.structure.get("screening") or {}
    qs = sc.get("questions", [])
    is_fu = body.question_id.endswith("#f1")
    base_id = body.question_id.removesuffix("#f1")
    q = next((x for x in qs if x["id"] == base_id), None)
    if not q:
        raise HTTPException(404, "question_not_found")
    if db.scalars(select(Answer).where(Answer.session_id == sid, Answer.question_id == body.question_id)).first():
        return {"followup": None, "duplicate": True}
    live = dict(s.live or {})  # a plain read: the follow-up budget; the write below re-reads under the lock
    qtext = live.get("pending_followups", {}).get(base_id, "") if is_fu else q["text"]
    db.add(Answer(session_id=sid, question_id=body.question_id, question_text=qtext, text=body.text.strip(),
                  started_at=sv.aware(body.started_at) or now(), ended_at=sv.aware(body.ended_at) or now()))
    db.commit()  # the answer first: no row is held across the follow-up's LLM call
    followup = None
    reason = None
    if not is_fu:
        # Budget (Q9): ≤1 per question, ≤ followups_max per session, time guard, per-question switch.
        used = live.get("followups", 0)
        remaining = [x for x in qs[qs.index(q) + 1:]]
        left_min = (sv.aware(s.started_at) + timedelta(minutes=s.duration_min) - now()).total_seconds() / 60
        slack = left_min - (sum(x.get("est_minutes", 3) for x in remaining) + 1)
        if body.skipped or body.timed_out or not body.text.strip():
            reason = "empty_or_skipped"
        elif q.get("followup") == "off":
            reason = "off_for_question"
        elif used >= sc.get("followups_max", 3):
            reason = "budget_used"
        elif slack < 2:
            reason = "time_guard"
        else:
            followup = evaluator.followup(q, body.text, s.case.language, position=s.case.position)
            reason = None if followup else "answer_covers_expected"
        if followup:
            # only its own keys, onto `live` as it is now (services.SESSION_LOCK): a grading's generation or the server
            # check's flag committed meanwhile is kept
            s = sv.lock_session(db, sid, case=False)
            live = dict(s.live or {})
            live["followups"] = int(live.get("followups") or 0) + 1
            live["pending_followups"] = {**(live.get("pending_followups") or {}), base_id: followup}
            s.live = live
            db.commit()
    return {"followup": followup, "reason": reason}


@router.post("/{sid}/screening/end")
def screening_end(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    candidate_session(sid, a, db)
    s = sv.lock_session(db, sid)
    check_link(a, s)  # a reschedule committed before the lock is seen
    if s.type != "screening" or s.mode != "ai_led" or orch.is_voice(s):  # a voice screening ends through its worker
        raise HTTPException(409, "wrong_phase_type")
    if s.status != "in_progress":
        raise HTTPException(409, "not_running")
    s.status, s.ended_at = "evaluating", now()
    log(db, "screening_ended", s.case_id, s.id, actor="candidate")
    db.commit()
    events.publish("phase_changed", case_id=s.case_id, session_id=s.id)
    sv.start_post_session(s.id, wait_s=2)
    return {"ok": True}


# ─── Phase 2 AI mode by voice (#15/#16): the LiveKit room + the Orchestrator ───
# The room token comes from POST /api/room/:sid/livekit (it creates the Orchestrator session and dispatches the worker).

def _voice_session(sid: str, a: Actor, db) -> PhaseSession:
    s = candidate_session(sid, a, db)
    if not orch.is_voice(s) or not orch.state_of(s).get("sid"):
        raise HTTPException(409, "not_voice_screening")
    return s


@router.get("/{sid}/screening/voice")
def voice_status(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    """Phase status, AI state, progress and deadline — nothing HR-only (contract 4.2)."""
    return orch.candidate_view(_voice_session(sid, a, db))


class PrecheckIn(BaseModel):
    passed: bool
    detail: str = Field(default="", max_length=200)


@router.post("/{sid}/screening/voice/precheck")
def voice_precheck(sid: str, body: PrecheckIn, a: Actor = Depends(actor), db=Depends(get_db)):
    """The mic check of the room page. 409 ai_not_ready until the worker has seen the candidate (the page retries)."""
    s = _voice_session(sid, a, db)
    with orch.phase_guard(sid):  # one Orchestrator writer of the phase; no row lock across the calls
        sv.lock_session(db, sid, case=False)
        try:
            state = orch.outside_row_lock(db, s, lambda s: orch.precheck(s, body.passed, body.detail))
        except orch.OrchError as e:
            raise orch.unavailable(e)
        db.commit()
    if state == "scheduled":
        raise HTTPException(409, "ai_not_ready")
    log(db, "voice_precheck", s.case_id, s.id, actor="candidate", passed=body.passed)
    db.commit()
    return orch.candidate_view(s)


# ─── reschedule requests (SOW-02 §2.4) ───────────────────────────────────────

def reschedule_allowed(db, s: PhaseSession) -> tuple[bool, str | None]:
    if s.status != "invited":
        return False, "not_invited"
    if s.scheduled_at and now() >= sv.aware(s.scheduled_at):
        return False, "already_started"
    n = db.scalar(select(func.count()).select_from(RescheduleRequest).where(
        RescheduleRequest.session_id == s.id, RescheduleRequest.status != "withdrawn"))
    if n >= 2:
        return False, "limit_reached"
    if sv.open_request(db, s.id):
        return False, "request_open"
    return True, None


@router.get("/{sid}/reschedule")
def reschedule_get(sid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    s = candidate_session(sid, a, db, device=False)
    let_in = _let_in(a, s)
    ok, why = reschedule_allowed(db, s)
    r = sv.open_request(db, s.id)
    return {"scheduled_at": sv.iso(s.scheduled_at), "allowed": ok, "reason": why, "type": s.type,
            "position": s.case.position if let_in else "", "candidate_name": s.case.candidate_name if let_in else "",
            "language": s.case.language,
            "open_request": r and {"id": r.id, "reason": r.reason if let_in else "", "proposed": r.proposed if let_in else [],
                                   "availability_text": r.availability_text if let_in else None, "created_at": sv.iso(r.created_at)}}


class RequestIn(BaseModel):
    reason: str = Field(min_length=10, max_length=500)
    proposed: list[datetime] = Field(default_factory=list, max_length=3)
    availability_text: str | None = Field(default=None, max_length=500)


@router.post("/{sid}/reschedule-requests")
def reschedule_create(sid: str, body: RequestIn, a: Actor = Depends(actor), db=Depends(get_db)):
    s = candidate_session(sid, a, db, device=False)
    ok, why = reschedule_allowed(db, s)
    if not ok:
        raise HTTPException(409, why)
    for p in body.proposed:
        p = sv.aware(p)
        if p <= now() or p > now() + timedelta(days=30):
            raise HTTPException(422, "proposed_time_out_of_range")
    if not body.proposed and not (body.availability_text or "").strip():
        raise HTTPException(422, "propose_a_time")
    r = RescheduleRequest(session_id=sid, reason=body.reason.strip(),
                          proposed=[{"start": sv.aware(p).isoformat()} for p in body.proposed],
                          availability_text=body.availability_text)
    db.add(r)
    ctx = sv._ctx(s)
    from .. import mail
    subj, text = mail.render("request_received", "en", **ctx, reason=r.reason,
                             proposed=[mail.local_time(sv.aware(p)) for p in body.proposed],
                             availability=r.availability_text or "", case_link=f"{config.PUBLIC_URL}/interviews/{s.case_id}")
    mail.send(config.HR_EMAIL, subj, text)
    sv.mail_candidate(db, s, "request_ack")
    log(db, "reschedule_requested", s.case_id, s.id, actor="candidate")
    db.commit()
    events.publish("reschedule_requested", case_id=s.case_id, session_id=s.id)
    return reschedule_get(sid, a, db)


@router.delete("/{sid}/reschedule-requests/{rid}")
def reschedule_withdraw(sid: str, rid: str, a: Actor = Depends(actor), db=Depends(get_db)):
    s = candidate_session(sid, a, db, device=False)
    r = db.get(RescheduleRequest, rid)
    if not r or r.session_id != sid or r.status != "open":
        raise HTTPException(404, "not_found")
    r.status, r.resolved_at = "withdrawn", now()
    db.commit()
    events.publish("phase_changed", case_id=s.case_id, session_id=s.id)
    return reschedule_get(sid, a, db)
