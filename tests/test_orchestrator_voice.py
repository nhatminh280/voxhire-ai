"""Phase 2 AI-led by voice (#15–#18): session body, report mapping, worker dispatch, webhook auth, checkpoints.

Plain pytest, no database and no network (httpx is replaced). Run from the repo root:
    python -m pytest -q tests/test_orchestrator_voice.py
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import config  # noqa: E402
from backend.app import orchestrator as orch  # noqa: E402

QUESTIONS = [
    {"id": "q1", "text": "Tell me about yourself.", "tag": "behavioral", "expected": "background; motivation", "must_ask": True,
     "followup": "auto", "est_minutes": 3},
    {"id": "q2", "text": "How do you use Redis?", "tag": "qa", "expected": "cache", "must_ask": False, "followup": "off"},
    {"id": "q3", "text": "   ", "tag": "qa"},  # blank: never sent
]


def phase(**kw):
    case = SimpleNamespace(language=kw.pop("language", "vi"), candidate_name="Nguyễn Văn An", cv_text="CV", position=kw.pop("position", "Backend Intern"),
                           jd_text=kw.pop("jd_text", "JD text"), changed_at=None)
    base = dict(id="11111111-2222-3333-4444-555555555555", case_id="case-1", case=case, type="screening", mode="ai_led",
                status="invited", duration_min=45, structure={"screening": {"questions": QUESTIONS, "followups_max": 3}},
                live={}, consent_at=datetime.now(timezone.utc), started_at=None, ended_at=None, report=None)
    base.update(kw)
    return SimpleNamespace(**base)


# ─── session body ────────────────────────────────────────────────────────────

def test_session_body_maps_the_team_questions():
    s = phase()
    b = orch.session_body(s, f"{s.id}.1", 1_800_000_000.0)
    assert b["session_type"] == "screening" and b["mode"] == "ai" and b["language"] == "vi"
    assert b["session_id"] == f"{s.id}.1" and b["application_id"] == "case-1"
    assert b["duration_minutes"] == 30  # 45 clamped to the contract's 1–30
    assert b["job"] == {"position": "Backend Intern", "level": "intern", "jd_text": "JD text"}
    assert b["pass_threshold"] == 3.5  # = 70/100, the team's pass line
    qs = b["screening"]["questions"]
    assert [q["id"] for q in qs] == ["q1", "q2"]
    assert qs[0] == {"id": "q1", "text": "Tell me about yourself.", "competency": "communication",
                     "probe": "background; motivation", "required": True, "follow_up": {"enabled": True, "max": 1}}
    assert qs[1]["competency"] == "technical_depth" and qs[1]["follow_up"] == {"enabled": False, "max": 0}


def test_session_body_has_closing():
    """The candidate's-questions part: 3 min, no facts (every question is deferred to HR), even with follow-ups off."""
    assert orch.session_body(phase(), "x.1", 1e9 + 1)["screening"]["closing"] == {"minutes": 3, "facts": []}
    s = phase()
    s.structure["screening"]["followups_max"] = 0
    assert orch.session_body(s, "x.1", 1e9 + 1)["screening"]["closing"] == {"minutes": 3, "facts": []}


def test_session_body_sends_hr_closing_facts():
    """HR's facts reach the Orchestrator trimmed, without blank lines, within the contract's limits (#70 B2)."""
    s = phase(structure={"screening": {"questions": QUESTIONS, "closing_facts": [
        "  Lương 15–20 triệu  ", "", "   ", "Làm việc tại Quận 1, TP.HCM", "x" * 500, 7]}})
    facts = orch.session_body(s, "x.1", 1e9 + 1)["screening"]["closing"]["facts"]
    assert facts == ["Lương 15–20 triệu", "Làm việc tại Quận 1, TP.HCM", "x" * orch.FACT_CHARS, "7"]


