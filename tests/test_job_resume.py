"""Background jobs resumed by the sweeper after a restart (A4): the backend is one process whose jobs are daemon threads,
so a restart drops a grading (post-session) or roll-up job in flight. The sweeper starts again every phase left in
`evaluating` well after its end and every case whose roll-up is still `pending`, never one whose job is running here."""
import logging
from datetime import timedelta

import pytest

from backend.app import evaluator, services as sv
from backend.app.entities import Case, PhaseSession
from test_server_proctor import env  # noqa: F401 — the shared sqlite fixture

REAL_SCHEDULE_ROLLUP = sv.schedule_rollup  # the env fixture replaces it with a no-op


@pytest.fixture(autouse=True)
def jobs(monkeypatch):
    """Fresh job marks for each test; threads are recorded (target, args), never started. A test runs one itself."""
    monkeypatch.setattr(sv, "_PS_ACTIVE", set(), raising=False)
    monkeypatch.setattr(sv, "_ROLLUP_ACTIVE", set(), raising=False)
    monkeypatch.setattr(sv, "_ROLLUP_AGAIN", set(), raising=False)
    monkeypatch.setattr(sv, "_PS_FAILS", {}, raising=False)
    monkeypatch.setattr(sv, "_PS_LOGGED", set(), raising=False)
    started = []

    class FakeThread:
        def __init__(self, target=None, args=(), kwargs=None, daemon=None):
            self.target, self.args = target, args

        def start(self):
            started.append((self.target, self.args))

    class FakeThreading:
        Thread = FakeThread
        Lock = sv.threading.Lock

    monkeypatch.setattr(sv, "threading", FakeThreading)
    return started


def _targets(started, fn):
    return [args for target, args in started if target is fn]


def _ended(env, sid, ago_s, **cols):
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.ended_at = None if ago_s is None else sv.now() - timedelta(seconds=ago_s)
        for k, v in cols.items():
            setattr(s, k, v)


def _case_of(env, sid):
    with env.db_session() as d:
        return d.get(PhaseSession, sid).case_id


# ─── post-session ────────────────────────────────────────────────────────────

def test_stuck_evaluating_is_resumed(env, monkeypatch, jobs):
    monkeypatch.setattr(sv, "retention", lambda: None)
    sid, _ = env.make(report=False)
    _ended(env, sid, sv.POST_SESSION_STUCK_S + 60)
    sv.sweep_once()
    assert _targets(jobs, sv.run_post_session) == [(sid, 0)]
    assert sid in sv._PS_ACTIVE  # marked before its thread runs: the next sweep does not start a second one
    sv.sweep_once()
    assert _targets(jobs, sv.run_post_session) == [(sid, 0)]
    sv.run_post_session(sid, 0)  # the thread runs: the same job as a normal start
    s = env.session(sid)
    assert s.status == "done" and s.report is not None
    assert sid not in sv._PS_ACTIVE
    assert sv.restart_stuck_post_sessions() == 0  # done now: nothing to resume


def test_running_job_not_resumed(env, jobs):
    sid, _ = env.make(report=False)
    _ended(env, sid, sv.POST_SESSION_STUCK_S + 60)
    sv._PS_ACTIVE.add(sid)
    assert sv.restart_stuck_post_sessions() == 0
    assert jobs == []


def test_recent_end_not_resumed(env, jobs):
    sid, _ = env.make(report=False)
    _ended(env, sid, sv.POST_SESSION_STUCK_S - 30)  # maybe still in its start delay (wait_s), or the LLM call
    assert sv.restart_stuck_post_sessions() == 0
    assert jobs == []


def test_no_end_time_not_resumed_but_logged(env, jobs, caplog):
    sid, _ = env.make(report=False)
    _ended(env, sid, None)
    with caplog.at_level(logging.WARNING, logger="services"):
        assert sv.restart_stuck_post_sessions() == 0
    assert jobs == [] and sid in caplog.text


def test_resume_skips_voice_sessions(env, jobs):
    voice, _ = env.make(type_="screening", report=False)
    web, _ = env.make(type_="screening", report=False)
    _ended(env, voice, sv.POST_SESSION_STUCK_S + 60, live={"orch": {"voice": True}})  # the Orchestrator grades it
    _ended(env, web, sv.POST_SESSION_STUCK_S + 60, live={"orch": {"voice": False}})  # the browser's speech: graded here
    assert sv.restart_stuck_post_sessions() == 1
    assert _targets(jobs, sv.run_post_session) == [(web, 0)]


