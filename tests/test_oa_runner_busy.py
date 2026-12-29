"""OA grading against a busy code runner (A2): the runner allows two runs at once and answers 429 at once when busy, so
the grading tries again, and a coding task still not graded is left pending for the sweeper instead of scored 0."""
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.app import security, services as sv
from backend.app.entities import Activity, PhaseSession
from backend.app.routes import hr
from test_server_proctor import _oa_live, env  # noqa: F401 — the shared sqlite fixture

GRADED = {"passed": 1, "total": 1, "ratio": 1.0, "compile": {"ok": True, "stderr": ""}}
DETAIL = {429: "runner_busy", 503: "code_runner_unreachable", 422: "language_unavailable"}


def _written(env, monkeypatch):
    """An OA in progress with the quiz answered right and code written (not the starter); post-sessions recorded."""
    sid = _oa_live(env, monkeypatch)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.oa_state = {**s.oa_state, "answers": {"q1": 1}, "drafts": {"c1": {"python": "print(1)"}},
                      "language": {"c1": "python"}}
    started = []
    monkeypatch.setattr(sv, "start_post_session", lambda sid_, wait_s=0: started.append(sid_))
    monkeypatch.setattr(sv, "retention", lambda: None)
    return sid, started


def _runner(monkeypatch, *outcomes):
    """runner.grade gives each outcome in turn (an int raises that HTTP status), then the last one from then on."""
    calls = []

    def grade(*a, **k):
        o = outcomes[min(len(calls), len(outcomes) - 1)]
        calls.append(o)
        if isinstance(o, int):
            raise HTTPException(o, DETAIL[o])
        return dict(o)
    monkeypatch.setattr(sv.runner, "grade", grade)
    return calls


def _submit(env, sid):
    with env.db_session() as d:
        sv.oa_submit(d, d.get(PhaseSession, sid), auto=False)


def test_busy_runner_is_retried_then_graded(env, monkeypatch):
    sid, started = _written(env, monkeypatch)
    calls = _runner(monkeypatch, 429, 429, GRADED)
    _submit(env, sid)
    assert len(calls) == 3 and env.sleeps == [1, 2]
    s = env.session(sid)
    res = s.oa_state["result"]
    item = res["coding"][0]
    assert (item["passed"], item["ratio"]) == (1, 1.0) and "pending" not in item and "error" not in item
    assert res["incomplete"] is False and (res["coding_pct"], res["score"]) == (100, 100)
    assert s.status == "evaluating" and started == [sid]


@pytest.mark.parametrize("status", [429, 503])
def test_still_busy_marks_incomplete_not_zero(env, monkeypatch, status):
    sid, started = _written(env, monkeypatch)
    calls = _runner(monkeypatch, status)
    _submit(env, sid)
    assert len(calls) == 5 and env.sleeps == list(sv.RUNNER_RETRY_DELAYS) == [1, 2, 4, 8]
    s = env.session(sid)
    res = s.oa_state["result"]
    item = res["coding"][0]
    assert item["pending"] is True and "error" not in item
    # the provisional score is over what was graded (the quiz), never a 0 for the coding task
    assert res["incomplete"] is True and res["coding_pct"] is None and res["score"] == 100
    assert s.status == "evaluating" and s.oa_state["submitted_at"] and started == []


def test_sweeper_regrades_incomplete(env, monkeypatch):
    sid, started = _written(env, monkeypatch)
    _runner(monkeypatch, 429)
    _submit(env, sid)
    with env.db_session() as d:  # a Run counted after the submit is kept, as oa_submit keeps it
        s = d.get(PhaseSession, sid)
        s.oa_state = {**s.oa_state, "runs": {"c1": 3}}
    env.sleeps.clear()
    calls = _runner(monkeypatch, GRADED)
    sv.sweep_once()
    s = env.session(sid)
    res = s.oa_state["result"]
    item = res["coding"][0]
    assert res["incomplete"] is False and (item["ratio"], item["runs"]) == (1.0, 3) and "pending" not in item
    assert res["score"] == 100 and s.status == "evaluating" and started == [sid] and len(calls) == 1
    sv.sweep_once()  # complete now: not graded again
    assert started == [sid] and len(calls) == 1


def test_sweeper_leaves_it_pending_while_the_runner_stays_busy(env, monkeypatch):
    sid, started = _written(env, monkeypatch)
    _runner(monkeypatch, 429)
    _submit(env, sid)
    sv.sweep_once()
    res = env.session(sid).oa_state["result"]
    assert res["incomplete"] is True and res["coding"][0]["pending"] is True and started == []