def test_closing_facts_are_capped_and_tolerate_bad_input():
    assert orch.closing_facts([f"fact {i}" for i in range(50)]) == [f"fact {i}" for i in range(orch.MAX_FACTS)]
    assert orch.closing_facts(None) == [] and orch.closing_facts("not a list") == []
    assert orch.closing_facts(["a", None, {"x": 1}, "b"]) == ["a", "b"]


@pytest.mark.parametrize("position,level", [("Senior Backend Engineer", "senior"), ("Middle Java Dev", "mid"),
                                            ("Thực tập sinh AI", "intern"), ("Frontend Developer", "junior")])
def test_level_from_position(position, level):
    assert orch.session_body(phase(position=position), "x.1", 1e9 + 1)["job"]["level"] == level


def test_no_follow_ups_when_hr_set_zero_and_empty_jd_uses_position():
    s = phase(jd_text="  ")
    s.structure["screening"]["followups_max"] = 0
    b = orch.session_body(s, "x.1", 1e9 + 1)
    assert all(q["follow_up"] == {"enabled": False, "max": 0} for q in b["screening"]["questions"])
    assert b["job"]["jd_text"] == "Backend Intern"
    s.structure["screening"]["followups_max"] = 3


def test_voice_flag_needs_every_setting(monkeypatch):
    for k, v in {"VOICE_SCREENING": True, "ORCHESTRATOR_URL": "http://o", "ORCH_KEY_BACKEND": "b", "BACKEND_WEBHOOK_KEY": "w",
                 "AGENT_NAME": "a", "LIVEKIT_URL": "wss://lk", "LIVEKIT_API_KEY": "k", "LIVEKIT_API_SECRET": "s"}.items():
        monkeypatch.setattr(config, k, v)
    assert config.voice_screening()
    s = phase()
    assert orch.is_voice(s)
    orch.lock_web_speech(s)  # the Web Speech flow started first: this phase stays Web Speech
    assert not orch.is_voice(s)
    monkeypatch.setattr(config, "BACKEND_WEBHOOK_KEY", "")
    assert not config.voice_screening()
    assert not orch.is_voice(phase(mode="human_led"))


def _voice_on(monkeypatch):
    for k, v in {"VOICE_SCREENING": True, "ORCHESTRATOR_URL": "http://o", "ORCH_KEY_BACKEND": "b", "BACKEND_WEBHOOK_KEY": "w",
                 "AGENT_NAME": "a", "LIVEKIT_URL": "wss://lk", "LIVEKIT_API_KEY": "k", "LIVEKIT_API_SECRET": "s"}.items():
        monkeypatch.setattr(config, k, v)
    assert config.voice_screening()


def test_english_case_uses_voice_when_enabled(monkeypatch):
    _voice_on(monkeypatch)
    assert orch.is_voice(phase(language="en"))
    assert orch.is_voice(phase(language=None))  # no language = "en"


def test_voice_languages_env_can_exclude_english(monkeypatch):
    _voice_on(monkeypatch)
    monkeypatch.setenv("VOICE_SCREENING_LANGUAGES", "vi")
    assert not orch.is_voice(phase(language="en"))
    assert not orch.is_voice(phase(language=None))
    assert orch.is_voice(phase(language="vi"))


def test_vietnamese_case_uses_voice(monkeypatch):
    _voice_on(monkeypatch)
    assert orch.is_voice(phase(language="vi"))


def test_english_case_already_orchestrated_stays_voice(monkeypatch):
    """The stored choice wins: the sweeper must not resume a session the Orchestrator owns."""
    _voice_on(monkeypatch)
    assert orch.is_voice(phase(language="en", live={"orch": {"voice": True, "sid": "x.1"}}))


# ─── ensure_session: the stored body is resent as is ─────────────────────────

