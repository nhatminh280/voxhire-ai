"""Phase 2 AI-led by voice: Orchestrator v2 client, LiveKit worker dispatch, webhook handling, report mapping (#15–#18).

Contract: docs/orchestrator/hop-dong-api-v2.md. Only the `screening` / `ai` session type goes through the Orchestrator; OA and
Phase 3 stay in this backend. State of one phase lives in ``sessions.live["orch"]``:

  voice      bool   chosen on the candidate's first entry (never flips mid-phase)
  sid        str    Orchestrator session id = "<phase id>.<attempt>" (a new attempt after a canceled run is re-invited)
  attempt    int
  body       dict   the exact POST /sessions body (the Orchestrator hashes it: a resend must be identical)
  state      str    the Orchestrator FSM state (scheduled · precheck · in_qa · in_closing · disconnected · awaiting_hr ·
                    evaluating · completed · failed · canceled)
  progress, timer_warning, hr_decision, notices[], answers{qid: answer_recorded}, hr_questions{id: text}
  last_seq   int    highest webhook seq applied (dedup)
  t0         float  the session's time zero (epoch s); transcript / citation start_s are relative to it
  report_v2  dict   the Inspector's report as sent (report.ready / report.updated)

  candidate ──token──▶ ensure_session (POST /sessions) ─▶ CreateRoom + CreateDispatch(agent_name, {session_id}) ─▶ worker
  worker ──candidate_joined──▶ Orchestrator ─webhook─▶ state precheck ─▶ candidate mic check ─▶ precheck_result ─▶ in_qa …
  … evaluating ─▶ transcript_ready ─▶ report.ready ─▶ team report (sessions.report) ─▶ SSE report_ready ─▶ roll-up

Logs carry ids, types and counts only — never candidate words.
"""
import hashlib
import json
import logging
import re
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import httpx
import jwt
from fastapi import HTTPException
from sqlalchemy import delete, select

from . import config, events
from .entities import IntegrityEvent, PhaseSession, TranscriptLine, log, now

logger = logging.getLogger("orchestrator")

CONTRACT_VERSION = "2.0"
TIMEOUT = 8.0
DISPATCH_GAP_S = 20  # no second dispatch while the first worker is still on its way
CLOSING_MINUTES = 3  # the candidate's-questions part after the questions
MAX_FACTS = 20  # HR's closing facts: the Orchestrator contract's ClosingBlock.facts limit
FACT_CHARS = 300  # one fact (salary, location, process…) is a short line
HR_SLOTS = 5  # the worker sends HR-only messages to hr-<sid>-1 … hr-<sid>-5
RUNNING = ("precheck", "in_qa", "in_closing", "disconnected", "awaiting_hr")
ENDED = ("evaluating", "completed", "failed", "canceled")
COMPETENCY_OF_TAG = {"qa": "technical_depth", "behavioral": "communication"}
COLUMNS = ("technical_depth", "domain_knowledge", "problem_solving", "communication", "collaboration")
COLUMN_LABEL = {"technical_depth": "Technical depth", "domain_knowledge": "Domain knowledge",
                "problem_solving": "Problem solving", "communication": "Communication", "collaboration": "Collaboration"}
PASS_THRESHOLD = 3.5  # = 70/100, the team's "pass" line (evaluator._verdict)
CANDIDATE_QUESTIONS_MAX, CANDIDATE_QUESTION_CHARS = 20, 1000  # HR's "candidate's questions" list
# Copy of `_DONE_ASKING` / `_DONE_SHORT` / `is_done_asking` in ai-services `app/orchestrator/fsm/phase2_ai.py` (the backend
# cannot import ai-services): the candidate says they have no (more) questions. KEEP IN SYNC with that file.
_DONE_ASKING = ("không có câu hỏi", "không còn câu hỏi", "hết câu hỏi", "không có thắc mắc",
                "không còn thắc mắc", "no more questions", "no questions", "that's all", "nothing else",
                "don't have any questions", "don't have any more questions", "do not have any questions",
                "do not have any more questions")
# English replies that only mean "done" as the WHOLE utterance ("I'm good at Python, ..." is not one), with an
# optional "no"/"nope" before and "thanks"/"thank you" after: "No, I'm good, thanks." / "That's it, thank you."
_DONE_SHORT_EN = frozenset(
    f"{pre}{core}{post}"
    for pre in ("", "no ", "nope ")
    for core in ("i'm good", "i'm all set", "that's it")
    for post in ("", " thanks", " thank you", " thank you so much", " thanks a lot")
)
_DONE_SHORT = frozenset({"không", "dạ không", "không ạ", "dạ không ạ", "không có", "dạ không có",
                         "dạ không có ạ", "không có ạ", "hết rồi", "dạ hết rồi", "hết rồi ạ", "no",
                         "no thanks", "no thank you", "nope"}) | _DONE_SHORT_EN
