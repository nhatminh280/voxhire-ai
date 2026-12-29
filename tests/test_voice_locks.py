"""Phase 2 by voice and the one lock order (services.SESSION_LOCK): no row is locked or written while an Orchestrator,
LiveKit or SMTP call runs, the writes lock the session row alone (FOR NO KEY UPDATE) or, for a report, the case row
then the session row, and what another writer committed during a call is kept.

Plain pytest: SQLite in memory, httpx and mail.send replaced, no network. SQLite drops FOR UPDATE, so the locks are
read from the ORM statements (compiled for Postgres) and the writes from the cursor. Run from the repo root:
    python -m pytest -q tests/test_voice_locks.py        (needs backend/requirements.txt + pytest)
"""
import json
import sys
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import config, db as dbmod, orchestrator as orch, services as sv  # noqa: E402
from backend.app.entities import Candidate, Case, PhaseSession  # noqa: E402
from backend.app.routes import candidate, hr, room  # noqa: E402
from backend.app.security import Actor  # noqa: E402

QUESTIONS = [{"id": "q1", "text": "Tell me about yourself.", "tag": "behavioral", "expected": "background"}]


class Resp:
    def __init__(self, body):
        self.status_code, self._b = 200, body
        self.content = json.dumps(body).encode()

    def json(self):
        return self._b


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    dbmod.Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def db_session():
        d = Session()
        try:
            yield d
            d.commit()
        except Exception:
            d.rollback()
            raise
        finally:
            d.close()

    class Env:
        pass

    e = Env()
    e.Session, e.db_session = Session, db_session
    e.trail = []      # ("lock", sql) · ("write", sql) · ("end",) in the order they ran
    e.at_call = []    # per outside call: (what, locks and writes since the last COMMIT / ROLLBACK)
    e.replies = {}
    e.during = None   # run once inside the first outside call (another writer committing meanwhile)

    def ended(*_a):
        e.trail.append(("end",))
    event.listen(engine, "commit", ended)
    event.listen(engine, "rollback", ended)
    event.listen(engine, "before_cursor_execute",
                 lambda conn, cur, stmt, *a: e.trail.append(("write", stmt[:40]))
                 if stmt.lstrip().split()[0] in ("INSERT", "UPDATE", "DELETE") else None)

    def open_tx():
        last = max((i for i, x in enumerate(e.trail) if x[0] == "end"), default=-1)
        return [x for x in e.trail[last + 1:] if x[0] != "end"]

    def outside(what):
        e.at_call.append((what, open_tx()))
        if e.during:
            f, e.during = e.during, None
            f()

    def reply(url):
        for k, r in e.replies.items():
            if k in url:
                return r
        return {}

    def request(method, url, json=None, timeout=None, headers=None):
        outside(f"{method} {url.split('8002', 1)[-1]}")
        return Resp(reply(f"{method} {url}"))

    def post(url, json=None, timeout=None, headers=None):
        outside(url.rsplit("/", 1)[-1])
        return Resp(reply(url))

    def send(to, subject, body, ics=None, method="REQUEST"):
        outside("smtp")
        return "sent"

    monkeypatch.setattr(orch.httpx, "request", request)
    monkeypatch.setattr(orch.httpx, "post", post)
    monkeypatch.setattr(sv.mail, "send", send)
    monkeypatch.setattr(sv, "db_session", db_session)
    monkeypatch.setattr(orch.events, "publish", lambda *a, **k: None)
    monkeypatch.setattr(sv.events, "publish", lambda *a, **k: None)
    monkeypatch.setattr(sv, "schedule_rollup", lambda cid: None)
    for k, v in {"VOICE_SCREENING": True, "ORCHESTRATOR_URL": "http://orchestrator:8002", "ORCH_KEY_BACKEND": "kb",
                 "BACKEND_WEBHOOK_KEY": "wk", "AGENT_NAME": "agent-test", "LIVEKIT_URL": "wss://lk.example",
                 "LIVEKIT_API_KEY": "key", "LIVEKIT_API_SECRET": "secret-0123456789abcdef"}.items():
        monkeypatch.setattr(config, k, v)

    def make(status="in_progress", **orch_state):
        with db_session() as d:
            cand = Candidate(full_name="An")
            d.add(cand)
            d.flush()
            case = Case(candidate_id=cand.id, candidate_name="Nguyen Van An", position="Backend Intern",
                        candidate_email="an@example.test", language="vi")
            d.add(case)
            d.flush()
            s = PhaseSession(case_id=case.id, order=2, type="screening", mode="ai_led", status=status,
                             structure={"screening": {"questions": QUESTIONS}}, consent_at=sv.now(),
                             started_at=sv.now() - timedelta(minutes=5), scheduled_at=sv.now() - timedelta(minutes=6),
                             live={"orch": {"voice": True, **orch_state}} if orch_state else {})
            d.add(s)
            d.flush()
            return s.id

    def session(sid):
        with db_session() as d:
            return d.get(PhaseSession, sid)

    def spied():
        d = Session()

        def seen(st):
            if st.is_select and st.statement._for_update_arg is not None:
                e.trail.append(("lock", str(st.statement.compile(dialect=postgresql.dialect())).rstrip()))
        event.listen(d, "do_orm_execute", seen)
        return d

    e.make, e.session, e.spied = make, session, spied
    return e