class Http:
    def __init__(self, replies=None):
        self.calls = []
        self.replies = replies or {}

    def reply(self, url, body):
        for key, r in self.replies.items():
            if key in url:
                return r(body) if callable(r) else r
        return {}

    def request(self, method, url, json=None, timeout=None, headers=None):
        self.calls.append({"method": method, "url": url, "json": json, "headers": headers})
        return Resp(self.reply(url, json))

    def post(self, url, json=None, timeout=None, headers=None):
        self.calls.append({"method": "POST", "url": url, "json": json, "headers": headers})
        return Resp(self.reply(url, json))


class Resp:
    def __init__(self, body, status=200):
        if isinstance(body, tuple):
            body, status = body
        self.status_code, self._b = status, body
        self.content = json.dumps(body).encode()

    def json(self):
        return self._b


@pytest.fixture
def http(monkeypatch):
    h = Http()
    monkeypatch.setattr(orch.httpx, "request", h.request)
    monkeypatch.setattr(orch.httpx, "post", h.post)
    for k, v in {"ORCHESTRATOR_URL": "http://orchestrator:8002", "ORCH_KEY_BACKEND": "kb", "AGENT_NAME": "interview-agent-test",
                 "LIVEKIT_URL": "wss://lk.example", "LIVEKIT_API_KEY": "key", "LIVEKIT_API_SECRET": "secret-0123456789abcdef"}.items():
        monkeypatch.setattr(config, k, v)
    return h


def test_ensure_session_posts_once_with_contract_headers(http):
    http.replies["/sessions"] = {"state": "scheduled", "created": True}
    s = phase()
    sid = orch.ensure_session(s)
    assert sid == f"{s.id}.1"
    call = http.calls[0]
    assert call["method"] == "POST" and call["url"] == "http://orchestrator:8002/sessions"
    assert call["headers"] == {"X-Service-Key": "kb", "X-Contract-Version": "2.0"}
    assert orch.ensure_session(s) == sid and len(http.calls) == 1  # created: no second POST


def test_failed_create_resends_the_identical_body(http):
    http.replies["/sessions"] = ({"detail": "boom"}, 500)
    s = phase()
    with pytest.raises(orch.OrchError):
        orch.ensure_session(s)
    http.replies["/sessions"] = {"state": "scheduled", "created": True}
    orch.ensure_session(s)
    assert http.calls[0]["json"] == http.calls[1]["json"]  # same scheduled_at: same hash on the Orchestrator


def test_canceled_run_reinvited_gets_a_new_attempt(http):
    http.replies["/sessions"] = {"state": "scheduled", "created": True}
    s = phase()
    orch.ensure_session(s)
    orch.put(s, state="canceled")
    assert orch.ensure_session(s) == f"{s.id}.2"


def test_reinvite_after_cancel_clears_the_old_candidate_questions(http):
    http.replies["/sessions"] = {"state": "scheduled", "created": True}
    s = phase()
    orch.ensure_session(s)
    orch.put(s, state="canceled", candidate_questions=[{"text": "Remote?", "t": 5.0}], closing_end="part_done")
    orch.ensure_session(s)
    assert orch.state_of(s)["candidate_questions"] == [] and orch.state_of(s)["closing_end"] is None


# ─── LiveKit dispatch ────────────────────────────────────────────────────────

def test_dispatch_creates_room_and_dispatch_with_the_session_id(http):
    http.replies.update({"ListParticipants": {"participants": [{"identity": "candidate-x"}]},
                         "ListDispatch": {"agentDispatches": [{"id": "AD_old", "agentName": "interview-agent-test"}]}})
    s = phase()
    orch.put(s, sid=f"{s.id}.1", body={"language": "vi"})
    assert orch.dispatch_worker(s) == "dispatched"
    urls = [c["url"].rsplit("/", 1)[1] for c in http.calls]
    assert urls == ["ListParticipants", "CreateRoom", "ListDispatch", "DeleteDispatch", "CreateDispatch"]
    assert http.calls[0]["url"].startswith("https://lk.example/twirp/livekit.RoomService/")
    create = http.calls[-1]["json"]
    assert create["room"] == f"vx-{s.id}.1" and create["agent_name"] == "interview-agent-test"
    assert json.loads(create["metadata"]) == {"session_id": f"{s.id}.1", "config": {"language": "vi"}}
    assert orch.dispatch_worker(s) == "recent"  # no second worker on its way


