"""The risk brain adapter (#33): what the backend sends to ai-services POST /api/v1/bridge/integrity, when it asks (after
the commit, never under a row lock), what it stores, the counts the brain also drops, the roll-up, the OA focus marks and
the review fixes (bulk dismiss keeps a confirmation, reviewed_by). Plain pytest on SQLite (the `env` fixture of
test_server_proctor.py), httpx.post replaced, no network. Run from the repo root:
    python -m pytest -q tests/test_risk_brain.py
"""
from datetime import timedelta

import pytest
from fastapi import HTTPException

from test_server_proctor import T0, T0S, Reply, env  # noqa: F401 — the fixture
from backend.app import config, evaluator, security, services as sv
from backend.app.entities import Case, IntegrityEvent, PhaseSession, RecordingPart, Segment, User
from backend.app.routes import candidate, hr, reports


def brain(level="medium", findings=(), provisional=False, note="Risk: medium."):
    return {"level": level, "provisional": provisional, "reasons": ["Two phones seen."], "findings": list(findings),
            "coverage": {"checked": ["face", "focus", "recording"], "not_checked": []}, "note": note}


def finding(level="high", ids=(), t=None, rule="R1"):
    return {"rule": rule, "level": level, "text": "phone", "event_ids": list(ids), "t": T0S + 30 if t is None else t}


def integrity_calls(env):
    return [c for c in env.bridge.calls if c["url"].endswith("/integrity")]


def request_of(env, sid):
    with env.db_session() as d:
        return sv.risk_request(d, d.get(PhaseSession, sid))


# ─── the request ──────────────────────────────────────────────────────────────────────────────────────────────────────

def test_request_has_epoch_times_whitelisted_details_and_every_part(env):
    sid, _ = env.make(parts=(("ready", 0, 150), ("deleted", 150, 300)))
    b = env.add_event(sid, "device_change", "dev", 5, 5, details={"inventory": True, "devices": [{"label": "Lan's cam"}],
                                                                  "note": "free text"})
    g = env.add_event(sid, "gaze_away", "g", 10, 20, details={"reason": "no_face", "server_check": "seen"})
    with env.db_session() as d:
        d.get(IntegrityEvent, g).ended_at = None
        d.get(PhaseSession, sid).live = {"server_proctor": {"not_checked": ["server_audio"]}}
    req = request_of(env, sid)
    assert (req["phase"], req["language"], req["started_at"], req["ended_at"]) == ("oa", "en", T0S, T0S + 300)
    assert req["recording_parts"] == [{"started_at": T0S, "ended_at": T0S + 150}, {"started_at": T0S + 150, "ended_at": T0S + 300}]
    assert (req["server_checking"], req["server_checked"], req["not_checked"]) == (False, True, ["server_audio"])
    evs = {e["id"]: e for e in req["events"]}
    assert evs[b]["details"] == {"inventory": True}  # never a device label or a free text
    assert evs[g]["details"] == {"reason": "no_face", "server_check": "seen"}
    assert (evs[g]["started_at"], evs[g]["ended_at"], evs[g]["source"]) == (T0S + 10, None, "browser")
    assert "Lan" not in str(req)


@pytest.mark.parametrize("live,checked,not_checked", [
    ({}, False, []),  # no check stored: never inferred
    ({"server_proctor": {"not_checked": ["server_video"]}}, False, ["server_video"]),
    ({"server_checking": True}, False, []),
])
def test_server_checked_only_when_said(env, live, checked, not_checked):
    sid, _ = env.make()
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = live
    req = request_of(env, sid)
    assert (req["server_checked"], req["not_checked"]) == (checked, not_checked)
    assert req["server_checking"] is bool(live.get("server_checking"))


@pytest.mark.parametrize("kw", [{"proctoring": "off"}, {"report": False}])
def test_no_request_when_not_proctored_or_no_report(env, kw):
    sid, _ = env.make(**kw)
    assert request_of(env, sid) is None


def test_vietnamese_case_and_oa_focus_and_task_results(env):
    sid, _ = env.make()
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.case.language = "vi"
        s.oa_state = {"focus": [{"task_id": "q1", "at": T0S + 1}, {"task_id": "c1", "at": T0S + 60}, {"bad": 1}],
                      "result": {"coding": [{"task_id": "c1", "passed": 3, "total": 3}, {"task_id": "c2", "passed": 0, "total": 0}]}}
    req = request_of(env, sid)
    assert req["language"] == "vi"
    assert req["focus"] == [{"task_id": "q1", "at": T0S + 1}, {"task_id": "c1", "at": T0S + 60}]
    assert req["task_results"] == [{"task_id": "c1", "all_passed": True}, {"task_id": "c2", "all_passed": False}]


