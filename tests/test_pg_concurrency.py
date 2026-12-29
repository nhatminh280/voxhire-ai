"""Row locks on a REAL Postgres (opt-in): HR reviews, the post-session grading, the server check's store step and finish
write the same case / session / event rows from different threads. Each test runs two of them on two real connections,
holds one at the point where a wrong lock order deadlocks, and checks that none fails and nothing is lost.

The one lock order (services.SESSION_LOCK): the case row, then the session row, then event rows.

Skipped unless VOXHIRE_PG_TEST_URL names a THROWAWAY database: every table is dropped and created again. Never point it
at the stack's database: the module refuses to run unless the database is named `voxhire_pgtest` (TEST_DB), which only
the throwaway container below creates. By hand, from the repo root:
    docker run --rm -d --name voxhire-pgtest -e POSTGRES_PASSWORD=pgtest -e POSTGRES_DB=voxhire_pgtest \\
        -p 127.0.0.1:55440:5432 postgres:16-alpine
    VOXHIRE_PG_TEST_URL=postgresql+psycopg://postgres:pgtest@127.0.0.1:55440/voxhire_pgtest \\
        python -m pytest -q tests/test_pg_concurrency.py              (needs backend/requirements.txt + pytest)
    docker stop voxhire-pgtest
or `scripts/ci-local.sh --only backend-pg`, which starts and stops its own container.
"""
import logging
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, make_url, select, text
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import config, db as dbmod, evaluator, runner, security, services as sv  # noqa: E402
from backend.app.entities import Activity, Candidate, Case, IntegrityEvent, Participant, PhaseSession  # noqa: E402
from backend.app.routes import candidate, hr  # noqa: E402

PG_URL = os.environ.get("VOXHIRE_PG_TEST_URL", "")
TEST_DB = "voxhire_pgtest"  # the throwaway container's database (POSTGRES_DB); any other name is refused
pytestmark = pytest.mark.skipif(not PG_URL, reason="VOXHIRE_PG_TEST_URL not set (a throwaway Postgres)")

T0 = datetime(2026, 11, 20, 9, 0, 0, tzinfo=timezone.utc)
T0S = T0.timestamp()
HOLD_S = 5.0  # how long a held transaction waits for the other one to block before it goes on anyway


@pytest.fixture(scope="module")
def engine():
    if make_url(PG_URL).database != TEST_DB:  # drop_all below: never on a database that is not the throwaway one
        pytest.exit(f"VOXHIRE_PG_TEST_URL must name the throwaway database {TEST_DB!r}; refusing to drop its tables",
                    returncode=2)
    eng = create_engine(PG_URL, pool_size=10, max_overflow=10)
    assert eng.dialect.name == "postgresql"
    dbmod.Base.metadata.drop_all(eng)
    dbmod.Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


