"""HR's "AI suggest questions" route (POST /api/sessions/{sid}/suggest-questions) and the `competency` kept by
put_structure. Plain pytest: SQLite in memory, httpx.post replaced, no network. Run from the repo root:
    python -m pytest -q tests/test_suggest_questions.py        (needs backend/requirements.txt + pytest)
"""
import logging

import pytest
from fastapi import HTTPException

from backend.app import config, services as sv
from backend.app.entities import PhaseSession
from backend.app.routes import hr
from test_server_proctor import Reply, env  # noqa: F401 — the shared sqlite fixture and the fake reply

GOOD = {"questions": [
    {"text": "Bạn đo chất lượng truy xuất của RAG thế nào?", "tag": "qa", "expected": "recall; mrr", "competency": "technical_depth",
     "must_ask": False, "followup": "auto", "est_minutes": 3},
    {"text": "Kể về lần bất đồng với đồng nghiệp?", "tag": "behavioral", "expected": "bình tĩnh; thoả hiệp",
     "competency": "collaboration", "must_ask": False, "followup": "auto", "est_minutes": 3},
]}
SECRET = "mật khẩu bí mật của ứng viên Lan"


def _p2(env, status="draft", questions=(), type_="screening", cv="CV text", jd="JD text", position="Backend Dev", lang="vi",
        completed=False):
    sid, _ = env.make(type_=type_, report=False)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status, s.ended_at, s.live = status, None, {}
        s.structure = {"screening": {"questions": list(questions)}}
        s.case.cv_text, s.case.jd_text, s.case.position, s.case.language = cv, jd, position, lang
        if completed:
            s.case.completed_at = s.case.created_at
    return sid


def _suggest(env, sid, body=None):
    with env.db_session() as d:
        return hr.suggest_questions(sid, body, db=d)


def _code(env, sid):
    with pytest.raises(HTTPException) as e:
        _suggest(env, sid)
    return e.value.status_code, e.value.detail


def _row(sid, env):
    return env.session(sid).structure


# ─── the route ───────────────────────────────────────────────────────────────

def test_returns_the_questions_and_writes_nothing(env):
    sid = _p2(env, questions=[{"id": "q1", "text": "Giới thiệu bản thân?"}])
    before = _row(sid, env)
    env.bridge.reply = Reply(200, GOOD)
    out = _suggest(env, sid)
    assert out == {"questions": GOOD["questions"]}
    assert _row(sid, env) == before
    assert len(env.bridge.calls) == 1
    call = env.bridge.calls[0]
    assert call["url"] == "http://ai-services:8001/api/v1/bridge/suggest-questions"
    assert call["headers"] == {"X-Service-Key": "k-test"}
    assert call["timeout"] == hr.SUGGEST_BRIDGE_TIMEOUT == 40
    body = call["json"]
    assert body == {"session_id": sid, "position": "Backend Dev", "jd": "JD text", "cv": "CV text", "language": "vi",
                    "level": "junior", "existing": ["Giới thiệu bản thân?"]}  # level: the one the live interview uses


def test_language_en_and_one_empty_case_text(env):
    sid = _p2(env, cv=None, jd="JD text", lang="en")
    env.bridge.reply = Reply(200, GOOD)
    _suggest(env, sid)
    body = env.bridge.calls[0]["json"]
    assert (body["language"], body["cv"], body["jd"], body["existing"]) == ("en", "", "JD text", [])
    sid = _p2(env, cv="CV text", jd="   ")
    _suggest(env, sid)
    assert env.bridge.calls[1]["json"]["cv"] == "CV text"  # a CV alone is enough, a blank JD is sent as it is


@pytest.mark.parametrize("jd, cv", [(None, None), ("", ""), ("  \n\t", " "), (None, "   ")], ids=["none", "empty", "blank", "blank_cv"])
def test_no_jd_and_no_cv_is_422_without_a_bridge_call(env, jd, cv):  # user decision 03/12
    sid = _p2(env, jd=jd, cv=cv)
    env.bridge.reply = Reply(200, GOOD)
    assert _code(env, sid) == (422, "need_jd_or_cv")
    assert env.bridge.calls == []


def test_need_jd_or_cv_comes_after_the_other_checks(env):
    sid = _p2(env, jd="", cv="", status="scheduled")
    assert _code(env, sid) == (409, "content_locked")
    sid = _p2(env, jd="", cv="", type_="oa")
    assert _code(env, sid) == (422, "not_screening")
    assert env.bridge.calls == []


def test_works_for_human_led_and_canceled_and_expired(env):
    env.bridge.reply = Reply(200, GOOD)
    sid = _p2(env, status="canceled")
    assert len(_suggest(env, sid)["questions"]) == 2
    sid = _p2(env)
    with env.db_session() as d:
        d.get(PhaseSession, sid).mode = "human_led"
    assert len(_suggest(env, sid)["questions"]) == 2