def test_no_dispatch_when_the_worker_is_in_the_room(http):
    s = phase()
    orch.put(s, sid=f"{s.id}.1", body={"language": "en"})
    http.replies["ListParticipants"] = {"participants": [{"identity": f"agent-{s.id}.1"}]}
    assert orch.dispatch_worker(s) == "present"
    assert len(http.calls) == 1


def test_hr_identities_cycle_over_five_slots():
    s = phase()
    orch.put(s, sid="x.1")
    assert [orch.hr_identity(s) for _ in range(6)] == ["hr-x.1-1", "hr-x.1-2", "hr-x.1-3", "hr-x.1-4", "hr-x.1-5", "hr-x.1-1"]


def test_candidate_view_hides_hr_only_fields():
    s = phase()
    orch.put(s, sid="x.1", state="in_qa", hr_decision={"reason": "x"}, notices=[{"kind": "late_join"}], timer_warning="cap_in_5m",
             progress={"phase": "qa", "parts": [], "deadline": 5.0, "accepts_hr_questions": True})
    v = orch.candidate_view(s)
    assert v == {"status": "invited", "state": "in_qa", "progress": {"phase": "qa", "parts": [], "deadline": 5.0},
                 "timer_warning": None}


# ─── report v2 → team report (#17) ───────────────────────────────────────────

REPORT_V2 = {
    "report_version": "2", "report_type": "screening", "transcript_source": "live", "complete": True,
    "criteria": [
        {"key": "technical_depth", "score": 3.5, "score_100": 70, "max": 5, "weight": 0.5, "assessed": True, "rationale": "ok",
         "citations": [{"quote": "em dùng Redis để cache", "turn": 3, "start_s": 95.4}]},
        {"key": "domain_knowledge", "score": 0, "score_100": 0, "max": 5, "weight": 0, "assessed": False, "rationale": "", "citations": []},
        {"key": "problem_solving", "score": 0, "score_100": 0, "max": 5, "weight": 0, "assessed": False, "rationale": "", "citations": []},
        {"key": "communication", "score": 4.5, "score_100": 90, "max": 5, "weight": 0.5, "assessed": True, "rationale": "clear",
         "citations": []},
        {"key": "collaboration", "score": 0, "score_100": 0, "max": 5, "weight": 0, "assessed": False, "rationale": "", "citations": []}],
    "overall": {"score": 4.0, "score_100": 80, "max": 5}, "verdict": "pass", "pass_threshold": 3.5,
    "sections": {"questions": [
        {"id": "q1", "competency": "communication", "source": "hr", "asked": True, "asked_at_s": 10.0, "follow_ups": [
            {"text": "Why backend?", "asked_at_s": 40.0}], "score": 4.0, "score_100": 80, "rationale": "good",
         "citations": [{"quote": "em thích backend", "turn": 1, "start_s": 20.0}]},
        {"id": "q2", "competency": "technical_depth", "source": "hr", "asked": True, "score": None, "score_100": None, "citations": []},
        {"id": "hr1", "competency": "technical_depth", "source": "hr_live", "asked": True, "score": 3.0, "score_100": 60,
         "rationale": "", "citations": []}]},
    "markdown": {"vi": "# Báo cáo\n\nĐiểm tổng: 4.00\n\nỨng viên trả lời mạch lạc, có ví dụ cụ thể về Redis và cách làm cache.\n",
                 "en": "# Report"},
    "integrity": {"review": "done", "checkpoints": [], "counts": {}},
}