class Errors(logging.Handler):
    """The jobs swallow their exceptions (they log them): collect what they log at WARNING and above."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.seen: list[str] = []

    def emit(self, rec):
        exc = rec.exc_info[1] if rec.exc_info else None
        orig = getattr(exc, "orig", None)
        self.seen.append(rec.getMessage() + (f" [{type(orig).__name__}]" if orig is not None else ""))


class Run:
    """A function in its own thread (its name tells the hooks below who is calling): ok / error, and how long it took."""

    def __init__(self, name, fn, *args):
        self.name, self.result, self.elapsed = name, None, None
        self.t = threading.Thread(target=self._go, args=(fn, args), name=name, daemon=True)
        self.t.start()

    def _go(self, fn, args):
        t = time.monotonic()
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001
            orig = getattr(e, "orig", None)
            self.result = f"error {type(orig or e).__name__}"
        else:
            self.result = "ok"
        self.elapsed = time.monotonic() - t

    def join(self):
        self.t.join(30)
        assert not self.t.is_alive(), f"{self.name} hangs"
        return self.result


@pytest.fixture
def pg(engine, monkeypatch):
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(dbmod, "SessionLocal", Session)  # services.db_session opens its sessions from here
    monkeypatch.setattr(config, "AI_SERVICES_URL", "http://ai-services:8001")
    monkeypatch.setattr(config, "AI_BRIDGE_KEY", "k-test")
    monkeypatch.setattr(sv.events, "publish", lambda kind, **kw: None)
    monkeypatch.setattr(sv, "schedule_rollup", lambda cid: None)
    started: list[str] = []
    monkeypatch.setattr(sv, "start_server_proctor", lambda sid: started.append(sid))
    monkeypatch.setattr(sv, "start_post_session", lambda sid, wait_s=0: None)
    errors = Errors()
    logging.getLogger("services").addHandler(errors)

    class Pg:
        pass

    p = Pg()
    p.S, p.engine, p.errors, p.started = Session, engine, errors, started

    def make(live=None, status="done", report=True, oa_state=None):
        """An OA phase with a browser multiple_faces b (200-204 s) and a server srv:m (203-260 s) stored as its
        duplicate, as the check leaves them. Returns (session id, b id, srv:m id)."""
        with dbmod.db_session() as d:
            cand = Candidate(full_name="Lan")
            d.add(cand)
            d.flush()
            case = Case(candidate_id=cand.id, candidate_name="Lan", position="Dev")
            d.add(case)
            d.flush()
            s = PhaseSession(case_id=case.id, order=1, type="oa", mode="proctored", status=status,
                             structure={"proctoring": "standard", "ai_assist": True}, started_at=T0,
                             ended_at=T0 + timedelta(seconds=300), consent_at=T0, live=live or {}, oa_state=oa_state,
                             report={"version": 2, "score": 1.0, "summary": "old", "integrity": {"total": 0},
                                     "integrity_note": "x"} if report else None)
            d.add(s)
            d.flush()
            b = IntegrityEvent(session_id=s.id, episode_id="b", kind="multiple_faces", severity="high",
                               started_at=T0 + timedelta(seconds=200), ended_at=T0 + timedelta(seconds=204), details={})
            d.add(b)
            d.flush()
            m = IntegrityEvent(session_id=s.id, episode_id="srv:m", kind="multiple_faces", severity="high",
                               counted=False, started_at=T0 + timedelta(seconds=203),
                               ended_at=T0 + timedelta(seconds=260),
                               details={"source": "server", "confidence": 0.9, "server_counted": True,
                                        "duplicate_of": b.id})
            d.add(m)
            d.flush()
            return s.id, b.id, m.id

    def blocked() -> int:
        """Backends of this database waiting for a row lock now."""
        with engine.connect() as c:
            return c.execute(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                  "AND wait_event_type = 'Lock'")).scalar()

    def wait_blocked(n=1, timeout=HOLD_S) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if blocked() >= n:
                return True
            time.sleep(0.02)
        return False

    def review(sid, eid, status="dismissed"):
        d = Session()
        try:
            hr.review_event(sid, eid, hr.ReviewIn(review_status=status), db=d)
        finally:
            d.close()

    def session(sid):
        with dbmod.db_session() as d:
            return d.get(PhaseSession, sid)

    def events(sid):
        with dbmod.db_session() as d:
            return {e.episode_id: e for e in d.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid))}

    def fresh_block(sid, server_checking, not_checked=()):
        """The integrity block of the rows as stored now: what a report must say after every writer is done."""
        evs = [sv.event_dict(e) for e in events(sid).values()]
        return evaluator.integrity_block(evs, server_checking=server_checking, not_checked=not_checked)[0]

    p.make, p.blocked, p.wait_blocked, p.review, p.session, p.events, p.fresh_block = (
        make, blocked, wait_blocked, review, session, events, fresh_block)
    yield p
    logging.getLogger("services").removeHandler(errors)


def regraded(ctx: dict, score=4.5) -> dict:
    """A report as evaluator.evaluate builds it: its integrity part from the events read before the LLM call."""
    block, note = evaluator.integrity_block(ctx["events"], ctx["server_checking"], ctx["server_not_checked"])
    return {"version": 2, "session_type": ctx["type"], "mode": ctx["mode"], "source": "ai", "score": score,
            "overall_score": score, "summary": "re-graded", "items": [], "strengths": [], "concerns": [],
            "integrity": block, "integrity_note": note}


def hold_in(monkeypatch, name: str, thread: str, until):
    """Replace services.<name> so that, called from `thread`, it first calls `until()` (it holds its transaction there)."""
    real = getattr(sv, name)

    def held(*a, **k):
        if threading.current_thread().name == thread:
            until()
        return real(*a, **k)
    monkeypatch.setattr(sv, name, held)


DONE_CHECK = {"server_proctor": {"at": "x", "not_checked": [], "video_s": 300.0, "analyzed_s": 300.0}}


# ─── I-1: a review against the writers that write both the case row and the session row ─────────────────────────────

def test_review_while_a_regrade_commits(pg, monkeypatch):
    # the re-grade's LLM call ends while a review holds its locks: the re-grade's write waits for the review (one order),
    # and its report carries the review (M-2), not the events it read before the LLM call
    sid, b, m = pg.make(live=dict(DONE_CHECK))
    in_llm, review_holds = threading.Event(), threading.Event()

    def evaluate(ctx):
        in_llm.set()
        assert review_holds.wait(10)
        return regraded(ctx)
    monkeypatch.setattr(evaluator, "evaluate", evaluate)
    hold_in(monkeypatch, "recheck_server_duplicates", "review", lambda: (review_holds.set(), pg.wait_blocked()))
    g = Run("grading", sv.run_post_session, sid)
    assert in_llm.wait(10)
    r = Run("review", pg.review, sid, b)
    assert (r.join(), g.join(), pg.errors.seen) == ("ok", "ok", [])
    s = pg.session(sid)
    assert (s.report["score"], s.report["summary"]) == (4.5, "re-graded")  # the new grade is kept
    assert pg.events(sid)["b"].review_status == "dismissed"  # and so is the review
    assert s.report["integrity"] == pg.fresh_block(sid, server_checking=False)


def _evaluation_put(pg, sid):
    d = pg.S()
    try:
        hr.evaluation(sid, hr.EvaluationIn(text="good work", decision="pass"), db=d)
    finally:
        d.close()


def _oa_submit(pg, sid):
    d = pg.S()
    try:
        sv.oa_submit(d, d.get(PhaseSession, sid), auto=True)
    finally:
        d.close()


OA_RUNNING = {"snapshot": {"quiz": [], "coding": [], "languages": ["python"], "weights": {"quiz": 40, "coding": 60}},
              "deadline": T0.isoformat()}


@pytest.mark.parametrize("writer", ["evaluation_put", "oa_submit"])
def test_writer_of_case_and_session_while_a_review_holds_its_locks(pg, monkeypatch, writer):
    # HR saves a decision (or the OA is submitted) while a review of the same phase is in flight
    oa = writer == "oa_submit"
    sid, b, m = pg.make(status="in_progress" if oa else "done", report=not oa, oa_state=dict(OA_RUNNING) if oa else None)
    review_holds, go = threading.Event(), threading.Event()
    hold_in(monkeypatch, "recheck_server_duplicates", "review", lambda: (review_holds.set(), go.wait(10)))
    r = Run("review", pg.review, sid, b)
    assert review_holds.wait(10)
    w = Run(writer, _evaluation_put if not oa else _oa_submit, pg, sid)
    assert pg.wait_blocked()  # the writer waits for the review
    go.set()
    assert (r.join(), w.join(), pg.errors.seen) == ("ok", "ok", [])
    s = pg.session(sid)
    assert pg.events(sid)["b"].review_status == "dismissed"
    if oa:
        assert s.status == "evaluating" and s.oa_state["submitted_at"] and s.oa_state["result"]["score"] == 0
    else:
        assert (s.hr_decision, s.hr_evaluation) == ("pass", "good work")


# ─── a review against the check's finish (both lock first: one waits for the other) ─────────────────────────────────

@pytest.mark.parametrize("first", ["review", "finish"])
def test_review_and_finish_run_one_after_the_other(pg, monkeypatch, first):
    sid, b, m = pg.make(live={"server_checking": True, "server_checking_since": 1.0})
    holds, go = threading.Event(), threading.Event()
    hold_in(monkeypatch, "recheck_server_duplicates", first, lambda: (holds.set(), go.wait(10)))
    runs = {"review": lambda: Run("review", pg.review, sid, b),
            "finish": lambda: Run("finish", sv._server_proctor_finish, sid, ["server_voice"], {"video_s": 300.0})}
    a = runs[first]()
    assert holds.wait(10)
    z = runs["finish" if first == "review" else "review"]()
    assert pg.wait_blocked()
    go.set()
    assert (a.join(), z.join(), pg.errors.seen) == ("ok", "ok", [])
    s = pg.session(sid)
    assert s.live["server_checking"] is False and s.live["server_proctor"]["not_checked"] == ["server_voice"]
    ev = pg.events(sid)
    assert ev["b"].review_status == "dismissed" and ev["srv:m"].counted is True  # b dismissed: srv:m counts
    assert s.report["integrity"] == pg.fresh_block(sid, server_checking=False, not_checked=["server_voice"])


# ─── I-1 and M-2: a re-grade against the check's finish ─────────────────────────────────────────────────────────────

def test_regrade_commit_while_the_finish_holds_its_locks(pg, monkeypatch):
    # HR clicks "re-evaluate" while the check runs; the re-grade's write lands while the finish holds its locks
    sid, b, m = pg.make(live={"server_checking": True, "server_checking_since": 1.0})
    finish_holds = threading.Event()
    monkeypatch.setattr(evaluator, "evaluate", regraded)
    hold_in(monkeypatch, "recheck_server_duplicates", "finish", lambda: (finish_holds.set(), pg.wait_blocked()))
    f = Run("finish", sv._server_proctor_finish, sid, ["server_voice"], {})
    assert finish_holds.wait(10)
    g = Run("grading", sv.run_post_session, sid)
    assert (f.join(), g.join(), pg.errors.seen) == ("ok", "ok", [])
    s = pg.session(sid)
    assert s.report["score"] == 4.5 and s.live["server_checking"] is False
    assert s.report["integrity"] == pg.fresh_block(sid, server_checking=False, not_checked=["server_voice"])
    assert pg.started == []  # the check was already running: a re-grade never starts a second one


def test_finish_during_the_regrades_llm_call_is_in_the_new_report(pg, monkeypatch):
    # M-2: the finish commits during the re-grade's LLM call; the new report must not say "Checking video..." for good
    sid, b, m = pg.make(live={"server_checking": True, "server_checking_since": 1.0})
    in_llm, finished = threading.Event(), threading.Event()

    def evaluate(ctx):
        in_llm.set()
        assert finished.wait(10)
        return regraded(ctx)
    monkeypatch.setattr(evaluator, "evaluate", evaluate)
    g = Run("grading", sv.run_post_session, sid)
    assert in_llm.wait(10)
    f = Run("finish", sv._server_proctor_finish, sid, ["server_voice"], {})
    assert f.join() == "ok"
    finished.set()
    assert (g.join(), pg.errors.seen) == ("ok", [])
    integ = pg.session(sid).report["integrity"]
    assert integ["server_checking"] is False and integ["not_checked"] == ["server_voice"]


# ─── I-2: the store step of a re-run against a review ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("review", ["patch", "bulk"])
def test_store_of_a_rerun_while_a_review_dismisses_the_browser_twin(pg, monkeypatch, review):
    # a late part re-runs the check: the server rows exist; the store has updated srv:m when HR dismisses b (one row,
    # or every multiple_faces row of the phase at once: the bulk review)
    sid, b, m = pg.make(live=dict(DONE_CHECK))
    data = {"new_events": [
        {"kind": "multiple_faces", "start_ts": T0S + 203, "end_ts": T0S + 260, "confidence": 0.8, "counted": True,
         "details": {}, "thumb_ts": [], "episode_id": "srv:m"},
        {"kind": "phone_detected", "start_ts": T0S + 100, "end_ts": T0S + 110, "confidence": 0.9, "counted": True,
         "details": {}, "thumb_ts": [], "episode_id": "srv:n"}],
        "checks": [{"event_id": b, "server_check": "seen", "confidence": 0.7}],
        "coverage": {"video_s": 300.0, "analyzed_s": 300.0, "not_checked": []}}
    calls, store_holds = [], threading.Event()
    real = sv._upsert_server_event

    def upsert(*a, **k):
        calls.append(1)
        if len(calls) == 2:  # srv:m is written (flushed): wait until the review blocks
            store_holds.set()
            pg.wait_blocked()
        return real(*a, **k)
    monkeypatch.setattr(sv, "_upsert_server_event", upsert)
    st = Run("store", sv._store_server_result, sid, data)
    assert store_holds.wait(10)
    r = Run("review", pg.review, sid, b) if review == "patch" else Run("review", _bulk_review, pg, sid)
    assert (st.join(), r.join(), pg.errors.seen) == ("ok", "ok", [])
    ev = pg.events(sid)
    assert ev["b"].review_status == "dismissed" and ev["b"].details["server_check"] == "seen"
    assert ev["srv:m"].counted is True and "duplicate_of" not in ev["srv:m"].details  # b dismissed: srv:m counts
    assert ev["srv:m"].review_status == ("dismissed" if review == "bulk" else "unreviewed")
    assert "srv:n" in ev


def _bulk_review(pg, sid):
    d = pg.S()
    try:
        hr.bulk_review(sid, hr.BulkReviewIn(kind="multiple_faces", review_status="dismissed"), db=d)
    finally:
        d.close()


# ─── M-1: a review during a slow first grading ──────────────────────────────────────────────────────────────────────

def test_review_during_a_slow_first_grading_does_not_wait(pg, monkeypatch):
    sid, b, m = pg.make(status="evaluating", report=False)
    in_llm, reviewed, seen = threading.Event(), threading.Event(), {}
    llm_s = 4.0

    def evaluate(ctx):
        in_llm.set()
        with dbmod.db_session() as d:  # another connection: the "checking" flag is committed before the LLM call
            seen["checking"] = (d.get(PhaseSession, sid).live or {}).get("server_checking")
        reviewed.wait(llm_s)
        return regraded(ctx, score=3.5)
    monkeypatch.setattr(evaluator, "evaluate", evaluate)
    g = Run("grading", sv.run_post_session, sid)
    assert in_llm.wait(10)
    r = Run("review", pg.review, sid, b)
    assert r.join() == "ok"
    reviewed.set()
    assert (g.join(), pg.errors.seen) == ("ok", [])
    assert seen["checking"] is True
    assert r.elapsed < llm_s / 2, f"the review waited {r.elapsed:.1f} s for the grading"
    s = pg.session(sid)
    assert s.status == "done" and s.report["score"] == 3.5 and s.live["server_checking"] is True
    assert pg.started == [sid]
    assert s.report["integrity"] == pg.fresh_block(sid, server_checking=True)  # the review is in the first report
    sv._server_proctor_finish(sid, [], {})  # the check ends: the flag and the block are cleared
    s = pg.session(sid)
    assert s.live["server_checking"] is False and s.report["integrity"]["server_checking"] is False


# ─── event INSERTs never wait ───────────────────────────────────────────────────────────────────────────────────────

def test_event_insert_never_waits_for_the_locks(pg):
    sid, b, m = pg.make(live=dict(DONE_CHECK))
    holder = pg.S()
    try:
        assert sv.lock_session(holder, sid) is not None  # what every review / finish / grading write holds
        holder.get(IntegrityEvent, b).review_status = "confirmed"
        holder.flush()  # and an event row
        d = pg.S()
        try:
            d.execute(text("SET LOCAL lock_timeout = '1s'"))
            t = time.monotonic()
            d.add(IntegrityEvent(session_id=sid, episode_id="new", kind="gaze_away", severity="low",
                                 started_at=T0 + timedelta(seconds=10), details={}))
            d.commit()
            assert time.monotonic() - t < 0.5
        finally:
            d.close()
        holder.commit()
    finally:
        holder.close()
    assert "new" in pg.events(sid)


# ─── the OA state: a Run against a submit, two submits at once ──────────────────────────────────────────────────────

def oa_live() -> dict:
    """An OA in progress as `oa/start` leaves it (one quiz question, one coding task, deadline in an hour)."""
    return {"snapshot": {"quiz": [{"ref": "q1", "topic": "t", "answer": 1}],
                         "coding": [{"ref": "c1", "title": "Sum", "tests": [{"in": "1", "out": "1"}],
                                     "starter_code": {"python": ""}}],
                         "languages": ["python"], "weights": {"quiz": 40, "coding": 60}},
            "started_at": sv.now().isoformat(), "deadline": (sv.now() + timedelta(hours=1)).isoformat(),
            "answers": {"q1": 1}, "drafts": {}, "language": {}, "runs": {}}


VISIBLE_RUN = {"passed": 1, "total": 1, "ratio": 1.0, "compile": {"ok": True, "stderr": ""}}


def _oa_run(pg, sid):
    """The candidate's Run (visible tests) of task c1, on its own connection."""
    d = pg.S()
    try:
        a = security.Actor("candidate", sid, {"v": d.get(PhaseSession, sid).link_version})
        candidate.oa_run(sid, candidate.CodeIn(ref="c1", language="python", code="x = 1"), a=a, db=d)
    finally:
        d.close()


