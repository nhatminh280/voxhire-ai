"""Phase 2 proctoring (#28, SOW Q2 changed on 29/11): one switch (config.P2_PROCTORING) and one test (services.proctored).

Every behaviour is checked with the switch on and off: off must be Phase 2 exactly as before (never proctored)."""
from datetime import timedelta

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.app import config, evaluator, orchestrator as orch, security, services as sv
from backend.app.entities import IntegrityEvent, PhaseSession
from backend.app.routes import candidate, hr, room
from test_server_proctor import T0, T0S, env  # noqa: F401 — the shared sqlite fixture


@pytest.fixture(params=[True, False], ids=["p2_on", "p2_off"])
def p2(request, monkeypatch):
    monkeypatch.setattr(config, "P2_PROCTORING", request.param)
    return request.param


def _p2(env, live=None, proctoring=None, consent=True, status="in_progress", mode="ai_led"):
    """A Phase 2 (screening) phase; live["consent_proctored"] unless live is given."""
    sid, _ = env.make(type_="screening", consent=consent, report=False)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        st = {"screening": {"questions": [{"id": "q1", "text": "Tell me about Kafka"}]}}
        if proctoring:
            st["proctoring"] = proctoring
        s.structure, s.status, s.mode, s.ended_at = st, status, mode, None
        s.live = {"consent_proctored": True} if live is None else live
    return sid


def _cand(env, sid):
    return security.Actor("candidate", sid, {"v": env.session(sid).link_version})


# ─── the one test ────────────────────────────────────────────────────────────

def test_proctored_follows_the_switch_the_profile_and_the_consent(env, p2):
    assert sv.proctored(env.session(_p2(env))) is p2
    assert sv.proctored(env.session(_p2(env, proctoring="strict"))) is p2
    assert sv.proctored(env.session(_p2(env, proctoring="off"))) is False
    assert sv.proctored(env.session(_p2(env, consent=False, live={}))) is p2  # no consent yet: the page will say so
    # a consent given before the change (recording only): that phase stays unproctored
    assert sv.proctored(env.session(_p2(env, live={}))) is False
    for t in ("oa", "interview"):  # Phase 1/3 never depend on the switch
        sid, _ = env.make(type_=t)
        assert sv.proctored(env.session(sid)) is True


# ─── candidate: entry + consent ──────────────────────────────────────────────

def test_entry_reports_the_p2_profile(env, p2):
    sid = _p2(env, consent=False, live={}, status="invited", proctoring="strict")
    with env.db_session() as d:
        out = candidate.entry(sid, _cand(env, sid), db=d)
    assert out["proctoring"] == ("strict" if p2 else "off")
    assert out["ai_vision"] is p2


def test_entry_is_off_for_a_consent_from_before_the_change(env, p2):
    sid = _p2(env, live={}, status="in_progress")
    with env.db_session() as d:
        assert candidate.entry(sid, _cand(env, sid), db=d)["proctoring"] == "off"


def _consent(env, sid, **body):
    with env.db_session() as d:
        candidate.consent(sid, candidate.ConsentIn(accepted=True, **body), type("R", (), {"client": None})(),
                          _cand(env, sid), db=d)


def test_consent_records_that_it_said_proctored(env, p2):
    sid = _p2(env, consent=False, live={"orch": {"voice": True}}, status="invited")
    _consent(env, sid, proctoring="standard" if p2 else "off")
    s = env.session(sid)
    assert s.consent_at is not None
    assert s.live.get("consent_proctored", False) is p2
    assert s.live["orch"] == {"voice": True}  # the other live keys are kept
    assert sv.proctored(s) is p2


def test_consent_with_the_profile_off_does_not_say_proctored(env, p2):
    sid = _p2(env, consent=False, live={}, status="invited", proctoring="off")
    _consent(env, sid, proctoring="standard")
    assert "consent_proctored" not in env.session(sid).live


@pytest.mark.parametrize("shown", [None, "off"], ids=["older_page", "page_said_off"])
def test_consent_from_a_page_that_did_not_say_proctored(env, p2, shown):
    # the page was loaded before the switch went on (it sends no profile, or "off"): the candidate agreed to the recording
    # only, so the phase stays unproctored whatever the server thinks now
    sid = _p2(env, consent=False, live={}, status="invited")
    _consent(env, sid, **({} if shown is None else {"proctoring": shown}))
    s = env.session(sid)
    assert "consent_proctored" not in s.live and sv.proctored(s) is False and sv.server_proctor_enabled(s) is False