def test_interview_stations_end_at_the_phase_end_when_open(env):
    sid, _ = env.make(type_="interview")
    with env.db_session() as d:
        d.add(Segment(session_id=sid, order=1, kind="coding", started_at=T0, ended_at=T0 + timedelta(seconds=100)))
        d.add(Segment(session_id=sid, order=2, kind="qa", started_at=T0 + timedelta(seconds=100), ended_at=None))
    assert request_of(env, sid)["stations"] == [{"t0": T0S, "t1": T0S + 100, "kind": "coding"},
                                                {"t0": T0S + 100, "t1": T0S + 300, "kind": "qa"}]


def test_screening_answer_windows_are_relative_to_the_orchestrators_time_zero(env, monkeypatch):
    monkeypatch.setattr(config, "P2_PROCTORING", True)
    sid, _ = env.make(type_="screening")
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"consent_proctored": True, "orch": {"t0": T0S, "answers": {
            "q2": {"asked_at_s": 100, "answer_start_s": 110.5, "answer_end_s": None},
            "q1": {"asked_at_s": 10, "answer_start_s": 15, "answer_end_s": 60},
            "q3": {"asked_at_s": None}}}}
    assert request_of(env, sid)["answer_windows"] == [
        {"question_id": "q1", "asked_at": T0S + 10, "start": T0S + 15, "end": T0S + 60},
        {"question_id": "q2", "asked_at": T0S + 100, "start": T0S + 110.5, "end": None}]


# ─── when it is asked: after the commit of every integrity refresh ───────────────────────────────────────────────────

def test_a_review_drops_the_old_risk_and_queues_the_brain_after_its_commit(env, risk_jobs):
    sid, _ = env.make()
    b = env.add_event(sid, "phone_detected", "b", 10, 20)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.report = {**s.report, "integrity": {"total": 1, "risk": {"level": "high"}}}
    with env.db_session() as d:
        hr.review_event(sid, b, hr.ReviewIn(review_status="dismissed"), db=d)
        d.commit()
    assert "risk" not in env.session(sid).report["integrity"]  # read off the old evidence: gone until asked again
    assert risk_jobs == [sid]


@pytest.mark.parametrize("why", ["proctoring_off", "bridge_off"])
def test_no_brain_job_when_off(env, risk_jobs, monkeypatch, why):
    if why == "bridge_off":
        monkeypatch.setattr(config, "AI_BRIDGE_KEY", "")
    sid, _ = env.make(proctoring="off" if why == "proctoring_off" else "standard")
    b = env.add_event(sid, "phone_detected", "b", 10, 20)
    with env.db_session() as d:
        hr.review_event(sid, b, hr.ReviewIn(review_status="dismissed"), db=d)
        d.commit()
    assert risk_jobs == []


def test_a_rolled_back_refresh_queues_nothing(env, risk_jobs):
    sid, _ = env.make()
    with env.db_session() as d:
        s = sv.lock_session(d, sid)
        assert sv._refresh_from_live(d, s)
        d.rollback()
    assert risk_jobs == []


# ─── run_risk: stored, fallback, newer evidence ──────────────────────────────────────────────────────────────────────

def test_run_risk_stores_the_verdict_and_its_note(env):
    sid, _ = env.make()
    b = env.add_event(sid, "phone_detected", "b", 10, 20)
    env.bridge.reply = Reply(200, brain("high", [finding("high", [b]), {"level": "low"}, "junk"], note="Mức: cao."))
    sv.run_risk(sid)
    [call] = integrity_calls(env)
    assert call["timeout"] == evaluator.RISK_TIMEOUT == 3
    assert call["headers"] == {"X-Service-Key": "k-test"}
    assert call["json"] == request_of(env, sid)
    rep = env.session(sid).report
    assert rep["integrity_note"] == "Mức: cao."
    rk = rep["integrity"]["risk"]
    assert (rk["level"], rk["provisional"], [f["event_ids"] for f in rk["findings"]]) == ("high", False, [[b]])
    assert "note" not in rk and rep["integrity"]["total"] == 0  # the old keys are kept as they were
    assert [k for k, _ in env.published] == ["integrity_updated"]


@pytest.mark.parametrize("reply", [Reply(500, {}), Reply(413, {"detail": "too_many_events"}), Reply(200, {"level": "bad"}),
                                   Reply(200, []), TimeoutError("slow")], ids=["500", "413", "bad_level", "not_object", "error"])