@pytest.mark.parametrize("when", ["after_the_submit", "during_the_submits_grading"])
def test_oa_run_committing_around_a_submit_keeps_the_result(pg, monkeypatch, when):
    # older Important: a Run started before the submit (the candidate's, the sweeper's at the deadline, HR's finalize)
    # rewrote oa_state whole from what it loaded: landing after the submit, it erased submitted_at and result (the
    # report then has no OA result). Landing during the submit's grading, its count was lost
    sid = pg.make(status="in_progress", report=False, oa_state=oa_live())[0]
    candidate._runs.pop(sid, None)
    in_run, submitted, grading, run_done = (threading.Event() for _ in range(4))

    def grade(task, lang, code, only_visible=False):
        if threading.current_thread().name == "run" and when == "after_the_submit":
            in_run.set()
            assert submitted.wait(10)
        return dict(VISIBLE_RUN)
    monkeypatch.setattr(runner, "grade", grade)
    if when == "after_the_submit":
        r = Run("run", _oa_run, pg, sid)
        assert in_run.wait(10)
        sub = Run("submit", _oa_submit, pg, sid)
        assert sub.join() == "ok"
        submitted.set()
        ran = r.join()
    else:
        hold_in(monkeypatch, "oa_grade", "submit", lambda: (grading.set(), run_done.wait(10)))
        sub = Run("submit", _oa_submit, pg, sid)
        assert grading.wait(10)
        r = Run("run", _oa_run, pg, sid)
        ran = r.join()
        run_done.set()
        assert sub.join() == "ok"
    st = pg.session(sid).oa_state
    assert st.get("submitted_at") and st.get("result", {}).get("quiz_pct") == 100, st.keys()
    assert pg.session(sid).status == "evaluating" and pg.errors.seen == []
    if when == "after_the_submit":
        assert ran == "error HTTPException"  # 409 not_running: the FE shows the test as finished
        assert st["runs"] == {}
    else:
        assert ran == "ok" and st["runs"] == {"c1": 1}  # counted, and kept by the submit's merge