CANDIDATE_PROGRESS_KEYS = ("phase", "parts", "deadline")  # what the candidate page may see (contract 4.2)


class OrchError(Exception):
    def __init__(self, status: int, detail):
        super().__init__(f"orchestrator {status}")
        self.status, self.detail = status, detail


# ─── per-phase state ─────────────────────────────────────────────────────────

def state_of(s: PhaseSession) -> dict:
    return dict((getattr(s, "live", None) or {}).get("orch") or {})


def put(s: PhaseSession, **kw) -> dict:
    live = dict(s.live or {})
    o = dict(live.get("orch") or {})
    o.update(kw)
    live["orch"] = o
    s.live = live
    return o


def is_voice(s: PhaseSession) -> bool:
    """This phase runs (or will run) by voice through the Orchestrator."""
    if s.type != "screening" or s.mode != "ai_led":
        return False
    o = (s.live or {}).get("orch") or {}
    if "voice" in o:
        return bool(o["voice"])
    return config.voice_screening() and (s.case.language or "en") in config.voice_screening_languages()


def lock_web_speech(s: PhaseSession):
    """The browser (Web Speech) flow started: this phase never switches to voice."""
    if "voice" not in ((s.live or {}).get("orch") or {}):
        put(s, voice=False)


def phase_id(orch_sid: str) -> str:
    return orch_sid.split(".", 1)[0]


# ─── one Orchestrator writer of a phase at a time, with no row lock across a call ──
# The voice routes, the webhooks and the catch-up of one phase run one at a time under phase_guard (in this process: the
# backend is one process). That is what the session row lock did here before, but an Orchestrator / LiveKit call
# (up to TIMEOUT s each) now runs with NO row lock held: the row locks follow the one order of services.SESSION_LOCK
# and are held for the few ms of each write. Take the guard first, before any row lock.

_GUARDS: dict[str, threading.RLock] = {}
_GUARDS_LOCK = threading.Lock()


@contextmanager
def phase_guard(pid: str):
    with _GUARDS_LOCK:
        g = _GUARDS.setdefault(pid, threading.RLock())
    with g:
        yield


def outside_row_lock(db, s: PhaseSession, fn, keep_on_error: bool = False):
    """``fn(s)``, the Orchestrator / LiveKit calls that change ``live["orch"]``, with no row lock held. The caller holds
    phase_guard and has the session row locked and fresh (services.lock_session(case=False)). This commits
    (releasing it), runs fn on the row as it is in memory (no flush meanwhile), drops that copy, locks the row again
    and writes onto the fresh row the orch keys fn changed: what other writers committed meanwhile (other keys of
    ``live``, other columns) is kept. An OrchError is raised after that, the orch keys kept only with keep_on_error.
    Only those orch keys are written back: any other change fn makes to ``s`` (another ``live`` key, another column) is
    dropped with the copy. Returns fn's result; ``s`` is the fresh, locked row afterwards (same object)."""
    from .services import lock_session
    sid, before = s.id, state_of(s)
    db.commit()
    err, out = None, None
    with db.no_autoflush:
        try:
            out = fn(s)
        except OrchError as e:
            err = e
        after = state_of(s)
    db.rollback()  # the working copy: only the keys fn changed are written, onto the fresh row
    if lock_session(db, sid, case=False) is None:
        raise HTTPException(404, "not_found")
    if err is None or keep_on_error:
        o = state_of(s)
        for k in set(before) | set(after):
            if k not in after:
                o.pop(k, None)
            elif k not in before or before[k] != after[k]:
                o[k] = after[k]
        live = dict(s.live or {})
        live["orch"] = o
        s.live = live
    if err is not None:
        raise err
    return out


# ─── HTTP client ─────────────────────────────────────────────────────────────

def _call(method: str, path: str, body: dict | None = None, timeout: float = TIMEOUT) -> dict:
    try:
        r = httpx.request(method, f"{config.ORCHESTRATOR_URL.rstrip('/')}{path}", json=body, timeout=timeout,
                          headers={"X-Service-Key": config.ORCH_KEY_BACKEND, "X-Contract-Version": CONTRACT_VERSION})
    except httpx.HTTPError as e:
        logger.warning("orchestrator %s %s failed: %s", method, path.split("/")[1], type(e).__name__)
        raise OrchError(0, type(e).__name__) from e
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = None
        logger.warning("orchestrator %s %s: %s", method, path.split("/")[1], r.status_code)
        raise OrchError(r.status_code, detail)
    return r.json() if r.content else {}


