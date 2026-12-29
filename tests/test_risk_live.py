"""The live HR alert of phases 1 and 3 (docs/orchestrator/thiet-ke-canh-bao-hr.md, "Việc của team"): the brain asked
DURING the phase (risk_request live=True), the throttle (one call per 30 s and session, one booked call at the end of the
window), what run_live_risk stores in live.risk_alert, when a proctor event or an HR review asks again, who sees the
alert, and the OA's one summary mail after the phase. Plain pytest on SQLite (the `env` fixture of
test_server_proctor.py), httpx.post replaced, no network, no thread. Run from the repo root:
    python -m pytest -q tests/test_risk_live.py
"""
import pytest

from test_risk_brain import _risk_models, brain, finding, integrity_calls
from test_server_proctor import T0S, Reply, env  # noqa: F401 — the fixture
from backend.app import config, evaluator, security, services as sv
from backend.app.entities import IntegrityEvent, PhaseSession, User
from backend.app.routes import hr, room
from backend.app.services import poke_live_risk as real_poke  # the conftest fixture replaces sv.poke_live_risk

ALERT = "Chuyển tab 1 lần, tổng 12 giây ở ngoài bài. Đang ở tab khác (12 giây)."


def running(env, type_="oa", **kw):
    """A phase in progress: started at T0, no end, no report yet."""
    sid, _ = env.make(type_=type_, report=False, **kw)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status, s.ended_at = "in_progress", None
        s.live = {"consent_proctored": True, "server_checking": False}
    return sid


def live_reply(alert=ALERT, level="high"):
    return Reply(200, {**brain(level, [finding("high")]), "alert": alert})


def candidate_of(env, sid):
    with env.db_session() as d:
        return security.Actor("candidate", sid, {"v": d.get(PhaseSession, sid).link_version})


def send(env, sid, episode, kind="tab_switch", phase="start", **details):
    with env.db_session() as d:
        return room.proctor_event(sid, room.ProctorIn(episode_id=episode, kind=kind, phase=phase, client_now=1e12, at=1e12,
                                                      details=details), a=candidate_of(env, sid), db=d)


# ─── the live request ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_live_request_runs_to_now_with_the_server_check_still_to_come(env, monkeypatch):
    sid = running(env)
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"server_proctor": {"not_checked": ["server_audio"]}, "server_checking": False}
    env.add_event(sid, "tab_switch", "t", 10, 20)
    with env.db_session() as d:
        d.get(IntegrityEvent, env.events_of(sid)["t"].id).ended_at = None  # still open
    monkeypatch.setattr(sv, "now", lambda: sv.aware(sv.datetime.fromtimestamp(T0S + 600, tz=sv.timezone.utc)))
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        assert sv.risk_request(d, s) is None  # no report yet: the call after the phase is not made
        req = sv.risk_request(d, s, live=True)
    assert (req["started_at"], req["ended_at"], req["live"]) == (T0S, T0S + 600, True)
    assert (req["server_checking"], req["server_checked"], req["not_checked"]) == (True, False, [])
    assert req["events"][0]["ended_at"] is None
    m = _risk_models().RiskRequest.model_validate(req)
    assert m.live is True


def test_the_call_after_the_phase_has_no_live_flag(env):
    sid, _ = env.make()
    with env.db_session() as d:
        assert "live" not in sv.risk_request(d, d.get(PhaseSession, sid))


@pytest.mark.parametrize("type_", ["oa", "interview"])
def test_the_live_request_validates_for_phases_1_and_3(env, type_):
    sid = running(env, type_=type_)
    with env.db_session() as d:
        req = sv.risk_request(d, d.get(PhaseSession, sid), live=True)
    assert _risk_models().RiskRequest.model_validate(req).phase == type_


# ─── run_live_risk ───────────────────────────────────────────────────────────────────────────────────────────────────

def test_an_alert_is_stored_over_the_old_one_keeping_its_first_time_and_published(env, live_risk_pokes):
    sid = running(env)
    env.bridge.reply = live_reply()
    sv.run_live_risk(sid)
    [call] = integrity_calls(env)
    assert call["json"]["live"] is True and call["timeout"] == evaluator.RISK_TIMEOUT
    live = env.session(sid).live
    first = live["risk_alert"]
    assert first["text"] == ALERT and first["first_at"] == first["at"]
    assert live["consent_proctored"] is True and "server_checking" in live  # the rest of `live` is kept
    assert env.published[-1] == ("risk_alert", {"case_id": env.session(sid).case_id, "session_id": sid, "risk_alert": first})
    env.bridge.reply = live_reply("Chuyển tab 2 lần, tổng 40 giây ở ngoài bài.")
    sv.run_live_risk(sid)
    second = env.session(sid).live["risk_alert"]
    assert second["text"].startswith("Chuyển tab 2 lần") and second["first_at"] == first["first_at"]
    assert live_risk_pokes == []  # no episode open: nothing more to follow