def test_regrade_does_not_overwrite_a_result_completed_meanwhile(env, monkeypatch):
    sid, started = _written(env, monkeypatch)
    _runner(monkeypatch, 429)
    _submit(env, sid)
    _runner(monkeypatch, GRADED)
    real = sv.lock_session

    def lock(db, sid_, case=True):  # another regrade commits its complete result right before this one locks
        with env.db_session() as d:
            s = d.get(PhaseSession, sid_)
            s.oa_state = {**s.oa_state, "result": {**s.oa_state["result"], "incomplete": False, "won": True}}
        return real(db, sid_, case)
    monkeypatch.setattr(sv, "lock_session", lock)
    assert sv.oa_regrade(sid) is False
    assert env.session(sid).oa_state["result"].get("won") is True and started == []


def test_other_runner_errors_unchanged(env, monkeypatch):
    sid, started = _written(env, monkeypatch)
    calls = _runner(monkeypatch, 422)
    _submit(env, sid)
    assert len(calls) == 1 and env.sleeps == []
    s = env.session(sid)
    res = s.oa_state["result"]
    item = res["coding"][0]
    assert item["error"] == "language_unavailable" and "pending" not in item and item["ratio"] == 0.0
    assert res["incomplete"] is False and res["coding_pct"] == 0 and res["score"] == 40
    assert s.status == "evaluating" and started == [sid]


def test_unconfigured_runner_is_not_pending(env, monkeypatch):
    # a setup condition, not a busy runner: no retry, the task is an error and the OA completes as before
    sid, started = _written(env, monkeypatch)
    calls = []

    def grade(*a, **k):
        calls.append(1)
        raise HTTPException(503, "code_runner_not_configured")
    monkeypatch.setattr(sv.runner, "grade", grade)
    _submit(env, sid)
    assert len(calls) == 1 and env.sleeps == []
    res = env.session(sid).oa_state["result"]
    item = res["coding"][0]
    assert item["error"] == "code_runner_not_configured" and "pending" not in item and item["ratio"] == 0.0
    assert res["incomplete"] is False and res["score"] == 40 and started == [sid]


def _pending(env, monkeypatch):
    """A submitted OA whose coding task is still pending (the runner stayed busy)."""
    sid, started = _written(env, monkeypatch)
    _runner(monkeypatch, 429)
    _submit(env, sid)
    assert env.session(sid).oa_state["result"]["incomplete"] is True
    return sid, started


def test_reevaluate_refuses_an_oa_waiting_for_the_runner(env, monkeypatch):
    sid, started = _pending(env, monkeypatch)
    with env.db_session() as d, pytest.raises(HTTPException) as e:
        hr.reevaluate(sid, a=security.Actor("hr", "hr1", {}), db=d)
    assert (e.value.status_code, e.value.detail) == (409, "oa_grading_pending")
    assert env.session(sid).status == "evaluating" and started == []


def test_post_session_skips_an_incomplete_oa(env, monkeypatch):
    sid, _ = _pending(env, monkeypatch)
    sv.run_post_session(sid)  # any other path that starts the job: only oa_regrade moves it forward
    s = env.session(sid)
    assert s.status == "evaluating" and s.report is None and not (s.live or {}).get("grading_gen")


def test_regrade_logs_the_final_score(env, monkeypatch):
    sid, _ = _pending(env, monkeypatch)
    _runner(monkeypatch, GRADED)
    assert sv.oa_regrade(sid) is True
    with env.db_session() as d:
        rows = d.scalars(select(Activity).where(Activity.session_id == sid, Activity.action == "oa_regraded")).all()
        assert len(rows) == 1 and rows[0].detail["score"] == 100


def test_a_regrade_error_does_not_skip_the_rest_of_the_sweep(env, monkeypatch):
    _written(env, monkeypatch)
    ran = []

    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(sv, "regrade_incomplete_oas", boom)
    for name in ("restart_stuck_post_sessions", "restart_pending_rollups", "restart_stuck_server_proctors"):
        monkeypatch.setattr(sv, name, lambda n=name: ran.append(n))
    sv.sweep_once()
    assert ran == ["restart_stuck_post_sessions", "restart_pending_rollups", "restart_stuck_server_proctors"]