def _locks(trail) -> list[str]:
    return [("cases" if "FROM cases" in sql else "sessions") + (" NO KEY UPDATE" if sql.endswith("FOR NO KEY UPDATE")
                                                                else " OTHER")
            for kind, *rest in trail if kind == "lock" for sql in rest]


def _no_lock_or_write_at_any_call(env):
    assert env.at_call, "no outside call ran"
    assert all(open_ == [] for _, open_ in env.at_call), env.at_call


def _another_writer(env, sid):
    def f():
        with env.db_session() as d:
            s = d.get(PhaseSession, sid)
            s.live = {**(s.live or {}), "asked": {"q1": True}}
            s.hr_evaluation = "written meanwhile"
    return f


def _kept(env, sid):
    s = env.session(sid)
    assert s.live["asked"] == {"q1": True} and s.hr_evaluation == "written meanwhile"
    return s


# ─── the voice routes ────────────────────────────────────────────────────────

def test_candidate_token_calls_with_no_lock_and_keeps_a_write_made_meanwhile(env):
    sid = env.make()
    env.replies.update({"POST http://orchestrator:8002/sessions": {"state": "scheduled", "created": True},
                        "ListParticipants": {"participants": []}})
    env.during = _another_writer(env, sid)
    d = env.spied()
    try:
        out = room.livekit_token(sid, Actor(scope="candidate", sub=sid, claims={"v": 1}), db=d)
    finally:
        d.close()
    assert out["token"]
    assert [w for w, _ in env.at_call] == ["POST /sessions", "ListParticipants", "CreateRoom", "ListDispatch",
                                           "CreateDispatch"]
    _no_lock_or_write_at_any_call(env)
    assert set(_locks(env.trail)) == {"sessions NO KEY UPDATE"}
    o = _kept(env, sid).live["orch"]
    assert o["sid"] == f"{sid}.1" and o["created"] is True and o["dispatched_at"] and o["body"]["session_id"] == o["sid"]


def test_failed_create_keeps_the_stored_body_for_the_retry(env, monkeypatch):
    sid = env.make()

    def boom(*a, **k):
        return type("R", (), {"status_code": 500, "content": b"{}", "json": lambda self: {}})()
    monkeypatch.setattr(orch.httpx, "request", boom)
    d = env.spied()
    try:
        with pytest.raises(HTTPException) as e:
            room.livekit_token(sid, Actor(scope="candidate", sub=sid, claims={"v": 1}), db=d)
    finally:
        d.close()
    assert e.value.status_code == 503
    o = env.session(sid).live["orch"]
    assert o["sid"] == f"{sid}.1" and o["body"]["session_id"] == o["sid"] and not o.get("created")