def view(orch_sid: str) -> dict:
    return _call("GET", f"/sessions/{orch_sid}")


def send(orch_sid: str, kind: str, event_id: str, **fields) -> dict:
    """One backend event. Returns the SessionView; a state-machine refusal is a 200 with `rejected` (the caller checks)."""
    return _call("POST", f"/sessions/{orch_sid}/events", {"type": kind, "event_id": event_id[:128], **fields})


def unavailable(e: OrchError) -> HTTPException:
    return HTTPException(503, "ai_interviewer_unavailable") if e.status in (0, 401, 403) or e.status >= 500 \
        else HTTPException(409, f"ai_{e.status}")


# ─── the session ─────────────────────────────────────────────────────────────

def _level(position: str) -> str:
    p = (position or "").lower()
    if "intern" in p or "thực tập" in p:
        return "intern"
    if "senior" in p or "lead" in p:
        return "senior"
    if re.search(r"\bmid(dle)?\b", p):
        return "mid"
    return "junior"


def _question(q: dict) -> dict:
    competency = q.get("competency") if q.get("competency") in COLUMNS else COMPETENCY_OF_TAG.get(q.get("tag"), "technical_depth")
    return {"id": str(q["id"])[:64], "text": (q.get("text") or "").strip()[:1000], "competency": competency,
            "probe": (q.get("expected") or "")[:1000], "required": bool(q.get("must_ask")),
            "follow_up": {"enabled": q.get("followup") != "off", "max": 1 if q.get("followup") != "off" else 0}}


def closing_facts(raw) -> list[str]:
    """HR's closing facts as sent and stored: trimmed strings, no blank ones, at most MAX_FACTS of FACT_CHARS each.

    The AI answers the candidate's questions about the company from these only; with none, every
    question is deferred to HR by email.
    """
    if not isinstance(raw, list):
        return []
    out = [str(f).strip()[:FACT_CHARS] for f in raw if isinstance(f, (str, int, float))]
    return [f for f in out if f][:MAX_FACTS]


def session_body(s: PhaseSession, orch_sid: str, scheduled_at: float) -> dict:
    c = s.case
    sc = (s.structure or {}).get("screening") or {}
    qs = [_question(q) for q in sc.get("questions", []) if (q.get("text") or "").strip()][:40]
    if sc.get("followups_max", 3) == 0:
        for q in qs:
            q["follow_up"] = {"enabled": False, "max": 0}
    return {
        "session_id": orch_sid, "application_id": s.case_id, "session_type": "screening", "mode": "ai",
        "language": c.language if c.language in ("vi", "en") else "en", "scheduled_at": round(scheduled_at, 3),
        "duration_minutes": max(1, min(30, int(s.duration_min or 15))),
        "candidate": {"name": c.candidate_name[:200], "cv_text": c.cv_text or ""},
        "job": {"position": c.position[:200], "level": _level(c.position), "jd_text": (c.jd_text or "").strip() or c.position},
        "pass_threshold": PASS_THRESHOLD,
        "screening": {"questions": qs, "closing": {"minutes": CLOSING_MINUTES, "facts": closing_facts(sc.get("closing_facts"))}},
    }


def ensure_session(s: PhaseSession) -> str:
    """The Orchestrator session of this phase, created on first use (idempotent: the stored body is resent as is)."""
    o = state_of(s)
    if o.get("sid") and o.get("state") == "canceled" and s.status == "invited":
        o = put(s, sid=None, body=None, state=None, last_seq=0, report_v2=None, hr_decision=None, progress=None,
                answers={}, hr_questions={}, t0=None, notices=[], candidate_questions=[], closing_end=None)  # re-invited after a canceled run: a fresh attempt
    if o.get("sid") and o.get("created"):
        return o["sid"]
    attempt = int(o.get("attempt") or 0) + (0 if o.get("sid") else 1)
    sid = o.get("sid") or f"{s.id}.{attempt}"
    body = o.get("body") or session_body(s, sid, time.time() + 30)
    o = put(s, voice=True, sid=sid, attempt=attempt, body=body, last_seq=int(o.get("last_seq") or 0))
    v = _call("POST", "/sessions", body)
    put(s, created=True, state=v.get("state", "scheduled"), progress=v.get("progress"))
    logger.info("orchestrator session %s created=%s questions=%d", sid, v.get("created"), len(body["screening"]["questions"]))
    return sid


# ─── LiveKit: rooms, tokens, worker dispatch ─────────────────────────────────