# ─── proctor events from the P2 page ─────────────────────────────────────────

def _post(env, sid, kind, episode="e1", phase="start"):
    now_ms = sv.now().timestamp() * 1000
    with env.db_session() as d:
        return room.proctor_event(sid, room.ProctorIn(episode_id=episode, kind=kind, phase=phase, client_now=now_ms,
                                                       at=now_ms), _cand(env, sid), db=d)


def test_p2_proctor_event_is_taken_when_on_and_refused_when_off(env, p2):
    sid = _p2(env)
    if not p2:
        with pytest.raises(HTTPException) as e:
            _post(env, sid, "tab_switch")
        assert (e.value.status_code, e.value.detail) == (409, "not_proctored")
        assert env.events_of(sid) == {}
        return
    assert _post(env, sid, "tab_switch", "t1")["counted"] is True
    assert _post(env, sid, "multiple_faces", "m1")["counted"] is True
    assert _post(env, sid, "gaze_away", "g1")["counted"] is False  # listed only in Phase 2


def test_p2_no_face_still_counts(env, p2):
    # the browser's "no face in view" is a gaze_away with reason no_face: leaving the camera is not looking away to think
    sid = _p2(env)
    if not p2:
        return
    now_ms = sv.now().timestamp() * 1000
    with env.db_session() as d:
        out = room.proctor_event(sid, room.ProctorIn(episode_id="nf", kind="gaze_away", phase="start", client_now=now_ms,
                                                      at=now_ms, details={"reason": "no_face"}), _cand(env, sid), db=d)
    assert out["counted"] is True


def test_eyes_only_look_away_is_listed_not_counted(env, p2):
    # the browser's eyes-only mark (head in range, eyes off) is listed in every phase until measured on real sessions
    sid = _p2(env)
    if not p2:
        return
    now_ms = sv.now().timestamp() * 1000
    with env.db_session() as d:
        out = room.proctor_event(sid, room.ProctorIn(episode_id="ey", kind="gaze_away", phase="start", client_now=now_ms,
                                                      at=now_ms, details={"reason": "eyes"}), _cand(env, sid), db=d)
    assert out["counted"] is False
    phase3 = SimpleNamespace(type="interview")
    assert sv.counted_kind(phase3, "gaze_away", {"reason": "eyes"}) is False
    assert sv.counted_kind(phase3, "gaze_away", {"reason": "head_turned"}) is True


def _gaze(env, sid, episode, phase, details=None, at_s=0.0):
    now_ms = sv.now().timestamp() * 1000
    with env.db_session() as d:
        return room.proctor_event(sid, room.ProctorIn(episode_id=episode, kind="gaze_away", phase=phase, client_now=now_ms,
                                                       at=now_ms + at_s * 1000, details=details or {}), _cand(env, sid), db=d)


def _running_p3(env):
    sid, _ = env.make(type_="interview", report=False)
    with env.db_session() as d:
        d.get(PhaseSession, sid).status = "in_progress"
    return sid


def test_eyes_only_episode_that_ends_head_turned_becomes_counted(env):
    # the head turned later in the same episode: the OEP measure decided over the whole episode, so the end upgrades it
    sid = _running_p3(env)
    assert _gaze(env, sid, "g1", "start", {"reason": "eyes", "profile": "standard"})["counted"] is False
    out = _gaze(env, sid, "g1", "end", {"reason": "head_turned"}, at_s=9)
    assert out["counted"] is True
    assert out["details"]["reason"] == "head_turned" and out["details"]["profile"] == "standard"
    with env.db_session() as d:
        e = d.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid, IntegrityEvent.episode_id == "g1")).one()
        assert e.counted is True and e.ended_at is not None


def test_eyes_only_episode_that_ends_no_face_becomes_counted(env):
    sid = _running_p3(env)
    _gaze(env, sid, "g1", "start", {"reason": "eyes"})
    assert _gaze(env, sid, "g1", "end", {"reason": "no_face"}, at_s=9)["counted"] is True


def test_eyes_only_episode_stays_listed_without_an_upgrade(env):
    sid = _running_p3(env)
    _gaze(env, sid, "g1", "start", {"reason": "eyes"})
    assert _gaze(env, sid, "g1", "end", {}, at_s=9)["counted"] is False  # the page sent nothing: as at the start
    _gaze(env, sid, "g2", "start", {"reason": "eyes"})
    out = _gaze(env, sid, "g2", "end", {"reason": "anything_else"}, at_s=9)  # not a reason the page may send
    assert out["counted"] is False and out["details"]["reason"] == "eyes"