def test_team_report_shape_and_scales():
    s = phase()
    orch.put(s, sid="x.1", t0=1000.0, report_v2=REPORT_V2, hr_questions={"hr1": "What about Kafka?"})
    r = orch.team_report(s)
    assert r["source"] == "inspector" and r["score"] == r["overall_score"] == 80 and r["max_score"] == 100
    assert r["verdict_hint"] == "pass" and r["ai_verdict"] == "pass" and r["overall_5"] == 4.0
    assert r["integrity"] is None and r["integrity_note"] == "Not proctored."
    assert r["competencies"] == {"technical_depth": 7, "domain_knowledge": None, "problem_solving": None, "communication": 9,
                                 "collaboration": None}
    assert [i["label"] for i in r["items"]] == ["Tell me about yourself.", "How do you use Redis?", "   ", "What about Kafka?"]
    q1, q2, q3, live = r["items"]
    assert q1["score"] == 8 and q1["evidence"] == [{"text": "em thích backend", "t": 1020.0}]
    assert q1["followups"] == [{"question": "Why backend?", "answer": ""}]
    assert q2["asked"] and q2["score"] is None and q2["comment"] == "Not scored by the Inspector"
    assert q3["asked"] is False
    assert live["score"] == 6 and live["tag"] == "hr_live"
    crit = {c["key"]: c for c in r["criteria"]}
    assert crit["technical_depth"]["evidence"] == [{"text": "em dùng Redis để cache", "t": 1095.4}]
    assert crit["technical_depth"]["label"] == "Technical depth" and crit["technical_depth"]["score_100"] == 70
    assert r["summary"].startswith("Ứng viên trả lời mạch lạc")
    assert r["strengths"] == ["Strong communication (4.5/5)"] and r["concerns"] == []


# ─── webhook route: auth before anything else ────────────────────────────────

@pytest.fixture
def api(monkeypatch):
    from backend.app.routes import orchestrator as route
    from fastapi import FastAPI
    from backend.app.db import get_db
    monkeypatch.setattr(config, "BACKEND_WEBHOOK_KEY", "wk")
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[get_db] = lambda: None
    seen = []
    monkeypatch.setattr(orch, "apply_webhook", lambda db, env: seen.append(env) or "applied")
    return TestClient(app), seen


def test_webhook_rejects_a_bad_key_or_version(api):
    c, seen = api
    env = {"type": "session.progress", "session_id": "x.1", "seq": 1}
    assert c.post("/api/orchestrator/webhook", json=env, headers={"X-Service-Key": "nope", "X-Contract-Version": "2.0"}).status_code == 401
    assert c.post("/api/orchestrator/webhook", json=env, headers={"X-Contract-Version": "2.0"}).status_code == 401
    assert c.post("/api/orchestrator/webhook", json=env, headers={"X-Service-Key": "wk", "X-Contract-Version": "1.0"}).status_code == 400
    assert seen == []
    r = c.post("/api/orchestrator/webhook", json=env, headers={"X-Service-Key": "wk", "X-Contract-Version": "2.0"})
    assert r.status_code == 200 and r.json()["result"] == "applied" and seen == [env]


# ─── apply_webhook on a fake DB (dedup, state mapping, P2 checkpoints dropped) ─

class FakeDb:
    new = dirty = deleted = ()  # read by services.lock_session (nothing pending)

    def __init__(self, s):
        self.s, self.added, self.commits = s, [], 0
        self.gets = []
        self.info = {}  # lock_session's flush marker (services._flushed_before_lock)

    def get(self, _model, pk, **kw):
        self.gets.append((_model.__name__, kw.get("with_for_update")))
        return self.s if pk == self.s.id else None

    def scalar(self, *_a):  # lock_session's case id
        return self.s.case_id

    def add(self, x):
        self.added.append(x)

    def commit(self):
        self.commits += 1

    def execute(self, *_a):
        pass

    def scalars(self, *_a):
        return SimpleNamespace(first=lambda: None)


@pytest.fixture
def quiet(monkeypatch):
    published = []
    monkeypatch.setattr(orch.events, "publish", lambda kind, **d: published.append(kind))
    monkeypatch.setattr(orch, "log", lambda *a, **k: None)
    return published