def test_any_failure_keeps_the_old_block(env, reply):
    sid, _ = env.make()
    before = env.session(sid).report
    env.bridge.reply = reply
    sv.run_risk(sid)
    assert env.session(sid).report == before
    assert env.published == []


def test_newer_evidence_meanwhile_asks_again_with_it(env, monkeypatch):
    sid, _ = env.make()
    first = []

    def answer(url, **kw):
        env.bridge.calls.append({"url": url, **kw})
        if not first:  # a review lands while the brain answers
            first.append(1)
            env.add_event(sid, "tab_switch", "late", 40, 41)
            return Reply(200, brain("low"))
        return Reply(200, brain("medium"))

    monkeypatch.setattr(evaluator.httpx, "post", answer)
    sv.run_risk(sid)
    calls = integrity_calls(env)
    assert len(calls) == 2 and len(calls[1]["json"]["events"]) == 1
    assert env.session(sid).report["integrity"]["risk"]["level"] == "medium"


# ─── the counts drop what the brain drops ───────────────────────────────────────────────────────────────────────────

def test_counts_and_block_drop_the_events_the_server_took_back(env):
    sid, _ = env.make()
    env.add_event(sid, "multiple_faces", "poster", 10, 20, details={"server_static": True})
    env.add_event(sid, "gaze_away", "unseen", 30, 40, details={"server_check": "not_seen"})
    env.add_event(sid, "gaze_away", "seen", 50, 60, details={"server_check": "seen"})
    env.add_event(sid, "multiple_faces", "srv", 70, 80, details={"source": "server", "server_static": True})
    with env.db_session() as d:
        evs = [sv.event_dict(e) for e in d.query(IntegrityEvent).filter_by(session_id=sid)]
        counts = sv.integrity_counts(d, sid)
    block, _ = evaluator.integrity_block(evs)
    assert (block["total"], block["counts"]) == (2, {"gaze_away": 1, "multiple_faces": 1})
    assert counts["total"] == counts["unreviewed"] == 2


# ─── roll-up ────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_rollup_counts_unreviewed_events_of_high_findings_only(env):
    sid, _ = env.make()
    a = env.add_event(sid, "phone_detected", "a", 10, 20)
    b = env.add_event(sid, "phone_detected", "b", 30, 40, review_status="confirmed")
    c = env.add_event(sid, "gaze_away", "c", 50, 60)  # only in a medium finding
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.report = {**s.report, "integrity": {"risk": {"level": "high", "findings": [
            finding("high", [a, b]), finding("high", [a]), finding("medium", [c])]}}}
    with env.db_session() as d:
        [p] = sv.rollup_input(d, d.get(PhaseSession, sid).case)
    assert (p["risk_level"], p["risk_high_unreviewed"]) == ("high", 1)


def test_rollup_text_keeps_the_recommendation():
    base = {"type": "oa", "status": "done", "score": 90, "hr_decision": "pass", "proctored": True}
    phases = [dict(base, order=1, risk_level="low"), dict(base, order=3, type="interview", risk_level="high",
                                                          risk_high_unreviewed=2)]
    r = evaluator.rollup(phases, "en")
    assert r["recommendation"] == "hire"  # the brain never changes it
    assert (r["risk_level"], r["risk_high_unreviewed"]) == ("high", 2)
    assert "risk high, 2 high-risk moment(s) not reviewed" in r["integrity_overview"]
    assert any("High integrity risk in phase 3" in x for x in r["risks"])
    assert evaluator.rollup([dict(base, order=1, risk_level="low"), dict(base, order=2, risk_level="insufficient")],
                            "en")["risk_level"] == "insufficient"
    assert evaluator.rollup([dict(base, order=1)], "en")["risk_level"] is None


# ─── report: ▶ for each finding ─────────────────────────────────────────────────────────────────────────────────────

def test_report_gives_each_finding_a_jump_also_without_events(env):
    sid, ids = env.make()
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.report = {**s.report, "integrity": {"risk": {"level": "medium", "findings": [
            finding("medium", [], t=T0S + 100, rule="R6")]}}}
        cid = s.case_id
    with env.db_session() as d:
        out = reports.final_report(cid, db=d)
    [f] = out["phases"][0]["report"]["integrity"]["risk"]["findings"]
    assert (f["jump"]["recording_id"], f["jump"]["seek_s"]) == (ids[0], 95.0)


# ─── review fixes: bulk keeps a confirmation, reviewed_by ────────────────────────────────────────────────────────────