def test_counted_episode_never_becomes_listed(env):
    # the end can never take a mark out of the counts: not by sending "eyes", nor by rewriting the reason
    sid = _running_p3(env)
    assert _gaze(env, sid, "g1", "start", {"reason": "head_turned"})["counted"] is True
    out = _gaze(env, sid, "g1", "end", {"reason": "eyes"}, at_s=9)
    assert out["counted"] is True and out["details"]["reason"] == "head_turned"
    assert _gaze(env, sid, "g2", "start", {"reason": "no_face"})["counted"] is True
    assert _gaze(env, sid, "g2", "end", {"reason": "eyes"}, at_s=9)["counted"] is True
    _gaze(env, sid, "g3", "start", {"reason": "eyes"})
    assert _gaze(env, sid, "g3", "end", {"reason": "head_turned"}, at_s=9)["counted"] is True
    assert _gaze(env, sid, "g3", "end", {"reason": "eyes"}, at_s=10)["counted"] is True  # a second end cannot undo it


def test_phase3_counted_kind_does_not_depend_on_p2(env):
    phase3 = SimpleNamespace(type="interview")
    assert sv.counted_kind(phase3, "gaze_away", {"reason": "eyes"}) is False
    assert sv.counted_kind(phase3, "gaze_away", {"reason": "head_turned"}) is True


def test_phase2_eyes_only_ending_head_turned_stays_listed_but_no_face_counts(env, p2):
    # Phase 2 lists its look-aways only (except no_face), so the upgrade follows the same rule as at the start
    sid = _p2(env)
    if not p2:
        return
    _gaze(env, sid, "g1", "start", {"reason": "eyes"})
    assert _gaze(env, sid, "g1", "end", {"reason": "head_turned"}, at_s=9)["counted"] is False
    _gaze(env, sid, "g2", "start", {"reason": "eyes"})
    assert _gaze(env, sid, "g2", "end", {"reason": "no_face"}, at_s=9)["counted"] is True


def test_p2_proctor_event_refused_for_a_consent_from_before_the_change(env, p2):
    sid = _p2(env, live={})
    with pytest.raises(HTTPException) as e:
        _post(env, sid, "tab_switch")
    assert e.value.status_code == 409


def test_p3_look_away_still_counts(env, p2):
    sid, _ = env.make(type_="interview", report=False)
    with env.db_session() as d:
        d.get(PhaseSession, sid).status = "in_progress"
    assert _post(env, sid, "gaze_away")["counted"] is True


# ─── server video check ──────────────────────────────────────────────────────

def test_server_check_for_p2_needs_the_switch_and_the_new_consent(env, p2):
    assert sv.server_proctor_enabled(env.session(_p2(env))) is p2
    assert sv.server_proctor_enabled(env.session(_p2(env, live={}))) is False  # consent from before the change


def test_server_check_sends_phase_screening(env, p2):
    sid = _p2(env, status="evaluating")
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.ended_at = T0 + timedelta(seconds=300)
        s.report = {"version": 2, "integrity": None, "integrity_note": "Not proctored."}
    sv.run_server_proctor(sid)
    if not p2:
        assert env.bridge.calls == []
        return
    assert env.bridge.calls[0]["json"]["phase"] == "screening"
    rep = env.session(sid).report
    assert rep["integrity"] is not None and rep["integrity"]["server_checking"] is False


def test_stuck_p2_check_is_restarted(env, monkeypatch, p2):
    sid = _p2(env, live={"consent_proctored": True, "server_checking": True, "server_checking_since": 0}, status="done")
    started = []
    monkeypatch.setattr(sv, "start_server_proctor", lambda s: started.append(s))
    sv.restart_stuck_server_proctors()
    assert started == [sid]


# ─── the worker's marks (checkpoints) ────────────────────────────────────────

def _webhook(env, sid, seq, kind, data):
    with env.db_session() as d:
        return orch.apply_webhook(d, {"session_id": f"{sid}.1", "seq": seq, "type": kind, "data": data})


def _voice(env, **kw):
    sid = _p2(env, **kw)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.live = {**(s.live or {}), "orch": {"voice": True, "sid": f"{sid}.1", "last_seq": 0, "t0": T0S}}
    return sid