def test_two_oa_submits_at_once_submit_once(pg, monkeypatch):
    # the candidate's Submit and the sweeper (or HR's finalize) at the same moment: both grade, the second one waits for
    # the first one's locks and then sees its submit; one submit, one post-session job
    sid = pg.make(status="in_progress", report=False, oa_state=oa_live())[0]
    posted = []
    monkeypatch.setattr(sv, "start_post_session", lambda sid_, wait_s=0: posted.append(sid_))
    real, holds, seen = sv.lock_session, threading.Event(), {}

    def lock(db, sid_, case=True):
        s = real(db, sid_, case)
        if threading.current_thread().name == "first":  # hold the locks until the second submit waits for them
            holds.set()
            seen["second_waited"] = pg.wait_blocked()
        return s
    monkeypatch.setattr(sv, "lock_session", lock)
    a = Run("first", _oa_submit, pg, sid)
    assert holds.wait(10)
    z = Run("second", _oa_submit, pg, sid)
    assert (a.join(), z.join(), pg.errors.seen) == ("ok", "ok", [])
    assert seen["second_waited"] and posted == [sid]
    with dbmod.db_session() as d:
        n = d.scalar(select(func.count()).select_from(Activity).where(Activity.session_id == sid,
                                                                      Activity.action == "oa_submitted"))
    assert n == 1 and pg.session(sid).oa_state["result"]["quiz_pct"] == 100