def room_name(orch_sid: str) -> str:
    return f"vx-{orch_sid}"


def _lk_http() -> str:
    u = config.LIVEKIT_URL.rstrip("/")
    return "https://" + u[6:] if u.startswith("wss://") else "http://" + u[5:] if u.startswith("ws://") else u


def _twirp(service: str, method: str, body: dict, room: str) -> dict:
    t = int(time.time())
    tok = jwt.encode({"iss": config.LIVEKIT_API_KEY, "sub": "voxhire-backend", "nbf": t - 10, "exp": t + 600,
                      "video": {"room": room, "roomCreate": True, "roomAdmin": True, "roomList": True}},
                     config.LIVEKIT_API_SECRET, algorithm="HS256")
    r = httpx.post(f"{_lk_http()}/twirp/livekit.{service}/{method}", json=body, timeout=TIMEOUT,
                   headers={"Authorization": f"Bearer {tok}"})
    if r.status_code >= 400:
        raise OrchError(r.status_code, f"livekit {method}")
    return r.json() if r.content else {}


def _agent_in_room(room: str, orch_sid: str) -> bool:
    try:
        ps = _twirp("RoomService", "ListParticipants", {"room": room}, room).get("participants") or []
    except OrchError as e:
        if e.status == 404:
            return False
        raise
    return any(p.get("identity") == f"agent-{orch_sid}" for p in ps)


def dispatch_worker(s: PhaseSession, force: bool = False) -> str:
    """Make sure the voice worker is (or is coming) in the room. → present | recent | dispatched."""
    o = state_of(s)
    sid = o["sid"]
    room = room_name(sid)
    if not force and time.time() - float(o.get("dispatched_at") or 0) < DISPATCH_GAP_S:
        return "recent"
    if _agent_in_room(room, sid):
        return "present"
    _twirp("RoomService", "CreateRoom", {"name": room, "empty_timeout": 600}, room)
    # a dispatch whose worker never came (worker down, job ended) is dropped first: no two workers with one identity
    old = _twirp("AgentDispatchService", "ListDispatch", {"room": room}, room)
    for d in old.get("agentDispatches") or old.get("agent_dispatches") or []:
        if (d.get("agentName") or d.get("agent_name")) == config.AGENT_NAME and d.get("id"):
            _twirp("AgentDispatchService", "DeleteDispatch", {"dispatch_id": d["id"], "room": room}, room)
    lang = (o.get("body") or {}).get("language", "en")
    _twirp("AgentDispatchService", "CreateDispatch", {"room": room, "agent_name": config.AGENT_NAME,
                                                      "metadata": json.dumps({"session_id": sid, "config": {"language": lang}})},
           room)
    put(s, dispatched_at=time.time())
    logger.info("worker dispatched for %s", sid)
    return "dispatched"


def hr_identity(s: PhaseSession) -> str:
    o = state_of(s)
    n = int(o.get("hr_slot") or 0) % HR_SLOTS + 1
    put(s, hr_slot=n)
    return f"hr-{o['sid']}-{n}"


# ─── candidate + HR actions ──────────────────────────────────────────────────

def rejoin_started(s: PhaseSession):
    o = state_of(s)
    if o.get("state") in ("disconnected", "awaiting_hr"):
        try:
            send(o["sid"], "candidate_rejoin_started", f"{o['sid']}:rejoin:{uuid.uuid4().hex[:12]}")
        except OrchError:
            pass  # the worker's candidate_rejoined still brings the session back


def precheck(s: PhaseSession, passed: bool, detail: str = "") -> str:
    """Report the candidate's mic check. → the Orchestrator state ('scheduled' = the worker has not seen the candidate yet)."""
    o = state_of(s)
    v = view(o["sid"])
    state = v.get("state")
    if state == "precheck":
        n = int(o.get("prechecks") or 0) + 1
        put(s, prechecks=n)
        v = send(o["sid"], "precheck_result", f"{o['sid']}:precheck:{n}", passed=passed, consent=s.consent_at is not None,
                 data_use_consent=False, detail=detail[:200])
        state = v.get("state")
    put(s, state=state, progress=v.get("progress") or o.get("progress"))
    return state


def actor(user_id: str = "hr") -> dict:
    return {"kind": "hr", "id": str(user_id)[:128], "name": "HR"}


def add_hr_question(s: PhaseSession, text: str, user_id: str) -> dict:
    o = state_of(s)
    qid = f"hr{len(o.get('hr_questions') or {}) + 1}"
    v = send(o["sid"], "hr_question_added", f"{o['sid']}:hrq:{qid}", id=qid, text=text, phase="qa", actor=actor(user_id))
    if v.get("rejected"):
        return {"ok": False, "rejected": v["rejected"], "hr_questions": v.get("hr_questions", [])}
    put(s, hr_questions={**(o.get("hr_questions") or {}), qid: text})
    return {"ok": True, "id": qid, "hr_questions": v.get("hr_questions", [])}


