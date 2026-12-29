"""end_call and screening_end only end their own phase types: a link of an OA, an AI screening or a voice screening
cannot be ended early through the other phase's endpoint (the OA would skip its grading, the call would drop its
checks). Both lock the session row first and re-check the status, so a concurrent end is refused."""
import pytest
from fastapi import HTTPException

from backend.app import security, services as sv
from backend.app.entities import PhaseSession
from backend.app.routes import candidate, room
from test_server_proctor import env  # noqa: F401 — the shared sqlite fixture
from test_start_and_grading_races import _before_first_lock, _cand


def _running(env, type_, mode, voice=None):
    sid, _ = env.make(type_=type_, report=False)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status, s.mode, s.ended_at = "in_progress", mode, None
        s.live = {"orch": {"voice": voice}} if voice is not None else {}
    return sid


def _hr():
    return security.Actor("hr", "hr", {})


def _quiet(monkeypatch):
    monkeypatch.setattr(sv, "start_post_session", lambda *a, **k: None)


def _refused(call, sid, env, code, detail):
    with env.db_session() as d, pytest.raises(HTTPException) as e:
        call(d)
    assert (e.value.status_code, e.value.detail) == (code, detail)
    assert env.session(sid).status == "in_progress"


def test_end_call_refuses_oa(env, monkeypatch):
    _quiet(monkeypatch)
    sid = _running(env, "oa", "proctored")
    _refused(lambda d: room.end_call(sid, _hr(), db=d), sid, env, 409, "wrong_phase_type")


def test_end_call_refuses_ai_screening(env, monkeypatch):
    _quiet(monkeypatch)
    sid = _running(env, "screening", "ai_led")
    _refused(lambda d: room.end_call(sid, _hr(), db=d), sid, env, 409, "wrong_phase_type")


def test_screening_end_refuses_oa(env, monkeypatch):
    _quiet(monkeypatch)
    sid = _running(env, "oa", "proctored")
    _refused(lambda d: candidate.screening_end(sid, _cand(sid), db=d), sid, env, 409, "wrong_phase_type")


def test_screening_end_refuses_voice(env, monkeypatch):
    _quiet(monkeypatch)
    sid = _running(env, "screening", "ai_led", voice=True)
    _refused(lambda d: candidate.screening_end(sid, _cand(sid), db=d), sid, env, 409, "wrong_phase_type")


def test_end_call_human_interview_ok(env, monkeypatch):
    _quiet(monkeypatch)
    sid = _running(env, "interview", "human_led")
    with env.db_session() as d:
        assert room.end_call(sid, _hr(), db=d) == {"ok": True}
    s = env.session(sid)
    assert s.status == "evaluating" and s.ended_at is not None


def test_screening_end_web_speech_ok(env, monkeypatch):
    _quiet(monkeypatch)
    sid = _running(env, "screening", "ai_led", voice=False)
    with env.db_session() as d:
        assert candidate.screening_end(sid, _cand(sid), db=d) == {"ok": True}
    assert env.session(sid).status == "evaluating"


def _other_end(env):
    def fn(sid):
        with env.db_session() as d:
            d.get(PhaseSession, sid).status = "evaluating"
    return fn


def test_end_after_concurrent_end_is_409(env, monkeypatch):
    _quiet(monkeypatch)
    sid = _running(env, "interview", "human_led")
    _before_first_lock(monkeypatch, _other_end(env))
    with env.db_session() as d, pytest.raises(HTTPException) as e:
        room.end_call(sid, _hr(), db=d)
    assert (e.value.status_code, e.value.detail) == (409, "not_running")

    sid = _running(env, "screening", "ai_led", voice=False)
    _before_first_lock(monkeypatch, _other_end(env))
    with env.db_session() as d, pytest.raises(HTTPException) as e:
        candidate.screening_end(sid, _cand(sid), db=d)
    assert (e.value.status_code, e.value.detail) == (409, "not_running")
