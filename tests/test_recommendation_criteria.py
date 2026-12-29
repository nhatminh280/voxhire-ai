"""AI candidate ranking, #89 phase 2: HR's criteria per position (activity_log "ranking_criteria"), the full stored
ranking, and the A/B compare (ai-services /compare-candidates). Same setup as test_recommendations.py. Run from the
repo root:
    python -m pytest -q tests/test_recommendation_criteria.py
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server_proctor import T0, Reply, env  # noqa: E402,F401
from test_recording_limits import client  # noqa: E402,F401
from test_recommendations import KEY, RankBridge, hr, mk, runs, started  # noqa: E402,F401
from backend.app import config, evaluator, recommend  # noqa: E402
from backend.app.entities import Case  # noqa: E402

CRIT = {"weights": {"interview": 0.5, "oa": 0.1, "cv_fit": 0.4},
        "school": {"enabled": True, "top_schools": ["HUST", " Đại học  Bách khoa "], "boost": 0.05},
        "custom": {"enabled": False, "text": "", "boost": 0.05}}
COMPARE = {"winner": "A", "components": {"a": {"interview": 0.9}, "b": {"interview": 0.6}},
           "reasons": ["A shows FastAPI in production"], "confidence": "high",
           "flags": {"a": [], "b": ["oa_missing"]}, "missing_must_have": {"a": [], "b": ["Docker"]}}


class Bridge(RankBridge):
    """httpx.post for both routes: rankings carry components and a CV reading; a compare answers `compare`."""

    def __init__(self):
        super().__init__()
        self.compare = Reply(200, COMPARE)

    def __call__(self, url, json=None, **kw):  # noqa: A002
        if url.endswith("/compare-candidates"):
            self.calls.append({"url": url, "json": json})
            return self.compare
        r = super().__call__(url, json=json, **kw)
        if self.reply is None:
            for i, row in enumerate(r._body["ranking"]):
                row.update(components={"interview": 0.8, "oa": None, "cv_fit": 0.7, "school_boost": 0.02 * i,
                                       "custom_boost": 0.0},
                           cv_fit={"score": 70 - i, "skills": [{"skill": "FastAPI", "status": "evidenced",
                                                                "quote": "Built the booking API with FastAPI"}]},
                           near_tie_with=[], meets_must_have=i == 0)
            r._body["meta"].update(school_applied=False, warnings=["mixed_stages"], must_have=["FastAPI"],
                                   must_have_source="jd")
        return r


@pytest.fixture
def br(env, monkeypatch):  # noqa: F811
    b = Bridge()
    monkeypatch.setattr(evaluator.httpx, "post", b)
    return b


def put(client, hr, criteria, position=KEY):  # noqa: F811
    return client.put("/api/recommendations/criteria", json={"position": position, "criteria": criteria}, headers=hr)


# ─── criteria ───

def test_criteria_start_from_the_defaults(env, client, hr):  # noqa: F811
    body = client.get("/api/recommendations/criteria", params={"position": " Backend Dev"}, headers=hr).json()
    assert body["position"] == KEY and body["is_default"] is True
    assert body["criteria"] == body["defaults"] == {
        "weights": {"interview": 0.55, "oa": 0.2, "cv_fit": 0.25},
        "school": {"enabled": False, "top_schools": [], "boost": 0.04},
        "custom": {"enabled": False, "text": "", "boost": 0.05}}
    assert body["updated_at"] is None and body["updated_by"] is None


def test_default_criteria_keep_the_phase1_request(env):  # noqa: F811
    mk(env, [70])
    with env.db_session() as d:
        assert recommend.criteria_of(d, KEY) == recommend.CRITERIA
        assert recommend.build_request(recommend.batch(d, KEY))["criteria"] == recommend.CRITERIA


def test_saved_criteria_are_logged_and_start_a_run(env, client, hr, started):  # noqa: F811
    mk(env, [70])
    r = put(client, hr, CRIT, position="backend   DEV")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["is_default"] is False and body["updated_by"] == "hr@example.com" and body["updated_at"]
    assert body["criteria"]["school"]["top_schools"] == ["HUST", "Đại học Bách khoa"]  # spaces collapsed
    assert body["pending"] is True and started == [(KEY, "hr@example.com", False)]
    (row,) = runs(env, "ranking_criteria")
    assert row["position"] == KEY and row["criteria"] == body["criteria"]
    again = client.get("/api/recommendations/criteria", params={"position": KEY}, headers=hr).json()
    assert again["criteria"] == body["criteria"] and again["is_default"] is False


def test_saved_criteria_go_to_the_ai(env, client, hr, br, started):  # noqa: F811
    mk(env, [70])
    saved = put(client, hr, CRIT).json()["criteria"]
    recommend.run_job(KEY)
    assert br.calls[-1]["json"]["criteria"] == saved
    assert runs(env)[-1]["criteria"] == saved


def test_new_criteria_make_the_stored_run_stale(env, client, hr, br, started):  # noqa: F811
    mk(env, [None, 70])
    recommend.run_job(KEY)
    assert client.get("/api/recommendations", params={"position": KEY}, headers=hr).json()["pending"] is False
    put(client, hr, CRIT)
    started.clear()
    recommend._reset()
    body = client.get("/api/recommendations", params={"position": KEY}, headers=hr).json()
    assert body["items"] and started == [(KEY, "system", False)]


@pytest.mark.parametrize("bad", [
    {"weights": {"interview": -0.1, "oa": 0.5, "cv_fit": 0.6}},
    {"weights": {"interview": 0, "oa": 0, "cv_fit": 0}},
    {"weights": {"interview": 1.5, "oa": 0, "cv_fit": 0}},
    {"school": {"enabled": True, "top_schools": ["x"], "boost": 0.3}},
    {"school": {"enabled": True, "top_schools": [f"s{i}" for i in range(51)], "boost": 0.04}},
    {"custom": {"enabled": True, "text": "x" * 1001, "boost": 0.05}},
])
def test_bad_criteria_are_refused(env, client, hr, started, bad):  # noqa: F811
    assert put(client, hr, bad).status_code == 422
    assert runs(env, "ranking_criteria") == [] and started == []


def test_criteria_need_hr(env, client):  # noqa: F811
    assert client.get("/api/recommendations/criteria", params={"position": KEY}).status_code == 401
    assert client.put("/api/recommendations/criteria", json={"position": KEY, "criteria": CRIT}).status_code == 401


# ─── the full ranking ───

def test_full_ranking_serves_every_field(env, client, hr, br, started):  # noqa: F811
    low, high = mk(env, [None, 60]), mk(env, [None, 85])
    recommend.run_job(KEY)
    r = client.get("/api/recommendations/ranking", params={"position": KEY}, headers=hr)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [i["case_id"] for i in body["items"]] == [high, low]
    top = body["items"][0]
    assert top["rank"] == 1 and top["score"] == 90
    assert top["components"]["cv_fit"] == 0.7 and top["cv_fit"]["skills"][0]["skill"] == "FastAPI"
    assert top["explanation"] == {"one_line": "line 1", "details": ["detail 1"]}
    assert top["meets_must_have"] is True and body["items"][1]["meets_must_have"] is False
    assert body["meta"]["must_have"] == ["FastAPI"] and body["meta"]["must_have_source"] == "jd"
    assert body["meta"]["warnings"] == ["mixed_stages"]
    assert body["criteria"] == recommend.DEFAULTS and body["criteria_changed"] is False
    assert body["computed_at"] and body["pending"] is False


def test_full_ranking_drops_cases_that_left_the_batch(env, client, hr, br, started):  # noqa: F811
    a, b = mk(env, [None, 60]), mk(env, [None, 85])
    recommend.run_job(KEY)
    with env.db_session() as d:
        c = d.get(Case, b)
        c.completed_at, c.final_decision = T0, "reject"
    body = client.get("/api/recommendations/ranking", params={"position": KEY}, headers=hr).json()
    assert [(i["case_id"], i["rank"]) for i in body["items"]] == [(a, 1)]


def test_full_ranking_says_when_criteria_changed(env, client, hr, br, started):  # noqa: F811
    mk(env, [None, 60])
    recommend.run_job(KEY)
    put(client, hr, CRIT)
    body = client.get("/api/recommendations/ranking", params={"position": KEY}, headers=hr).json()
    assert body["criteria_changed"] is True and body["items"]


def test_full_ranking_without_a_run(env, client, hr, br, started):  # noqa: F811
    assert client.get("/api/recommendations/ranking", params={"position": KEY}, headers=hr).status_code == 404
    mk(env, [70])
    r = client.get("/api/recommendations/ranking", params={"position": KEY}, headers=hr)
    assert r.status_code == 503 and r.json()["detail"] == "recommendations_pending"


# ─── compare ───

def compare(client, hr, a, b, position=KEY):  # noqa: F811
    return client.post("/api/recommendations/compare", json={"position": position, "case_a": a, "case_b": b},
                       headers=hr)


def test_compare_uses_the_stored_readings(env, client, hr, br, started):  # noqa: F811
    a = mk(env, [74, 80])
    b = mk(env, [None, 60], name="Trần Bình", cv="Trần Bình — Go dev")
    recommend.run_job(KEY)
    r = compare(client, hr, a, b)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["winner"] == "A" and body["confidence"] == "high" and body["reasons"]
    assert body["flags"] == {"a": [], "b": ["oa_missing"]} and body["missing_must_have"]["b"] == ["Docker"]
    assert body["stored"] is True
    sent = br.calls[-1]
    assert sent["url"].endswith("/api/v1/bridge/compare-candidates")
    req = sent["json"]
    assert req["a"]["candidate_id"] == a and req["b"]["candidate_id"] == b and req["final_stage"] == 2
    assert req["criteria"] == recommend.CRITERIA and "Trần Bình" not in str(req)
    assert req["a"]["stored"] == {"cv_fit": 70, "school_boost": 0.0, "custom_boost": 0.0,
                                  "skills": [{"skill": "FastAPI", "status": "evidenced",
                                              "quote": "Built the booking API with FastAPI"}]}
    assert req["b"]["stored"]["cv_fit"] == 69 and req["b"]["stored"]["school_boost"] == 0.02
    (row,) = runs(env, "recommendation_compare")
    assert row["position"] == KEY and row["case_a"] == a and row["case_b"] == b and row["result"]["winner"] == "A"


def test_compare_reads_again_after_the_criteria_changed(env, client, hr, br, started):  # noqa: F811
    a, b = mk(env, [None, 80]), mk(env, [None, 60])
    recommend.run_job(KEY)
    saved = put(client, hr, CRIT).json()["criteria"]
    body = compare(client, hr, a, b).json()
    req = br.calls[-1]["json"]
    assert body["stored"] is False and "stored" not in req["a"] and "stored" not in req["b"]
    assert req["criteria"] == saved


def test_compare_refuses_bad_pairs(env, client, hr, br, started):  # noqa: F811
    a = mk(env, [None, 80])
    mk(env, [None, 60])
    other = mk(env, [None, 90], position="QA")
    assert compare(client, hr, a, a).status_code == 422
    assert compare(client, hr, a, other).status_code == 404
    assert compare(client, hr, a, "nope").status_code == 404
    assert [c for c in br.calls if c["url"].endswith("/compare-candidates")] == []


def test_compare_when_the_ai_cannot_answer(env, client, hr, br, started, monkeypatch):  # noqa: F811
    a, b = mk(env, [None, 80]), mk(env, [None, 60])
    br.compare = Reply(503, {"detail": "ranking_unavailable"})
    r = compare(client, hr, a, b)
    assert r.status_code == 503 and r.json()["detail"] == "ranking_unavailable"
    assert runs(env, "recommendation_compare") == []
    monkeypatch.setattr(config, "AI_BRIDGE_KEY", "")
    assert compare(client, hr, a, b).json()["detail"] == "ai_off"


# ─── review fixes ───

def test_back_to_defaults_keeps_the_phase1_request(env, client, hr, br, started):  # noqa: F811
    mk(env, [None, 70])
    recommend.run_job(KEY)
    put(client, hr, CRIT)
    body = put(client, hr, recommend.DEFAULTS).json()
    assert body["is_default"] is True and body["criteria"] == recommend.DEFAULTS and body["updated_by"]
    with env.db_session() as d:
        assert recommend.criteria_of(d, KEY) == recommend.CRITERIA
    n = len(br.calls)
    recommend.run_job(KEY)
    assert len(br.calls) == n  # the stored run is fresh again


def test_full_ranking_shows_default_criteria_in_full(env, client, hr, br, started):  # noqa: F811
    mk(env, [None, 70])
    recommend.run_job(KEY)
    body = client.get("/api/recommendations/ranking", params={"position": KEY}, headers=hr).json()
    assert body["criteria"] == recommend.DEFAULTS and body["criteria_changed"] is False


def test_criteria_saved_during_a_failed_run_are_still_ranked(env, br):  # noqa: F811
    mk(env, [None, 70])
    first = Reply(503, {"detail": "busy"})
    calls = []

    def once(url, json=None, **kw):  # noqa: A002
        calls.append(json)
        if len(calls) == 1:  # HR saves criteria while the AI works on the first call, which then fails
            with env.db_session() as d:
                recommend.log(d, "ranking_criteria", actor="hr", position=KEY, criteria=CRIT)
            recommend._again.add(KEY)
            return first
        return br(url, json=json, **kw)

    evaluator.httpx.post = once
    recommend.run_job(KEY)
    assert len(calls) == 2 and calls[1]["criteria"] == CRIT and len(runs(env)) == 1


def test_a_failed_run_is_not_retried_for_the_same_inputs(env, br):  # noqa: F811
    mk(env, [None, 70])
    calls = []

    def fail(url, json=None, **kw):  # noqa: A002
        calls.append(json)
        recommend._again.add(KEY)  # a GET asked meanwhile, nothing changed
        return Reply(503, {"detail": "busy"})

    evaluator.httpx.post = fail
    recommend.run_job(KEY)
    assert len(calls) == 1


def test_hr_note_and_long_position_are_safe_to_send(env):  # noqa: F811
    long = "Backend " + "x" * 240
    mk(env, [None, {"report": {"score": 70}, "hr_evaluation": "Anh Nguyễn Văn Lan trả lời tốt, lan.nguyen@example.com"}],
       position=long)
    with env.db_session() as d:
        req = recommend.build_request(recommend.batch(d, recommend.position_key(long)))
    note = req["candidates"][0]["hr_note"]
    assert "Nguyễn Văn Lan" not in note and "lan.nguyen@example.com" not in note and "trả lời tốt" in note
    assert len(req["jd"]["position"]) == 200


def test_compare_says_when_the_ai_is_busy(env, client, hr, br, started):  # noqa: F811
    a, b = mk(env, [None, 80]), mk(env, [None, 60])
    br.compare = Reply(503, {"detail": "busy"})
    r = compare(client, hr, a, b)
    assert r.status_code == 503 and r.json()["detail"] == "busy"