def test_bridge_none_is_503_ai_unavailable(env):
    sid = _p2(env)
    for reply in (Reply(503, {"detail": "suggest_unavailable"}), Reply(422, {"detail": []}), Reply(204),
                  RuntimeError(SECRET)):
        env.bridge.reply = reply
        assert _code(env, sid) == (503, "ai_unavailable")


def test_bridge_off_is_503_without_a_call(env, monkeypatch):
    monkeypatch.setattr(config, "AI_BRIDGE_KEY", "")
    sid = _p2(env)
    assert _code(env, sid) == (503, "ai_unavailable")
    assert env.bridge.calls == []


@pytest.mark.parametrize("reply", [{}, {"questions": []}, {"questions": "x"}, {"questions": [None, 3, {"text": " "}, {"tag": "qa"}]}],
                         ids=["no_key", "empty", "not_list", "no_usable_item"])
def test_a_reply_without_usable_questions_is_503(env, reply):
    sid = _p2(env)
    env.bridge.reply = Reply(200, reply)
    assert _code(env, sid) == (503, "ai_unavailable")


@pytest.mark.parametrize("type_", ["oa", "interview"])
def test_not_a_screening_session_is_422(env, type_):
    sid = _p2(env, type_=type_)
    assert _code(env, sid) == (422, "not_screening")
    assert env.bridge.calls == []


def test_unknown_session_is_404(env):
    assert _code(env, "nope") == (404, "session_not_found")


@pytest.mark.parametrize("status", ["scheduled", "in_progress"])
def test_locked_content_is_409(env, status):
    sid = _p2(env, status=status)
    with env.db_session() as d:
        assert sv.phase_state(d, d.get(PhaseSession, sid)) != "expired"
    assert _code(env, sid) == (409, "content_locked")
    assert env.bridge.calls == []


def test_a_completed_case_is_409(env):
    sid = _p2(env, completed=True)
    assert _code(env, sid) == (409, "case_completed")
    assert env.bridge.calls == []


def test_an_expired_phase_is_allowed_like_put_structure(env, monkeypatch):
    sid = _p2(env, status="scheduled")
    monkeypatch.setattr(sv, "phase_state", lambda db, s: "expired")
    env.bridge.reply = Reply(200, GOOD)
    assert len(_suggest(env, sid)["questions"]) == 2


# ─── what goes to the AI (its 422 limits) ────────────────────────────────────

def test_existing_is_the_first_40_non_empty_texts_cut_to_1000(env):
    qs = [{"id": "x", "text": ""}, {"id": "y"}, {"id": "z", "text": "  "}, "junk", None]
    qs += [{"id": f"q{i}", "text": f"Câu {i} " + "x" * 1200} for i in range(45)]
    sid = _p2(env, questions=qs)
    env.bridge.reply = Reply(200, GOOD)
    _suggest(env, sid)
    ex = env.bridge.calls[0]["json"]["existing"]
    assert len(ex) == 40
    assert all(0 < len(t) <= 1000 for t in ex)
    assert ex[0].startswith("Câu 0 ") and ex[-1].startswith("Câu 39 ")


def test_body_existing_replaces_the_saved_questions(env):
    sid = _p2(env, questions=[{"id": "q1", "text": "Đã lưu?"}])
    env.bridge.reply = Reply(200, GOOD)
    _suggest(env, sid, hr.SuggestIn(existing=["Đã lưu?", "Chưa lưu?"]))
    assert env.bridge.calls[-1]["json"]["existing"] == ["Đã lưu?", "Chưa lưu?"]
    _suggest(env, sid, hr.SuggestIn(existing=[]))  # an empty editor list is still the editor's list
    assert env.bridge.calls[-1]["json"]["existing"] == []
    for body in (None, hr.SuggestIn()):  # no body / no field: the saved questions
        _suggest(env, sid, body)
        assert env.bridge.calls[-1]["json"]["existing"] == ["Đã lưu?"]


def test_body_existing_is_cut_like_the_saved_ones(env):
    sid = _p2(env)
    env.bridge.reply = Reply(200, GOOD)
    texts = ["", "  "] + [f"Câu {i} " + "x" * 1200 for i in range(45)]
    _suggest(env, sid, hr.SuggestIn(existing=texts))
    ex = env.bridge.calls[0]["json"]["existing"]
    assert len(ex) == 40 and all(0 < len(t) <= 1000 for t in ex)
    assert ex[0].startswith("Câu 0 ") and ex[-1].startswith("Câu 39 ")