def hr_decision(s: PhaseSession, choice: str, user_id: str, new_scheduled_at: float | None = None) -> dict:
    o = state_of(s)
    fields = {"choice": choice, "actor": actor(user_id)}
    if new_scheduled_at:
        fields["new_scheduled_at"] = new_scheduled_at
    v = send(o["sid"], "hr_decision", f"{o['sid']}:hrd:{uuid.uuid4().hex[:12]}", **fields)
    if v.get("rejected"):
        return {"ok": False, "rejected": v["rejected"]}
    put(s, state=v.get("state", o.get("state")), hr_decision=v.get("hr_decision"))
    if choice == "continue":
        try:
            dispatch_worker(s, force=True)
        except OrchError:
            logger.warning("re-dispatch after continue failed for %s", o["sid"])
    return {"ok": True, "state": v.get("state")}


def candidate_view(s: PhaseSession) -> dict:
    """What the candidate page may know: the phase status, the AI state and the progress (contract 4.2)."""
    o = state_of(s)
    p = o.get("progress") or {}
    tw = o.get("timer_warning")
    return {"status": s.status, "state": o.get("state"), "progress": {k: p.get(k) for k in CANDIDATE_PROGRESS_KEYS if k in p},
            "timer_warning": tw if tw == "2m_left" else None}


def hr_view(s: PhaseSession) -> dict | None:
    o = state_of(s)
    if not o.get("voice"):
        return None
    return {"session_id": o.get("sid"), "state": o.get("state"), "progress": o.get("progress"),
            "timer_warning": o.get("timer_warning"), "hr_decision": o.get("hr_decision"),
            "notices": (o.get("notices") or [])[-10:], "hr_questions": o.get("hr_questions") or {},
            "has_report": bool(o.get("report_v2")), "dropped_checkpoints": o.get("dropped_checkpoints", 0)}


def candidate_questions(s: PhaseSession) -> list[dict]:
    """What the candidate asked in the closing part, for HR's report: ``t`` is the epoch second (like TranscriptLine.t)."""
    o = state_of(s)
    t0 = float(o.get("t0") or 0)
    return [{"text": q["text"], "t": t0 + float(q["t"])} for q in o.get("candidate_questions") or [] if t0]


# ─── webhooks (contract 5.3) ─────────────────────────────────────────────────

def _resolve_t0(s: PhaseSession) -> float:
    """The session's time zero from the Orchestrator (one GET: call it with no row lock held), else its start."""
    o = state_of(s)
    try:
        t0 = float(_call("GET", f"/sessions/{o['sid']}/evidence").get("t0") or 0) or None
    except OrchError:
        t0 = None
    if t0 is None:
        t0 = (s.started_at.replace(tzinfo=s.started_at.tzinfo or timezone.utc).timestamp() if s.started_at else time.time())
    return t0


def _t0(s: PhaseSession) -> float:
    o = state_of(s)
    if o.get("t0"):
        return float(o["t0"])
    t0 = _resolve_t0(s)
    put(s, t0=t0)
    return t0


def _apply_state(db, s: PhaseSession, data: dict):
    to, reason = data.get("to"), data.get("reason")
    kw = {"state": to, "hr_decision": data.get("hr_decision") if to in ("awaiting_hr", "failed") else None}
    if data.get("progress"):
        kw["progress"] = data["progress"]
    if data.get("from") == "in_closing":
        kw["closing_end"] = reason  # "part_done": a candidate turn ended the closing part; "time_up"/"end_requested": not
    put(s, **kw)
    if to in RUNNING and s.status == "invited":
        s.status, s.started_at = "in_progress", s.started_at or now()
    elif to == "evaluating" and s.status in ("invited", "in_progress"):
        s.status, s.ended_at = "evaluating", now()
    elif to == "canceled" and s.status in ("invited", "in_progress", "evaluating"):
        s.status, s.ended_at = "canceled", s.ended_at or now()
    elif to == "failed" and s.status == "in_progress":
        s.status, s.ended_at = "evaluating", now()  # HR chooses rescore / cancel on the phase panel
    log(db, "ai_state", s.case_id, s.id, actor="ai", to=to, reason=reason)