# ─── Phase 2 by voice (main's #17 report webhook) in the same order ────────────────────────────────────────────────

def test_report_webhook_and_an_evaluation_put_run_one_after_the_other(pg, monkeypatch):
    # report.ready writes the session's report and cases.changed_at; HR's evaluation PUT writes both too. Before the
    # webhook took lock_session (case, then session) it locked the session row first and the case row at its commit:
    # the evaluation, holding the case row and waiting for the session row, deadlocked with it
    from backend.app import orchestrator as orch
    with dbmod.db_session() as d:
        cand = Candidate(full_name="An")
        d.add(cand)
        d.flush()
        case = Case(candidate_id=cand.id, candidate_name="An", position="Dev")
        d.add(case)
        d.flush()
        s = PhaseSession(case_id=case.id, order=2, type="screening", mode="ai_led", status="evaluating",
                         structure={"screening": {"questions": [{"id": "q1", "text": "Tell me about yourself."}]}},
                         started_at=T0, consent_at=T0, live={"orch": {"voice": True, "state": "evaluating", "t0": T0S}})
        d.add(s)
        d.flush()
        sid = s.id
        s.live = {"orch": {**s.live["orch"], "sid": f"{sid}.1"}}
    monkeypatch.setattr(orch.events, "publish", lambda *a, **k: None)
    monkeypatch.setattr(orch, "log", lambda *a, **k: None)
    real, seen = orch.team_report, {}

    def held(s_):  # runs with the webhook's row locks held: wait until the evaluation PUT waits for them
        if threading.current_thread().name == "webhook":
            seen["evaluation_waited"] = (holds.set(), pg.wait_blocked())[1]
        return real(s_)
    holds = threading.Event()
    monkeypatch.setattr(orch, "team_report", held)
    report = {"criteria": [], "overall": {"score": 4.0, "score_100": 80}, "verdict": "pass",
              "sections": {"questions": [{"id": "q1", "asked": True, "score": 4.0, "citations": []}]}, "markdown": {}}

    def webhook():
        d = pg.S()
        try:
            assert orch.apply_webhook(d, {"event_id": f"{sid}.1:1", "seq": 1, "type": "report.ready",
                                          "session_id": f"{sid}.1", "data": {"report": report}}) == "applied"
        finally:
            d.close()
    w = Run("webhook", webhook)
    assert holds.wait(10)
    e = Run("evaluation_put", _evaluation_put, pg, sid)
    assert (w.join(), e.join(), pg.errors.seen) == ("ok", "ok", [])
    assert seen["evaluation_waited"]
    s = pg.session(sid)
    assert s.status == "done" and s.report["score"] == 80 and s.hr_decision == "pass"


