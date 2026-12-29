"""AI candidate ranking per position (#89 phase 1): GET /api/recommendations serves the last stored run of a position
(activity_log), a background job asks ai-services /rank-candidates when the batch's inputs changed. SQLite in memory,
httpx.post replaced, no thread (the job is called directly). Run from the repo root:
    python -m pytest -q tests/test_recommendations.py
"""
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server_proctor import T0, Reply, env  # noqa: E402,F401
from test_recording_limits import client  # noqa: E402,F401
from backend.app import config, evaluator, recommend, security  # noqa: E402
from backend.app.entities import Activity, Candidate, Case, PhaseSession, User  # noqa: E402

KEY = "backend dev"
CV = ("NGUYỄN VĂN LAN\nlan.nguyen@example.com · +84 912 345 678\n"
      "Built the booking API with FastAPI and PostgreSQL (2021 - 2024). Contact: 0912.345.678")


class RankBridge:
    """httpx.post for /rank-candidates: ranks the sent candidates by interview score (or answers `reply`)."""

    def __init__(self):
        self.calls = []
        self.reply = None

    def __call__(self, url, json=None, **kw):  # noqa: A002
        self.calls.append({"url": url, "json": json})
        if self.reply is not None:
            return self.reply
        cs = sorted(json["candidates"], key=lambda c: -((c.get("interview") or {}).get("score") or 0))
        return Reply(200, {"ranking": [
            {"candidate_id": c["candidate_id"], "rank": i + 1, "score_100": 90 - i,
             "explanation": {"one_line": f"line {i + 1}", "details": [f"detail {i + 1}"]},
             "flags": [], "missing_must_have": []} for i, c in enumerate(cs)],
            "meta": {"weights_used": {"interview": 0.55, "oa": 0.2, "cv_fit": 0.25}, "grader_versions": []}})


@pytest.fixture
def rb(env, monkeypatch):  # noqa: F811
    b = RankBridge()
    monkeypatch.setattr(evaluator.httpx, "post", b)
    return b


@pytest.fixture
def started(monkeypatch):
    """Jobs the routes start (no thread here); a test runs recommend.run_job itself."""
    out = []
    monkeypatch.setattr(recommend, "_start", lambda key, actor="system", force=False: out.append((key, actor, force)))
    recommend._reset()
    yield out
    recommend._reset()


@pytest.fixture
def hr(env):  # noqa: F811
    with env.db_session() as d:
        u = User(email="hr@example.com", password_hash="h")
        d.add(u)
        d.flush()
        return {"Authorization": f"Bearer {security.hr_token(u.id, 'h')}"}


def mk(env, scores, *, name="Nguyễn Văn Lan", position="Backend  Dev ", cv=CV, jd="Python, FastAPI", created=0,  # noqa: F811
       email="lan.nguyen@example.com", phone="+84912345678", **case):
    """A case with one session per entry of `scores` (order 1 = oa, 2 = screening, 3 = interview); an entry is a
    score, None (not scored) or a dict of session fields."""
    with env.db_session() as d:
        cand = Candidate(full_name=name)
        d.add(cand)
        d.flush()
        c = Case(candidate_id=cand.id, candidate_name=name, candidate_email=email, candidate_phone=phone,
                 position=position, jd_text=jd, cv_text=cv, created_at=T0 + timedelta(minutes=created), **case)
        d.add(c)
        d.flush()
        for i, sc in enumerate(scores):
            extra = sc if isinstance(sc, dict) else {"report": None if sc is None else {"score": sc}}
            d.add(PhaseSession(case_id=c.id, order=i + 1, type=("oa", "screening", "interview")[i],
                               mode=("proctored", "ai_led", "human_led")[i], status="completed", **extra))
        return c.id


def runs(env, action="recommendation_run"):  # noqa: F811
    with env.db_session() as d:
        return [a.detail for a in d.scalars(select(Activity).where(Activity.action == action).order_by(Activity.at))]


# ─── the batch and the request ───

def test_position_key_matches_the_frontend():
    assert recommend.position_key("  Backend \t  Dev ") == "backend dev"
    assert recommend.position_key("") == "-" and recommend.position_key(None) == "-"


def test_batch_keeps_the_frontend_rule(env):  # noqa: F811
    live = mk(env, [70])
    hired = mk(env, [80, 75, 90], completed_at=T0, final_decision="hire")
    mk(env, [95], completed_at=T0, final_decision="reject")
    mk(env, [95], completed_at=T0, final_decision="hold")
    mk(env, [90, {"report": {"score": 40}, "hr_decision": "fail"}])
    mk(env, [None])
    mk(env, [99], position="QA")
    with env.db_session() as d:
        assert {c.id for c in recommend.batch(d, KEY)} == {live, hired}