def env(s, seq, kind, data):
    return {"event_id": f"{s.id}.1:{seq}", "seq": seq, "type": kind, "session_id": f"{s.id}.1", "data": data}


def test_webhooks_move_the_phase_and_drop_duplicates(quiet):
    s = phase()
    orch.put(s, sid=f"{s.id}.1", voice=True)
    db = FakeDb(s)
    assert orch.apply_webhook(db, env(s, 1, "session.state_changed", {"from": "scheduled", "to": "precheck", "reason": "candidate_joined"})) == "applied"
    assert s.status == "in_progress" and s.started_at is not None
    assert orch.apply_webhook(db, env(s, 1, "session.state_changed", {"to": "precheck"})) == "duplicate"
    orch.apply_webhook(db, env(s, 2, "session.state_changed", {"to": "awaiting_hr", "reason": "candidate_left",
                                                               "hr_decision": {"reason": "candidate_left", "options": ["continue"]}}))
    assert orch.state_of(s)["hr_decision"]["options"] == ["continue"] and s.status == "in_progress"
    orch.apply_webhook(db, env(s, 3, "session.state_changed", {"to": "evaluating"}))
    assert s.status == "evaluating" and orch.state_of(s)["hr_decision"] is None
    assert orch.apply_webhook(db, {**env(s, 4, "session.progress", {}), "session_id": f"{s.id}.0"}) == "stale"
    assert orch.apply_webhook(db, {**env(s, 4, "session.progress", {}), "session_id": "other.1"}) == "unknown"


def test_report_ready_fills_the_team_report(quiet, monkeypatch):
    s = phase(status="evaluating")
    orch.put(s, sid=f"{s.id}.1", voice=True, t0=500.0)
    monkeypatch.setattr("backend.app.services.schedule_rollup", lambda cid: None)
    orch.apply_webhook(FakeDb(s), env(s, 1, "report.ready", {"report": REPORT_V2, "evidence_version": 1}))
    assert s.status == "done" and s.report["score"] == 80 and "report_ready" in quiet


def test_phase2_checkpoints_are_dropped(quiet):
    """#18: Phase 2 is not proctored (C7) — an other_voice mark from the worker never reaches HR."""
    s = phase(status="in_progress")
    orch.put(s, sid=f"{s.id}.1", voice=True)
    db = FakeDb(s)
    orch.apply_webhook(db, env(s, 1, "session.checkpoint", {"checkpoint": {"checkpoint_id": "c1", "kind": "other_voice",
                                                                          "start_ts": 1.0, "end_ts": 2.0}}))
    assert db.added == [] and orch.state_of(s)["dropped_checkpoints"] == 1


def test_other_phase_checkpoint_keeps_superseded_by(quiet):
    s = phase(type="interview", mode="human_led", status="in_progress")
    orch.put(s, sid=f"{s.id}.1")
    db = FakeDb(s)
    orch.apply_webhook(db, env(s, 1, "session.checkpoint", {"checkpoint": {
        "checkpoint_id": f"{s.id}.1:gaze_away:10.000", "kind": "gaze_away", "start_ts": 10.0, "end_ts": 14.0, "n_signals": 6,
        "note": "Looked away", "superseded_by": f"{s.id}.1:gaze_away:5.000"}}))
    (e,) = db.added
    assert e.kind == "gaze_away" and e.counted is False and e.details["superseded_by"].endswith("5.000")
    assert len(e.episode_id) <= 64


