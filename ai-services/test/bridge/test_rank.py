"""Bridge rank / compare routes: key check, the shapes of backend issue #89, 422 / 503 paths (scripted model, no network)."""

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.bridge import rank as bridge_rank
from app.agents.ranking.models import RankResponse
from app.agents.ranking.reading import ExtractRead, SkillRead
from app.api import bridge_router
from app.config import settings
from app.llm.errors import LlmTimeout
from test.ranking.fakes import FakeClient, cv

RANK = "/api/v1/bridge/rank-candidates"
COMPARE = "/api/v1/bridge/compare-candidates"
KEY = {"X-Service-Key": "k"}

# The request and response examples of backend issue #89, as posted.
ISSUE_REQUEST = {
    "jd": {"position": "Backend Engineer (Python/FastAPI)", "text": "...", "must_have": ["FastAPI", "PostgreSQL"], "language": "en"},
    "criteria": {
        "weights": {"interview": 0.55, "oa": 0.20, "cv_fit": 0.25},
        "school": {"enabled": False, "top_schools": [], "boost": 0.04},
        "custom": {"enabled": False, "text": "", "boost": 0.05},
    },
    "candidates": [{
        "candidate_id": "c3f1…", "cv_text": cv(),
        "oa": {"score": 74},
        "interview": {"score": 78, "stage": 2, "columns": [{"name": "technical_depth", "score": 80}],
                      "grader": {"model": "google/gemma-4-31b-it", "prompt_version": "inspector-session-v16"}},
        "hr_note": "",
    }],
}
ISSUE_RESPONSE = {
    "ranking": [{
        "candidate_id": "c3f1…", "rank": 1, "score_100": 81,
        "components": {"interview": 0.78, "oa": 0.74, "cv_fit": 0.85, "school_boost": 0.0, "custom_boost": 0.0},
        "cv_fit": {"score": 85, "skills": [{"skill": "FastAPI", "status": "evidenced", "quote": "Built the booking API with FastAPI ..."}]},
        "explanation": {"one_line": "Strong FastAPI/PostgreSQL experience, interview 78/100", "details": ["..."]},
        "flags": ["oa_missing"],
        "near_tie_with": ["a91b…"],
    }],
    "meta": {"weights_used": {"interview": 0.55, "oa": 0.20, "cv_fit": 0.25}, "school_applied": False,
             "grader_versions": ["inspector-session-v16"], "warnings": ["mixed_grader_versions"], "cost_usd": 0.003},
}


@pytest.fixture(autouse=True)
def _real_path(monkeypatch):
    monkeypatch.setattr(bridge_rank, "get_agent_runner", lambda agent: None)  # a mock-provider machine must not flip it


@pytest.fixture
def http(monkeypatch):
    app = FastAPI()
    app.include_router(bridge_router.router)
    monkeypatch.setattr(settings, "ai_bridge_key", "k")
    return TestClient(app, raise_server_exceptions=False)


def use(monkeypatch, fake):
    monkeypatch.setattr(bridge_rank, "_client", lambda deadline: (bridge_rank._Guard(fake, deadline), lambda: 0.002))


def test_route_key(http, monkeypatch):
    monkeypatch.setattr(bridge_rank, "_client", lambda deadline: pytest.fail("the LLM client was built"))
    for url in (RANK, COMPARE):
        assert http.post(url, json=ISSUE_REQUEST).status_code == 401
        assert http.post(url, json=ISSUE_REQUEST, headers={"X-Service-Key": "wrong"}).status_code == 401
    monkeypatch.setattr(settings, "ai_bridge_key", "")
    assert http.post(RANK, json=ISSUE_REQUEST, headers=KEY).status_code == 503


def test_the_issue_request_is_accepted_and_the_answer_has_the_issue_shape(http, monkeypatch):
    use(monkeypatch, FakeClient(fits={"c3f1…": 85}))
    r = http.post(RANK, json=ISSUE_REQUEST, headers=KEY)
    assert r.status_code == 200, r.text
    got = r.json()
    assert set(got) == {"ranking", "meta"}
    assert set(got["ranking"][0]) == set(ISSUE_RESPONSE["ranking"][0]) | {"missing_must_have", "meets_must_have"}  # additive
    assert set(got["ranking"][0]["components"]) == set(ISSUE_RESPONSE["ranking"][0]["components"])
    assert set(got["meta"]) == set(ISSUE_RESPONSE["meta"]) | {"must_have", "must_have_source"}  # additive
    assert got["ranking"][0]["rank"] == 1 and got["ranking"][0]["score_100"] == 79  # .55*.78 + .20*.74 + .25*.85 = .7895
    assert got["meta"]["grader_versions"] == ["inspector-session-v16"] and got["meta"]["cost_usd"] == 0.002