# ─── HR's cancel against the candidate's start, the start against a new participant (merge review Minor 2, 6) ───────

def _invited_oa(pg) -> str:
    """An invited OA phase, consented, its window open now, no snapshot yet."""
    sid = pg.make(status="invited", report=False)[0]
    with dbmod.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.scheduled_at, s.started_at, s.ended_at = sv.now(), None, None
        s.case.candidate_email = "lan@example.test"
    return sid


def _oa_start(pg, sid, lock_timeout=None):
    """The candidate's OA start, on its own connection (with a lock_timeout: it fails instead of waiting longer)."""
    d = pg.S()
    try:
        if lock_timeout:
            d.execute(text(f"SET LOCAL lock_timeout = '{lock_timeout}'"))
        a = security.Actor("candidate", sid, {"v": d.get(PhaseSession, sid).link_version})
        candidate.oa_start(sid, a=a, db=d)
    finally:
        d.close()


def _cancel(pg, sid):
    d = pg.S()
    try:
        hr.cancel(sid, db=d)
    finally:
        d.close()


def test_cancel_while_the_candidate_starts_the_oa_refuses(pg, monkeypatch):
    # HR cancels while the candidate's start holds the session row: the cancel waits for it, then sees the phase
    # running and refuses (409 not_invited), instead of writing canceled over in_progress from its earlier read
    monkeypatch.setattr(sv.mail, "send", lambda *a, **k: "sent")
    sid = _invited_oa(pg)
    holds, seen = threading.Event(), {}
    hold_in(monkeypatch, "oa_snapshot", "start", lambda: (holds.set(), seen.update(cancel_waited=pg.wait_blocked())))
    st = Run("start", _oa_start, pg, sid)
    assert holds.wait(10)
    c = Run("cancel", _cancel, pg, sid)
    assert (st.join(), c.join(), pg.errors.seen) == ("ok", "error HTTPException", [])
    assert seen["cancel_waited"]
    s = pg.session(sid)
    assert s.status == "in_progress" and s.oa_state["snapshot"] is not None and s.candidate_mail_status is None