def test_transcript_keeps_the_candidates_closing_questions_for_hr(quiet):
    """Task 5: only the candidate's turns of the `closing` section are HR's "candidate's questions"; all lines still stored."""
    s = phase(status="evaluating")
    orch.put(s, sid=f"{s.id}.1", voice=True, t0=1000.0)
    db = FakeDb(s)
    turns = [
        {"speaker": "agent", "text": "Bạn có câu hỏi nào cho mình không?", "start_s": 300.0, "end_s": 303.0, "section": "closing"},
        {"speaker": "candidate", "text": "Công ty có làm việc từ xa không?", "start_s": 305.5, "end_s": 308.0, "section": "closing"},
        {"speaker": "candidate", "text": "Mình dùng Redis để cache.", "start_s": 120.0, "end_s": 125.0, "section": "qa"},
        {"speaker": "candidate", "text": "Lương thử việc bao nhiêu?", "end_s": 320.0, "section": "closing"},
        {"speaker": "candidate", "text": "   ", "start_s": 330.0, "section": "closing"},
        {"speaker": "candidate", "text": "x" * 1500, "start_s": 340.0, "section": "closing"},
    ]
    orch.apply_webhook(db, env(s, 1, "session.transcript_ready", {"transcript": turns, "transcript_source": "live"}))
    lines = [x for x in db.added if hasattr(x, "text")]
    assert len(lines) == len(turns)  # transcript is still complete
    cq = orch.state_of(s)["candidate_questions"]
    assert [q["text"][:20] for q in cq] == ["Công ty có làm việc ", "Lương thử việc bao n", "x" * 20]
    assert len(cq[2]["text"]) == 1000
    assert [q["t"] for q in cq] == [305.5, 320.0, 340.0]  # seconds since t0


def test_candidate_questions_are_capped_and_reset_by_a_new_transcript(quiet):
    s = phase(status="evaluating")
    orch.put(s, sid=f"{s.id}.1", voice=True, t0=1000.0)
    db = FakeDb(s)
    many = [{"speaker": "candidate", "text": f"Câu {i}", "start_s": float(i), "section": "closing"} for i in range(30)]
    orch.apply_webhook(db, env(s, 1, "session.transcript_ready", {"transcript": many}))
    assert len(orch.state_of(s)["candidate_questions"]) == 20
    orch.apply_webhook(db, env(s, 2, "session.transcript_ready", {"transcript": [{"speaker": "agent", "text": "Hi", "section": "qa"}]}))
    assert orch.state_of(s)["candidate_questions"] == []


def test_candidate_questions_for_the_report_are_epoch_seconds(quiet):
    s = phase()
    assert orch.candidate_questions(s) == []
    orch.put(s, sid=f"{s.id}.1", voice=True, t0=1000.0, candidate_questions=[{"text": "Remote?", "t": 305.5}])
    assert orch.candidate_questions(s) == [{"text": "Remote?", "t": 1305.5}]


def _closing_questions(quiet, turns, closing_end=None):
    """closing_end: the `reason` of the in_closing -> evaluating state_changed (None: that webhook was not seen)."""
    s = phase(status="evaluating")
    orch.put(s, sid=f"{s.id}.1", voice=True, t0=1000.0)
    db = FakeDb(s)
    if closing_end:
        orch.apply_webhook(db, env(s, 1, "session.state_changed", {"from": "in_closing", "to": "evaluating", "reason": closing_end}))
    orch.apply_webhook(db, env(s, 2, "session.transcript_ready", {"transcript": [
        {**t, "section": "closing", "start_s": float(i)} for i, t in enumerate(turns)]}))
    return [q["text"] for q in orch.state_of(s)["candidate_questions"]]


def test_closing_no_questions_reply_is_not_listed_as_a_question(quiet):
    """The last turn that says "no (more) questions" ends the part: not something HR has to answer."""
    got = _closing_questions(quiet, [
        {"speaker": "agent", "text": "Bạn có câu hỏi nào cho mình không?"},
        {"speaker": "candidate", "text": "Công ty có làm việc từ xa không?"},
        {"speaker": "agent", "text": "HR sẽ trả lời bạn qua email. Bạn còn câu hỏi nào nữa không?"},
        {"speaker": "candidate", "text": "Dạ em không có câu hỏi ạ."}])
    assert got == ["Công ty có làm việc từ xa không?"]