def _is_done_asking(text: str) -> bool:
    """The candidate says they have no (more) questions (mirror of ai-services `is_done_asking`)."""
    low = " ".join(text.lower().replace("\u2019", "'").replace(",", " ").replace(".", " ").replace("!", " ").split())
    if "?" in low:
        return False
    return low in _DONE_SHORT or any(p in low for p in _DONE_ASKING)


def _apply_transcript(db, s: PhaseSession, data: dict):
    t0 = _t0(s)
    db.execute(delete(TranscriptLine).where(TranscriptLine.session_id == s.id))
    questions = []  # what the candidate asked in the closing part: HR answers by email (kept in live["orch"], no column)
    turns = data.get("transcript") or []
    closing_end = state_of(s).get("closing_end")
    is_closing = lambda t, who: t.get("speaker") == who and t.get("section") == "closing"  # noqa: E731
    last_agent_closing = max((i for i, t in enumerate(turns) if is_closing(t, "agent")), default=-1)
    last_candidate_closing = max((i for i, t in enumerate(turns) if is_closing(t, "candidate")), default=-1)
    for i, turn in enumerate(turns):
        sp = turn.get("speaker")
        start = turn.get("start_s") if turn.get("start_s") is not None else turn.get("end_s") or 0
        db.add(TranscriptLine(session_id=s.id, speaker="AI interviewer" if sp == "agent" else s.case.candidate_name if
                              sp == "candidate" else (turn.get("name") or "Interviewer"),
                              role="ai" if sp == "agent" else "candidate" if sp == "candidate" else "interviewer",
                              text=(turn.get("text") or "")[:4000], t=t0 + float(start)))
        asked = (turn.get("text") or "").strip()[:CANDIDATE_QUESTION_CHARS]
        if not (is_closing(turn, "candidate") and asked and len(questions) < CANDIDATE_QUESTIONS_MAX):
            continue
        if i < last_agent_closing:
            keep = True  # an agent closing line answered it
        elif closing_end == "part_done":
            keep = i != last_candidate_closing  # the turn that ended the part is the "I'm done" signal, whatever its words
        elif closing_end is None:
            keep = not _is_done_asking(asked)  # no state_changed seen: fall back to the phrase list
        else:
            keep = True  # cut off by time or HR: a question nobody answered
        if keep:
            questions.append({"text": asked, "t": float(start)})  # seconds since t0
    put(s, transcript_source=data.get("transcript_source"), candidate_questions=questions)


def _apply_checkpoint(db, s: PhaseSession, cp: dict):
    """#18 / #28. One integrity row per checkpoint id (a resent webhook updates it, never adds one). A phase that is not
    proctored (a Phase 2 with P2_PROCTORING off, profile off, or a consent from before the change) drops its marks and
    counts them; in a proctored Phase 2 the other-voice mark and the look-aways are listed, never counted."""
    from .services import counted_kind, proctored
    if not proctored(s):
        put(s, dropped_checkpoints=int(state_of(s).get("dropped_checkpoints") or 0) + 1)
        return
    cid = str(cp.get("checkpoint_id") or "")
    if not cid or cp.get("start_ts") is None:
        return
    ep = "orch:" + hashlib.sha256(cid.encode()).hexdigest()[:40]
    e = db.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == s.id, IntegrityEvent.episode_id == ep)).first()
    kind = str(cp.get("kind") or "unknown")[:32]
    if e is None:
        from .routes.room import SEVERITY  # late: routes import this module
        e = IntegrityEvent(session_id=s.id, episode_id=ep, kind=kind,
                           severity=SEVERITY.get(kind, "high") if s.type == "screening" else "high",
                           started_at=datetime.fromtimestamp(float(cp["start_ts"]), tz=timezone.utc))
        db.add(e)
    if cp.get("end_ts") is not None:
        e.ended_at = datetime.fromtimestamp(float(cp["end_ts"]), tz=timezone.utc)
    e.counted = not cp.get("superseded_by") and counted_kind(s, e.kind)
    e.details = {**(e.details or {}), "source": "orchestrator", "checkpoint_id": cid, "note": cp.get("note"),
                 "n_signals": cp.get("n_signals"), "superseded_by": cp.get("superseded_by")}


def _notice(s: PhaseSession, kind: str, message: str | None, ts: float | None):
    o = state_of(s)
    put(s, notices=((o.get("notices") or []) + [{"kind": kind, "message": message, "ts": ts}])[-20:])


REPORT_KINDS = ("report.ready", "report.updated")
T0_KINDS = REPORT_KINDS + ("session.transcript_ready",)  # they need the session's t0