def test_oa_start_does_not_wait_for_a_new_participant_being_mailed(pg):
    # add-interviewers holds its new participant row (FOR KEY SHARE on the session) across the SMTP send; the start
    # locks the row FOR NO KEY UPDATE, as every session writer does, which that lets through: it does not wait for the mail
    sid = _invited_oa(pg)
    holder = pg.S()
    try:
        holder.add(Participant(session_id=sid, email="iv@example.test"))
        holder.flush()
        t = time.monotonic()
        _oa_start(pg, sid, lock_timeout="1s")
        assert time.monotonic() - t < 0.5
        holder.commit()
    finally:
        holder.close()
    s = pg.session(sid)
    assert s.status == "in_progress" and s.oa_state["snapshot"] is not None


# ─── #25: a start re-reads the phase under its lock: a cancel / reschedule that commits first is seen ───────────────

def hold_attr(monkeypatch, module, name: str, thread: str, until):
    """hold_in for any module attribute: called from `thread`, it first calls `until()` (holding its transaction)."""
    real = getattr(module, name)

    def held(*a, **k):
        if threading.current_thread().name == thread:
            until()
        return real(*a, **k)
    monkeypatch.setattr(module, name, held)


def _invited_phase(pg, type_, mode) -> str:
    sid = _invited_oa(pg)
    with dbmod.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.type, s.mode = type_, mode
        s.structure = {**(s.structure or {}), "screening": {"questions": [{"id": "q1", "text": "Why us?"}]}}
    return sid


def _start_as_candidate(pg, sid, route, out):
    from fastapi import HTTPException

    from backend.app.routes import room
    d = pg.S()
    try:
        a = security.Actor("candidate", sid, {"v": d.get(PhaseSession, sid).link_version})  # the link it opened
        {"screening": lambda: candidate.screening_start(sid, a=a, db=d),
         "call": lambda: room.livekit_token(sid, a=a, db=d),
         "oa": lambda: candidate.oa_start(sid, a=a, db=d)}[route]()
        out["start"] = "ok"
    except HTTPException as e:
        out["start"] = (e.status_code, e.detail)
    finally:
        d.close()


def _hr_route(pg, sid, route):
    d = pg.S()
    try:
        if route == "cancel":
            hr.cancel(sid, db=d)
        else:
            hr.change_timeline(sid, hr.TimelineIn(scheduled_at=sv.now() + timedelta(days=1), notify=False), db=d)
    finally:
        d.close()


@pytest.mark.parametrize("route,hr_route,expected", [
    ("screening", "cancel", (409, "phase_canceled")), ("call", "cancel", (409, "phase_canceled")),
    ("oa", "cancel", (409, "phase_canceled")), ("screening", "reschedule", (410, "link_replaced")),
    ("call", "reschedule", (410, "link_replaced")), ("oa", "reschedule", (410, "link_replaced")),
])
def test_start_waiting_for_a_cancel_or_reschedule_is_refused(pg, monkeypatch, route, hr_route, expected):
    # HR's cancel / reschedule holds the session row (between its lock and its commit) while the candidate starts: the
    # start's own lock waits, then it sees the change and refuses; before #25 it wrote in_progress from its earlier read
    monkeypatch.setattr(sv.mail, "send", lambda *a, **k: "sent")
    sid = _invited_phase(pg, *{"screening": ("screening", "ai_led"), "call": ("interview", "human_led"),
                               "oa": ("oa", "proctored")}[route])
    holds, seen, out = threading.Event(), {}, {}
    hold_attr(monkeypatch, hr, "log", "hr", lambda: (holds.set(), seen.update(start_waited=pg.wait_blocked())))
    h = Run("hr", _hr_route, pg, sid, hr_route)
    assert holds.wait(10)
    st = Run("start", _start_as_candidate, pg, sid, route, out)
    assert (h.join(), st.join(), pg.errors.seen) == ("ok", "ok", [])
    assert seen["start_waited"] and out["start"] == expected
    s = pg.session(sid)
    assert s.status == ("canceled" if hr_route == "cancel" else "invited") and s.started_at is None and s.oa_state is None