def test_resume_skips_incomplete_oa(env, jobs):
    pending, _ = env.make(report=False)
    graded, _ = env.make(report=False)
    _ended(env, pending, sv.POST_SESSION_STUCK_S + 60, oa_state={"result": {"incomplete": True, "score": 50}})
    _ended(env, graded, sv.POST_SESSION_STUCK_S + 60, oa_state={"result": {"incomplete": False, "score": 50}})
    assert sv.restart_stuck_post_sessions() == 1  # the pending one waits for oa_regrade, which starts its job
    assert _targets(jobs, sv.run_post_session) == [(graded, 0)]


def test_one_failing_resume_does_not_stop_the_sweep(env, monkeypatch, jobs):
    swept = []
    monkeypatch.setattr(sv, "retention", lambda: swept.append("retention"))
    a, _ = env.make(report=False)
    b, _ = env.make(report=False)
    for sid in (a, b):
        _ended(env, sid, sv.POST_SESSION_STUCK_S + 60)
    real = sv.start_post_session
    tried = []

    def start(sid, wait_s=0):
        tried.append(sid)
        if len(tried) == 1:
            raise RuntimeError("can't start new thread")
        real(sid, wait_s)

    monkeypatch.setattr(sv, "start_post_session", start)
    sv.sweep_once()
    assert sorted(tried) == sorted([a, b]) and len(_targets(jobs, sv.run_post_session)) == 1
    assert sv._PS_ACTIVE == {tried[1]}  # the failed start leaves no mark: the next sweep tries it again
    assert swept == ["retention"]


def test_early_return_clears_the_mark(env):
    pending, _ = env.make(report=False)
    _ended(env, pending, 60, oa_state={"result": {"incomplete": True, "score": 50}})
    sv.run_post_session(pending)  # waits for the code runner: returns at once
    sv.run_post_session("no-such-session")
    assert sv._PS_ACTIVE == set()


def test_a_regrade_keeps_the_mark_for_its_next_run(env, monkeypatch, jobs):
    sid, _ = env.make(report=False)

    def evaluate(req):  # a scorecard comes while the LLM grades (room.put_scorecard)
        with env.db_session() as d:
            s = d.get(PhaseSession, sid)
            s.live = {**(s.live or {}), "regrade_pending": True}
        return {"version": 2, "score": 70, "items": [], "integrity": None}

    monkeypatch.setattr(sv.evaluator, "evaluate", evaluate)
    sv.run_post_session(sid)
    assert _targets(jobs, sv.run_post_session) == [(sid, 0)]
    assert sid in sv._PS_ACTIVE  # never unmarked between the two runs: no sweep slips a third one in


def _failing_write(monkeypatch):
    """The report write fails after the LLM call (as a JSONB-rejected text or a bad event row would): rolled back."""
    def boom(case):
        raise RuntimeError("write failed")
    monkeypatch.setattr(sv, "touch", boom)


def test_failing_job_is_resumed_at_most_three_times(env, monkeypatch, jobs, caplog):
    monkeypatch.setattr(sv, "retention", lambda: None)
    sid, _ = env.make(report=False)
    _ended(env, sid, sv.POST_SESSION_STUCK_S + 60)
    _failing_write(monkeypatch)
    for _ in range(sv.POST_SESSION_MAX_RESUMES):
        sv.run_post_session(sid)
    assert sv._PS_FAILS[sid] == 3 and env.session(sid).status == "evaluating"
    caplog.clear()  # the three failures' own tracebacks
    with caplog.at_level(logging.ERROR, logger="services"):
        sv.sweep_once()
        sv.sweep_once()
    assert _targets(jobs, sv.run_post_session) == []  # no paid LLM call every 30 s for ever
    gave_up = [r for r in caplog.records if r.levelno == logging.ERROR and sid in r.getMessage()]
    assert len(gave_up) == 1  # once, not at every sweep
    sv.start_post_session(sid)  # HR's re-evaluate still runs it
    assert _targets(jobs, sv.run_post_session) == [(sid, 0)]


def test_success_clears_the_failure_count(env, monkeypatch, jobs):
    sid, _ = env.make(report=False)
    _ended(env, sid, sv.POST_SESSION_STUCK_S + 60)
    real_touch = sv.touch
    _failing_write(monkeypatch)
    sv.run_post_session(sid)
    sv.run_post_session(sid)
    assert sv._PS_FAILS[sid] == 2
    monkeypatch.setattr(sv, "touch", real_touch)
    sv.run_post_session(sid)
    assert env.session(sid).status == "done" and sid not in sv._PS_FAILS


def test_no_end_time_is_logged_once(env, jobs, caplog):
    sid, _ = env.make(report=False)
    _ended(env, sid, None)
    with caplog.at_level(logging.WARNING, logger="services"):
        sv.restart_stuck_post_sessions()
        sv.restart_stuck_post_sessions()
    assert sum(sid in r.getMessage() for r in caplog.records) == 1