def apply_webhook(db, env: dict) -> str:
    """Apply one webhook. → applied | duplicate | unknown | stale. phase_guard and the row lock serialise the webhooks
    of a phase. Row locks (services.SESSION_LOCK): the session row alone, or for a report (it writes cases.changed_at)
    the case row then the session row; the t0 GET runs before them."""
    osid = str(env.get("session_id") or "")
    if not osid:
        return "unknown"
    with phase_guard(phase_id(osid)):
        return _apply_webhook(db, env, osid)


def _apply_webhook(db, env: dict, osid: str) -> str:
    from . import services
    from .services import lock_session
    pid = phase_id(osid)
    check = False
    kind, data = env.get("type"), env.get("data") or {}
    t0 = None
    if kind in T0_KINDS:  # a plain read, then the Orchestrator call with no row lock held
        s0 = db.get(PhaseSession, pid)
        o0 = state_of(s0) if s0 is not None else {}
        if o0.get("sid") == osid and not o0.get("t0"):
            t0 = _resolve_t0(s0)
    s = lock_session(db, pid, case=kind in REPORT_KINDS)
    if s is None:
        return "unknown"
    o = state_of(s)
    if o.get("sid") != osid:
        return "stale"  # an older attempt
    seq = int(env.get("seq") or 0)
    last = int(o.get("last_seq") or 0)
    if seq and seq <= last:
        return "duplicate"
    if t0 is not None and not o.get("t0"):
        o = put(s, t0=t0)  # _t0 below finds it: no call under the lock (only phase_guard writers change orch)
    gap = bool(seq and seq > last + 1)
    if kind == "session.state_changed":
        _apply_state(db, s, data)
    elif kind == "session.progress":
        put(s, progress=data.get("progress"), timer_warning=data.get("timer_warning"))
    elif kind == "session.answer_recorded":
        qid = str(data.get("question_id") or "")
        put(s, answers={**(o.get("answers") or {}), qid: data})
    elif kind == "session.transcript_ready":
        _apply_transcript(db, s, data)
    elif kind in ("report.ready", "report.updated"):
        put(s, report_v2=data.get("report"), report_cause=data.get("cause"))
        _t0(s)
        s.report = team_report(s)
        check = services.voice_report_integrity(db, s)  # a proctored phase: integrity part, server check flagged
        if s.status in ("in_progress", "evaluating"):
            s.status, s.ended_at = "done", s.ended_at or now()
        s.case.changed_at = now()
    elif kind == "session.checkpoint":
        _apply_checkpoint(db, s, data.get("checkpoint") or {})
    elif kind == "session.notice":
        _notice(s, data.get("kind") or "notice", data.get("message"), env.get("ts"))
    elif kind == "session.hr_reminder":
        _notice(s, "hr_reminder", f"Waiting for HR for {data.get('hours')} h", env.get("ts"))
    put(s, last_seq=seq or last)
    case_id, sid = s.case_id, s.id
    db.commit()
    logger.info("webhook %s seq=%s for %s", kind, seq, osid)
    try:  # applied and committed: a failing side effect must not make the Orchestrator resend (it would be a duplicate)
        if kind in ("report.ready", "report.updated"):
            events.publish("report_ready", case_id=case_id, session_id=sid)
            if check:  # after the report is out, as run_post_session does
                services.start_server_proctor(sid)
            services.schedule_rollup(case_id)
        elif kind in ("session.notice", "session.hr_reminder"):
            events.publish("ai_notice", case_id=case_id, session_id=sid, notice=data.get("kind") or "hr_reminder")
        else:
            events.publish("phase_changed", case_id=case_id, session_id=sid)
    except Exception:  # noqa: BLE001
        logger.exception("webhook side effect failed for %s", osid)
    if gap and kind not in ("report.ready", "report.updated"):
        threading.Thread(target=catch_up, args=(sid,), daemon=True).start()
    return "applied"


def catch_up(sid: str):
    """A seq gap: pull the state and the latest report (contract 5.3). The calls run under phase_guard with no row lock;
    the write locks the session row alone (no case column is written here)."""
    from . import services
    from .db import db_session
    from .services import lock_session
    check = False
    try:
        with phase_guard(sid), db_session() as db:
            s = db.get(PhaseSession, sid)  # plain read
            o = state_of(s)
            v = view(o["sid"])
            try:
                rep = _call("GET", f"/sessions/{o['sid']}/report")
            except OrchError:
                rep = None
            t0 = _resolve_t0(s) if rep and not o.get("t0") else None
            s = lock_session(db, sid, case=False)
            put(s, state=v.get("state"), progress=v.get("progress"), hr_decision=v.get("hr_decision"))
            if rep:
                put(s, report_v2=rep)
                if t0 is not None and not state_of(s).get("t0"):
                    put(s, t0=t0)
                _t0(s)
                s.report = team_report(s)
                check = services.voice_report_integrity(db, s)
                if s.status in ("in_progress", "evaluating"):
                    s.status, s.ended_at = "done", s.ended_at or now()
        events.publish("phase_changed", case_id=s.case_id, session_id=sid)
        if check:
            services.start_server_proctor(sid)
    except Exception:  # noqa: BLE001
        logger.exception("catch-up failed for %s", sid)