@pytest.mark.parametrize("reply", [live_reply(""), Reply(500, {}), Reply(413, {"detail": "too_many_events"})])
def test_no_alert_or_a_failure_keeps_the_last_sentence(env, reply):
    sid = running(env)
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"risk_alert": {"first_at": "a", "at": "b", "text": "old"}}
    env.bridge.reply = reply
    n = len(env.published)
    sv.run_live_risk(sid)
    assert env.session(sid).live["risk_alert"]["text"] == "old" and len(env.published) == n


@pytest.mark.parametrize("why", ["finished", "screening", "proctoring_off", "bridge_off"])
def test_no_live_call_outside_a_running_proctored_phase_1_or_3(env, monkeypatch, why):
    monkeypatch.setattr(config, "P2_PROCTORING", True)
    sid = running(env, type_="screening" if why == "screening" else "oa",
                  proctoring="off" if why == "proctoring_off" else "standard")
    if why == "finished":
        with env.db_session() as d:
            d.get(PhaseSession, sid).status = "evaluating"
    if why == "bridge_off":
        monkeypatch.setattr(config, "AI_BRIDGE_KEY", "")
    sv._live_risk[sid] = {"last": 1.0, "timer": None}
    sv.run_live_risk(sid)
    assert integrity_calls(env) == [] and sid not in sv._live_risk  # its throttle state is dropped too


def test_an_alert_that_comes_back_after_the_phase_ended_is_not_stored(env, monkeypatch):
    sid = running(env)
    env.bridge.reply = live_reply()
    real = evaluator.risk

    def risk_then_finish(req):
        with env.db_session() as d:
            d.get(PhaseSession, sid).status = "evaluating"
        return real(req)

    monkeypatch.setattr(evaluator, "risk", risk_then_finish)
    sv.run_live_risk(sid)
    assert "risk_alert" not in env.session(sid).live


def at(monkeypatch, t):
    """The server clock at T0 + t seconds."""
    monkeypatch.setattr(sv, "now", lambda: sv.datetime.fromtimestamp(T0S + t, tz=sv.timezone.utc))


@pytest.mark.parametrize("kind,end,review,again", [
    ("tab_switch", None, "unreviewed", True),  # still on another tab: "going on (40 s)" must keep growing
    ("secondary_monitor", None, "confirmed", True),
    ("tab_switch", 20, "unreviewed", False),  # closed
    ("tab_switch", None, "dismissed", False),  # HR dismissed it
    ("gaze_away", None, "unreviewed", False),  # not a kind that runs on
])
def test_an_open_episode_asks_again_after_the_window(env, live_risk_pokes, monkeypatch, kind, end, review, again):
    at(monkeypatch, 60)
    sid = running(env)
    eid = env.add_event(sid, kind, "e", 10, 20, review_status=review, counted=True)
    if end is None:
        with env.db_session() as d:
            d.get(IntegrityEvent, eid).ended_at = None
    env.bridge.reply = live_reply()
    sv.run_live_risk(sid)
    assert live_risk_pokes == ([sid] if again else [])


@pytest.mark.parametrize("case", ["superseded", "before_reload", "page_gone"])
def test_a_lost_episode_or_a_dead_page_is_not_followed(env, live_risk_pokes, monkeypatch, case):
    """As the brain's `_running`: an open episode that is not the latest of its kind, or older than the page's last
    start-of-run marker, lost its end; and a page silent for 5 min (no event, no chunk) is gone."""
    at(monkeypatch, 1000 if case == "page_gone" else 60)
    sid = running(env)
    eid = env.add_event(sid, "tab_switch", "old", 10, 20)
    with env.db_session() as d:
        d.get(IntegrityEvent, eid).ended_at = None
    if case == "superseded":
        env.add_event(sid, "tab_switch", "new", 30, 35)
    if case == "before_reload":  # the page reloaded at 40 s: its run marker
        env.add_event(sid, "device_change", "inv", 40, 40, counted=False, details={"inventory": True})
    env.bridge.reply = live_reply()
    sv.run_live_risk(sid)
    assert live_risk_pokes == []