def test_body_existing_does_not_change_the_lock_rules(env):
    sid = _p2(env, status="scheduled")
    assert _code(env, sid) == (409, "content_locked")  # (no body) ...
    with pytest.raises(HTTPException) as e:
        _suggest(env, sid, hr.SuggestIn(existing=["x"]))
    assert e.value.status_code == 409


def test_http_body_types(env):
    """Through the real app: a bad body type is 422, an empty body and a body without the field are accepted."""
    from fastapi.testclient import TestClient
    from backend.app.main import app
    from backend.app.db import get_db
    from backend.app.security import Actor, require_hr
    sid = _p2(env)
    env.bridge.reply = Reply(200, GOOD)

    def _db():
        with env.db_session() as d:
            yield d
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[require_hr] = lambda: Actor("hr", "hr", {})
    try:
        c = TestClient(app)
        url = f"/api/sessions/{sid}/suggest-questions"
        for bad in ({"existing": "x"}, {"existing": [1, 2]}, {"existing": {"a": 1}}):
            assert c.post(url, json=bad).status_code == 422
        assert env.bridge.calls == []
        assert c.post(url).status_code == 200
        assert c.post(url, json={}).status_code == 200
        r = c.post(url, json={"existing": ["Chưa lưu?"]})
        assert r.status_code == 200 and r.json() == {"questions": GOOD["questions"]}
        assert env.bridge.calls[-1]["json"]["existing"] == ["Chưa lưu?"]
    finally:
        app.dependency_overrides.clear()


def test_long_texts_are_cut_to_the_ai_limits(env):
    sid = _p2(env, cv="c" * 120000, jd="j" * 120000, position="p" * 300)
    env.bridge.reply = Reply(200, GOOD)
    _suggest(env, sid)
    b = env.bridge.calls[0]["json"]
    assert (len(b["cv"]), len(b["jd"]), len(b["position"]), len(b["session_id"])) == (100000, 100000, 200, len(sid))
    assert len(sid) <= 100


# ─── validating the reply ────────────────────────────────────────────────────

def test_reply_is_cleaned_to_the_known_keys_and_values(env):
    sid = _p2(env)
    env.bridge.reply = Reply(200, {"questions": [
        {"text": "  Hợp lệ?  ", "tag": "weird", "expected": 5, "competency": "charisma", "must_ask": "yes", "followup": "maybe",
         "est_minutes": 9999, "id": "q9", "evil": "x"},
        {"text": "Ok?", "tag": "behavioral", "expected": "một; hai", "competency": "problem_solving", "must_ask": True,
         "followup": "off", "est_minutes": 7},
        {"text": "", "tag": "qa"}, "bad", {"text": "L" * 1500},
    ]})
    qs = _suggest(env, sid)["questions"]
    assert qs[0] == {"text": "Hợp lệ?", "tag": "qa", "expected": "", "must_ask": False, "followup": "auto", "est_minutes": 3}
    assert qs[1] == {"text": "Ok?", "tag": "behavioral", "expected": "một; hai", "competency": "problem_solving",
                     "must_ask": True, "followup": "off", "est_minutes": 7}
    assert len(qs[2]["text"]) == 1000 and len(qs) == 3


def test_at_most_five_questions(env):
    sid = _p2(env)
    env.bridge.reply = Reply(200, {"questions": [{"text": f"Q{i}?"} for i in range(9)]})
    assert len(_suggest(env, sid)["questions"]) == 5


def test_logs_hold_ids_and_counts_only(env, caplog):
    sid = _p2(env, cv=SECRET, jd=SECRET, questions=[{"id": "q1", "text": SECRET}])
    env.bridge.reply = Reply(200, {"questions": [{"text": SECRET}]})
    with caplog.at_level(logging.DEBUG):
        _suggest(env, sid)
        env.bridge.reply = RuntimeError(SECRET)
        _code(env, sid)
    assert caplog.records and SECRET not in caplog.text
    assert any("suggest-questions" in r.getMessage() and sid in r.getMessage() for r in caplog.records)


# ─── put_structure keeps `competency` only when valid ────────────────────────

def test_put_structure_keeps_a_valid_competency_and_drops_a_bad_one(env):
    sid = _p2(env)
    qs = [{"text": "A?", "competency": "problem_solving"}, {"text": "B?", "competency": "charisma"},
          {"text": "C?", "competency": 3}, {"text": "D?", "competency": None}, {"text": "E?"}]
    with env.db_session() as d:
        out = hr.put_structure(sid, hr.StructureIn(structure={"screening": {"questions": qs}}), db=d)
    got = out["structure"]["screening"]["questions"]
    assert got[0]["competency"] == "problem_solving"
    assert all("competency" not in q for q in got[1:])
    assert _row(sid, env)["screening"]["questions"][0]["competency"] == "problem_solving"
    assert "competency" not in _row(sid, env)["screening"]["questions"][1]