# ─── #24: the sweeper's submit waits for HR's extend, then sees the new deadline and leaves the OA running ──────────

def test_sweeper_submit_waiting_for_an_extend_leaves_the_oa_running(pg, monkeypatch):
    late = {**OA_RUNNING, "deadline": (sv.now() - timedelta(minutes=2)).isoformat()}
    sid = pg.make(status="in_progress", report=False, oa_state=late)[0]
    holds, seen = threading.Event(), {}
    hold_attr(monkeypatch, hr, "log", "extend", lambda: (holds.set(), seen.update(sweeper_waited=pg.wait_blocked())))

    def extend(pg, sid):
        d = pg.S()
        try:
            hr.extend(sid, hr.ExtendIn(minutes=10), db=d)
        finally:
            d.close()

    def sweep(pg, sid):
        d = pg.S()
        try:
            sv.oa_submit(d, d.get(PhaseSession, sid), auto=True, if_overdue=True)
        finally:
            d.close()
    e = Run("extend", extend, pg, sid)
    assert holds.wait(10)
    w = Run("sweeper", sweep, pg, sid)
    assert (e.join(), w.join(), pg.errors.seen) == ("ok", "ok", [])
    assert seen["sweeper_waited"]
    s = pg.session(sid)
    assert s.status == "in_progress" and "submitted_at" not in s.oa_state and s.oa_state["deadline"] > sv.now().isoformat()


# ─── #23: a scorecard sent while the grading writes its report waits for it, then asks for a regrade ────────────────

def test_scorecard_waiting_for_the_grading_write_regrades(pg, monkeypatch):
    # the grading's second transaction holds case + session while the scorecard comes: the scorecard waits, then reads
    # "done" (not the "evaluating" it would have read without the lock) and starts the regrade itself
    from backend.app.routes import room
    sid = pg.make(status="evaluating", report=False)[0]
    regrades: list[str] = []
    monkeypatch.setattr(sv, "start_post_session", lambda s, wait_s=0: regrades.append(s))
    monkeypatch.setattr(sv.evaluator, "evaluate", lambda ctx: regraded(ctx))
    holds, seen = threading.Event(), {}
    hold_in(monkeypatch, "touch", "grade", lambda: (holds.set(), seen.update(card_waited=pg.wait_blocked())))

    def card(pg, sid):
        d = pg.S()
        try:
            room.put_scorecard(sid, room.ScorecardIn(ratings={"coding": 4}, recommendation="yes"),
                               security.Actor("hr", "hr-1", {}), db=d)
        finally:
            d.close()
    g = Run("grade", sv.run_post_session, sid)
    assert holds.wait(10)
    c = Run("card", card, pg, sid)
    assert (g.join(), c.join(), pg.errors.seen) == ("ok", "ok", [])
    assert seen["card_waited"]
    s = pg.session(sid)
    assert s.status == "done" and s.report["summary"] == "re-graded" and regrades == [sid]
    assert not s.live.get("regrade_pending")


def test_a_draft_case_is_deleted_under_every_foreign_key(pg):
    """DELETE /cases/{cid} on Postgres (SQLite does not check foreign keys): the interviewers, a note, the phases, the
    case and its now caseless candidate go in an order every constraint accepts; the lock it takes first is the invite's."""
    from backend.app.entities import Note

    with dbmod.db_session() as d:
        cand = Candidate(full_name="Linh")
        d.add(cand)
        d.flush()
        c = Case(candidate_id=cand.id, candidate_name="Linh", position="Backend")
        d.add(c)
        d.flush()
        for order, type_, mode in ((1, "oa", "proctored"), (2, "screening", "ai_led"), (3, "interview", "human_led")):
            d.add(PhaseSession(case_id=c.id, order=order, type=type_, mode=mode, structure={}, live={}))
        d.flush()
        third = d.scalars(select(PhaseSession).where(PhaseSession.case_id == c.id, PhaseSession.order == 3)).one()
        dana = Participant(session_id=third.id, email="dana@example.com")
        d.add(dana)
        d.flush()
        d.add(Note(session_id=third.id, participant_id=dana.id, author="Dana", text="ask about Kafka"))
        cid, cand_id = c.id, cand.id

    with dbmod.db_session() as d:
        assert hr.delete_case(cid, db=d) == {"deleted": cid}

    with dbmod.db_session() as d:
        assert d.get(Case, cid) is None and d.get(Candidate, cand_id) is None
        assert d.scalar(select(func.count()).select_from(PhaseSession).where(PhaseSession.case_id == cid)) == 0
        assert d.scalar(select(func.count()).select_from(Activity).where(Activity.action == "case_deleted",
                                                                          Activity.case_id == cid)) == 1
    assert not pg.errors.seen