def test_bulk_dismiss_keeps_confirmed_rows_and_records_the_reviewer(env):
    sid, _ = env.make()
    a = env.add_event(sid, "gaze_away", "a", 10, 20, review_status="confirmed")
    b = env.add_event(sid, "gaze_away", "b", 30, 40)
    with env.db_session() as d:
        u = User(email="hr@voxhire.local", password_hash="x")
        d.add(u)
        d.flush()
        uid = u.id
    who = security.Actor("hr", uid, {})
    with env.db_session() as d:
        assert hr.bulk_review(sid, hr.BulkReviewIn(kind="gaze_away", review_status="dismissed"), db=d, a=who) == {"updated": 1}
    evs = env.events_of(sid)
    assert evs["a"].review_status == "confirmed" and "reviewed_by" not in evs["a"].details
    assert evs["b"].review_status == "dismissed" and evs["b"].details["reviewed_by"] == "hr@voxhire.local"
    with env.db_session() as d:
        out = hr.review_event(sid, a, hr.ReviewIn(review_status="unreviewed"), db=d, a=who)
    assert out["reviewed_by"] == "hr@voxhire.local"


# ─── OA focus marks ─────────────────────────────────────────────────────────────────────────────────────────────────

def _running_oa(env):
    sid, _ = env.make()
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status = "in_progress"
        s.oa_state = {"snapshot": {"quiz": [{"ref": "q1"}], "coding": [{"ref": "c1"}]},
                      "deadline": (sv.now() + timedelta(hours=1)).isoformat()}
        v = s.link_version
    return sid, security.Actor("candidate", sid, {"v": v})


def _focus(env, sid, who, task, at_ms=None):
    at = sv.now().timestamp() * 1000 if at_ms is None else at_ms
    with env.db_session() as d:
        return candidate.oa_focus(sid, candidate.FocusIn(task_id=task, at=at, client_now=at), a=who, db=d)


def test_focus_marks_are_stored_once_per_switch(env):
    sid, who = _running_oa(env)
    for task in ("q1", "q1", "c1", "q1"):
        _focus(env, sid, who, task)
    marks = env.session(sid).oa_state["focus"]
    assert [m["task_id"] for m in marks] == ["q1", "c1", "q1"]
    assert all(abs(m["at"] - sv.now().timestamp()) < 5 for m in marks)


def test_focus_refuses_an_unknown_task_and_a_finished_test(env):
    sid, who = _running_oa(env)
    with pytest.raises(HTTPException) as e:
        _focus(env, sid, who, "nope")
    assert e.value.status_code == 404
    with env.db_session() as d:
        d.get(PhaseSession, sid).status = "evaluating"
    with pytest.raises(HTTPException) as e:
        _focus(env, sid, who, "q1")
    assert e.value.status_code == 409


def test_focus_keeps_the_last_marks_only(env, monkeypatch):
    monkeypatch.setattr(sv, "RISK_FOCUS_MAX", 3)
    sid, who = _running_oa(env)
    for task in ("q1", "c1", "q1", "c1", "q1"):
        _focus(env, sid, who, task)
    assert [m["task_id"] for m in env.session(sid).oa_state["focus"]] == ["q1", "c1", "q1"]


# ─── after the review (#33 follow-ups) ──────────────────────────────────────────────────────────────────────────────