def test_the_issue_response_example_parses_with_our_model():
    RankResponse.model_validate(ISSUE_RESPONSE)


def test_defaults_when_criteria_is_left_out(http, monkeypatch):
    use(monkeypatch, FakeClient(fits={"c3f1…": 85}))
    body = {k: v for k, v in ISSUE_REQUEST.items() if k != "criteria"}
    r = http.post(RANK, json=body, headers=KEY)
    assert r.status_code == 200 and r.json()["meta"]["weights_used"] == {"interview": 0.55, "oa": 0.20, "cv_fit": 0.25}
    assert r.json()["meta"]["school_applied"] is False


def test_extra_keys_from_the_backend_are_ignored(http, monkeypatch):
    use(monkeypatch, FakeClient(fits={"c3f1…": 85}))
    body = {**ISSUE_REQUEST, "extra": 1, "candidates": [{**ISSUE_REQUEST["candidates"][0], "candidate_name": "ignored"}]}
    assert http.post(RANK, json=body, headers=KEY).status_code == 200


def _with(**patch):
    body = {**ISSUE_REQUEST}
    body.update(patch)
    return body


@pytest.mark.parametrize("body", [
    _with(candidates=[]),
    _with(candidates=[ISSUE_REQUEST["candidates"][0]] * 2),  # duplicate candidate_id
    _with(candidates=[{**ISSUE_REQUEST["candidates"][0], "candidate_id": f"c{i}"} for i in range(201)]),
    _with(criteria={"weights": {"interview": -1}}),
    _with(criteria={"weights": {"interview": 0, "oa": 0, "cv_fit": 0}}),
    _with(criteria={"school": {"boost": 0.5}}),
    _with(candidates=[{**ISSUE_REQUEST["candidates"][0], "interview": {"score": 140}}]),
    _with(candidates=[{**ISSUE_REQUEST["candidates"][0], "cv_text": "x" * 50_001}]),
    _with(jd={**ISSUE_REQUEST["jd"], "language": "fr"}),
])
def test_a_bad_body_is_422_and_no_model_is_called(http, monkeypatch, body):
    monkeypatch.setattr(bridge_rank, "_client", lambda deadline: pytest.fail("the LLM client was built"))
    assert http.post(RANK, json=body, headers=KEY).status_code == 422


def test_too_many_failed_reads_is_503(http, monkeypatch):
    use(monkeypatch, FakeClient(fail=[("f", "c3f1…")]))
    r = http.post(RANK, json=ISSUE_REQUEST, headers=KEY)
    assert r.status_code == 503 and r.json()["detail"] == "ranking_unavailable"


def test_a_client_that_cannot_be_built_is_503_not_500(http, monkeypatch):
    def boom(deadline):
        raise RuntimeError("no key")
    monkeypatch.setattr(bridge_rank, "_client", boom)
    r = http.post(RANK, json=ISSUE_REQUEST, headers=KEY)
    assert r.status_code == 503 and r.json()["detail"] == "ranking_unavailable"


def test_the_mock_provider_makes_no_call_and_answers_503(http, monkeypatch):
    monkeypatch.setattr(bridge_rank, "get_agent_runner", lambda agent: object())
    monkeypatch.setattr(bridge_rank, "_client", lambda deadline: pytest.fail("the LLM client was built"))
    assert http.post(RANK, json=ISSUE_REQUEST, headers=KEY).status_code == 503
    assert http.post(COMPARE, json=COMPARE_BODY, headers=KEY).status_code == 503


def test_the_guard_stops_calls_once_the_deadline_is_close():
    fake = FakeClient()
    guard = bridge_rank._Guard(fake, deadline=time.monotonic() + 1.0)  # under MIN_CALL_S
    with pytest.raises(LlmTimeout):
        guard.call("rank", [{"role": "user", "content": "x"}], object, interview_id="rank-f-a")
    assert fake.calls == []