def test_the_same_sentence_is_neither_written_nor_pushed_again(env):
    sid = running(env)
    env.bridge.reply = live_reply()
    sv.run_live_risk(sid)
    first = env.session(sid).live["risk_alert"]
    n = len(env.published)
    sv.run_live_risk(sid)
    assert env.session(sid).live["risk_alert"] == first and len(env.published) == n


def test_the_live_request_sends_the_last_run_of_each_task(env, monkeypatch):
    from backend.app.routes import candidate
    from test_risk_brain import _running_oa
    sid, who = _running_oa(env)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.oa_state = {**s.oa_state, "snapshot": {**s.oa_state["snapshot"], "languages": ["python"]}}
    outcome = {"passed": 2, "total": 2}
    monkeypatch.setattr(candidate.runner, "grade", lambda *a, **k: dict(outcome))
    monkeypatch.setattr(candidate, "_runs", candidate.defaultdict(candidate.deque))
    with env.db_session() as d:
        candidate.oa_run(sid, candidate.CodeIn(ref="c1", language="python", code="x"), a=who, db=d)
    with env.db_session() as d:
        assert sv.risk_request(d, d.get(PhaseSession, sid), live=True)["task_results"] == [{"task_id": "c1", "all_passed": True}]
    outcome["passed"] = 1  # a later Run fails a test: the task is no longer solved
    with env.db_session() as d:
        candidate.oa_run(sid, candidate.CodeIn(ref="c1", language="python", code="y"), a=who, db=d)
    assert env.session(sid).oa_state["run_passed"] == {"c1": False}