# ─── report v2 → the team's report shape (#17) ───────────────────────────────

def _half(score_5) -> int | None:
    return None if score_5 is None else min(10, max(0, round(float(score_5) * 2)))


def _cites(cites, t0: float) -> list[dict]:
    out = []
    for c in cites or []:
        if c.get("quote"):
            st = c.get("start_s")
            out.append({"text": c["quote"], "t": t0 + float(st) if st is not None else None})
    return out


def _summary(md: str) -> str:
    """The first plain paragraph of the AI's markdown (its head carries the score / verdict lines, shown elsewhere)."""
    for para in re.split(r"\n\s*\n", md or ""):
        p = para.strip()
        if p and not p.startswith(("#", "|", "-", "*", ">")) and len(p) > 40:
            return re.sub(r"[*_`]", "", p)[:600]
    return ""


def team_report(s: PhaseSession) -> dict:
    from .evaluator import _verdict
    o = state_of(s)
    rep = o.get("report_v2") or {}
    t0 = float(o.get("t0") or 0)
    lang = s.case.language if s.case.language in ("vi", "en") else "en"
    rows = {str(r.get("id")): r for r in (rep.get("sections") or {}).get("questions") or []}
    planned = ((s.structure or {}).get("screening") or {}).get("questions", [])
    live_qs = o.get("hr_questions") or {}
    items = []
    for q in planned + [{"id": k, "text": v, "tag": "hr_live"} for k, v in live_qs.items()]:
        r = rows.get(str(q["id"]))
        label = (q.get("text") or "")[:90]
        if not r or not r.get("asked"):
            items.append({"label": label, "tag": q.get("tag"), "score": None, "asked": False, "comment": "Not asked",
                          "evidence": []})
            continue
        items.append({"label": label, "tag": q.get("tag"), "asked": True, "score": _half(r.get("score")),
                      "comment": r.get("rationale") or ("Not scored by the Inspector" if r.get("score") is None else ""),
                      "evidence": _cites(r.get("citations"), t0), "expected_covered": [], "expected_missed": [],
                      "followups": [{"question": f.get("text", ""), "answer": ""} for f in r.get("follow_ups") or []]})
    criteria = []
    for c in rep.get("criteria") or []:
        criteria.append({"key": c.get("key"), "label": COLUMN_LABEL.get(c.get("key"), c.get("key")), "score": c.get("score"),
                         "score_100": c.get("score_100"), "max": c.get("max", 5), "weight": c.get("weight"),
                         "assessed": bool(c.get("assessed")), "rationale": c.get("rationale") or "",
                         "evidence": _cites(c.get("citations"), t0)})
    overall = rep.get("overall") or {}
    score = overall.get("score_100")
    shown = [c for c in criteria if c["assessed"]]
    strengths = [f"Strong {c['label'].lower()} ({c['score']:.1f}/5)" for c in shown if (c["score"] or 0) >= 4]
    concerns = [f"Weak {c['label'].lower()} ({c['score']:.1f}/5)" for c in shown if (c["score"] or 0) <= 2]
    md = rep.get("markdown") or {}
    summary = _summary(md.get(lang) or md.get("en") or "") or \
        (f"Overall {overall.get('score', 0):.1f}/5 across {len(shown)} criteria." if overall else "No grade.")
    return {"version": 2, "session_type": "screening", "mode": s.mode, "source": "inspector", "items": items,
            "criteria": criteria, "overall_5": overall.get("score"), "score": score, "overall_score": score,
            "max_score": 100, "competencies": {c["key"]: (_half(c["score"]) if c["assessed"] else None) for c in criteria},
            "strengths": strengths, "concerns": concerns, "summary": summary, "verdict_hint": _verdict(score),
            "ai_verdict": rep.get("verdict"), "pass_threshold": rep.get("pass_threshold"), "markdown": md,
            "transcript_source": rep.get("transcript_source"), "complete": rep.get("complete"),
            # a proctored phase gets its integrity part from the stored events (services.voice_report_integrity)
            "grader": rep.get("grader"), "integrity": None, "integrity_note": "Not proctored.",
            "generated_at": datetime.now(timezone.utc).isoformat()}