def test_other_voice_checkpoint_is_listed_not_counted_and_never_twice(env, p2):
    sid = _voice(env)
    cp = {"checkpoint_id": "cp-1", "kind": "other_voice", "start_ts": T0S + 30, "end_ts": T0S + 34, "n_signals": 2}
    assert _webhook(env, sid, 1, "session.checkpoint", {"checkpoint": cp}) == "applied"
    assert _webhook(env, sid, 1, "session.checkpoint", {"checkpoint": cp}) == "duplicate"  # a resent webhook
    assert _webhook(env, sid, 2, "session.checkpoint", {"checkpoint": {**cp, "end_ts": T0S + 36}}) == "applied"
    rows = list(env.events_of(sid).values())
    if not p2:
        assert rows == []
        assert orch.state_of(env.session(sid))["dropped_checkpoints"] == 2
        return
    assert len(rows) == 1
    e = rows[0]
    assert (e.kind, e.counted, e.severity) == ("other_voice", False, "medium")
    assert e.ended_at.replace(tzinfo=None) == (T0 + timedelta(seconds=36)).replace(tzinfo=None)
    assert e.details["source"] == "orchestrator"


def test_checkpoints_dropped_for_a_consent_from_before_the_change(env, p2):
    sid = _voice(env, live={})
    cp = {"checkpoint_id": "cp-1", "kind": "other_voice", "start_ts": T0S + 30}
    _webhook(env, sid, 1, "session.checkpoint", {"checkpoint": cp})
    assert env.events_of(sid) == {}
    assert orch.state_of(env.session(sid))["dropped_checkpoints"] == 1


# ─── reports ─────────────────────────────────────────────────────────────────

def test_voice_report_gets_the_integrity_part_and_starts_the_check(env, monkeypatch, p2):
    started = []
    monkeypatch.setattr(sv, "start_server_proctor", lambda s: started.append(s))
    sid = _voice(env)
    env.add_event(sid, kind="tab_switch", episode="t1", counted=True)
    report = {"overall": {"score": 4.0, "score_100": 80}, "criteria": [], "sections": {"questions": []}}
    assert _webhook(env, sid, 1, "report.ready", {"report": report}) == "applied"
    s = env.session(sid)
    assert s.status == "done" and s.report["score"] == 80
    if not p2:
        assert (s.report["integrity"], s.report["integrity_note"]) == (None, "Not proctored.")
        assert started == [] and "server_checking" not in s.live
        return
    assert s.report["integrity"]["total"] == 1 and s.report["integrity"]["server_checking"] is True
    assert s.live["server_checking"] is True and started == [sid]
    # report.updated (a re-grade): the integrity part is rebuilt, the check is not started a second time
    assert _webhook(env, sid, 2, "report.updated", {"report": report}) == "applied"
    assert env.session(sid).report["integrity"]["total"] == 1 and started == [sid]


def test_browser_p2_report_has_the_integrity_part(env, monkeypatch, p2):
    monkeypatch.setattr(sv, "start_server_proctor", lambda s: None)
    monkeypatch.setattr(config, "AI_BRIDGE_KEY", "")  # the backend's own grader
    sid = _p2(env, status="evaluating")
    env.add_event(sid, kind="tab_switch", episode="t1", counted=True)
    sv.run_post_session(sid)
    rep = env.session(sid).report
    if p2:
        assert rep["integrity"]["total"] == 1
    else:
        assert (rep["integrity"], rep["integrity_note"]) == (None, "Not proctored.")


def test_grader_never_gets_proctoring_keys(env, monkeypatch, p2):
    sent = {}

    def bridge(path, payload, timeout):
        sent.update(payload)
        return {"score": 70, "items": []}, False
    monkeypatch.setattr(evaluator, "_bridge", bridge)
    sid = _p2(env, status="evaluating")
    env.add_event(sid, kind="tab_switch", episode="t1", counted=True)
    with env.db_session() as d:
        ctx = sv.evidence_ctx(d, d.get(PhaseSession, sid))
    assert ctx["proctored"] is p2
    rep = evaluator.evaluate(ctx)
    assert sent and not {"events", "proctored", "server_checking", "server_not_checked"} & set(sent)
    assert (rep["integrity"] is not None) is p2


@pytest.mark.parametrize("status", ["skipped", "canceled", "evaluating"])
def test_p2_never_consented_shows_no_integrity_part(env, p2, status):
    # skipped, canceled, or ended by HR from "invited": nobody was watched, so no empty block and "not proctored" stays
    sid = _p2(env, consent=False, live={}, status=status)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        assert sv.session_dict(d, s)["integrity"] is None and sv.rollup_input(d, s.case)[0]["proctored"] is False


