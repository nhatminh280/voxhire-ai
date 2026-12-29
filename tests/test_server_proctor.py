"""The server video check job (services.run_server_proctor): when it runs, what it stores, and that it never delays the
report. Plain pytest: SQLite in memory stands in for the database, httpx.post and subprocess.run are replaced, no network.
Run from the repo root:
    python -m pytest -q tests/test_server_proctor.py        (needs backend/requirements.txt + pytest)
"""
import json
import logging
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import config, db as dbmod, evaluator, security, services as sv  # noqa: E402
from backend.app.entities import (Activity, Candidate, Case, IntegrityEvent, Participant, PhaseSession, RecordingPart,  # noqa: E402
                                  RescheduleRequest)
from backend.app.routes import candidate, hr, room  # noqa: E402

URL = "http://ai-services:8001"
T0 = datetime(2026, 11, 20, 9, 0, 0, tzinfo=timezone.utc)
T0S = T0.timestamp()
SECRET_WORDS = "mật khẩu bí mật của ứng viên Lan"


class Reply:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body
        self.content = b"" if status == 204 else b"x"

    def json(self):
        return self._body


class Bridge:
    """Stands in for httpx.post: records every call, answers with `reply` (an exception is raised)."""

    def __init__(self):
        self.calls = []
        self.reply = Reply(200, result())

    def __call__(self, url, **kw):
        self.calls.append({"url": url, **kw})
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def new_event(kind="phone_detected", start=60.0, end=70.0, eid="srv:aaaa", counted=True, conf=0.9, thumbs=(61.0,), **details):
    return {"kind": kind, "start_ts": T0S + start, "end_ts": T0S + end, "confidence": conf, "counted": counted,
            "details": details, "thumb_ts": [T0S + t for t in thumbs], "episode_id": eid}


def result(events=(), checks=(), not_checked=()):
    return {"new_events": list(events), "checks": list(checks),
            "coverage": {"video_s": 300.0, "analyzed_s": 300.0, "not_checked": list(not_checked)},
            "timing": {"cpu_s": 1.0, "wall_s": 2.0}}


@pytest.fixture
def env(monkeypatch, tmp_path):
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
    e.engine = engine
    e.db_session = db_session
    e.bridge = Bridge()
    e.sleeps = []
    e.published = []
    e.ffmpeg = []
    e.ffmpeg_ok = True
    e.media = tmp_path
    monkeypatch.setattr(sv, "db_session", db_session)
    monkeypatch.setattr(config, "AI_SERVICES_URL", URL)
    monkeypatch.setattr(config, "AI_BRIDGE_KEY", "k-test")
    monkeypatch.setattr(config, "MEDIA_DIR", str(tmp_path))
    monkeypatch.setattr(evaluator.httpx, "post", e.bridge)
    monkeypatch.setattr(sv, "_sleep", lambda s: e.sleeps.append(s))
    monkeypatch.setattr(sv.events, "publish", lambda kind, **kw: e.published.append((kind, kw)))
    monkeypatch.setattr(sv, "schedule_rollup", lambda cid: None)

    def fake_run(cmd, **kw):
        e.ffmpeg.append(cmd)
        out = cmd[-1]
        if e.ffmpeg_ok and str(out).endswith(".jpg"):
            Path(out).write_bytes(b"\xff\xd8jpg")
        return type("P", (), {"returncode": 0 if e.ffmpeg_ok else 1})()

    monkeypatch.setattr(sv.subprocess, "run", fake_run)

    def make(type_="oa", proctoring="standard", consent=True, parts=(("ready", 0, 300),), report=True, **structure):
        with db_session() as d:
            cand = Candidate(full_name="Lan")
            d.add(cand)
            d.flush()
            case = Case(candidate_id=cand.id, candidate_name="Lan", position="Dev")
            d.add(case)
            d.flush()
            st = {"proctoring": proctoring, **structure}
            s = PhaseSession(case_id=case.id, order=1, type=type_, mode="proctored" if type_ != "screening" else "ai_led",
                             status="evaluating", structure=st, started_at=T0, ended_at=T0 + timedelta(seconds=300),
                             consent_at=T0 if consent else None, live={},
                             report={"version": 2, "integrity": {"total": 0}, "integrity_note": "x"} if report else None)
            d.add(s)
            d.flush()
            ids = []
            for status, a, b in parts:
                p = RecordingPart(session_id=s.id, started_at=T0 + timedelta(seconds=a), ended_at=T0 + timedelta(seconds=b),
                                  last_chunk_at=T0 + timedelta(seconds=b), chunks=3, status=status)
                d.add(p)
                d.flush()
                ids.append(p.id)
                if status == "ready":
                    f = tmp_path / s.id / "rec" / f"{p.id}.webm"
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_bytes(b"\x1aE\xdf\xa3webm")
            return s.id, ids

    def add_event(sid, kind="gaze_away", episode="ep1", start=10.0, end=20.0, details=None, **cols):
        with db_session() as d:
            ev = IntegrityEvent(session_id=sid, episode_id=episode, kind=kind, severity=room.SEVERITY.get(kind, "medium"),
                                started_at=T0 + timedelta(seconds=start), ended_at=T0 + timedelta(seconds=end),
                                details=details or {}, **cols)
            d.add(ev)
            d.flush()
            return ev.id

    def events_of(sid):
        with db_session() as d:
            return {x.episode_id: x for x in d.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid))}

    def session(sid):
        with db_session() as d:
            return d.get(PhaseSession, sid)

    e.make, e.add_event, e.events_of, e.session = make, add_event, events_of, session
    return e


# ─── 1. when it runs ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("kw", [
    {"type_": "screening"},
    {"proctoring": "off"},
    {"consent": False},
    {"type_": "oa", "off_bridge": True},
], ids=["screening", "proctoring_off", "no_consent", "bridge_off"])
def test_skipped_for_screening_or_no_consent_or_off(env, monkeypatch, kw):
    if kw.pop("off_bridge", False):
        monkeypatch.setattr(config, "AI_BRIDGE_KEY", "")
    sid, _ = env.make(**kw)
    sv.run_server_proctor(sid)
    assert env.bridge.calls == []
    assert env.sleeps == []
    assert "server_checking" not in env.session(sid).live
    assert env.events_of(sid) == {}


def test_interview_and_oa_are_eligible(env):
    for t in ("oa", "interview"):
        sid, _ = env.make(type_=t)
        assert sv.server_proctor_enabled(env.session(sid))


# ─── 2. waiting, request ─────────────────────────────────────────────────────

def test_waits_for_parts_then_calls(env, monkeypatch):
    sid, ids = env.make(parts=(("ready", 0, 150), ("processing", 150, 300)))
    n = []

    def sleeper(s):
        env.sleeps.append(s)
        n.append(s)
        if len(n) == 2:
            with env.db_session() as d:
                d.get(RecordingPart, ids[1]).status = "ready"
            f = env.media / sid / "rec" / f"{ids[1]}.webm"
            f.write_bytes(b"\x1aE\xdf\xa3webm")

    monkeypatch.setattr(sv, "_sleep", sleeper)
    sv.run_server_proctor(sid)
    assert env.sleeps == [10, 10]
    assert len(env.bridge.calls) == 1
    c = env.bridge.calls[0]
    assert c["url"] == f"{URL}/api/v1/bridge/proctor/analyze"
    assert c["headers"] == {"X-Service-Key": "k-test"}
    assert c["timeout"] == 360 and c["json"]["budget_s"] == 300  # 300 s of video: the 300 s floor + 60 s
    body = c["json"]
    assert body["session_id"] == sid and body["phase"] == "oa"
    assert body["started_at"] == T0S and body["ended_at"] == T0S + 300
    assert [p["path"] for p in body["parts"]] == [f"{sid}/rec/{i}.webm" for i in ids]
    assert body["parts"][1]["started_at"] == T0S + 150 and body["parts"][1]["ended_at"] == T0S + 300
    assert env.session(sid).live["server_checking"] is False


def test_wait_gives_up_after_180_s(env):
    sid, ids = env.make(parts=(("ready", 0, 150), ("processing", 150, 300)))
    sv.run_server_proctor(sid)
    assert env.sleeps == [10] * 18
    body = env.bridge.calls[0]["json"]
    assert [p["path"] for p in body["parts"]] == [f"{sid}/rec/{ids[0]}.webm"]  # the part that never got ready is left out


def test_browser_events_are_sent_in_epoch_seconds(env):
    sid, _ = env.make()
    eid = env.add_event(sid, "gaze_away", "ep1", 10, 20)
    env.add_event(sid, "tab_switch", "ep2", 30, 31)
    sv.run_server_proctor(sid)
    sent = env.bridge.calls[0]["json"]["browser_events"]
    assert {"id": eid, "kind": "gaze_away", "started_at": T0S + 10, "ended_at": T0S + 20} in sent


# ─── 3. storing events ───────────────────────────────────────────────────────

def test_new_server_event_is_stored_as_returned(env):
    sid, _ = env.make()
    env.bridge.reply = Reply(200, result([
        new_event("phone_detected", 60, 70, "srv:p1", counted=True, conf=0.9),
        new_event("low_light", 100, 160, "srv:l1", counted=False, conf=0.4, thumbs=()),
        new_event("multiple_faces", 5, 9, "srv:m1", counted=False, conf=0.8, static=True, thumbs=()),
    ]))
    sv.run_server_proctor(sid)
    evs = env.events_of(sid)
    p = evs["srv:p1"]
    assert (p.kind, p.severity, p.counted) == ("phone_detected", "high", True)
    assert p.details["source"] == "server" and p.details["confidence"] == 0.9
    assert p.started_at.replace(tzinfo=timezone.utc) == T0 + timedelta(seconds=60)
    assert p.review_status == "unreviewed"
    assert evs["srv:l1"].counted is False and evs["srv:l1"].severity == "low"
    assert evs["srv:m1"].counted is False and evs["srv:m1"].severity == "high"  # existing severity kept
    assert evs["srv:m1"].details["static"] is True


def test_upsert_keeps_review(env):
    sid, _ = env.make()
    env.bridge.reply = Reply(200, result([new_event(eid="srv:p1", conf=0.6)]))
    sv.run_server_proctor(sid)
    with env.db_session() as d:
        e = d.scalars(select(IntegrityEvent).where(IntegrityEvent.episode_id == "srv:p1")).one()
        e.review_status, e.review_note, e.reviewed_at = "confirmed", "yes, a phone", T0 + timedelta(hours=1)
    env.bridge.reply = Reply(200, result([new_event(eid="srv:p1", conf=0.95, end=75.0)]))
    sv.run_server_proctor(sid)
    evs = env.events_of(sid)
    assert len(evs) == 1
    e = evs["srv:p1"]
    assert (e.review_status, e.review_note) == ("confirmed", "yes, a phone")
    assert e.reviewed_at is not None
    assert e.details["confidence"] == 0.95 and e.ended_at.replace(tzinfo=timezone.utc) == T0 + timedelta(seconds=75)