def test_closing_only_a_no_reply_gives_an_empty_list(quiet):
    assert _closing_questions(quiet, [
        {"speaker": "agent", "text": "Bạn có câu hỏi nào cho mình không?"},
        {"speaker": "candidate", "text": "Dạ không ạ"}]) == []


def test_closing_last_question_without_an_answer_is_kept(quiet):
    """Time ran out before the agent replied: the question still has to reach HR."""
    got = _closing_questions(quiet, [
        {"speaker": "agent", "text": "Bạn có câu hỏi nào cho mình không?"},
        {"speaker": "candidate", "text": "Quy trình tuyển dụng còn mấy vòng nữa?"}])
    assert got == ["Quy trình tuyển dụng còn mấy vòng nữa?"]


def test_closing_a_candidate_turn_with_an_agent_line_after_it_is_kept(quiet):
    got = _closing_questions(quiet, [
        {"speaker": "agent", "text": "Bạn có câu hỏi nào cho mình không?"},
        {"speaker": "candidate", "text": "Dạ không ạ"},
        {"speaker": "agent", "text": "Cảm ơn bạn, HR sẽ liên hệ lại."}])
    assert got == ["Dạ không ạ"]  # the agent answered it, so it was not the end of the part by phrase


@pytest.mark.parametrize("said", ["No, I don't have any questions.", "I'm good, thanks.", "That's it, thank you.", "I don't have any more questions", "No more questions.", "I'm all set.", "Nope, I'm good.", "I don’t have any questions, thank you"])
def test_done_asking_english_phrases(said):
    """F4: mirror of the ai-services list (KEEP IN SYNC)."""
    assert orch._is_done_asking(said)


@pytest.mark.parametrize("said", ["I'm good at Python but what does the team use", "That's its main selling point right", "What is the stack you use"])
def test_done_asking_english_real_questions(said):
    assert not orch._is_done_asking(said)


def test_closing_part_done_drops_the_last_turn_whatever_its_words(quiet):
    """"à à em không" matches no phrase; the part_done state change is what says a candidate turn ended the part."""
    assert not orch._is_done_asking("à à em không")
    assert orch._is_done_asking("Dạ em không có câu hỏi ạ") and orch._is_done_asking("Dạ không ạ!")
    assert not orch._is_done_asking("Remote không ạ?")
    turns = [{"speaker": "agent", "text": "Bạn có câu hỏi nào cho mình không?"},
             {"speaker": "candidate", "text": "Công ty có remote không?"},
             {"speaker": "agent", "text": "HR sẽ trả lời qua email. Bạn còn câu hỏi nào không?"},
             {"speaker": "candidate", "text": "à à em không"}]
    assert _closing_questions(quiet, turns, "part_done") == ["Công ty có remote không?"]
    assert _closing_questions(quiet, turns[:2] + turns[3:], "part_done") == ["Công ty có remote không?"]  # no agent line between
    assert _closing_questions(quiet, turns) == ["Công ty có remote không?", "à à em không"]  # webhook unseen: phrases only


def test_closing_cut_off_by_time_or_hr_keeps_the_unanswered_last_turn(quiet):
    turns = [{"speaker": "agent", "text": "Bạn có câu hỏi nào cho mình không?"},
             {"speaker": "candidate", "text": "Quy trình còn mấy vòng nữa?"}]
    assert _closing_questions(quiet, turns, "time_up") == ["Quy trình còn mấy vòng nữa?"]
    assert _closing_questions(quiet, turns, "end_requested") == ["Quy trình còn mấy vòng nữa?"]
    assert _closing_questions(quiet, turns, "part_done") == []  # the same turn, when it did end the part


def test_a_state_change_out_of_another_part_does_not_set_closing_end(quiet):
    s = phase(status="in_progress")
    orch.put(s, sid=f"{s.id}.1", voice=True)
    orch.apply_webhook(FakeDb(s), env(s, 1, "session.state_changed", {"from": "in_qa", "to": "in_coding", "reason": "part_done"}))
    assert orch.state_of(s).get("closing_end") is None