def test_the_table_drops_sessions_quiet_for_ten_windows(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(sv, "_live_risk", {"old": {"last": 0.0, "timer": None}, "booked": {"last": 0.0, "timer": object()}})
    monkeypatch.setattr(sv, "_clock", lambda: clock[0])
    monkeypatch.setattr(sv, "_spawn_live_risk", lambda sid: None)
    clock[0] = 10 * sv.LIVE_RISK_EVERY_S + 1
    real_poke("new")
    assert set(sv._live_risk) == {"booked", "new"}  # a booked call is never dropped


# ─── the throttle ────────────────────────────────────────────────────────────────────────────────────────────────────

def test_one_call_per_window_and_one_booked_call_at_its_end(monkeypatch):
    clock, spawned, booked = [100.0], [], []

    class Timer:
        def __init__(self, wait, sid):
            self.wait, self.sid, self.cancelled = wait, sid, False

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(sv, "_live_risk", {})
    monkeypatch.setattr(sv, "_clock", lambda: clock[0])
    monkeypatch.setattr(sv, "_spawn_live_risk", spawned.append)
    monkeypatch.setattr(sv, "_book_live_risk", lambda wait, sid: booked.append(Timer(wait, sid)) or booked[-1])
    ran = []
    monkeypatch.setattr(sv, "run_live_risk", ran.append)
    real_poke("s1")
    assert spawned == ["s1"] and booked == []  # the first event: at once
    clock[0] = 110.0
    real_poke("s1")
    real_poke("s1")  # a third event inside the window joins the booked call
    assert spawned == ["s1"] and [(t.wait, t.sid) for t in booked] == [(20.0, "s1")]
    real_poke("s2")  # another session has its own window
    assert spawned == ["s1", "s2"]
    clock[0] = 130.0
    sv._booked_live_risk("s1")  # the booked call fires at the end of the window
    assert ran == ["s1"] and sv._live_risk["s1"] == {"last": 130.0, "timer": None}
    clock[0] = 150.0
    real_poke("s1")  # 20 s after the booked call: booked again, never two calls inside 30 s
    assert spawned == ["s1", "s2"] and booked[-1].wait == 10.0
    sv._forget_live_risk("s1")
    assert booked[-1].cancelled and "s1" not in sv._live_risk
    sv._booked_live_risk("s1")  # a timer that fired after the phase was forgotten does nothing
    assert ran == ["s1"]


# ─── who asks again ──────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_counted_proctor_event_of_a_running_phase_pokes_the_live_alert(env, live_risk_pokes, monkeypatch):
    monkeypatch.setattr(room.events, "publish", lambda *a, **k: None)
    sid = running(env)
    send(env, sid, "t1")  # start
    send(env, sid, "t1", phase="end")  # end: the total time moved
    send(env, sid, "u1", kind="detection_unsupported", phase="instant", detector="window_management")  # never counted
    assert live_risk_pokes == [sid, sid]
    out = send(env, sid, "t2")
    assert out["severity"] == "high"  # tab switches are red since the rules of 30/11


def test_no_poke_when_the_bridge_is_off(env, live_risk_pokes, monkeypatch):
    monkeypatch.setattr(room.events, "publish", lambda *a, **k: None)
    monkeypatch.setattr(config, "AI_SERVICES_URL", "")
    sid = running(env)
    send(env, sid, "t1")
    assert live_risk_pokes == []


def test_an_hr_review_mid_phase_pokes_the_live_alert(env, live_risk_pokes):
    sid = running(env)
    eid = env.add_event(sid, "multiple_faces", "m", 10, 20)
    with env.db_session() as d:
        u = User(email="hr@voxhire.local", password_hash="x")
        d.add(u)
        d.flush()
        who = security.Actor("hr", u.id, {})
    with env.db_session() as d:
        hr.review_event(sid, eid, hr.ReviewIn(review_status="confirmed"), db=d, a=who)
    with env.db_session() as d:
        hr.bulk_review(sid, hr.BulkReviewIn(kind="multiple_faces", review_status="dismissed"), db=d, a=who)
    assert live_risk_pokes == [sid, sid]


# ─── who sees it ─────────────────────────────────────────────────────────────────────────────────────────────────────

def test_hr_views_show_the_alert_of_a_running_phase_only(env):
    sid = running(env)
    alert = {"first_at": "a", "at": "b", "text": ALERT}
    with env.db_session() as d:
        d.get(PhaseSession, sid).live = {"risk_alert": alert}
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        assert sv.session_dict(d, s)["risk_alert"] == alert
        assert sv.session_dict(d, s, full=False)["risk_alert"] == alert  # the case list
        s.status = "evaluating"
        assert sv.session_dict(d, s)["risk_alert"] is None  # after the phase: the report says it


# ─── the brain's reply and the OA's summary mail ─────────────────────────────────────────────────────────────────────

def test_the_reply_keeps_the_alert_but_the_report_does_not_store_it(env):
    sid, _ = env.make()
    env.bridge.reply = Reply(200, {**brain(), "alert": "x"})
    assert evaluator.risk({"phase": "oa"})["alert"] == "x"
    sv.run_risk(sid)
    assert "alert" not in env.session(sid).report["integrity"]["risk"]


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(sv.mail, "send", lambda to, subject, body, *a, **k: sent.append((to, subject, body)) or "sent")
    return sent


def test_a_final_high_oa_mails_hr_once(env, mails, monkeypatch):
    at(monkeypatch, 900)  # the OA ended at 300 s
    monkeypatch.setattr(config, "PUBLIC_URL", "https://vox.example")
    sid, _ = env.make()
    env.bridge.reply = Reply(200, {**brain("high", [finding("high")]), "reasons": ["Chuyển tab 2 lần, tổng 52 giây."]})
    sv.run_risk(sid)
    sv.run_risk(sid)  # a later refresh (an HR review): no second mail
    [(to, subject, body)] = mails
    s = env.session(sid)
    assert to == config.HR_EMAIL and "Lan" in subject
    assert "Chuyển tab 2 lần, tổng 52 giây." in body and f"https://vox.example/interviews/{s.case_id}/report" in body
    assert s.live["risk_mail_sent_at"]


@pytest.mark.parametrize("type_,level,provisional", [("oa", "high", True), ("oa", "medium", False),
                                                     ("interview", "high", False)])
def test_no_mail_while_provisional_below_high_or_outside_the_oa(env, mails, monkeypatch, type_, level, provisional):
    at(monkeypatch, 900)
    sid, _ = env.make(type_=type_)
    env.bridge.reply = Reply(200, brain(level, [finding(level)], provisional=provisional))
    sv.run_risk(sid)
    assert mails == [] and "risk_mail_sent_at" not in env.session(sid).live
    assert env.session(sid).report["integrity"]["risk"]["level"] == level  # the verdict itself is stored


def test_no_mail_for_an_oa_that_ended_long_ago(env, mails, monkeypatch):
    at(monkeypatch, 300 + 25 * 3600)  # graded before the mail existed, or raised by a review a day later
    sid, _ = env.make()
    env.bridge.reply = Reply(200, brain("high", [finding("high")]))
    sv.run_risk(sid)
    assert mails == [] and env.session(sid).report["integrity"]["risk"]["level"] == "high"


def test_the_mail_renders_in_both_languages():
    for lang, word in (("en", "Open the report"), ("vi", "Mở báo cáo")):
        subject, body = sv.mail.render("risk_high", lang, candidate="Lan", position="Dev", reasons=["r1", "r2"],
                                       link="https://x/interviews/c/report")
        assert "Lan" in subject and "  - r1\n  - r2\n" in body and word in body