def test_rerun_no_duplicates(env):
    sid, _ = env.make()
    ev = [new_event(eid="srv:a"), new_event("face_absent", 100, 110, "srv:b", thumbs=())]
    env.bridge.reply = Reply(200, result(ev))
    sv.run_server_proctor(sid)
    sv.run_server_proctor(sid)
    assert sorted(env.events_of(sid)) == ["srv:a", "srv:b"]


def test_rerun_missing_server_events_deleted_or_marked_stale(env):
    sid, _ = env.make()
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a"), new_event("face_absent", 100, 110, "srv:b", thumbs=()),
                                          new_event("face_absent", 200, 210, "srv:c", thumbs=())]))
    sv.run_server_proctor(sid)
    with env.db_session() as d:
        d.scalars(select(IntegrityEvent).where(IntegrityEvent.episode_id == "srv:b")).one().review_status = "dismissed"
    gone = env.events_of(sid)["srv:a"]
    thumb_dir = env.media / sid / "integrity" / gone.id
    assert thumb_dir.exists()
    browser = env.add_event(sid, "gaze_away", "ep-browser", 1, 2)
    env.bridge.reply = Reply(200, result([new_event("face_absent", 200, 210, "srv:c", thumbs=())]))
    sv.run_server_proctor(sid)
    evs = env.events_of(sid)
    assert sorted(evs) == ["ep-browser", "srv:b", "srv:c"]  # srv:a (unreviewed) deleted, the browser event untouched
    assert not thumb_dir.exists()
    assert evs["srv:b"].details["stale"] is True and evs["srv:b"].review_status == "dismissed"
    assert "stale" not in evs["srv:c"].details
    assert evs["ep-browser"].id == browser and "stale" not in evs["ep-browser"].details


def test_stale_flag_is_cleared_when_the_event_comes_back(env):
    sid, _ = env.make()
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a")]))
    sv.run_server_proctor(sid)
    with env.db_session() as d:
        d.scalars(select(IntegrityEvent)).one().review_status = "confirmed"
    env.bridge.reply = Reply(200, result([]))
    sv.run_server_proctor(sid)
    assert env.events_of(sid)["srv:a"].details["stale"] is True
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a")]))
    sv.run_server_proctor(sid)
    assert "stale" not in env.events_of(sid)["srv:a"].details


def test_check_written_on_browser_event(env):
    sid, _ = env.make()
    eid = env.add_event(sid, "gaze_away", "ep1", 10, 20, details={"seen": 1})
    other = env.add_event(sid, "multiple_faces", "ep2", 30, 40)
    with env.db_session() as d:
        e = d.get(IntegrityEvent, eid)
        e.review_status, e.review_note, e.reviewed_at = "confirmed", "ok", T0 + timedelta(minutes=30)
    env.bridge.reply = Reply(200, result(checks=[{"event_id": eid, "server_check": "seen", "confidence": 0.8},
                                                 {"event_id": other, "server_check": "unknown", "confidence": 0.0}]))
    sv.run_server_proctor(sid)
    evs = env.events_of(sid)
    e = evs["ep1"]
    assert e.details == {"seen": 1, "server_check": "seen", "server_confidence": 0.8}
    assert (e.review_status, e.review_note) == ("confirmed", "ok")
    assert e.reviewed_at is not None
    assert evs["ep2"].details["server_check"] == "unknown" and evs["ep2"].review_status == "unreviewed"
    assert "source" not in e.details  # a browser event stays a browser event


# ─── 4. thumbnails ───────────────────────────────────────────────────────────

def test_thumbnails_use_part_offset_and_browser_layout(env):
    sid, ids = env.make(parts=(("ready", 0, 100), ("ready", 150, 300)))
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a", thumbs=(10.5, 160.25, 170, 180, 190))]))
    sv.run_server_proctor(sid)
    e = env.events_of(sid)["srv:a"]
    assert e.frames == 3  # at most three
    jpgs = sorted(p.name for p in (env.media / sid / "integrity" / e.id).iterdir())
    assert jpgs == ["0.jpg", "1.jpg", "2.jpg"]
    cmds = [c for c in env.ffmpeg if c[-1].endswith(".jpg")]
    assert len(cmds) == 3
    first, second = cmds[0], cmds[1]
    assert first[0] == "ffmpeg"
    assert float(first[first.index("-ss") + 1]) == 10.5
    assert first[first.index("-i") + 1] == str(env.media / sid / "rec" / f"{ids[0]}.webm")
    assert "-frames:v" in first and first[first.index("-frames:v") + 1] == "1"
    assert float(second[second.index("-ss") + 1]) == 10.25  # 160.25 - 150
    assert second[second.index("-i") + 1] == str(env.media / sid / "rec" / f"{ids[1]}.webm")
    assert first[-1] == str(env.media / sid / "integrity" / e.id / "0.jpg")


def test_failed_ffmpeg_is_skipped_not_fatal(env):
    sid, _ = env.make()
    env.ffmpeg_ok = False
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a", thumbs=(1, 2))]))
    sv.run_server_proctor(sid)
    assert env.events_of(sid)["srv:a"].frames == 0
    assert env.session(sid).live["server_checking"] is False


def test_ffmpeg_exception_is_skipped(env, monkeypatch):
    sid, _ = env.make()

    def boom(cmd, **kw):
        raise OSError(SECRET_WORDS)

    monkeypatch.setattr(sv.subprocess, "run", boom)
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a", thumbs=(1,))]))
    sv.run_server_proctor(sid)
    assert "srv:a" in env.events_of(sid)


# ─── 5. flag, report, errors ─────────────────────────────────────────────────

def test_flag_is_true_while_the_bridge_call_runs(env, monkeypatch):
    sid, _ = env.make()
    seen = []
    orig = env.bridge.__call__

    def spy(url, **kw):
        seen.append(env.session(sid).live.get("server_checking"))
        return orig(url, **kw)

    monkeypatch.setattr(evaluator.httpx, "post", spy)
    sv.run_server_proctor(sid)
    assert seen == [True]
    assert env.session(sid).live["server_checking"] is False


def test_report_integrity_recomputed_in_place(env):
    sid, _ = env.make()
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a"), new_event("recording_gap", 100, 140, "srv:g", thumbs=())],
                                         not_checked=["server_voice"]))
    sv.run_server_proctor(sid)
    s = env.session(sid)
    rep = s.report
    assert rep["version"] == 2  # the rest of the report is untouched
    assert rep["integrity"]["total"] == 2
    assert rep["integrity"]["counts"] == {"phone_detected": 1, "recording_gap": 1}
    assert rep["integrity"]["server_checking"] is False
    assert rep["integrity"]["not_checked"] == ["server_voice"]
    assert "phone" in rep["integrity_note"] and "gap" in rep["integrity_note"]
    assert ("integrity_updated", {"case_id": s.case_id, "session_id": sid}) in env.published
    assert not [k for k, _ in env.published if k == "report_ready"]


def test_bridge_error_marks_not_checked(env):
    sid, _ = env.make()
    keep = env.add_event(sid, "gaze_away", "ep1")
    for reply in (Reply(503, {}), httpx.ReadTimeout(SECRET_WORDS), Reply(204)):
        env.bridge.reply = reply
        sv.run_server_proctor(sid)
        s = env.session(sid)
        assert s.live["server_checking"] is False
        assert "server_video" in s.report["integrity"]["not_checked"]
        assert s.report["integrity"]["server_checking"] is False
        assert list(env.events_of(sid)) == ["ep1"] and env.events_of(sid)["ep1"].id == keep
        assert "server_check" not in env.events_of(sid)["ep1"].details


def test_logs_have_no_candidate_text_or_paths(env, caplog):
    sid, _ = env.make()
    env.bridge.reply = httpx.ReadTimeout(SECRET_WORDS)
    with caplog.at_level(logging.DEBUG):
        sv.run_server_proctor(sid)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert SECRET_WORDS not in text and "/rec/" not in text and ".webm" not in text and str(env.media) not in text


def test_error_while_storing_still_clears_the_flag(env, monkeypatch):
    sid, _ = env.make()
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a")]))

    def boom(*a, **k):
        raise RuntimeError(SECRET_WORDS)

    monkeypatch.setattr(sv, "_store_server_result", boom)
    sv.run_server_proctor(sid)
    s = env.session(sid)
    assert s.live["server_checking"] is False
    assert "server_video" in s.report["integrity"]["not_checked"]


# ─── 6. never delays the report ──────────────────────────────────────────────

def test_report_not_delayed(env, monkeypatch, risk_jobs):
    order = []
    started = []

    class FakeThread:
        def __init__(self, target=None, args=(), kwargs=None, daemon=None):
            self.target, self.args = target, args

        def start(self):
            order.append("thread_start")
            started.append((self.target, self.args))

    class FakeThreading:
        Thread = FakeThread
        Lock = sv.threading.Lock

    monkeypatch.setattr(sv, "threading", FakeThreading)
    monkeypatch.setattr(sv.events, "publish", lambda kind, **kw: order.append(kind))
    proctor_ran = []
    real = sv.run_server_proctor
    monkeypatch.setattr(sv, "run_server_proctor", lambda sid, *a, **k: proctor_ran.append(sid))
    sid, _ = env.make(report=False)
    sv.run_post_session(sid)
    # run_post_session has returned: the report is stored and published, the job is only handed to a thread
    assert order[0] == "report_ready" and order.index("report_ready") < order.index("thread_start")
    assert risk_jobs == [sid]  # the risk brain (#33) is asked in its own job, after the grading's commit
    assert proctor_ran == [] and env.bridge.calls == []
    s = env.session(sid)
    assert s.status == "done" and s.report is not None
    assert s.report["integrity"]["server_checking"] is True  # the report already tells HR the check is running
    assert s.live["server_checking"] is True
    target, args = started[0]
    assert args == (sid,)
    real(*args)  # now the job runs
    s = env.session(sid)
    assert len(env.bridge.calls) == 1
    assert s.report["integrity"]["server_checking"] is False


def test_post_session_does_not_start_the_job_when_ineligible(env, monkeypatch):
    started = []
    monkeypatch.setattr(sv, "start_server_proctor", lambda sid: started.append(sid))
    sid, _ = env.make(type_="screening", report=False)
    sv.run_post_session(sid)
    sid2, _ = env.make(proctoring="off", report=False)
    sv.run_post_session(sid2)
    assert started == []
    assert "server_checking" not in env.session(sid2).live


def test_post_session_writes_nothing_when_the_inspector_report_is_gone_at_the_write(env, monkeypatch, caplog):
    # merge review Minor 4: the Inspector's report_v2 is there at the first lock (so no grading) but gone at the second
    # one (a re-invite after a canceled run clears it): the job logs the ids and stops instead of failing on no report
    sid, _ = env.make(type_="screening", report=False)
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"orch": {"voice": True, "report_v2": {"overall": {"score": 4.0}}}}
    real, calls = sv.lock_session, []

    def lock(db, sid_, case=True):
        calls.append(sid_)
        if len(calls) == 2:  # between the two locks: report_v2 is cleared and committed elsewhere
            with env.db_session() as d2:  # as orchestrator.put does: the other live keys (grading_gen) are kept
                row = d2.get(PhaseSession, sid_)
                row.live = {**(row.live or {}), "orch": {"voice": True}}
        return real(db, sid_, case)
    monkeypatch.setattr(sv, "lock_session", lock)
    with caplog.at_level(logging.INFO, logger="services"):
        sv.run_post_session(sid)
    assert len(calls) == 2
    s = env.session(sid)
    assert (s.status, s.report) == ("evaluating", None)
    assert [r.levelname for r in caplog.records if r.levelno >= logging.ERROR] == []
    assert f"report_v2 gone at the write for session {sid}" in caplog.text