def test_hr_question_calls_with_no_lock(env):
    sid = env.make()
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"orch": {"voice": True, "sid": f"{sid}.1", "state": "in_qa", "created": True}}
    env.replies["/events"] = {"hr_questions": [{"id": "hr1"}]}
    env.during = _another_writer(env, sid)
    d = env.spied()
    try:
        r = room.hr_question(sid, room.HrQuestionIn(text="What about  Kafka?"), Actor(scope="hr", sub="hr-1", claims={}),
                             db=d)
    finally:
        d.close()
    assert r["ok"] and r["id"] == "hr1"
    _no_lock_or_write_at_any_call(env)
    assert set(_locks(env.trail)) == {"sessions NO KEY UPDATE"}
    assert _kept(env, sid).live["orch"]["hr_questions"] == {"hr1": "What about Kafka?"}


def test_precheck_calls_with_no_lock(env):
    sid = env.make()
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"orch": {"voice": True, "sid": f"{sid}.1", "state": "scheduled", "created": True}}
    env.replies.update({"GET http://orchestrator:8002/sessions/": {"state": "precheck"},
                        "/events": {"state": "in_qa", "progress": {"phase": "qa"}}})
    env.during = _another_writer(env, sid)
    d = env.spied()
    try:
        v = candidate.voice_precheck(sid, candidate.PrecheckIn(passed=True), Actor(scope="candidate", sub=sid,
                                                                                    claims={"v": 1}), db=d)
    finally:
        d.close()
    assert v["state"] == "in_qa"
    _no_lock_or_write_at_any_call(env)
    assert set(_locks(env.trail)) == {"sessions NO KEY UPDATE"}
    o = _kept(env, sid).live["orch"]
    assert o["state"] == "in_qa" and o["prechecks"] == 1


@pytest.mark.parametrize("choice", ["continue", "reschedule"])
def test_ai_decision_calls_and_mails_with_no_lock(env, choice):
    sid = env.make()
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"orch": {"voice": True, "sid": f"{sid}.1", "state": "awaiting_hr",
                                                  "created": True, "hr_decision": {"options": [choice]}}}
    env.replies["/events"] = {"state": "in_qa" if choice == "continue" else "scheduled", "hr_decision": None}
    env.replies["ListParticipants"] = {"participants": []}
    env.during = _another_writer(env, sid)
    when = sv.now() + timedelta(days=1) if choice == "reschedule" else None
    d = env.spied()
    try:
        hr.ai_decision(sid, hr.AiDecisionIn(choice=choice, new_scheduled_at=when), Actor(scope="hr", sub="hr-1", claims={}),
                       db=d)
    finally:
        d.close()
    calls = [w for w, _ in env.at_call]
    assert calls[0].startswith("POST /sessions/") and calls[0].endswith("/events")
    assert ("smtp" in calls) == (choice == "reschedule")
    if choice == "continue":
        assert "CreateDispatch" in calls  # the worker is sent again
    _no_lock_or_write_at_any_call(env)
    assert set(_locks(env.trail)) == {"sessions NO KEY UPDATE"}
    s = _kept(env, sid)
    assert s.live["orch"]["hr_decision"] is None
    if choice == "reschedule":
        assert sv.aware(s.scheduled_at) == sv.aware(when) and s.candidate_mail_status == "sent"


def test_ai_reschedule_returns_200_and_mails_the_candidate(env):
    # main's bug: ai_decision sent the reschedule mail without `reason`, which reschedule.*.txt reads under
    # StrictUndefined: jinja2 UndefinedError, so HR got a 500 and no mail status. The template is not stubbed here
    app = FastAPI()
    app.include_router(hr.router)
    app.dependency_overrides[hr.require_hr] = lambda: Actor(scope="hr", sub="hr-1", claims={})

    def get_db():
        d = env.spied()
        try:
            yield d
        finally:
            d.close()
    app.dependency_overrides[hr.get_db] = get_db
    sid = env.make()
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"orch": {"voice": True, "sid": f"{sid}.1", "state": "awaiting_hr",
                                                  "created": True, "hr_decision": {"options": ["reschedule"]}}}
    env.replies["/events"] = {"state": "scheduled", "hr_decision": None}
    when = sv.now() + timedelta(days=1)
    r = TestClient(app, raise_server_exceptions=False).post(f"/api/sessions/{sid}/ai-decision",
                                                            json={"choice": "reschedule",
                                                                  "new_scheduled_at": when.isoformat()})
    assert r.status_code == 200, r.text
    assert "smtp" in [w for w, _ in env.at_call]
    s = env.session(sid)
    assert sv.aware(s.scheduled_at) == sv.aware(when) and s.candidate_mail_status == "sent"