def test_put_structure_cleans_the_closing_facts(env):
    """#70 B2: one fact per line from the HR form; blank lines dropped, each trimmed, at most MAX_FACTS kept."""
    from backend.app import orchestrator as orch
    sid = _p2(env)
    raw = ["  Lương 15–20 triệu ", "", "Quy trình: 3 vòng"] + [f"f{i}" for i in range(30)]
    with env.db_session() as d:
        out = hr.put_structure(sid, hr.StructureIn(structure={"screening": {"questions": [], "closing_facts": raw}}), db=d)
    got = out["structure"]["screening"]["closing_facts"]
    assert got[:2] == ["Lương 15–20 triệu", "Quy trình: 3 vòng"] and len(got) == orch.MAX_FACTS
    assert _row(sid, env)["screening"]["closing_facts"] == got


def test_put_structure_without_closing_facts_stores_an_empty_list(env):
    sid = _p2(env)
    with env.db_session() as d:
        out = hr.put_structure(sid, hr.StructureIn(structure={"screening": {"questions": []}}), db=d)
    assert out["structure"]["screening"]["closing_facts"] == []


def test_all_five_columns_are_kept(env):
    from backend.app import orchestrator as orch
    sid = _p2(env)
    qs = [{"text": f"Q{i}?", "competency": c} for i, c in enumerate(orch.COLUMNS)]
    with env.db_session() as d:
        out = hr.put_structure(sid, hr.StructureIn(structure={"screening": {"questions": qs}}), db=d)
    assert [q["competency"] for q in out["structure"]["screening"]["questions"]] == list(orch.COLUMNS)
    assert len(orch.COLUMNS) == 5


# ─── level sent, language mapping, and the seam from the AI's reply to the live session body ──────────────────

@pytest.mark.parametrize("position,level", [("Senior DevOps Engineer", "senior"), ("Thực tập sinh Data", "intern"),
                                            ("Backend Developer", "junior"), ("Tech Lead", "senior"), ("Mid Java", "mid")])
def test_the_level_sent_is_the_one_the_live_session_uses(env, position, level):
    sid = _p2(env, position=position)
    env.bridge.reply = Reply(200, GOOD)
    _suggest(env, sid)
    assert env.bridge.calls[0]["json"]["level"] == level
    with env.db_session() as d:
        assert hr.orch.session_body(d.get(PhaseSession, sid), "o1", 1.0)["job"]["level"] == level


def test_an_unknown_language_is_sent_like_session_body_does(env):
    sid = _p2(env, lang="fr")
    env.bridge.reply = Reply(200, GOOD)
    _suggest(env, sid)
    assert env.bridge.calls[0]["json"]["language"] == "en"


def test_ai_reply_to_saved_structure_to_live_session_body(env, monkeypatch):
    """The AI's own `SuggestedQuestion` (dumped as the route sends it) reaches the v2 body with competency, probe, required."""
    import sys
    from pathlib import Path
    before = set(sys.modules)
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "ai-services"))  # undone after the test
    try:
        from app.agents.planning.suggest import SuggestedQuestion
        from app.contracts import ScoreColumn
    finally:  # the ai-services `app` package must not stay importable as a top-level `app` for the other tests
        for name in set(sys.modules) - before:
            if name == "app" or name.startswith("app."):
                del sys.modules[name]

    ai = [SuggestedQuestion(text="Bạn đo recall thế nào?", tag="qa", expected="recall; mrr", competency=ScoreColumn.problem_solving),
          SuggestedQuestion(text="Kể về một lần trễ hạn?", tag="behavioral", expected="báo sớm; xin trợ giúp",
                            competency=ScoreColumn.collaboration)]
    sid = _p2(env)
    env.bridge.reply = Reply(200, {"questions": [q.model_dump(mode="json") for q in ai]})
    suggested = _suggest(env, sid)["questions"]
    with env.db_session() as d:
        hr.put_structure(sid, hr.StructureIn(structure={"screening": {"questions": [
            {**q, "id": f"q{i}"} for i, q in enumerate(suggested)]}}), db=d)
    with env.db_session() as d:
        body = hr.orch.session_body(d.get(PhaseSession, sid), "o1", 1.0)
    qs = body["screening"]["questions"]
    assert [q["competency"] for q in qs] == ["problem_solving", "collaboration"]
    assert qs[0]["probe"] == "recall; mrr" and qs[1]["probe"] == "báo sớm; xin trợ giúp"
    assert all(q["required"] is False for q in qs)  # suggestions are not must-ask until HR ticks them (03/12)