# ─── 7. a late part ──────────────────────────────────────────────────────────

def test_late_finalize_part_reschedules_when_already_analysed(env, monkeypatch):
    sid, ids = env.make(parts=(("ready", 0, 150), ("processing", 150, 300)))
    started = []
    monkeypatch.setattr(sv, "start_server_proctor", lambda s: started.append(s))
    chunks = env.media / sid / "rec" / ids[1]
    chunks.mkdir(parents=True)
    (chunks / "00000.bin").write_bytes(b"\x1aE\xdf\xa3webm")
    sv.finalize_part(ids[1])  # not analysed yet: the job (still waiting) will pick the part up itself
    assert started == []
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.live = {**s.live, "server_proctor": {"at": "x"}}
        d.get(RecordingPart, ids[1]).status = "processing"
    chunks.mkdir()  # the first merge dropped them
    (chunks / "00000.bin").write_bytes(b"\x1aE\xdf\xa3webm")
    sv.finalize_part(ids[1])
    assert started == [sid]


def test_job_already_running_gets_a_second_pass(env, monkeypatch):
    sid, ids = env.make()
    n = {"calls": 0}
    orig = env.bridge.__call__

    def slow(url, **kw):
        n["calls"] += 1
        if n["calls"] == 1:
            sv.run_server_proctor(sid)  # a late part: the second request is queued, not run in parallel
            assert n["calls"] == 1
        return orig(url, **kw)

    monkeypatch.setattr(evaluator.httpx, "post", slow)
    sv.run_server_proctor(sid)
    assert n["calls"] == 2


# ─── 8. kinds ────────────────────────────────────────────────────────────────

def test_new_kinds_have_severity_and_label():
    high = ("phone_detected", "video_frozen")
    medium = ("face_absent", "recording_gap", "speech_during_oa", "other_voice", "gaze_down_sustained")
    low = ("gaze_down", "low_light")
    for k in high:
        assert room.SEVERITY[k] == "high"
    for k in medium:
        assert room.SEVERITY[k] == "medium"
    for k in low:
        assert room.SEVERITY[k] == "low"
    assert room.SEVERITY["multiple_faces"] == "high" and room.SEVERITY["gaze_away"] == "high"
    for k in high + medium + low:
        assert evaluator.KIND_LABEL[k].isascii()


def test_integrity_block_server_checking_and_not_checked():
    ev = [{"kind": "phone_detected", "counted": True, "review_status": "unreviewed", "details": {}},
          {"kind": "detection_unsupported", "counted": False, "review_status": "unreviewed", "details": {"detector": "gaze"}}]
    block, note = evaluator.integrity_block(ev, server_checking=True, not_checked=["server_video"])
    assert block["server_checking"] is True
    assert block["not_checked"] == ["gaze", "server_video"]
    assert "1 moments flagged" in note
    block, _ = evaluator.integrity_block(ev)
    assert block["server_checking"] is False and block["not_checked"] == ["gaze"]


# ─── fix round 1 ─────────────────────────────────────────────────────────────

def _fake_threads(monkeypatch):
    started = []

    class FakeThread:
        def __init__(self, target=None, args=(), kwargs=None, daemon=None):
            self.target, self.args = target, args

        def start(self):
            started.append((self.target, self.args))

    class FakeThreading:
        Thread = FakeThread

    monkeypatch.setattr(sv, "threading", FakeThreading)
    return started


def test_skipped_when_ai_assist_is_off(env):
    sid, _ = env.make(ai_assist=False)
    assert not sv.server_proctor_enabled(env.session(sid))
    sv.run_server_proctor(sid)
    assert env.bridge.calls == [] and "server_checking" not in env.session(sid).live


def test_post_session_twice_checks_once_and_keeps_not_checked(env, monkeypatch):
    started = _fake_threads(monkeypatch)
    sid, _ = env.make(report=False)
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a")], not_checked=["server_voice"]))
    sv.run_post_session(sid)
    sv.run_post_session(sid)  # a second scorecard / re-evaluate while the job has not run yet
    assert len(started) == 1
    started[0][0](*started[0][1])
    assert len(env.bridge.calls) == 1
    sv.run_post_session(sid)  # after the check: the rebuilt report keeps what it found
    assert len(started) == 1 and len(env.bridge.calls) == 1
    integ = env.session(sid).report["integrity"]
    assert integ["server_checking"] is False and integ["not_checked"] == ["server_voice"]
    assert integ["total"] == 1


def test_reevaluate_after_parts_deleted_keeps_the_earlier_result(env, monkeypatch):
    started = _fake_threads(monkeypatch)
    sid, ids = env.make(report=False)
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a")], not_checked=["server_voice"]))
    sv.run_post_session(sid)
    started[0][0](*started[0][1])
    with env.db_session() as d:
        d.get(RecordingPart, ids[0]).status = "deleted"  # retention
    env.bridge.reply = Reply(503, {})
    sv.run_post_session(sid)
    assert len(started) == 1 and len(env.bridge.calls) == 1
    rep = env.session(sid).report
    assert rep["integrity"]["not_checked"] == ["server_voice"] and rep["integrity"]["total"] == 1
    assert "srv:a" in env.events_of(sid)


def test_stuck_flag_is_restarted(env, monkeypatch):
    started = []
    monkeypatch.setattr(sv, "start_server_proctor", lambda s: started.append(s))
    stuck, _ = env.make(type_="oa")
    fresh, _ = env.make(type_="interview")
    running, _ = env.make(type_="oa")
    plain, _ = env.make(type_="oa")
    with env.db_session() as d:
        for sid, since in ((stuck, sv.time.time() - 26 * 60), (fresh, sv.time.time() - 60), (running, sv.time.time() - 3600)):
            s = d.get(PhaseSession, sid)
            s.status = "done"
            s.live = {"server_checking": True, "server_checking_since": since}
    sv._SP_ACTIVE.add(running)
    try:
        assert sv.restart_stuck_server_proctors() == 1
    finally:
        sv._SP_ACTIVE.discard(running)
    assert started == [stuck]


def test_sweeper_restarts_the_job(env, monkeypatch):
    started = []
    monkeypatch.setattr(sv, "start_server_proctor", lambda s: started.append(s))
    monkeypatch.setattr(sv, "retention", lambda: None)
    sid, _ = env.make()
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status, s.live = "done", {"server_checking": True}  # no `since`: an old flag
    sv.sweep_once()
    assert started == [sid]


def test_unreviewed_delete_is_conditional_and_thumbs_removed_after_commit(env, monkeypatch):
    sid, _ = env.make()
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a"), new_event("face_absent", 100, 110, "srv:b", thumbs=())]))
    sv.run_server_proctor(sid)
    evs = env.events_of(sid)
    a_dir = env.media / sid / "integrity" / evs["srv:a"].id
    assert a_dir.exists()
    # HR confirms srv:a after this transaction has read it as unreviewed: the DELETE must not take it
    real_execute = None

    def hr_confirms_first(self, stmt, *a, **k):
        if str(stmt).startswith("DELETE"):
            with env.db_session() as d2:
                d2.get(IntegrityEvent, evs["srv:a"].id).review_status = "confirmed"
        return real_execute(self, stmt, *a, **k)

    from sqlalchemy.orm import Session as OrmSession
    real_execute = OrmSession.execute
    monkeypatch.setattr(OrmSession, "execute", hr_confirms_first)
    env.bridge.reply = Reply(200, result([]))
    sv.run_server_proctor(sid)
    monkeypatch.setattr(OrmSession, "execute", real_execute)
    after = env.events_of(sid)
    assert after["srv:a"].review_status == "confirmed" and after["srv:a"].details["stale"] is True
    assert a_dir.exists()  # not deleted, so its frames stay
    assert "srv:b" not in after


def test_thumb_folders_removed_after_commit_for_deleted_rows(env, monkeypatch):
    sid, _ = env.make()
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a")]))
    sv.run_server_proctor(sid)
    a_dir = env.media / sid / "integrity" / env.events_of(sid)["srv:a"].id
    removed = []
    monkeypatch.setattr(sv.shutil, "rmtree", lambda p, **k: removed.append(p))
    env.bridge.reply = Reply(200, result([]))
    sv.run_server_proctor(sid)
    assert removed == [str(a_dir)]  # after the commit, for the row that was really deleted


def test_stale_events_are_not_counted_but_confirmed_still_feeds_the_review(env):
    def ev(kind, status, stale=False, counted=True):
        return {"kind": kind, "counted": counted, "review_status": status, "details": {"stale": True} if stale else {}}

    block, note = evaluator.integrity_block([ev("phone_detected", "confirmed", stale=True), ev("phone_detected", "unreviewed"),
                                             ev("face_absent", "unreviewed", stale=True), ev("low_light", "dismissed", stale=True)])
    assert block["total"] == 1 and block["counts"] == {"phone_detected": 1}
    assert block["confirmed"] == 1 and block["unreviewed"] == 1
    assert "1 moments flagged" in note
    sid, _ = env.make()
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a")]))
    sv.run_server_proctor(sid)
    with env.db_session() as d:
        d.scalars(select(IntegrityEvent)).one().review_status = "confirmed"
        s = d.get(PhaseSession, sid)
        s.live = {**s.live}
    env.bridge.reply = Reply(200, result([]))
    sv.run_server_proctor(sid)
    integ = env.session(sid).report["integrity"]
    assert integ["total"] == 0 and integ["confirmed"] == 1
    with env.db_session() as d:
        assert sv.integrity_counts(d, sid) == {"total": 0, "confirmed": 1, "unreviewed": 0}


def test_thumbnail_failure_does_not_mark_not_checked(env, monkeypatch):
    sid, _ = env.make()

    def boom(*a, **k):
        raise RuntimeError(SECRET_WORDS)

    monkeypatch.setattr(sv, "_server_thumbnails", boom)
    env.bridge.reply = Reply(200, result([new_event(eid="srv:a")], not_checked=["server_voice"]))
    sv.run_server_proctor(sid)
    assert "srv:a" in env.events_of(sid)
    assert env.session(sid).report["integrity"]["not_checked"] == ["server_voice"]


def test_thumbnail_for_a_deleted_event_is_guarded(env):
    sid, ids = env.make()
    parts = [{"id": ids[0], "path": f"{sid}/rec/{ids[0]}.webm", "started_at": T0S, "ended_at": T0S + 300}]
    sv._server_thumbnails(sid, [("no-such-event", [T0S + 5])], parts)  # must not raise