def test_request_has_no_personal_data(env):  # noqa: F811
    a = mk(env, [74, {"report": {"score": 78, "model": "m1", "prompt_version": "v16"}, "hr_evaluation": "solid"}],
           jd="old JD", created=0)
    b = mk(env, [None, 60], name="Trần Bình", email="binh@example.com", phone="0987654321", cv="Trần Bình — Go dev",
           jd="new JD", created=5, language="vi")
    with env.db_session() as d:
        req = recommend.build_request(recommend.batch(d, KEY))
    dumped = json.dumps(req, ensure_ascii=False)
    for secret in ("Nguyễn Văn Lan", "NGUYỄN VĂN LAN", "lan.nguyen@example.com", "912 345 678", "0912.345.678",
                   "Trần Bình", "binh@example.com", "0987654321"):
        assert secret not in dumped, secret
    assert "FastAPI and PostgreSQL (2021 - 2024)" in dumped  # years are not phone numbers
    assert req["jd"] == {"position": "Backend  Dev ", "text": "new JD", "language": "vi"}
    assert req["criteria"] == {"school": {"enabled": False}, "custom": {"enabled": False}}  # AI default weights
    by = {c["candidate_id"]: c for c in req["candidates"]}
    assert set(by) == {a, b}
    assert by[a]["oa"] == {"score": 74}
    assert by[a]["interview"] == {"score": 78, "stage": 2, "grader": {"model": "m1", "prompt_version": "v16"}}
    assert by[a]["hr_note"] == "solid"
    assert by[b]["oa"] == {"score": None} and by[b]["interview"]["score"] == 60


# ─── the job ───

def test_job_stores_a_run_and_skips_unchanged_inputs(env, rb):  # noqa: F811
    low, high = mk(env, [60]), mk(env, [None, 85])
    recommend.run_job(KEY)
    assert len(rb.calls) == 1 and rb.calls[0]["url"].endswith("/api/v1/bridge/rank-candidates")
    (run,) = runs(env)
    assert run["position"] == KEY and [r["candidate_id"] for r in run["ranking"]] == [high, low]
    assert run["input_hash"] and run["computed_at"]
    recommend.run_job(KEY)
    assert len(rb.calls) == 1  # same inputs: no second AI call
    recommend.run_job(KEY, force=True)
    assert len(rb.calls) == 2  # HR asked


def test_job_failure_is_logged_and_not_retried_by_itself(env, rb, started):  # noqa: F811
    mk(env, [70])
    rb.reply = Reply(503, {"detail": "busy"})
    recommend.run_job(KEY)
    assert runs(env) == [] and runs(env, "recommendation_failed")[0]["reason"] == "busy"
    assert not recommend.request(KEY)  # same inputs failed a moment ago: no new job
    assert started == []
    assert recommend.request(KEY, force=True) and started == [(KEY, "system", True)]


def test_ranking_never_touches_decisions(env, rb):  # noqa: F811
    cid = mk(env, [70, 80])
    recommend.run_job(KEY)
    with env.db_session() as d:
        c = d.get(Case, cid)
        assert c.final_decision is None and c.completed_at is None
        assert all(s.hr_decision is None and s.status == "completed" for s in c.sessions)


# ─── the route ───

def test_get_answers_503_and_starts_a_job_until_a_run_exists(env, client, hr, rb, started):  # noqa: F811
    mk(env, [70])
    r = client.get("/api/recommendations", params={"position": KEY}, headers=hr)
    assert r.status_code == 503 and r.json()["detail"] == "recommendations_pending"
    assert started == [(KEY, "system", False)]
    assert rb.calls == []  # never on the request itself


def test_get_serves_the_stored_run(env, client, hr, rb, started):  # noqa: F811
    ids = [mk(env, [None, s]) for s in (50, 90, 70)]
    recommend.run_job(KEY)
    r = client.get("/api/recommendations", params={"position": KEY, "k": 2}, headers=hr)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [i["case_id"] for i in body["items"]] == [ids[1], ids[2]]
    assert body["items"][0]["score"] == 90 and body["items"][0]["reasons"] == ["line 1", "detail 1"]
    assert body["pending"] is False and body["computed_at"]
    assert started == []


def test_stale_run_is_served_while_a_new_one_starts(env, client, hr, rb, started):  # noqa: F811
    first = mk(env, [None, 70])
    recommend.run_job(KEY)
    mk(env, [None, 95])  # a new candidate: the inputs changed
    body = client.get("/api/recommendations", params={"position": KEY}, headers=hr).json()
    assert [i["case_id"] for i in body["items"]] == [first] and body["pending"] is True
    assert started == [(KEY, "system", False)]


def test_dropped_candidates_leave_the_answer(env, client, hr, rb, started):  # noqa: F811
    a = mk(env, [None, 70])
    recommend.run_job(KEY)
    with env.db_session() as d:
        c = d.get(Case, a)
        c.completed_at, c.final_decision = T0, "reject"
    r = client.get("/api/recommendations", params={"position": KEY}, headers=hr)
    assert r.status_code == 404  # no usable item: the panel keeps its score list


def test_ai_off_and_empty_batch(env, client, hr, started, monkeypatch):  # noqa: F811
    assert client.get("/api/recommendations", params={"position": KEY}, headers=hr).status_code == 404
    mk(env, [70])
    monkeypatch.setattr(config, "AI_BRIDGE_KEY", "")
    r = client.get("/api/recommendations", params={"position": KEY}, headers=hr)
    assert r.status_code == 503 and r.json()["detail"] == "ai_off" and started == []


def test_refresh_forces_a_run_and_needs_hr(env, client, hr, started):  # noqa: F811
    mk(env, [70])
    assert client.get("/api/recommendations", params={"position": KEY}).status_code == 401
    r = client.post("/api/recommendations/refresh", json={"position": KEY}, headers=hr)
    assert r.status_code == 202 and r.json() == {"pending": True}
    assert started == [(KEY, "hr@example.com", True)]


def test_scrub_removes_whole_names_only():
    out = recommend.scrub("An — planned the Android app. AN, an engineer", ["An"])
    assert out == "[name] — planned the Android app. [name], [name] engineer"
    assert recommend.scrub("Đỗ  Minh   Đức, do minh duc", ["Đỗ Minh Đức"]) == "[name], [name]"