# ─── the webhooks ────────────────────────────────────────────────────────────

def _webhook(env, sid, kind, data, seq=1):
    d = env.spied()
    try:
        return orch.apply_webhook(d, {"event_id": f"{sid}.1:{seq}", "seq": seq, "type": kind, "session_id": f"{sid}.1",
                                      "data": data})
    finally:
        d.close()


REPORT = {"criteria": [], "overall": {"score": 4.0, "score_100": 80}, "verdict": "pass",
          "sections": {"questions": [{"id": "q1", "asked": True, "score": 4.0, "citations": []}]}, "markdown": {}}


def test_report_webhook_fetches_t0_first_then_locks_case_then_session(env):
    sid = env.make(status="evaluating")
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"orch": {"voice": True, "sid": f"{sid}.1", "state": "evaluating"}}
    env.replies["/evidence"] = {"t0": 1000.0}
    assert _webhook(env, sid, "report.ready", {"report": REPORT}) == "applied"
    assert [w for w, _ in env.at_call] == [f"GET /sessions/{sid}.1/evidence"]
    _no_lock_or_write_at_any_call(env)
    assert _locks(env.trail) == ["cases NO KEY UPDATE", "sessions NO KEY UPDATE"]
    s = env.session(sid)
    assert s.status == "done" and s.report["score"] == 80 and s.live["orch"]["t0"] == 1000.0


@pytest.mark.parametrize("kind,data", [("session.progress", {"progress": {"phase": "qa"}}),
                                       ("session.state_changed", {"to": "in_qa"})])
def test_other_webhooks_lock_the_session_row_alone(env, kind, data):
    sid = env.make()
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"orch": {"voice": True, "sid": f"{sid}.1", "state": "precheck"}}
    assert _webhook(env, sid, kind, data) == "applied"
    assert env.at_call == [] and _locks(env.trail) == ["sessions NO KEY UPDATE"]


def test_transcript_webhook_fetches_t0_before_the_lock(env):
    sid = env.make()
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"orch": {"voice": True, "sid": f"{sid}.1", "state": "evaluating"}}
    env.replies["/evidence"] = {"t0": 500.0}
    assert _webhook(env, sid, "session.transcript_ready", {"transcript": [{"speaker": "agent", "text": "Hi",
                                                                           "start_s": 1.0}]}) == "applied"
    _no_lock_or_write_at_any_call(env)
    assert _locks(env.trail) == ["sessions NO KEY UPDATE"] and env.session(sid).live["orch"]["t0"] == 500.0


def test_catch_up_calls_with_no_lock_then_locks_the_session_row(env, monkeypatch):
    sid = env.make(status="evaluating")
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"orch": {"voice": True, "sid": f"{sid}.1", "state": "evaluating", "t0": 10.0}}
    env.replies.update({"/report": REPORT, f"GET http://orchestrator:8002/sessions/{sid}.1": {"state": "completed"}})
    env.during = _another_writer(env, sid)

    @contextmanager
    def spied_session():
        d = env.spied()
        try:
            yield d
            d.commit()
        finally:
            d.close()
    monkeypatch.setattr(dbmod, "db_session", spied_session)  # catch_up imports it when it runs
    orch.catch_up(sid)
    assert [w.split("/")[-1] for w, _ in env.at_call] == [f"{sid}.1", "report"]
    _no_lock_or_write_at_any_call(env)
    assert _locks(env.trail) == ["sessions NO KEY UPDATE"]
    s = _kept(env, sid)
    assert s.status == "done" and s.report["score"] == 80 and s.live["orch"]["state"] == "completed"