# ─── final-review fix wave ───────────────────────────────────────────────────

@pytest.mark.parametrize("disable", ["bridge_off", "proctoring_off", "ai_assist_off"])
def test_restarted_job_finding_the_check_disabled_clears_the_report_flag(env, monkeypatch, disable):
    # I1: a job left "checking" (backend restart) whose check is now disabled must not leave the pill spinning
    sid, _ = env.make()
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status = "done"
        s.live = {"server_checking": True, "server_checking_since": sv.time.time() - 26 * 60}
        s.report = {"version": 2, "integrity": {"total": 0, "server_checking": True}, "integrity_note": "x"}
        if disable == "proctoring_off":
            s.structure = {**s.structure, "proctoring": "off"}
    if disable == "bridge_off":
        monkeypatch.setattr(config, "AI_BRIDGE_KEY", "")
    if disable == "ai_assist_off":
        monkeypatch.setattr(sv, "ai_assist", lambda s: False)
    sv.run_server_proctor(sid)
    s = env.session(sid)
    assert env.bridge.calls == []
    assert s.live["server_checking"] is False
    assert s.live["server_proctor"]["not_checked"] == ["server_video"]  # once per session: no re-run later
    assert s.report["integrity"]["server_checking"] is False
    assert s.report["integrity"]["not_checked"] == ["server_video"]
    assert [k for k, _ in env.published] == ["integrity_updated"]


@pytest.mark.parametrize("earlier", [["server_voice"], []])
def test_restarted_job_finding_the_check_disabled_keeps_the_earlier_not_checked(env, monkeypatch, earlier):
    # m-new-5: a late-part re-run was left "checking" after a first pass that stored its result: keep that pass's list
    sid, _ = env.make()
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status = "done"
        s.live = {"server_checking": True, "server_checking_since": sv.time.time() - 26 * 60,
                  "server_proctor": {"at": "2026-11-20T09:10:00Z", "not_checked": earlier,
                                     "video_s": 300.0, "analyzed_s": 290.0}}
        s.report = {"version": 2, "integrity": {"total": 0, "server_checking": True}, "integrity_note": "x"}
    monkeypatch.setattr(sv, "ai_assist", lambda s: False)
    sv.run_server_proctor(sid)
    s = env.session(sid)
    assert env.bridge.calls == []
    assert s.live["server_checking"] is False
    sp = s.live["server_proctor"]
    assert (sp["not_checked"], sp["video_s"], sp["analyzed_s"]) == (earlier, 300.0, 290.0)
    assert s.report["integrity"]["server_checking"] is False and s.report["integrity"]["not_checked"] == earlier


def _dup_case(env, browser, server):
    sid, _ = env.make()
    ids = {}
    for name, kind, a, b, details in browser:
        ids[name] = env.add_event(sid, kind, name, a, b, details=details)
    env.bridge.reply = Reply(200, result([new_event(kind, a, b, eid, counted=True) for eid, kind, a, b in server]))
    sv.run_server_proctor(sid)
    return sid, ids, env.events_of(sid)


def test_server_event_overlapping_a_browser_event_is_not_counted_twice(env):
    # I2: the same moment seen by the browser and by the server is counted once (the browser's), the server one is listed
    sid, ids, evs = _dup_case(env, [
        ("b_gaze", "gaze_away", 10, 20, {"reason": "head_turned"}),
        ("b_noface", "gaze_away", 100, 110, {"reason": "no_face"}),
        ("b_multi", "multiple_faces", 200, 204, {}),
    ], [
        ("srv:g", "gaze_away", 12, 19),          # same kind, inside: duplicate
        ("srv:fa", "face_absent", 101, 125),     # face_absent <-> browser no_face gaze_away, 9 of the shorter 10 s
        ("srv:m", "multiple_faces", 199, 206),   # covers the whole browser event
    ])
    assert (evs["srv:g"].counted, evs["srv:g"].details["duplicate_of"]) == (False, ids["b_gaze"])
    assert (evs["srv:fa"].counted, evs["srv:fa"].details["duplicate_of"]) == (False, ids["b_noface"])
    assert (evs["srv:m"].counted, evs["srv:m"].details["duplicate_of"]) == (False, ids["b_multi"])
    assert all(evs[k].counted for k in ("b_gaze", "b_noface", "b_multi"))  # browser events are never touched
    integ = env.session(sid).report["integrity"]
    assert integ["total"] == 3 and integ["counts"] == {"gaze_away": 2, "multiple_faces": 1}


def test_server_event_without_a_browser_twin_stays_counted(env):
    sid, ids, evs = _dup_case(env, [
        ("b_gaze", "gaze_away", 10, 20, {"reason": "head_turned"}),
        ("b_gaze2", "gaze_away", 300, 310, {"reason": "head_turned"}),
    ], [
        ("srv:early", "gaze_away", 2, 7.5),      # ends 2.5 s before the browser start: past check_pad_s (2 s)
        ("srv:late", "gaze_away", 23, 40),       # starts 3 s after the browser end: past check_pad_s (2 s)
        ("srv:fa", "face_absent", 301, 309),     # face_absent vs a head-turn gaze_away: not the same moment
        ("srv:m", "multiple_faces", 12, 18),     # another kind
        ("srv:p", "phone_detected", 10, 20),     # phone is never matched
    ])
    for k in ("srv:early", "srv:late", "srv:fa", "srv:m", "srv:p"):
        assert evs[k].counted is True and "duplicate_of" not in evs[k].details, k


def test_an_eyes_only_browser_mark_never_hides_a_server_mark(env):
    sid, ids, evs = _dup_case(env, [("b_eyes", "gaze_away", 10, 20, {"reason": "eyes"})], [("srv:g", "gaze_away", 12, 19)])
    assert evs["srv:g"].counted is True and "duplicate_of" not in evs["srv:g"].details


def test_overlap_of_exactly_half_the_shorter_event_is_a_duplicate(env):
    sid, ids, evs = _dup_case(env, [("b", "gaze_away", 10, 20, {})], [("srv:h", "gaze_away", 15, 60)])
    assert evs["srv:h"].counted is False and evs["srv:h"].details["duplicate_of"] == ids["b"]


def test_server_event_starting_inside_a_browser_event_is_a_duplicate(env):
    # m-new-2: the browser closed its episode early (1/4 overlap), the server kept one open: still the same visitor
    sid, ids, evs = _dup_case(env, [("b", "multiple_faces", 200, 204, {"k": 1})], [("srv:m", "multiple_faces", 203, 260)])
    assert evs["srv:m"].counted is False and evs["srv:m"].details["duplicate_of"] == ids["b"]
    assert evs["b"].counted is True and evs["b"].details == {"k": 1}  # browser rows are never changed
    assert env.session(sid).report["integrity"]["counts"] == {"multiple_faces": 1}


def test_server_event_starting_within_check_pad_after_the_browser_end_is_a_duplicate(env):
    sid, ids, evs = _dup_case(env, [("b", "gaze_away", 10, 20, {})], [("srv:g", "gaze_away", 21.5, 60)])
    assert evs["srv:g"].counted is False and evs["srv:g"].details["duplicate_of"] == ids["b"]
    assert sv.SERVER_DEDUP_PAD_S == 2.0  # the same as VideoRules.check_pad_s in ai-services


def test_start_rule_needs_a_counted_browser_event(env):
    sid, _ = env.make()
    # a browser row stored uncounted (browser gaze_away / multiple_faces rows are counted today, so this guards a future one)
    env.add_event(sid, "multiple_faces", "b", 200, 204, counted=False)
    env.bridge.reply = Reply(200, result([new_event("multiple_faces", 203, 260, "srv:m", counted=True)]))
    sv.run_server_proctor(sid)
    evs = env.events_of(sid)
    assert evs["srv:m"].counted is True and "duplicate_of" not in evs["srv:m"].details


@pytest.mark.parametrize("server", [(203, 260), (199, 206)], ids=["start_inside", "overlap_half"])
def test_a_dismissed_browser_event_never_absorbs_a_server_event(env, server):
    # N1: HR dismissed the short browser blip, the server saw a longer episode: the server row counts and HR reviews it
    sid, _ = env.make()
    env.add_event(sid, "multiple_faces", "b", 200, 204, counted=True, review_status="dismissed")
    env.bridge.reply = Reply(200, result([new_event("multiple_faces", *server, "srv:m", counted=True)]))
    sv.run_server_proctor(sid)
    evs = env.events_of(sid)
    assert evs["srv:m"].counted is True and "duplicate_of" not in evs["srv:m"].details
    assert evs["b"].review_status == "dismissed" and evs["b"].counted is True  # browser rows are never changed
    assert env.session(sid).report["integrity"]["counts"] == {"multiple_faces": 1}


def test_browser_event_starting_inside_the_server_event_makes_it_a_duplicate(env):
    # N2: the mirror of m-new-2: the server closed early (2 of the shorter 7 s), the browser kept its episode open
    sid, ids, evs = _dup_case(env, [("b", "multiple_faces", 200, 260, {"k": 1})], [("srv:m", "multiple_faces", 195, 202)])
    assert evs["srv:m"].counted is False and evs["srv:m"].details["duplicate_of"] == ids["b"]
    assert evs["b"].counted is True and evs["b"].details == {"k": 1}
    assert env.session(sid).report["integrity"]["counts"] == {"multiple_faces": 1}


def test_browser_event_starting_within_check_pad_after_the_server_end_makes_it_a_duplicate(env):
    sid, ids, evs = _dup_case(env, [("b", "gaze_away", 21.5, 60, {})], [("srv:g", "gaze_away", 10, 20)])
    assert evs["srv:g"].counted is False and evs["srv:g"].details["duplicate_of"] == ids["b"]


def test_browser_event_starting_past_check_pad_after_the_server_end_is_not_a_duplicate(env):
    # gap 3 s > check_pad_s (2 s)
    sid, ids, evs = _dup_case(env, [("b", "multiple_faces", 205, 260, {})], [("srv:m", "multiple_faces", 195, 202)])
    assert evs["srv:m"].counted is True and "duplicate_of" not in evs["srv:m"].details


def test_mirror_start_rule_needs_a_counted_not_dismissed_browser_event(env):
    sid, _ = env.make()
    env.add_event(sid, "multiple_faces", "b_m", 200, 260, counted=False)
    env.add_event(sid, "gaze_away", "b_g", 18, 60, counted=True, review_status="dismissed")
    env.bridge.reply = Reply(200, result([new_event("multiple_faces", 195, 202, "srv:m", counted=True),
                                          new_event("gaze_away", 10, 20, "srv:g", counted=True)]))
    sv.run_server_proctor(sid)
    evs = env.events_of(sid)
    for k in ("srv:m", "srv:g"):
        assert evs[k].counted is True and "duplicate_of" not in evs[k].details, k


# ─── I1: the duplicate decision is made again when HR reviews ────────────────

def _patch(env, sid, eid, status, note=None):
    env.published.clear()
    with env.db_session() as d:
        return hr.review_event(sid, eid, hr.ReviewIn(review_status=status, note=note), db=d)