def test_a_request_past_its_deadline_is_503_without_a_model_call(http, monkeypatch):
    fake = FakeClient(fits={"c3f1…": 85})
    monkeypatch.setattr(bridge_rank, "_client", lambda deadline: (bridge_rank._Guard(fake, time.monotonic() - 1), lambda: 0.0))
    assert http.post(RANK, json=ISSUE_REQUEST, headers=KEY).status_code == 503
    assert fake.calls == []


COMPARE_BODY = {
    "jd": ISSUE_REQUEST["jd"],
    "a": {**ISSUE_REQUEST["candidates"][0], "candidate_id": "a"},
    "b": {**ISSUE_REQUEST["candidates"][0], "candidate_id": "b", "interview": {"score": 50, "stage": 2}},
}


def test_compare_answers_with_the_agreed_shape(http, monkeypatch):
    use(monkeypatch, FakeClient(fits={"a": 85, "b": 85}))
    r = http.post(COMPARE, json=COMPARE_BODY, headers=KEY)
    assert r.status_code == 200, r.text
    got = r.json()
    assert set(got) == {"winner", "components", "reasons", "confidence", "flags", "missing_must_have"}
    assert got["winner"] == "A" and set(got["components"]) == {"a", "b"}


def test_compare_with_the_same_id_twice_is_422(http, monkeypatch):
    monkeypatch.setattr(bridge_rank, "_client", lambda deadline: pytest.fail("the LLM client was built"))
    body = {**COMPARE_BODY, "b": {**COMPARE_BODY["b"], "candidate_id": "a"}}
    assert http.post(COMPARE, json=body, headers=KEY).status_code == 422


def test_compare_failure_is_503(http, monkeypatch):
    use(monkeypatch, FakeClient(fail=[("f", "a")]))
    assert http.post(COMPARE, json=COMPARE_BODY, headers=KEY).status_code == 503


def test_compare_with_stored_readings_never_builds_the_model_client(http, monkeypatch):
    monkeypatch.setattr(bridge_rank, "_client", lambda deadline: pytest.fail("the LLM client was built"))
    body = {**COMPARE_BODY,
            "a": {**COMPARE_BODY["a"], "stored": {"cv_fit": 85, "school_boost": 0.0, "custom_boost": 0.0,
                                                  "skills": [{"skill": "FastAPI", "status": "evidenced", "quote": "Built the booking API"}]}},
            "b": {**COMPARE_BODY["b"], "stored": {"cv_fit": 60}}, "final_stage": 2}
    r = http.post(COMPARE, json=body, headers=KEY)
    assert r.status_code == 200, r.text
    assert r.json()["winner"] == "A" and r.json()["components"]["a"]["cv_fit"] == 0.85


def test_compare_with_stored_readings_works_under_the_mock_provider(http, monkeypatch):
    monkeypatch.setattr(bridge_rank, "get_agent_runner", lambda agent: object())
    body = {**COMPARE_BODY, "a": {**COMPARE_BODY["a"], "stored": {"cv_fit": 85}}, "b": {**COMPARE_BODY["b"], "stored": {"cv_fit": 60}}}
    assert http.post(COMPARE, json=body, headers=KEY).status_code == 200


def _types(v):
    """The shape of a JSON value: dict keys with the types of their values; a list by the shape of its first item."""
    if isinstance(v, dict):
        return {k: _types(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_types(v[0])] if v else []
    return "number" if isinstance(v, (int, float)) and not isinstance(v, bool) else type(v).__name__


def test_the_answer_has_the_types_of_the_issue_example(http, monkeypatch):
    use(monkeypatch, FakeClient(fits={"c3f1…": 85}, extracts={"c3f1…": ExtractRead(must_have=[SkillRead(
        skill="FastAPI", status="evidenced", quote="Built the booking API with FastAPI")])}))
    got = http.post(RANK, json=ISSUE_REQUEST, headers=KEY).json()
    RankResponse.model_validate(got)
    want, have = _types(ISSUE_RESPONSE), _types(got)
    for key in ("candidate_id", "rank", "score_100", "components", "cv_fit", "explanation"):
        assert have["ranking"][0][key] == want["ranking"][0][key], key
    assert have["meta"]["weights_used"] == want["meta"]["weights_used"] and have["meta"]["cost_usd"] == "number"
