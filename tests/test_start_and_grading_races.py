"""Races found in the review of feat/proctor-video (#23, #24, #25), each replayed on sqlite by committing the other side's
write right before the route's own row lock (on Postgres that write would have committed while the route waited)."""
from datetime import timedelta

import pytest
from fastapi import HTTPException

from backend.app import config, security, services as sv
from backend.app.entities import PhaseSession
from backend.app.routes import candidate, hr, room
from test_server_proctor import _oa_live, env  # noqa: F401 — the shared sqlite fixture


def _cand(sid, v=1):
    return security.Actor("candidate", sid, {"v": v})


def _before_first_lock(monkeypatch, fn):
    """Run fn (another transaction, committed) right before the first lock_session of the code under test."""
    real, calls = sv.lock_session, []

    def lock(db, sid, case=True):
        calls.append(sid)
        if len(calls) == 1:
            fn(sid)
        return real(db, sid, case)
    monkeypatch.setattr(sv, "lock_session", lock)
    return calls


def _invited(env, type_="screening", mode="ai_led"):
    sid, _ = env.make(type_=type_, report=False)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status, s.mode, s.started_at, s.ended_at = "invited", mode, None, None
        s.scheduled_at = sv.now()
        s.structure = {**(s.structure or {}), "screening": {"questions": [{"id": "q1", "text": "Why us?"}]}}
    return sid


def _hr_cancel(env):
    def fn(sid):
        with env.db_session() as d:
            d.get(PhaseSession, sid).status = "canceled"
    return fn


def _hr_reschedule(env):
    def fn(sid):
        with env.db_session() as d:
            s = d.get(PhaseSession, sid)
            s.link_version += 1
            s.scheduled_at = sv.now() + timedelta(days=1)
    return fn


# ─── #25: a start never overwrites a cancel / reschedule committed just before it ───

def _start(route, sid, d):
    if route == "screening":
        return candidate.screening_start(sid, _cand(sid), db=d)
    if route == "call":
        return room.livekit_token(sid, _cand(sid), db=d)
    return candidate.oa_start(sid, _cand(sid), db=d)


ROUTES = {"screening": ("screening", "ai_led"), "call": ("interview", "human_led"), "oa": ("oa", "proctored")}


@pytest.mark.parametrize("route", ROUTES)
def test_start_after_a_cancel_is_refused(env, monkeypatch, route):
    sid = _invited(env, *ROUTES[route])
    _before_first_lock(monkeypatch, _hr_cancel(env))
    with env.db_session() as d, pytest.raises(HTTPException) as e:
        _start(route, sid, d)
    assert (e.value.status_code, e.value.detail) == (409, "phase_canceled")
    s = env.session(sid)
    assert (s.status, s.started_at, s.oa_state) == ("canceled", None, None)


@pytest.mark.parametrize("route", ROUTES)
def test_start_on_a_link_replaced_by_a_reschedule_is_refused(env, monkeypatch, route):
    sid = _invited(env, *ROUTES[route])
    _before_first_lock(monkeypatch, _hr_reschedule(env))
    with env.db_session() as d, pytest.raises(HTTPException) as e:
        _start(route, sid, d)
    assert (e.value.status_code, e.value.detail) == (410, "link_replaced")
    s = env.session(sid)
    assert (s.status, s.started_at, s.oa_state) == ("invited", None, None)


def test_screening_start_without_a_race_still_starts(env):
    sid = _invited(env)
    with env.db_session() as d:
        out = candidate.screening_start(sid, _cand(sid), db=d)
    assert out["questions"][0]["id"] == "q1"
    s = env.session(sid)
    assert s.status == "in_progress" and s.live["orch"] == {"voice": False}


def test_call_start_without_a_race_still_starts(env, monkeypatch):
    for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"):
        monkeypatch.setattr(config, k, "x" * 32)
    sid = _invited(env, "interview", "human_led")
    with env.db_session() as d:
        assert "token" in room.livekit_token(sid, _cand(sid), db=d)
    assert env.session(sid).status == "in_progress"


# ─── #24: the sweeper never submits an OA that HR extended while it graded ───

def _overdue(env, monkeypatch):
    sid = _oa_live(env, monkeypatch)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.oa_state = {**s.oa_state, "deadline": (sv.now() - timedelta(minutes=2)).isoformat()}
    return sid


def test_sweeper_skips_an_oa_extended_while_it_graded(env, monkeypatch):
    sid = _overdue(env, monkeypatch)

    def hr_extend(sid_):
        with env.db_session() as d:
            hr.extend(sid_, hr.ExtendIn(minutes=10), db=d)
    _before_first_lock(monkeypatch, hr_extend)
    with env.db_session() as d:
        sv.oa_submit(d, d.get(PhaseSession, sid), auto=True, if_overdue=True)
    s = env.session(sid)
    assert s.status == "in_progress" and "submitted_at" not in s.oa_state
    assert sv.now().isoformat() < s.oa_state["deadline"]