def _bulk(env, sid, kind, status, note=None):
    env.published.clear()
    with env.db_session() as d:
        return hr.bulk_review(sid, hr.BulkReviewIn(kind=kind, review_status=status, note=note), db=d)


def _updated(env, sid):
    return [kw for k, kw in env.published if k == "integrity_updated" and kw.get("session_id") == sid]


def _blip_case(env, server_counted=True, kind="multiple_faces", **server_details):
    # browser multiple_faces 200-204, server 203-260: stored as a duplicate by the job (the m-new-2 start rule)
    sid, _ = env.make()
    b = env.add_event(sid, "multiple_faces", "b", 200, 204, details={"k": 1})
    env.bridge.reply = Reply(200, result([new_event(kind, 203, 260, "srv:m", counted=server_counted,
                                                    **server_details)]))
    sv.run_server_proctor(sid)
    return sid, b


def test_job_stores_the_detectors_own_counted_value(env):
    sid, b = _blip_case(env)
    m = env.events_of(sid)["srv:m"]
    assert (m.counted, m.details["duplicate_of"], m.details["server_counted"]) == (False, b, True)
    sid2, _ = env.make()
    env.bridge.reply = Reply(200, result([new_event("low_light", 100, 160, "srv:l", counted=False, thumbs=())]))
    sv.run_server_proctor(sid2)
    assert env.events_of(sid2)["srv:l"].details["server_counted"] is False


def test_dismissing_the_browser_twin_counts_the_server_event_again(env):
    sid, b = _blip_case(env)
    _patch(env, sid, b, "dismissed")
    evs = env.events_of(sid)
    m = evs["srv:m"]
    assert m.counted is True and "duplicate_of" not in m.details and m.details["server_counted"] is True
    assert m.review_status == "unreviewed"
    assert (evs["b"].counted, evs["b"].review_status, evs["b"].details) == (True, "dismissed", {"k": 1})
    integ = env.session(sid).report["integrity"]
    assert integ["total"] == 1 and integ["counts"] == {"multiple_faces": 1} and integ["unreviewed"] == 1
    assert len(_updated(env, sid)) == 1
    # a later re-run of the job agrees (the browser twin is dismissed) and keeps server_counted
    sv.run_server_proctor(sid)
    m = env.events_of(sid)["srv:m"]
    assert m.counted is True and "duplicate_of" not in m.details and m.details["server_counted"] is True


@pytest.mark.parametrize("back_to", ["unreviewed", "confirmed"])
def test_undismissing_the_browser_twin_makes_the_server_event_a_duplicate_again(env, back_to):
    sid, b = _blip_case(env)
    _patch(env, sid, b, "dismissed")
    _patch(env, sid, b, back_to)
    m = env.events_of(sid)["srv:m"]
    assert m.counted is False and m.details["duplicate_of"] == b and m.details["server_counted"] is True
    integ = env.session(sid).report["integrity"]
    assert integ["total"] == 1 and integ["counts"] == {"multiple_faces": 1}  # the moment counts once, not twice
    assert len(_updated(env, sid)) == 1


def test_undismissing_a_browser_event_dismissed_before_the_job_ran_removes_the_double_count(env):
    sid, _ = env.make()
    b = env.add_event(sid, "multiple_faces", "b", 200, 204, review_status="dismissed")
    env.bridge.reply = Reply(200, result([new_event("multiple_faces", 203, 260, "srv:m", counted=True)]))
    sv.run_server_proctor(sid)
    assert env.events_of(sid)["srv:m"].counted is True
    _patch(env, sid, b, "unreviewed")
    m = env.events_of(sid)["srv:m"]
    assert m.counted is False and m.details["duplicate_of"] == b
    assert env.session(sid).report["integrity"]["counts"] == {"multiple_faces": 1}


def test_bulk_dismiss_of_the_browser_kind_counts_the_server_event_again(env):
    # bulk review is by kind: browser gaze_away (no_face) rows dismissed, the server face_absent row is restored
    sid, _ = env.make()
    b = env.add_event(sid, "gaze_away", "b", 100, 110, details={"reason": "no_face"})
    env.bridge.reply = Reply(200, result([new_event("face_absent", 101, 125, "srv:fa", counted=True)]))
    sv.run_server_proctor(sid)
    assert env.events_of(sid)["srv:fa"].details["duplicate_of"] == b
    assert _bulk(env, sid, "gaze_away", "dismissed", "flicker") == {"updated": 1}
    evs = env.events_of(sid)
    fa = evs["srv:fa"]
    assert fa.counted is True and "duplicate_of" not in fa.details and fa.review_status == "unreviewed"
    assert evs["b"].review_status == "dismissed"
    integ = env.session(sid).report["integrity"]
    assert integ["total"] == 1 and integ["counts"] == {"face_absent": 1}
    assert len(_updated(env, sid)) == 1


def test_bulk_dismiss_of_the_same_kind_restores_counted_and_keeps_the_bulk_review(env):
    sid, b = _blip_case(env)
    _bulk(env, sid, "multiple_faces", "dismissed", "flicker")
    m = env.events_of(sid)["srv:m"]
    assert m.counted is True and "duplicate_of" not in m.details
    assert (m.review_status, m.review_note) == ("dismissed", "flicker")  # the bulk review reached the server row too
    assert env.session(sid).report["integrity"]["total"] == 0  # both rows dismissed
    assert len(_updated(env, sid)) == 1


def test_server_event_uncounted_by_its_detector_never_becomes_counted_on_review(env):
    sid, b = _blip_case(env, server_counted=False, provisional=True)
    m = env.events_of(sid)["srv:m"]
    assert m.counted is False and m.details["duplicate_of"] == b and m.details["server_counted"] is False
    _patch(env, sid, b, "dismissed")
    m = env.events_of(sid)["srv:m"]
    assert m.counted is False and "duplicate_of" not in m.details and m.details["provisional"] is True
    assert env.session(sid).report["integrity"]["total"] == 0
    _patch(env, sid, b, "unreviewed")
    m = env.events_of(sid)["srv:m"]
    assert m.counted is False and m.details["duplicate_of"] == b


def test_hr_review_on_the_server_row_survives_the_new_decision(env):
    sid, b = _blip_case(env)
    srv = env.events_of(sid)["srv:m"].id
    _patch(env, sid, srv, "confirmed", "a second person")
    _patch(env, sid, b, "dismissed")
    m = env.events_of(sid)["srv:m"]
    assert m.counted is True and (m.review_status, m.review_note) == ("confirmed", "a second person")
    assert m.reviewed_at is not None
    integ = env.session(sid).report["integrity"]
    assert integ["total"] == 1 and integ["confirmed"] == 1 and integ["unreviewed"] == 0


def test_rows_without_server_counted_or_stale_are_left_unchanged(env):
    sid, _ = env.make()
    b = env.add_event(sid, "multiple_faces", "b", 200, 204)
    env.add_event(sid, "multiple_faces", "srv:old", 203, 260, counted=False,
                  details={"source": "server", "duplicate_of": b})  # stored before server_counted existed
    env.add_event(sid, "multiple_faces", "srv:stale", 201, 230, counted=False,
                  details={"source": "server", "duplicate_of": b, "server_counted": True, "stale": True})
    _patch(env, sid, b, "dismissed")
    evs = env.events_of(sid)
    assert (evs["srv:old"].counted, evs["srv:old"].details) == (False, {"source": "server", "duplicate_of": b})
    assert evs["srv:stale"].counted is False and evs["srv:stale"].details["duplicate_of"] == b
    assert len(_updated(env, sid)) == 1  # M-new-2: every review publishes once, even when no server row moved
    assert env.session(sid).report["integrity"]["total"] == 0


def test_review_refreshes_the_report_block_and_publishes_once_when_no_server_row_changed(env):
    # M-new-2: other open HR tabs reload on integrity_updated, so a review that only moves the block is published too
    sid, _ = env.make()
    b = env.add_event(sid, "phone_detected", "b", 10, 20)
    sv.run_server_proctor(sid)  # no server events: the report block is computed once
    assert env.session(sid).report["integrity"]["unreviewed"] == 1
    _patch(env, sid, b, "confirmed")
    integ = env.session(sid).report["integrity"]
    assert (integ["total"], integ["confirmed"], integ["unreviewed"]) == (1, 1, 0)
    assert integ["server_checking"] is False
    assert len(_updated(env, sid)) == 1
    # #33: a bulk dismiss never undoes a confirmation; it still publishes (the other tabs reload)
    assert _bulk(env, sid, "phone_detected", "dismissed") == {"updated": 0}
    integ = env.session(sid).report["integrity"]
    assert (integ["total"], integ["confirmed"]) == (1, 1)
    assert len(_updated(env, sid)) == 1
    _patch(env, sid, b, "unreviewed")
    assert _bulk(env, sid, "phone_detected", "dismissed") == {"updated": 1}
    assert env.session(sid).report["integrity"]["total"] == 0


def test_review_keeps_the_server_checks_not_checked_and_checking_flag(env):
    sid, _ = env.make()
    b = env.add_event(sid, "phone_detected", "b", 10, 20)
    env.bridge.reply = Reply(200, result(not_checked=["server_voice"]))
    sv.run_server_proctor(sid)
    _patch(env, sid, b, "dismissed")
    assert env.session(sid).report["integrity"]["not_checked"] == ["server_voice"]
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"server_checking": True}
    _patch(env, sid, b, "confirmed")
    assert env.session(sid).report["integrity"]["server_checking"] is True


def test_review_of_a_session_without_a_report_does_not_create_one(env):
    sid, _ = env.make(report=False)
    b = env.add_event(sid, "phone_detected", "b", 10, 20)
    _patch(env, sid, b, "confirmed")
    assert env.session(sid).report is None


def test_bulk_review_rejects_an_unknown_status_and_writes_nothing(env):
    # the same statuses as the PATCH endpoint: a typo such as "Dismissed" would leave a browser twin active
    sid, b = _blip_case(env)
    before = env.session(sid).report
    with pytest.raises(HTTPException) as ei:
        _bulk(env, sid, "multiple_faces", "Dismissed")
    assert (ei.value.status_code, ei.value.detail) == (422, "bad_status")
    evs = env.events_of(sid)
    assert all(e.review_status == "unreviewed" and e.reviewed_at is None for e in evs.values())
    assert evs["srv:m"].details["duplicate_of"] == b
    assert env.session(sid).report == before and _updated(env, sid) == []


# ─── races between a review and the other writers (I-new-1, M-new-1) ─────────

def _once(fn, before):
    """`fn` that runs `before(*args)` on its first call only (a commit that lands in the middle of a transaction)."""
    fired = []

    def wrapped(*args, **kw):
        if not fired:
            fired.append(1)
            before(*args)
        return fn(*args, **kw)
    return wrapped