def test_catch_up_report_gets_the_integrity_part(env, monkeypatch, p2):
    started = []
    monkeypatch.setattr(sv, "start_server_proctor", lambda s: started.append(s))
    sid = _voice(env)
    env.add_event(sid, kind="tab_switch", episode="t1", counted=True)
    report = {"overall": {"score": 4.0, "score_100": 80}, "criteria": [], "sections": {"questions": []}}

    def call(method, path, body=None, timeout=None):
        return report if path.endswith("/report") else {"state": "completed", "progress": None}
    monkeypatch.setattr(orch, "_call", call)
    monkeypatch.setattr("backend.app.db.db_session", env.db_session)
    orch.catch_up(sid)
    s = env.session(sid)
    assert s.report["score"] == 80 and s.status == "done"
    assert (s.report["integrity"] is not None) is p2 and started == ([sid] if p2 else [])


def test_post_session_rebuild_from_the_inspector_report_keeps_the_integrity_part(env, monkeypatch, p2):
    # run_post_session on a voice phase (a scorecard, a re-evaluate): rebuilt from report_v2, never re-graded, and the
    # integrity part of a proctored Phase 2 is computed again from the rows
    monkeypatch.setattr(sv, "start_server_proctor", lambda s: None)
    sid = _voice(env)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status = "evaluating"
        s.live = {**s.live, "server_proctor": {"not_checked": []},
                  "orch": {**s.live["orch"], "report_v2": {"overall": {"score": 4.0, "score_100": 80}}}}
    env.add_event(sid, kind="tab_switch", episode="t1", counted=True)
    monkeypatch.setattr(sv.evaluator, "evaluate", lambda ctx: pytest.fail("a voice phase is never re-graded here"))
    sv.run_post_session(sid)
    rep = env.session(sid).report
    assert rep["score"] == 80
    assert (rep["integrity"] or {}).get("total") == (1 if p2 else None)


def test_rollup_says_phase_2_not_proctored_only_when_it_is_not(env, p2):
    phases = [{"order": 1, "type": "oa", "status": "done", "score": 80, "proctored": True},
              {"order": 2, "type": "screening", "status": "done", "score": 75, "proctored": p2}]
    note = evaluator.rollup(phases, "en")["integrity_overview"]
    assert ("(Phase 2 not proctored)" in note) is (not p2)


def test_case_and_session_views(env, p2):
    sid = _p2(env)
    env.add_event(sid, kind="tab_switch", episode="t1", counted=True)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        sd = sv.session_dict(d, s)
        cd = sv.case_dict(d, s.case)
        ri = sv.rollup_input(d, s.case)
    assert (sd["proctoring_allowed"], sd["proctored"]) == (p2, p2)
    assert (sd["integrity"] is not None) is p2
    assert cd["integrity"]["unreviewed"] == (1 if p2 else 0)
    assert ri[0]["proctored"] is p2 and (ri[0]["integrity"] is not None) is p2


def test_room_info_and_live_integrity(env, p2):
    sid = _p2(env)
    hr_actor = security.Actor("hr", "hr-1", {})
    with env.db_session() as d:
        assert room.room_info(sid, hr_actor, db=d)["proctored"] is p2
        assert room.live_integrity(sid, hr_actor, db=d)["proctored"] is p2


# ─── HR: the profile of a P2 phase ───────────────────────────────────────────

def test_structure_keeps_the_p2_profile_only_when_on(env, p2):
    sid = _p2(env, status="draft", live={})
    st = {"screening": {"questions": [{"text": "Why us?"}]}, "proctoring": "strict"}
    with env.db_session() as d:
        out = hr.put_structure(sid, hr.StructureIn(structure=st), db=d)
    assert out["structure"].get("proctoring") == ("strict" if p2 else None)
    with env.db_session() as d:
        out = hr.put_structure(sid, hr.StructureIn(structure={**st, "proctoring": "bogus"}), db=d)
    assert out["structure"].get("proctoring") == ("standard" if p2 else None)


def test_p1_p3_structure_unchanged(env, p2):
    sid, _ = env.make(type_="interview", report=False)
    with env.db_session() as d:
        d.get(PhaseSession, sid).status = "draft"
    with env.db_session() as d:
        assert hr.put_structure(sid, hr.StructureIn(structure={"proctoring": "off"}), db=d)["structure"]["proctoring"] == "off"
    with env.db_session() as d:
        rows = d.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid)).all()
    assert rows == []