def test_sweeper_still_submits_an_overdue_oa(env, monkeypatch):
    sid = _overdue(env, monkeypatch)
    with env.db_session() as d:
        sv.oa_submit(d, d.get(PhaseSession, sid), auto=True, if_overdue=True)
    s = env.session(sid)
    assert s.status == "evaluating" and s.oa_state["auto"] is True


def test_hr_finalize_submits_before_the_deadline(env, monkeypatch):
    sid = _oa_live(env, monkeypatch)  # deadline in an hour
    with env.db_session() as d:
        hr.finalize(sid, db=d)
    assert env.session(sid).status == "evaluating"


# ─── #23: two gradings of one phase, and a scorecard sent while it is graded ───

def _graded(env, monkeypatch, reports):
    """An interview phase being graded; evaluator.evaluate returns reports[i] on its i-th call (a callable is run)."""
    sid, _ = env.make(type_="interview", consent=False, report=False)
    calls = []

    def evaluate(ctx):
        calls.append(ctx)
        r = reports[len(calls) - 1]
        return r() if callable(r) else r
    monkeypatch.setattr(sv.evaluator, "evaluate", evaluate)
    monkeypatch.setattr(sv, "start_server_proctor", lambda s: None)
    return sid, calls


def _rep(score):
    return {"version": 2, "score": score, "integrity": None, "integrity_note": ""}


def test_an_earlier_grading_never_overwrites_a_later_one(env, monkeypatch):
    sid = None

    def first():  # while the first run waits for its LLM, a second run (newer evidence) starts and writes
        sv.run_post_session(sid)
        return _rep(10)
    sid, calls = _graded(env, monkeypatch, [first, _rep(90)])
    sv.run_post_session(sid)
    s = env.session(sid)
    assert len(calls) == 2
    assert s.report["score"] == 90 and s.status == "done"
    assert s.live["grading_gen"] == 2


def test_a_scorecard_sent_during_grading_grades_once_more(env, monkeypatch):
    again = []
    monkeypatch.setattr(sv, "start_post_session", lambda sid, wait_s=0: again.append(sid))
    sid = None

    def first():  # an interviewer sends a scorecard while the phase is graded (status evaluating)
        with env.db_session() as d:
            room.put_scorecard(sid, room.ScorecardIn(ratings={"coding": 4}, recommendation="yes"),
                               security.Actor("hr", "hr-1", {}), db=d)
        return _rep(50)
    sid, calls = _graded(env, monkeypatch, [first])
    sv.run_post_session(sid)
    s = env.session(sid)
    assert s.report["score"] == 50 and s.status == "done"
    assert again == [sid]  # the run that wrote started one more grading
    assert s.live["regrade_pending"] is False


def test_a_scorecard_after_the_report_regrades_as_before(env, monkeypatch):
    again = []
    monkeypatch.setattr(sv, "start_post_session", lambda sid, wait_s=0: again.append(sid))
    sid, _ = env.make(type_="interview", report=True)
    with env.db_session() as d:
        d.get(PhaseSession, sid).status = "done"
    with env.db_session() as d:
        room.put_scorecard(sid, room.ScorecardIn(ratings={"coding": 4}, recommendation="yes"),
                           security.Actor("hr", "hr-1", {}), db=d)
    assert again == [sid]
    assert not env.session(sid).live.get("regrade_pending")


def test_screening_follow_up_keeps_live_keys_written_during_its_llm_call(env, monkeypatch):
    # the Web Speech answer route used to write `live` whole from a read taken before the follow-up's LLM call: a grading
    # generation or the server check's flag committed meanwhile was erased (#23 review)
    sid = _invited(env)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status, s.started_at, s.duration_min = "in_progress", sv.now(), 60

    def followup(q, text, lang, position=None):
        with env.db_session() as d2:
            row = d2.get(PhaseSession, sid)
            row.live = {**(row.live or {}), "grading_gen": 5}
        return "Why Kafka?"
    monkeypatch.setattr(candidate.evaluator, "followup", followup)
    with env.db_session() as d:
        out = candidate.screening_answer(sid, candidate.ScreeningAnswerIn(question_id="q1", text="I used Kafka at work"),
                                         _cand(sid), db=d)
    assert out == {"followup": "Why Kafka?", "reason": None}
    live = env.session(sid).live
    assert live["grading_gen"] == 5 and live["followups"] == 1 and live["pending_followups"] == {"q1": "Why Kafka?"}