def test_review_keeps_a_report_committed_meanwhile(env, monkeypatch):
    # I-new-1: a re-evaluate commits a new report after the review loaded the session; the review writes back only a
    # fresh integrity part, never the old score / summary it loaded
    sid, _ = env.make()
    b = env.add_event(sid, "phone_detected", "b", 10, 20)
    sv.run_server_proctor(sid)

    def regrade(db, sid_, reviewed):
        with env.db_session() as d2:
            s2 = d2.get(PhaseSession, sid_)
            s2.report = {**s2.report, "score": 4.5, "summary": "re-graded"}
    monkeypatch.setattr(sv, "recheck_server_duplicates", _once(sv.recheck_server_duplicates, regrade))
    _patch(env, sid, b, "confirmed")
    rep = env.session(sid).report
    assert (rep["score"], rep["summary"]) == (4.5, "re-graded")
    assert (rep["integrity"]["total"], rep["integrity"]["confirmed"], rep["integrity"]["unreviewed"]) == (1, 1, 0)


def test_review_takes_the_server_checks_state_committed_meanwhile(env, monkeypatch):
    # M-new-1 (c), closed by the same re-read: the check finishes after the review loaded the session; the block the
    # review writes says "checked" with the finished check's not_checked list, not the "checking" it loaded
    sid, _ = env.make()
    b = env.add_event(sid, "phone_detected", "b", 10, 20)
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"server_checking": True}

    def finish(db, sid_, reviewed):
        sv._server_proctor_finish(sid_, ["server_voice"], {})
    monkeypatch.setattr(sv, "recheck_server_duplicates", _once(sv.recheck_server_duplicates, finish))
    _patch(env, sid, b, "confirmed")
    integ = env.session(sid).report["integrity"]
    assert integ["server_checking"] is False and integ["not_checked"] == ["server_voice"]
    assert integ["confirmed"] == 1


def test_finish_honours_a_dismissal_of_the_browser_twin_committed_during_the_store_step(env, monkeypatch):
    # M-new-1 (a): the store read b as unreviewed and stored srv:m as its duplicate; HR's dismissal of b committed
    # meanwhile, and its own re-decision ran before srv:m existed. The finish decides again: srv:m counts.
    sid, _ = env.make()
    b = env.add_event(sid, "multiple_faces", "b", 200, 204)
    env.bridge.reply = Reply(200, result([new_event("multiple_faces", 203, 260, "srv:m", counted=True)]))
    store = sv._store_server_result

    def store_then_dismiss(sid_, data):
        out = store(sid_, data)
        assert env.events_of(sid_)["srv:m"].details["duplicate_of"] == b
        with env.db_session() as d:
            d.get(IntegrityEvent, b).review_status = "dismissed"
        return out
    monkeypatch.setattr(sv, "_store_server_result", store_then_dismiss)
    sv.run_server_proctor(sid)
    m = env.events_of(sid)["srv:m"]
    assert m.counted is True and "duplicate_of" not in m.details
    integ = env.session(sid).report["integrity"]
    assert integ["total"] == 1 and integ["counts"] == {"multiple_faces": 1}


def test_finish_with_an_unchanged_twin_keeps_the_duplicate(env):
    sid, b = _blip_case(env)
    sv._server_proctor_finish(sid, [], {})
    m = env.events_of(sid)["srv:m"]
    assert m.counted is False and m.details["duplicate_of"] == b


def _orm_statements(d) -> list:
    seen: list = []
    event.listen(d, "do_orm_execute", lambda st: seen.append(st.statement))
    return seen


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect())).rstrip()


def _starts_with_the_locks(seen: list) -> bool:
    """The one lock order (SESSION_LOCK), before any other statement: the case id (no lock), the case row, then the
    session row, both FOR NO KEY UPDATE (Postgres; SQLite drops FOR UPDATE, so only the statements are checked here).
    NO KEY UPDATE: the candidate's and the job's event INSERTs (FOR KEY SHARE on the session) never wait."""
    head = [_sql(st) for st in seen[:3]]
    return (len(head) == 3 and head[0].startswith("SELECT sessions.case_id") and " FOR " not in head[0]
            and "FROM cases" in head[1] and head[1].endswith("FOR NO KEY UPDATE")
            and "FROM sessions" in head[2] and head[2].endswith("FOR NO KEY UPDATE") and "integrity_events" not in head[2])


@contextmanager
def _spying(env, monkeypatch):
    """Every ORM statement of every services.db_session, in order."""
    seen: list = []
    base = sv.db_session

    @contextmanager
    def spying():
        with base() as d:
            event.listen(d, "do_orm_execute", lambda st: seen.append(st.statement))
            yield d
    monkeypatch.setattr(sv, "db_session", spying)
    yield seen


OA_RUNNING = {"snapshot": {"quiz": [], "coding": [], "languages": ["python"], "weights": {"quiz": 40, "coding": 60}},
              "deadline": T0.isoformat()}


@pytest.mark.parametrize("call", ["patch", "bulk", "evaluation", "invite", "skip", "oa_submit", "store", "finish"])
def test_every_writer_of_the_case_and_session_rows_locks_them_first_in_order(env, monkeypatch, call):
    # I-1 / I-2: case row, then session row, then event rows, everywhere. The ORM's flush writes `cases` before
    # `sessions` whatever the code order, so the order must come from these explicit locks
    sid, b = _blip_case(env)
    monkeypatch.setattr(sv, "start_post_session", lambda sid, wait_s=0: None)
    if call == "oa_submit":
        with env.db_session() as d:
            s = d.get(PhaseSession, sid)
            s.status, s.oa_state = "in_progress", dict(OA_RUNNING)
    if call in ("store", "finish"):
        with _spying(env, monkeypatch) as seen:
            if call == "store":
                sv._store_server_result(sid, result([new_event("multiple_faces", 203, 260, "srv:m", conf=0.8)]))
            else:
                sv._server_proctor_finish(sid, [], {})
    else:
        with env.db_session() as d:
            seen = _orm_statements(d)
            try:
                if call == "patch":
                    hr.review_event(sid, b, hr.ReviewIn(review_status="dismissed"), db=d)
                elif call == "bulk":
                    hr.bulk_review(sid, hr.BulkReviewIn(kind="multiple_faces", review_status="dismissed"), db=d)
                elif call == "evaluation":
                    hr.evaluation(sid, hr.EvaluationIn(text="good work", decision="pass"), db=d)
                elif call == "invite":
                    hr.invite(sid, hr.InviteIn(scheduled_at=T0), db=d)
                elif call == "skip":
                    hr.skip(sid, hr.SkipIn(reason="not needed"), db=d)
                else:
                    sv.oa_submit(d, d.get(PhaseSession, sid), auto=True)
                    seen[:] = seen[1:]  # the caller's own load; oa_submit's first statements follow
            except HTTPException as e:  # invite / skip of a phase that ran: refused after the lock, nothing written
                assert call in ("invite", "skip") and e.status_code == 409
    assert _starts_with_the_locks(seen), [_sql(st)[:60] for st in seen[:3]]
    if call in ("patch", "bulk"):
        assert env.events_of(sid)["srv:m"].counted is True


def test_store_locks_before_reading_the_events_and_a_review_waits_for_it(env, monkeypatch):
    # I-2: the store's first statements are the locks, so a review (which locks first too) waits for the whole store
    # instead of holding a browser row the store's commit wants
    sid, b = _blip_case(env)
    with _spying(env, monkeypatch) as seen:
        sv._store_server_result(sid, result([new_event("multiple_faces", 203, 260, "srv:m", conf=0.8)]))
    events_at = next(i for i, st in enumerate(seen) if "integrity_events" in _sql(st))
    assert _starts_with_the_locks(seen) and events_at == 3


def _regraded(ctx, score=4.5):
    """A report as evaluator.evaluate builds it: its integrity part from the events read before the LLM call."""
    block, note = evaluator.integrity_block(ctx["events"], ctx["server_checking"], ctx["server_not_checked"])
    return {"version": 2, "session_type": ctx["type"], "mode": ctx["mode"], "source": "ai", "score": score,
            "summary": "re-graded", "items": [], "integrity": block, "integrity_note": note}


def _fresh_block(env, sid, server_checking, not_checked=()):
    evs = [sv.event_dict(x) for x in env.events_of(sid).values()]
    return evaluator.integrity_block(evs, server_checking=server_checking, not_checked=not_checked)[0]


def test_grading_commits_the_checking_flag_before_the_llm_call(env, monkeypatch):
    # M-1 / I-1 part 2: no row lock is held while the evaluator runs (a review never waits for it), the flag is visible
    # to everyone from the first moment, and the write locks again, in order
    sid, _ = env.make(report=False)
    env.add_event(sid, "phone_detected", "b", 10, 20)
    monkeypatch.setattr(sv, "start_server_proctor", lambda s: None)
    state = {"commits": 0, "flushed": False}
    at_llm = {}
    base = sv.db_session

    @contextmanager
    def counting():
        with base() as d:
            event.listen(d, "do_orm_execute", lambda st: seen.append(st.statement))
            event.listen(d, "after_flush", lambda *a: state.update(flushed=True))
            event.listen(d, "after_commit", lambda *a: state.update(commits=state["commits"] + 1, flushed=False))
            yield d
    seen: list = []
    monkeypatch.setattr(sv, "db_session", counting)

    def evaluate(ctx):
        at_llm.update(commits=state["commits"], flushed=state["flushed"], at=len(seen))
        at_llm["locks"] = [_sql(st) for st in seen if "FOR NO KEY UPDATE" in _sql(st)]
        with env.db_session() as d:  # another session reads the flag
            at_llm["checking"] = d.get(PhaseSession, sid).live.get("server_checking")
        return _regraded(ctx)
    monkeypatch.setattr(evaluator, "evaluate", evaluate)
    sv.run_post_session(sid)
    assert at_llm["commits"] == 1 and at_llm["flushed"] is False  # the flag is committed, nothing pending
    assert at_llm["checking"] is True
    assert _starts_with_the_locks(seen) and len(at_llm["locks"]) == 2  # the first lock pair only, released
    assert _starts_with_the_locks(seen[at_llm["at"]:])  # the write locks again, in order
    s = env.session(sid)
    assert s.status == "done" and s.report["score"] == 4.5 and s.report["integrity"]["server_checking"] is True


def test_review_committed_during_the_llm_call_is_in_the_new_report(env, monkeypatch):
    # M-2, variant one: the new report's integrity part is computed from the rows at write time, not before the call
    sid, _ = env.make()
    b = env.add_event(sid, "phone_detected", "b", 10, 20)
    sv.run_server_proctor(sid)

    def evaluate(ctx):
        _patch(env, sid, b, "confirmed")
        return _regraded(ctx)
    monkeypatch.setattr(evaluator, "evaluate", evaluate)
    sv.run_post_session(sid)  # a re-evaluate
    rep = env.session(sid).report
    assert (rep["score"], rep["summary"]) == (4.5, "re-graded")
    assert rep["integrity"] == _fresh_block(env, sid, server_checking=False)
    assert (rep["integrity"]["confirmed"], rep["integrity"]["unreviewed"]) == (1, 0)