def test_a_row_whose_check_raises_does_not_stop_the_sweep(env, monkeypatch, jobs):
    from backend.app import orchestrator as orch
    swept = []
    monkeypatch.setattr(sv, "retention", lambda: swept.append("retention"))
    odd, _ = env.make(report=False)
    fine, _ = env.make(report=False)
    for sid in (odd, fine):
        _ended(env, sid, sv.POST_SESSION_STUCK_S + 60)
    real = orch.is_voice

    def is_voice(s):
        if s.id == odd:
            raise AttributeError("'list' object has no attribute 'get'")  # odd JSON in live
        return real(s)

    monkeypatch.setattr(orch, "is_voice", is_voice)
    cid = _pending_rollup(env, monkeypatch)
    sv.sweep_once()
    assert _targets(jobs, sv.run_post_session) == [(fine, 0)]
    assert _targets(jobs, sv.run_rollup) == [(cid,)] and swept == ["retention"]


def test_a_failing_resume_step_does_not_stop_the_sweep(env, monkeypatch, jobs):
    swept = []
    monkeypatch.setattr(sv, "retention", lambda: swept.append("retention"))

    def boom():
        raise RuntimeError("db gone")

    monkeypatch.setattr(sv, "restart_stuck_post_sessions", boom)
    cid = _pending_rollup(env, monkeypatch)
    sv.sweep_once()
    assert _targets(jobs, sv.run_rollup) == [(cid,)] and swept == ["retention"]
    monkeypatch.setattr(sv, "restart_pending_rollups", boom)
    sv.sweep_once()
    assert swept == ["retention", "retention"]


# ─── roll-up ─────────────────────────────────────────────────────────────────

def _pending_rollup(env, monkeypatch):
    monkeypatch.setattr(sv, "schedule_rollup", REAL_SCHEDULE_ROLLUP)
    sid, _ = env.make()
    cid = _case_of(env, sid)
    with env.db_session() as d:
        d.get(PhaseSession, sid).status = "done"
        d.get(Case, cid).rollup_status = "pending"  # its job was in flight when the backend stopped
    return cid


def _rollup_status(env, cid):
    with env.db_session() as d:
        return d.get(Case, cid).rollup_status


def test_pending_rollup_is_restarted_once(env, monkeypatch, jobs):
    cid = _pending_rollup(env, monkeypatch)
    calls = []
    monkeypatch.setattr(evaluator, "rollup", lambda data, lang: calls.append(1) or {"summary": "ok"})
    assert sv.restart_pending_rollups() == 1
    assert sv.restart_pending_rollups() == 0  # its job is running
    assert _targets(jobs, sv.run_rollup) == [(cid,)] and cid in sv._ROLLUP_ACTIVE
    sv.run_rollup(cid)
    assert calls == [1] and _rollup_status(env, cid) == "ready"
    assert cid not in sv._ROLLUP_ACTIVE
    assert sv.restart_pending_rollups() == 0  # ready now
    assert _targets(jobs, sv.run_rollup) == [(cid,)]


def test_sweeper_restarts_a_pending_rollup(env, monkeypatch, jobs):
    monkeypatch.setattr(sv, "retention", lambda: None)
    cid = _pending_rollup(env, monkeypatch)
    sv.sweep_once()
    assert _targets(jobs, sv.run_rollup) == [(cid,)]


def test_rollup_scheduled_while_running_runs_once_more(env, monkeypatch, jobs):
    """A phase result that comes while a roll-up runs still gets a roll-up: the running job makes one more pass (no
    second job at once), so a write of the older pass never hides it."""
    cid = _pending_rollup(env, monkeypatch)
    calls = []

    def rollup(data, lang):
        calls.append(1)
        if len(calls) == 1:  # a new phase result while the LLM call runs
            sv.schedule_rollup(cid)
            sv.schedule_rollup(cid)  # twice: still one more pass
        return {"n": len(calls)}

    monkeypatch.setattr(evaluator, "rollup", rollup)
    sv.schedule_rollup(cid)
    assert len(_targets(jobs, sv.run_rollup)) == 1
    sv.run_rollup(cid)
    assert calls == [1, 1] and len(_targets(jobs, sv.run_rollup)) == 1
    with env.db_session() as d:
        c = d.get(Case, cid)
        assert (c.rollup_status, c.rollup) == ("ready", {"n": 2})
    assert sv._ROLLUP_ACTIVE == set() and sv._ROLLUP_AGAIN == set()


def test_failed_rollup_clears_the_mark(env, monkeypatch, jobs):
    cid = _pending_rollup(env, monkeypatch)

    def boom(data, lang):
        raise RuntimeError("llm down")

    monkeypatch.setattr(evaluator, "rollup", boom)
    sv.schedule_rollup(cid)
    sv.run_rollup(cid)
    assert _rollup_status(env, cid) == "failed" and sv._ROLLUP_ACTIVE == set()