def _risk_models():
    """ai-services' own request model, loaded from its file (pydantic only): the backend's request must validate."""
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "ai-services" / "app" / "proctor" / "risk_models.py"
    spec = importlib.util.spec_from_file_location("risk_models_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("type_", ["oa", "interview", "screening"])
def test_request_validates_against_the_brains_model(env, monkeypatch, type_):
    monkeypatch.setattr(config, "P2_PROCTORING", True)
    sid, _ = env.make(type_=type_, parts=(("ready", 0, 150), ("deleted", 150, 300)))
    env.add_event(sid, "tab_switch", "t", 10, 20, details={"via": "blur", "note": "x", "internal": True})
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.live = {"consent_proctored": True, "server_proctor": {"not_checked": []},
                  "orch": {"t0": T0S, "answers": {"q1": {"asked_at_s": 1, "answer_start_s": True, "answer_end_s": 9}}}}
        s.oa_state = {"focus": [{"task_id": "c1", "at": T0S}], "result": {"coding": [{"task_id": "c1", "passed": 1, "total": 2}]}}
        if type_ == "interview":
            d.add(Segment(session_id=sid, order=1, kind="qa", started_at=T0, ended_at=None))
    req = _risk_models().RiskRequest.model_validate(request_of(env, sid))
    assert req.phase == type_ and req.server_checked is True
    assert req.events[0].details == {"internal": True}


def test_the_job_is_queued_only_when_the_refresh_commits(env, risk_jobs):
    sid, _ = env.make()
    with env.db_session() as d:
        s = sv.lock_session(d, sid)
        assert sv._refresh_from_live(d, s)
        d.flush()
        assert risk_jobs == []  # nothing before the commit: the brain never sees uncommitted evidence
    assert risk_jobs == [sid]


def test_the_server_checks_finish_asks_the_brain_again(env, risk_jobs):
    sid, _ = env.make()
    sv.run_server_proctor(sid)  # the provisional verdict is replaced after the check
    assert risk_jobs == [sid]


def test_evidence_that_keeps_moving_writes_nothing(env, monkeypatch):
    sid, _ = env.make()
    n = []

    def answer(url, **kw):
        env.bridge.calls.append({"url": url, **kw})
        n.append(1)
        env.add_event(sid, "tab_switch", f"t{len(n)}", 40 + len(n), 41 + len(n))
        return Reply(200, brain("low"))

    monkeypatch.setattr(evaluator.httpx, "post", answer)
    sv.run_risk(sid)
    assert len(n) == sv.RISK_TRIES
    assert "risk" not in env.session(sid).report["integrity"]


def test_an_orchestrator_checkpoint_counts_as_the_brain_counts_it():
    # the brain exempts only the server's own events (risk._from_server): a checkpoint the server did not see is dropped
    assert evaluator.server_rejected("multiple_faces", {"source": "orchestrator", "server_check": "not_seen"})
    assert not evaluator.server_rejected("multiple_faces", {"source": "server", "server_static": True})


def test_a_server_event_rerun_keeps_its_reviewer(env):
    sid, _ = env.make()
    with env.db_session() as d:
        e = sv._upsert_server_event(d, sid, {"kind": "phone_detected", "episode_id": "srv:1", "start_ts": T0S, "end_ts": T0S + 5,
                                             "counted": True, "details": {}}, {}, {})
        e.details = {**e.details, "reviewed_by": "hr@voxhire.local"}
        d.flush()
        again = sv._upsert_server_event(d, sid, {"kind": "phone_detected", "episode_id": "srv:1", "start_ts": T0S,
                                                 "end_ts": T0S + 6, "counted": True, "details": {"x": 1}}, {"srv:1": e}, {})
        assert again.details["reviewed_by"] == "hr@voxhire.local" and again.details["x"] == 1


def test_the_page_cannot_send_server_owned_details(env, monkeypatch):
    from backend.app.routes import room
    monkeypatch.setattr(room.events, "publish", lambda *a, **k: None)
    sid, _ = env.make()
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status = "in_progress"
        who = security.Actor("candidate", sid, {"v": s.link_version})
    body = room.ProctorIn(episode_id="e1", kind="multiple_faces", phase="start", client_now=1e12, at=1e12,
                          details={"faces": 2, "server_static": True, "server_check": "not_seen", "source": "server",
                                   "reviewed_by": "me", "stale": True})
    with env.db_session() as d:
        out = room.proctor_event(sid, body, a=who, db=d)
    assert out["details"] == {"faces": 2}


def test_a_late_end_of_a_graded_phase_asks_the_brain(env, risk_jobs, monkeypatch):
    from backend.app.routes import room
    monkeypatch.setattr(room.events, "publish", lambda *a, **k: None)
    sid, _ = env.make()  # evaluating, with a report
    env.add_event(sid, "tab_switch", "late", 10, 20)
    with env.db_session() as d:
        who = security.Actor("candidate", sid, {"v": d.get(PhaseSession, sid).link_version})
    with env.db_session() as d:
        room.proctor_event(sid, room.ProctorIn(episode_id="late", kind="tab_switch", phase="end", client_now=1e12, at=1e12),
                           a=who, db=d)
    assert risk_jobs == [sid]


def test_a_rollup_made_from_an_older_input_is_made_again(env, monkeypatch):
    sid, _ = env.make()
    with env.db_session() as d:
        cid = d.get(PhaseSession, sid).case_id
    seen = []

    def rollup(data, lang):
        seen.append(data[0]["risk_level"])
        if len(seen) == 1:  # the risk job writes while this (older) run waits for its LLM call
            with env.db_session() as d:
                s = d.get(PhaseSession, sid)
                s.report = {**s.report, "integrity": {"risk": {"level": "medium", "findings": []}}}
        return {"risk_level": data[0]["risk_level"]}

    monkeypatch.setattr(evaluator, "rollup", rollup)
    sv.run_rollup(cid)
    assert seen == [None, "medium"]
    with env.db_session() as d:
        assert d.get(Case, cid).rollup == {"risk_level": "medium"}