def test_finish_committed_during_the_llm_call_is_in_the_new_report(env, monkeypatch):
    # M-2, variant two: a re-evaluate while the check runs; the finish commits during the LLM call. Before, the new
    # report said "Checking video..." until some review recomputed it
    sid, _ = env.make()
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"server_checking": True, "server_checking_since": 1.0}
    started = []
    monkeypatch.setattr(sv, "start_server_proctor", lambda s: started.append(s))

    def evaluate(ctx):
        assert ctx["server_checking"] is True
        sv._server_proctor_finish(sid, ["server_voice"], {})
        return _regraded(ctx)
    monkeypatch.setattr(evaluator, "evaluate", evaluate)
    sv.run_post_session(sid)
    integ = env.session(sid).report["integrity"]
    assert integ["server_checking"] is False and integ["not_checked"] == ["server_voice"]
    assert started == []  # a running check is never started a second time


def test_fallback_report_keeps_no_integrity_part(env, monkeypatch):
    sid, _ = env.make()

    def boom(ctx):
        raise RuntimeError("bridge down")
    monkeypatch.setattr(evaluator, "evaluate", boom)
    monkeypatch.setattr(sv, "start_server_proctor", lambda s: None)
    sv.run_post_session(sid)
    rep = env.session(sid).report
    assert rep["source"] == "fallback" and rep["integrity"] is None


def test_oa_submitted_meanwhile_is_not_submitted_again(env, monkeypatch):
    # the candidate and the sweeper at the same moment: the second one sees the first one's submit under the lock
    sid, _ = env.make(report=False)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status, s.oa_state = "in_progress", dict(OA_RUNNING)
    posted = []
    monkeypatch.setattr(sv, "start_post_session", lambda sid, wait_s=0: posted.append(sid))
    grade, calls = sv.oa_grade, []

    def grade_then_other_submit(db, s):  # the first submit grades; the second one runs and commits meanwhile
        calls.append(1)
        out = grade(db, s)
        if len(calls) == 1:
            with env.db_session() as d2:
                sv.oa_submit(d2, d2.get(PhaseSession, sid), auto=False)
        return out
    monkeypatch.setattr(sv, "oa_grade", grade_then_other_submit)
    with env.db_session() as d:
        sv.oa_submit(d, d.get(PhaseSession, sid), auto=True)
    s = env.session(sid)
    assert posted == [sid] and s.oa_state["auto"] is False and s.status == "evaluating"


@pytest.mark.parametrize("route", ["asked", "scratch"])
def test_room_writers_keep_a_finish_committed_meanwhile(env, monkeypatch, route):
    # untouched-code note: the checklist / scratch save rewrites `live` whole; it re-reads it under the session lock,
    # so a finish committed after the route loaded the session is not undone ("Checking video..." for good)
    sid, _ = env.make(type_="interview")
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"server_checking": True, "server_checking_since": 1.0}
    load = room.load

    def load_then_finish(*a, **k):
        s = load(*a, **k)
        sv._server_proctor_finish(sid, [], {})
        return s
    monkeypatch.setattr(room, "load", load_then_finish)
    hr_actor = security.Actor("hr", "hr@x", {})
    with env.db_session() as d:
        if route == "asked":
            room.asked(sid, "q1", room.AskedIn(), a=hr_actor, db=d)
        else:
            room.save_scratch(sid, room.ScratchIn(text="x = 1"), a=hr_actor, db=d)
    live = env.session(sid).live
    assert live["server_checking"] is False and live["server_proctor"]["not_checked"] == []
    assert ("q1" in live["asked"]) if route == "asked" else (live["scratch"]["editor"]["text"] == "x = 1")


def test_tie_between_browser_twins_is_broken_by_the_earlier_start(env):
    # M3: two pad-only neighbours (zero overlap): the earlier-starting one wins whatever the query order
    sid, _ = env.make()
    env.add_event(sid, "gaze_away", "b_late", 21.9, 40)  # added first
    early = env.add_event(sid, "gaze_away", "b_early", 0, 9.5)
    env.bridge.reply = Reply(200, result([new_event("gaze_away", 10, 20, "srv:g", counted=True)]))
    sv.run_server_proctor(sid)
    assert env.events_of(sid)["srv:g"].details["duplicate_of"] == early
    assert sv._browser_twin(new_event("gaze_away", 10, 20, "x"), list(reversed(_browser_rows(env, sid)))).id == early


def _browser_rows(env, sid):
    with env.db_session() as d:
        return [e for e in d.scalars(select(IntegrityEvent).where(IntegrityEvent.session_id == sid))
                if (e.details or {}).get("source") != "server"]


def test_budget_and_timeout_are_computed_from_the_parts(env):
    # I4: budget = clamp(120 + 0.35 x video s, 300, 2700), sent to the route; the backend waits 60 s more
    sid, _ = env.make(parts=(("ready", 0, 1800), ("ready", 1800, 3600)))
    sv.run_server_proctor(sid)
    c = env.bridge.calls[0]
    assert c["json"]["budget_s"] == 120 + 0.35 * 3600
    assert c["timeout"] == 120 + 0.35 * 3600 + 60
    assert evaluator.proctor_budget_s(60) == 300 and evaluator.proctor_budget_s(10 * 3600) == 2700


@pytest.mark.parametrize("detail", ["busy", "timeout"])
def test_busy_or_timeout_is_retried_after_120_and_600_s(env, detail):
    sid, _ = env.make()
    env.bridge.reply = Reply(503, {"detail": detail})
    sv.run_server_proctor(sid)
    assert len(env.bridge.calls) == 3 and env.sleeps == [120, 600]
    s = env.session(sid)
    assert s.live["server_checking"] is False and s.report["integrity"]["not_checked"] == ["server_video"]


def test_retry_that_succeeds_stores_the_result(env, monkeypatch):
    sid, _ = env.make()
    replies = [Reply(503, {"detail": "busy"}), Reply(200, result([new_event(eid="srv:ok")]))]
    calls = []

    def post(url, **kw):
        calls.append(kw)
        return replies.pop(0)

    monkeypatch.setattr(evaluator.httpx, "post", post)
    sv.run_server_proctor(sid)
    assert len(calls) == 2 and env.sleeps == [120]
    assert "srv:ok" in env.events_of(sid)
    assert env.session(sid).report["integrity"]["not_checked"] == []


def test_other_503_is_not_retried(env):
    sid, _ = env.make()
    env.bridge.reply = Reply(503, {"detail": "proctor_analyze_unavailable"})
    sv.run_server_proctor(sid)
    assert len(env.bridge.calls) == 1 and env.sleeps == []


def test_too_slow_is_not_retried_and_ends_not_checked_at_once(env):
    # m-new-1: the analysis itself ran out of time with the worker free: a retry would hold the worker for nothing
    sid, _ = env.make()
    env.bridge.reply = Reply(503, {"detail": "too_slow"})
    sv.run_server_proctor(sid)
    assert len(env.bridge.calls) == 1 and env.sleeps == []
    s = env.session(sid)
    assert s.live["server_checking"] is False and s.live["server_proctor"]["not_checked"] == ["server_video"]
    assert s.report["integrity"]["not_checked"] == ["server_video"]
    assert "too_slow" not in evaluator.PROCTOR_RETRY_DETAILS


def test_static_check_on_a_browser_multiple_faces_is_stored(env):
    # I3: "seen, but the only extra face was a still picture" reaches the browser event as server_static
    sid, _ = env.make()
    poster = env.add_event(sid, "multiple_faces", "ep1", 30, 40)
    live = env.add_event(sid, "multiple_faces", "ep2", 50, 60)
    env.bridge.reply = Reply(200, result(checks=[
        {"event_id": poster, "server_check": "seen", "confidence": 0.5, "details": {"static": True}},
        {"event_id": live, "server_check": "seen", "confidence": 0.9, "details": {}}]))
    sv.run_server_proctor(sid)
    evs = env.events_of(sid)
    assert evs["ep1"].details == {"server_check": "seen", "server_confidence": 0.5, "server_static": True}
    assert evs["ep2"].details == {"server_check": "seen", "server_confidence": 0.9}
    # a later pass without the static flag drops it again
    env.bridge.reply = Reply(200, result(checks=[{"event_id": poster, "server_check": "seen", "confidence": 0.9}]))
    sv.run_server_proctor(sid)
    assert "server_static" not in env.events_of(sid)["ep1"].details


# ─── the OA state: a save never erases a submit; invite mails after its commit; the pending-changes guard ────────────

OA_LIVE_SNAPSHOT = {"quiz": [{"ref": "q1", "topic": "t", "answer": 1}],
                    "coding": [{"ref": "c1", "title": "Sum", "tests": [{"in": "1", "out": "1"}],
                                "starter_code": {"python": ""}}],
                    "languages": ["python"], "weights": {"quiz": 40, "coding": 60}}
VISIBLE_RUN = {"passed": 1, "total": 1, "ratio": 1.0, "compile": {"ok": True, "stderr": ""}}


def _oa_live(env, monkeypatch):
    """An OA in progress (deadline in an hour), as `oa/start` leaves it. The post-session job is not started."""
    sid, _ = env.make(report=False)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status, s.ended_at = "in_progress", None
        s.oa_state = {"snapshot": OA_LIVE_SNAPSHOT, "started_at": sv.now().isoformat(),
                      "deadline": (sv.now() + timedelta(hours=1)).isoformat(),
                      "answers": {}, "drafts": {}, "language": {}, "runs": {}}
    monkeypatch.setattr(sv, "start_post_session", lambda sid, wait_s=0: None)
    monkeypatch.setattr(candidate.runner, "grade", lambda *a, **k: dict(VISIBLE_RUN))
    candidate._runs.pop(sid, None)
    return sid


def _cand(env, sid):
    return security.Actor("candidate", sid, {"v": env.session(sid).link_version})


def _oa_route(env, sid, route, d, ref="q1"):
    """One OA writer: the candidate's answer / code / run save, or HR's extend."""
    if route == "answers":
        return candidate.oa_answer(sid, candidate.AnswerIn(ref=ref, answer=1), a=_cand(env, sid), db=d)
    if route == "code":
        return candidate.oa_code(sid, candidate.CodeIn(ref="c1", language="python", code="x = 1"), a=_cand(env, sid),
                                 db=d)
    if route == "run":
        return candidate.oa_run(sid, candidate.CodeIn(ref="c1", language="python", code="x = 1"), a=_cand(env, sid),
                                db=d)
    return hr.extend(sid, hr.ExtendIn(minutes=10), db=d)


def _submit_elsewhere(env, sid):
    with env.db_session() as d2:
        sv.oa_submit(d2, d2.get(PhaseSession, sid), auto=True)


@pytest.mark.parametrize("route", ["answers", "code", "run", "extend"])
def test_oa_save_landing_after_a_submit_does_not_erase_it(env, monkeypatch, route):
    # older Important: every OA writer rewrote oa_state whole from what it loaded; one committing after the submit
    # (the candidate's Run that started before it, a save from a second tab, HR's extend) erased submitted_at and result
    sid = _oa_live(env, monkeypatch)
    with env.db_session() as d:
        if route == "run":  # the slow part: the code runs while the sweeper / HR / the candidate submits
            def grade(*a, **k):
                _submit_elsewhere(env, sid)
                return dict(VISIBLE_RUN)
            monkeypatch.setattr(candidate.runner, "grade", grade)
        else:  # the route loaded the session (held: the identity map keeps it); the submit commits before it writes
            held = d.get(PhaseSession, sid)  # noqa: F841
            _submit_elsewhere(env, sid)
        with pytest.raises(HTTPException) as e:
            _oa_route(env, sid, route, d)
    assert (e.value.status_code, e.value.detail) == (409, "not_running")  # what the FE already treats as "finished"
    s = env.session(sid)
    assert s.status == "evaluating" and s.oa_state["submitted_at"] and s.oa_state["result"]["score"] == 0


@pytest.mark.parametrize("route", ["answers", "code", "run", "extend"])
def test_oa_save_keeps_what_another_writer_committed_meanwhile(env, monkeypatch, route):
    # each writer re-reads oa_state under the session lock and changes only its own keys
    sid = _oa_live(env, monkeypatch)
    deadline = env.session(sid).oa_state["deadline"]
    with env.db_session() as d:
        if route == "run":
            def grade(*a, **k):
                with env.db_session() as d2:
                    _oa_route(env, sid, "answers", d2, ref="q2")
                return dict(VISIBLE_RUN)
            monkeypatch.setattr(candidate.runner, "grade", grade)
        else:
            held = d.get(PhaseSession, sid)  # noqa: F841
            with env.db_session() as d2:
                _oa_route(env, sid, "answers", d2, ref="q2")
        _oa_route(env, sid, route, d)
    st = env.session(sid).oa_state
    assert st["answers"]["q2"] == 1  # the other save is kept
    assert (st["answers"].get("q1") == 1) == (route == "answers")
    assert (st["drafts"].get("c1") == {"python": "x = 1"}) == (route == "code")
    assert st["runs"].get("c1", 0) == (1 if route == "run" else 0)
    assert (st["deadline"] != deadline) == (route == "extend")


def test_oa_submit_keeps_a_run_counted_during_its_grading(env, monkeypatch):
    # the submit writes the answers it graded, merged into oa_state as it is under the lock (a Run counted meanwhile)
    sid = _oa_live(env, monkeypatch)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.oa_state = {**s.oa_state, "answers": {"q1": 1}}
    grade = sv.oa_grade

    def grade_then_run(db, s):
        out = grade(db, s)
        with env.db_session() as d2:
            _oa_route(env, sid, "run", d2)
        return out
    monkeypatch.setattr(sv, "oa_grade", grade_then_run)
    _submit_elsewhere(env, sid)
    st = env.session(sid).oa_state
    assert st["submitted_at"] and st["result"]["quiz_pct"] == 100 and st["runs"] == {"c1": 1}
    # the graded result (and so the report) counts it too: the count read under the lock, not the one before grading
    assert [c["runs"] for c in st["result"]["coding"]] == [1]


def test_oa_save_past_the_deadline_is_refused_under_the_lock(env, monkeypatch):
    sid = _oa_live(env, monkeypatch)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.oa_state = {**s.oa_state, "deadline": (sv.now() - timedelta(minutes=5)).isoformat()}
    with env.db_session() as d, pytest.raises(HTTPException) as e:
        _oa_route(env, sid, "answers", d)
    assert (e.value.status_code, e.value.detail) == (409, "time_over")


def _invitable(env):
    sid, _ = env.make(type_="interview", report=False)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status, s.started_at, s.ended_at = "draft", None, None
        s.case.candidate_email = "lan@example.test"
        d.add(Participant(session_id=sid, email="iv@example.test"))
    return sid


def _invited(env):
    """An invited interview phase (its invite mails sent), with one open reschedule request from the candidate."""
    sid = _invitable(env)
    with env.db_session() as d:
        hr.invite(sid, hr.InviteIn(scheduled_at=sv.now() + timedelta(days=1)), db=d)
        r = RescheduleRequest(session_id=sid, reason="exam that day")
        d.add(r)
        d.flush()
        return sid, r.id


# per HR route that mails: the table its change writes, how many mails it sends, the candidate's mail event
MAIL_ROUTES = {"invite": ("sessions", 2, "phase_invite"), "schedule": ("sessions", 2, "reschedule"),
               "cancel": ("sessions", 2, "cancel"), "decline": ("reschedule_requests", 1, "request_declined"),
               "resend": ("participants", 1, None)}


def _mail_route(route, sid, rid, d):
    later = sv.now() + timedelta(days=2)
    if route == "invite":
        return hr.invite(sid, hr.InviteIn(scheduled_at=later), db=d)
    if route == "schedule":
        return hr.change_timeline(sid, hr.TimelineIn(scheduled_at=later, reason="clash", request_id=rid), db=d)
    if route == "cancel":
        return hr.cancel(sid, db=d)
    if route == "decline":
        return hr.decline_request(sid, rid, hr.DeclineIn(note="no other slot"), db=d)
    return hr.resend(sid, d.scalar(select(Participant.id).where(Participant.session_id == sid)), db=d)


@pytest.mark.parametrize("route", ["invite", "schedule", "cancel", "decline", "resend"])
@pytest.mark.parametrize("status", ["sent", "failed: connection refused"])
def test_mails_go_out_after_the_commit(env, monkeypatch, status, route):
    # Minor 1: no row lock is held across SMTP (10 s per mail when it is slow): the route commits its change first; the
    # mails and their status are a second short transaction. A failed mail is recorded as before; the route still succeeds
    monkeypatch.setattr(sv.mail, "send", lambda *a, **k: "sent")
    sid, rid = (_invitable(env), None) if route == "invite" else _invited(env)
    table, mails, cand_event = MAIL_ROUTES[route]
    sql: list[str] = []
    event.listen(env.engine, "before_cursor_execute", lambda conn, cur, stmt, *a: sql.append(stmt.lstrip()))
    event.listen(env.engine, "commit", lambda conn: sql.append("COMMIT"))
    at_send = []

    def send(to, subject, body, ics=None, method="REQUEST"):
        last = max((i for i, x in enumerate(sql) if x == "COMMIT"), default=-1)
        at_send.append({"wrote_since_commit": [x[:30] for x in sql[last + 1:] if x.split()[0] in ("INSERT", "UPDATE",
                                                                                               "DELETE")],
                        "committed": any(x.startswith(f"UPDATE {table}") for x in sql[:max(last, 0)])})
        return status
    monkeypatch.setattr(sv.mail, "send", send)
    with env.db_session() as d:
        out = _mail_route(route, sid, rid, d)
    assert len(at_send) == mails  # the candidate and / or the interviewer
    assert all(x == {"wrote_since_commit": [], "committed": True} for x in at_send), at_send
    s = env.session(sid)
    assert s.status == ("canceled" if route == "cancel" else "invited")
    with env.db_session() as d:
        if route != "decline":  # the interviewer is mailed too
            assert [p.last_mail_status for p in d.scalars(select(Participant).where(Participant.session_id == sid))] == [
                status]
        if cand_event:
            assert s.candidate_mail_status == status
            assert d.scalar(select(Activity.id).where(Activity.session_id == sid, Activity.action == f"mail_{cand_event}"))
        if rid:
            assert d.get(RescheduleRequest, rid).status == {"schedule": "accepted", "cancel": "declined",
                                                            "decline": "declined"}.get(route, "open")
    if route == "invite":
        assert out["links"]["candidate_mail_status"] == status


@pytest.mark.parametrize("route", ["schedule", "cancel"])
def test_reschedule_and_cancel_check_the_status_under_the_lock(env, monkeypatch, route):
    # merge review Minor 2: the candidate's start commits after HR's request read the phase as invited. The status is
    # checked on the row re-read under its lock, so the route refuses (409) as for any running phase: no canceled
    # running phase, no link_version bump mid-session, no mail
    sent = []
    monkeypatch.setattr(sv.mail, "send", lambda *a, **k: sent.append(1) or "sent")
    sid, rid = _invited(env)
    sent.clear()
    version = env.session(sid).link_version
    with env.db_session() as d:
        mine = d.get(PhaseSession, sid)  # this request's copy, read before the start (held: the identity map keeps it)
        assert mine.status == "invited"
        with env.db_session() as d2:
            d2.get(PhaseSession, sid).status = "in_progress"  # the candidate's start commits
        with pytest.raises(HTTPException) as e:
            _mail_route(route, sid, rid, d)
    assert (e.value.status_code, e.value.detail) == (409, "not_invited")
    s = env.session(sid)
    assert (s.status, s.link_version, sent) == ("in_progress", version, [])
    with env.db_session() as d:
        assert d.get(RescheduleRequest, rid).status == "open"


def test_lock_session_with_pending_changes_raises_in_tests_and_only_logs_otherwise(env, monkeypatch, caplog):
    # Minor 3: a change made before the lock can be autoflushed before it (`sessions` written before the case lock).
    # The guard raises when config.STRICT_LOCKS is on (tests/conftest.py, or STRICT_LOCKS=1) and only logs otherwise
    sid, _ = env.make()
    with env.db_session() as d:
        d.get(PhaseSession, sid).hr_evaluation = "early"
        with pytest.raises(RuntimeError, match="pending changes"):
            sv.lock_session(d, sid)
        d.rollback()
    monkeypatch.setattr(config, "STRICT_LOCKS", False)
    with env.db_session() as d, caplog.at_level(logging.WARNING, logger="services"):
        d.get(PhaseSession, sid).hr_evaluation = "early"
        assert sv.lock_session(d, sid) is not None
    assert "lock_session with 1 pending change" in caplog.text and "early" not in caplog.text


def test_lock_session_after_a_flushed_write_raises_in_tests_and_only_logs_otherwise(env, monkeypatch, caplog):
    # Minor 2: a write flushed before the lock (an explicit flush, or a query that autoflushes it) has already written
    # `sessions` before the case lock, and nothing is pending any more: the after_flush marker is what catches it
    sid, _ = env.make()
    with env.db_session() as d:
        d.get(PhaseSession, sid).hr_evaluation = "early"
        d.flush()
        with pytest.raises(RuntimeError, match="flushed"):
            sv.lock_session(d, sid)
        d.rollback()
        assert sv.lock_session(d, sid) is not None  # the rollback cleared the marker
        d.get(PhaseSession, sid).hr_evaluation = "under the lock"
        d.flush()
        assert sv.lock_session(d, sid) is not None  # a flush once the locks are held is in order
        d.commit()
        d.get(PhaseSession, sid).hr_evaluation = "committed"
        d.flush()
        d.commit()
        assert sv.lock_session(d, sid) is not None  # and so did the commit
    monkeypatch.setattr(config, "STRICT_LOCKS", False)
    with env.db_session() as d, caplog.at_level(logging.WARNING, logger="services"):
        d.get(PhaseSession, sid).hr_evaluation = "early"
        d.flush()
        assert sv.lock_session(d, sid) is not None
    assert "lock_session after a write flushed" in caplog.text and "early" not in caplog.text
