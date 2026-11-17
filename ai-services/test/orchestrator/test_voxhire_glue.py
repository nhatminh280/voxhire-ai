"""Temporary VoxHire glue (K1-K4): detail -> request, VoxHire problem, auto join, silent cognitive coding;
plus B11: the HR-approved Q&A questions travel in the request and are asked first."""

import ast
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import (CodingMode, Difficulty, InterviewState as S, ProblemSpec, QaPurpose, QaQuestion,
                           SeniorityLevel)
from app.orchestrator.adapters import voxhire
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.adapters.mock.planning import MockPlanning
from app.orchestrator.config import directive_for
from app.orchestrator.fsm import THANKS, planned_qa
from app.orchestrator.serve import build_app
from app.orchestrator.store.sessions import SessionStore
from test.orchestrator.factories import FakeClock, at_state

JUNIOR = SeniorityLevel.junior
# Shape of VoxHire's GET /api/v1/interviews/{id}: no jd_text, cv_text, language or level.
DETAIL = {
    "candidate_name": "Nguyễn Văn An",
    "position": "Backend Intern",
    "plan": {
        "interview_brief": "Hỏi về Python, FastAPI và PostgreSQL.",
        "evaluation_brief": "Chấm theo độ sâu kỹ thuật.",
        "assignment_brief": "Bài code về mảng và băm.",
    },
    "cv_fields": {
        "summary": "Sinh viên năm cuối, thích làm API.",
        "skills": ["Python", "SQL"],
        "experience": ["Thực tập 3 tháng tại công ty A"],
        "education": ["ĐH Bách khoa"],
    },
    "assignment": {
        "type": "coding",
        "coding": {
            "title": "Two Sum", "difficulty": "Medium", "statement": "Tìm hai số có tổng bằng target.",
            "function_name": "two_sum", "starter_code": "def two_sum(nums, target):\n    pass\n",
            "test_cases": [{"label": "Basic", "inputs": [[2, 7, 11, 15], 9], "expected": [0, 1]}],
        },
    },
}
COGNITIVE = {**DETAIL, "assignment": {"type": "cognitive", "coding": None}}
JOINED = {"type": "candidate_joined"}
SUBMIT = {"type": "part_submitted"}
TICK = {"type": "tick"}


def _says(view):
    return [a["say"] for a in view.actions if "say" in a]


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def store(clock, tmp_path):
    return SessionStore(mock_ports, MemorySaver(), clock, report_dir=tmp_path)


async def _glue_send(store, event, iid="v1"):
    return await store.send(iid, event, follow_up=voxhire.follow_up, action_filter=voxhire.action_filter)


# ----- K1 ---------------------------------------------------------------------------------

def test_k1_request_from_brief_and_cv_fields():
    req = voxhire.request_from_detail(DETAIL, JUNIOR)
    assert req.jd.splitlines()[0] == "Backend Intern"  # position first
    assert "FastAPI" in req.jd and "Bài code về mảng" in req.jd
    assert "Python" in req.cv and "Bách khoa" in req.cv
    assert req.level == JUNIOR
    assert req.candidate_name == "Nguyễn Văn An" and req.position == "Backend Intern"
    assert req.overrides.problems == [ProblemSpec(difficulty=Difficulty.medium, minutes=15)]


def test_k1_skills_found_by_mock_planning():
    plan = MockPlanning().plan(voxhire.request_from_detail(DETAIL, JUNIOR))
    names = {s.name for s in plan.jd_skills}
    assert {"python", "fastapi", "postgresql"} <= names and "programming" not in names


def test_k1_level_rules():
    assert voxhire.level_from_detail({"level": "intern"}, JUNIOR) == SeniorityLevel.intern
    assert voxhire.level_from_detail({"level": "Senior"}, JUNIOR) == SeniorityLevel.senior  # case-insensitive
    assert voxhire.level_from_detail({"level": "manager"}, JUNIOR) == JUNIOR  # no defaults for manager
    assert voxhire.level_from_detail({"level": "boss"}, JUNIOR) == JUNIOR
    assert voxhire.level_from_detail({}, SeniorityLevel.mid) == SeniorityLevel.mid
    assert voxhire.request_from_detail({**DETAIL, "level": "intern"}, JUNIOR).level == SeniorityLevel.intern


def test_k1_missing_plan_and_cv_fields():
    bare = voxhire.request_from_detail({"candidate_name": "", "position": "Dev"}, JUNIOR)
    assert bare.jd == "Dev" and bare.cv == "" and bare.candidate_name == "Ứng viên"
    assert voxhire.request_from_detail({"plan": None, "cv_fields": None, "position": "Dev"}, JUNIOR).jd == "Dev"


def test_k1_unknown_difficulty_is_medium_and_extra_problems_get_minutes():
    odd = {**DETAIL, "assignment": {"type": "coding", "coding": {**DETAIL["assignment"]["coding"],
                                                                  "difficulty": "legendary"}}}
    assert voxhire.problems_from_detail(odd)[0].difficulty == Difficulty.medium
    three = {**DETAIL, "assignment": {"problems": [
        {"title": f"P{i}", "difficulty": d, "statement": "s"} for i, d in enumerate(["EASY", "hard", "medium"])]}}
    req = voxhire.request_from_detail(three, JUNIOR)  # junior defaults: 15, 15 -> third reuses the last
    assert [(p.difficulty.value, p.minutes) for p in req.overrides.problems] == [
        ("easy", 15), ("hard", 15), ("medium", 15)]


# ----- K2 ---------------------------------------------------------------------------------

def _items(*specs):
    """Problem dicts from ``(mode, difficulty)`` pairs; ``mode`` None leaves the key out."""
    return [{"title": f"P{i}", "difficulty": d, "statement": "s", **({"mode": m} if m is not None else {})}
            for i, (m, d) in enumerate(specs)]


def test_voxhire_project_problem_sets_project_mode():
    detail = {**DETAIL, "position": "Backend", "assignment": {"problems": _items(("project", "medium"))}}
    req = voxhire.request_from_detail(detail, SeniorityLevel.mid)  # position alone would say DSA
    assert req.overrides.coding_mode == CodingMode.project
    d = directive_for(req.level, req.overrides, req.position)
    assert d.coding_mode == CodingMode.project and d.ai_assistant_enabled
    assert [p.minutes for p in req.overrides.problems] == [30]


def test_voxhire_single_coding_item_mode_is_read():
    coding = {**DETAIL["assignment"]["coding"], "mode": "project"}
    req = voxhire.request_from_detail({**DETAIL, "assignment": {"type": "coding", "coding": coding}},
                                      SeniorityLevel.senior)
    assert req.overrides.coding_mode == CodingMode.project


def test_voxhire_dsa_overrides_frontend_position():
    detail = {**DETAIL, "position": "Frontend Developer", "assignment": {"problems": _items(("dsa", "hard"))}}
    req = voxhire.request_from_detail(detail, SeniorityLevel.senior)  # rule says project; the screen shows DSA
    assert req.overrides.coding_mode == CodingMode.dsa
    assert not directive_for(req.level, req.overrides, req.position).ai_assistant_enabled


def test_voxhire_dsa_two_problems_minutes_from_plan():
    detail = {**DETAIL, "assignment": {"problems": _items(("dsa", "easy"), ("dsa", "medium"))}}
    req = voxhire.request_from_detail(detail, JUNIOR)
    assert req.overrides.coding_mode == CodingMode.dsa
    assert [(p.difficulty.value, p.minutes) for p in req.overrides.problems] == [("easy", 15), ("medium", 15)]


@pytest.mark.parametrize("raw", [None, "", "quiz", 7])
def test_unknown_mode_does_not_override(raw):
    detail = {**DETAIL, "position": "Frontend Developer", "assignment": {"problems": _items((raw, "medium"))}}
    req = voxhire.request_from_detail(detail, SeniorityLevel.mid)
    assert req.overrides.coding_mode is None  # the level/position rule decides
    assert directive_for(req.level, req.overrides, req.position).coding_mode == CodingMode.project


def test_mode_label_tolerates_case_and_spaces():
    detail = {**DETAIL, "assignment": {"problems": _items((" PROJECT ", "medium"))}}
    assert voxhire.request_from_detail(detail, SeniorityLevel.mid).overrides.coding_mode == CodingMode.project


def test_first_item_decides_the_mode():
    detail = {**DETAIL, "assignment": {"problems": _items(("project", "easy"), ("dsa", "easy"))}}
    assert voxhire.request_from_detail(detail, SeniorityLevel.mid).overrides.coding_mode == CodingMode.project


def test_no_problems_means_no_overrides():
    assert voxhire.request_from_detail(COGNITIVE, JUNIOR).overrides is None


async def test_k2_session_uses_voxhire_problem(store):
    view = await voxhire.create_from_detail(store, "v1", DETAIL, "junior")
    assert view.created and view.state == "scheduled"
    a = (await store._open("v1")).ctx.assignment
    assert a.source == "voxhire" and [p.title for p in a.problems] == ["Two Sum"]
    assert a.problems[0].function_name == "two_sum" and a.problems[0].test_cases[0].label == "Basic"
    assert a.quiz and a.qa_questions  # quiz and Q&A still come from the base assignment agent


async def test_k2_cognitive_falls_back_to_mock_problems(store, caplog):
    with caplog.at_level(logging.WARNING):
        await voxhire.create_from_detail(store, "v1", COGNITIVE, "junior")
    ctx = (await store._open("v1")).ctx
    assert ctx.assignment.source == "voxhire-no-problem"
    assert len(ctx.assignment.problems) == 2 and ctx.request.overrides is None  # mock items, level defaults
    assert "no coding problem" in caplog.text


async def test_k2_problem_count_must_fit_the_directive(store):
    detail = {**DETAIL, "position": "Frontend Developer", "assignment": {"problems": [
        {"title": f"P{i}", "difficulty": "easy", "statement": "s"} for i in range(3)]}}
    with pytest.raises(ValueError):  # mid + frontend is project mode: at most 2 items
        await voxhire.create_from_detail(store, "v1", detail, "mid")
    with pytest.raises(ValueError):
        await voxhire.create_from_detail(store, "v2", DETAIL, "boss")


# ----- K3 ---------------------------------------------------------------------------------

def _glue_client(store):
    return TestClient(build_app(store, glue=True))


def test_glue_route_serves_only_the_v1_view_fields(store):
    from app.orchestrator.store.sessions import V1_VIEW_FIELDS
    body = {"interview_id": "v1", "voxhire_detail": DETAIL, "default_level": "junior"}
    with _glue_client(store) as client:
        created = client.post("/sessions", json=body)
        sent = client.post("/sessions/v1/events", json=JOINED)
        got = client.get("/sessions/v1")
    for r in (created, sent, got):
        assert r.status_code == 200 and set(r.json()) == V1_VIEW_FIELDS


def test_k3_join_auto_advances_to_qa(store):
    body = {"interview_id": "v1", "voxhire_detail": DETAIL, "default_level": "junior"}
    with _glue_client(store) as client:
        created = client.post("/sessions", json=body)
        assert created.status_code == 200 and created.json()["state"] == "scheduled"
        r = client.post("/sessions/v1/events", json=JOINED)
        assert r.status_code == 200 and r.json()["state"] == "in_qa"
        assert any("say" in a for a in r.json()["actions"]) and r.json()["rejected"] == []
    ctx = store._sessions["v1"].ctx
    assert ctx.consent_at is not None and ctx.quiz_result is not None  # auto consent, quiz submitted at once
    assert ctx.quiz_result.correct == 0  # quiz score 0/N: the glue answers nothing


def test_k3_other_events_untouched():
    assert voxhire.follow_up(at_state("in_qa"), {"type": "candidate_spoke", "text": "x"}) == []
    assert voxhire.follow_up(at_state("in_coding"), {"type": "tick"}) == []
    assert voxhire.follow_up(at_state("scheduled"), {"type": "tick"}) == []
    assert voxhire.follow_up(at_state("in_quiz"), {"type": "precheck_result"}) == [SUBMIT]
    assert voxhire.follow_up(at_state("precheck"), JOINED) == [
        {"type": "precheck_result", "passed": True, "consent": True, "detail": "auto (keo K3)"}, SUBMIT]
    assert voxhire.follow_up(at_state("precheck"), {"type": "candidate_rejoined"}) == []  # K3a: join only
    assert voxhire.follow_up(at_state("in_quiz"), {"type": "candidate_rejoined"}) == [SUBMIT]  # K3b, no answers
    assert voxhire.follow_up(at_state("precheck"), {"type": "tick"}) == []  # not an entry event
    assert voxhire.follow_up(at_state("precheck"), {"type": "precheck_result", "passed": False}) == []


async def test_k3_respects_consent_refusal(store):
    await voxhire.create_from_detail(store, "v1", DETAIL, "junior")
    await store.send("v1", JOINED)  # no hooks: the session waits in precheck
    refusal = {"type": "precheck_result", "passed": True, "consent": False}
    view = await _glue_send(store, refusal)
    ctx = store._sessions["v1"].ctx
    assert view.state == "precheck" and ctx.consent_at is None  # the candidate's answer stands
    failed = await _glue_send(store, {"type": "precheck_result", "passed": False, "consent": True})
    assert failed.state == "precheck"


async def test_k3_rejoin_after_refusal_keeps_precheck(store):
    await voxhire.create_from_detail(store, "v1", DETAIL, "junior")
    await store.send("v1", JOINED)  # no hooks: waits in precheck
    await _glue_send(store, {"type": "precheck_result", "passed": True, "consent": False})
    await _glue_send(store, {"type": "candidate_left"})
    view = await _glue_send(store, {"type": "candidate_rejoined"})
    assert view.state == "precheck" and store._sessions["v1"].ctx.consent_at is None


async def test_k3_does_not_submit_half_answered_quiz(store):
    await voxhire.create_from_detail(store, "v1", DETAIL, "junior")
    await store.send("v1", JOINED)
    await store.send("v1", {"type": "precheck_result", "passed": True, "consent": True})
    await _glue_send(store, {"type": "quiz_answered", "index": 0, "choice": "A"})
    assert store._sessions["v1"].ctx.quiz_draft == {0: "A"}
    await _glue_send(store, {"type": "candidate_left"})
    view = await _glue_send(store, {"type": "candidate_rejoined"})
    assert view.state == "in_quiz"  # answers exist: the candidate finishes the quiz
    assert voxhire.follow_up(store._sessions["v1"].ctx, {"type": "candidate_rejoined"}) == []


async def test_k3_does_not_submit_quiz_on_answer(store):
    await voxhire.create_from_detail(store, "v1", DETAIL, "junior")
    await store.send("v1", JOINED)
    await store.send("v1", {"type": "precheck_result", "passed": True, "consent": True})
    assert store._sessions["v1"].ctx.state == S.in_quiz
    view = await _glue_send(store, {"type": "quiz_answered", "index": 0, "choice": "A"})
    assert view.state == "in_quiz"  # an answer is candidate input: no auto submit
    assert (await _glue_send(store, {"type": "precheck_result", "passed": True, "consent": True})).rejected
    assert voxhire.follow_up(store._sessions["v1"].ctx, {"type": "quiz_answered"}) == []
    # opening the quiz through an explicit precheck_result still auto-submits it (K3b)
    await voxhire.create_from_detail(store, "v2", DETAIL, "junior")
    await store.send("v2", JOINED)
    opened = await _glue_send(store, {"type": "precheck_result", "passed": True, "consent": True}, iid="v2")
    assert opened.state == "in_qa"


async def test_glue_notes_logged_once_per_created_session(store, caplog):
    with caplog.at_level(logging.WARNING, logger="app.orchestrator.adapters.voxhire"):
        await voxhire.create_from_detail(store, "v1", DETAIL, "junior")
        await voxhire.create_from_detail(store, "v1", DETAIL, "junior")  # existing session: no new note
        await voxhire.create_from_detail(store, "v2", COGNITIVE, "junior")
    notes = [r.getMessage() for r in caplog.records if r.getMessage().startswith("glue_notes")]
    assert len(notes) == 2
    assert notes[0].startswith("glue_notes interview_id=v1: ") and "K3a" in notes[0] and "K3b" in notes[0]
    assert "K1" in notes[0] and "K4" not in notes[0]
    assert "glue_notes interview_id=v2" in notes[1] and "K4" in notes[1]


# ----- R1: Q&A questions from the plan ----------------------------------------------------
def _q(qid, text, probe="", competency="Python"):
    return {"id": qid, "text": text, "probe": probe, "competency": competency}


def _plan(intro=(), qa=(), extra=()):
    phases = [{"id": "intro", "kind": "intro", "title": "Mở đầu", "questions": list(intro)},
              {"id": "tech", "kind": "qa", "title": "Kỹ thuật", "questions": list(qa)}, *extra]
    return {**DETAIL["plan"], "phases": phases}


V2_CONFIG = {"sections": {"intro": {"enabled": True, "minutes": 3}, "technical": {"enabled": True, "minutes": 10}}}
PLAN_INTRO = [_q("i1", "Bạn giới thiệu ngắn về bản thân nhé?", "dự án nổi bật", "Giao tiếp"),
              _q("i2", "Vì sao bạn chọn vị trí này?", "", "Động lực")]
PLAN_QA = [_q("q1", "Dict trong Python hoạt động thế nào?", "độ phức tạp tra cứu", "Python"),
           _q("q2", "Index trong SQL giúp gì?", "khi nào không nên đánh index", "SQL"),
           _q("q3", "Docker khác máy ảo ở đâu?", "", "Docker")]


def test_qa_from_plan_orders_intro_then_qa_and_keeps_probe():
    out = voxhire.qa_from_plan(_plan(PLAN_INTRO, PLAN_QA))
    assert [q.text for q in out] == [q["text"] for q in PLAN_INTRO + PLAN_QA]
    assert [q.competency for q in out] == ["Giao tiếp", "Động lực", "Python", "SQL", "Docker"]
    assert [q.probe for q in out] == ["dự án nổi bật", "", "độ phức tạp tra cứu", "khi nào không nên đánh index", ""]
    assert [q.skill for q in out] == ["Giao tiếp", "Động lực", "Python", "SQL", "Docker"]
    assert {q.purpose for q in out} == {QaPurpose.main}


def test_qa_from_plan_skips_coding_wrapup_empty_and_duplicates():
    extra = [{"id": "c", "kind": "coding", "title": "Code", "questions": [_q("c1", "Bài code của bạn?")]},
             {"id": "w", "kind": "wrapup", "title": "Kết", "questions": [_q("w1", "Bạn có câu hỏi nào không?")]}]
    qa = [PLAN_QA[0], _q("e", "   "), _q("d", " dict trong python hoạt động thế nào? "), PLAN_QA[1]]
    out = voxhire.qa_from_plan(_plan(PLAN_INTRO[:1], qa, extra))
    assert [q.text for q in out] == [PLAN_INTRO[0]["text"], PLAN_QA[0]["text"], PLAN_QA[1]["text"]]


def test_qa_from_detail_caps_at_the_approved_max():
    # merge with B11: the plan's set is HR-approved, so the cap is the contract's (40), not R1's old 10
    qa = [_q(f"q{i}", f"Câu số {i}?") for i in range(45)]
    out = voxhire.qa_from_detail({**DETAIL, "plan": _plan(PLAN_INTRO, qa), "config": V2_CONFIG})
    assert voxhire._MAX_APPROVED == 40 and len(out) == 40
    assert [q.text for q in out][:3] == [PLAN_INTRO[0]["text"], PLAN_INTRO[1]["text"], "Câu số 0?"]


@pytest.mark.parametrize("plan", [None, {}, {"phases": None}, {"phases": "x"}, {"phases": [None, 3]},
                                  {"phases": [{"kind": "qa"}]}, {"phases": [{"kind": "qa", "questions": None}]},
                                  {"phases": [{"kind": "qa", "questions": [None, "x", {"id": "a"}]}]}])
def test_qa_from_plan_tolerates_bad_plan(plan):
    assert voxhire.qa_from_plan(plan) == []


def test_qa_from_plan_question_without_competency_or_probe():
    out = voxhire.qa_from_plan({"phases": [{"kind": "qa", "questions": [{"id": "a", "text": "Câu A?"},
                                                                         {"text": "Câu B?", "competency": None, "probe": None}]}]})
    # merge with B11: a question with no competency is labelled "HR" (the CV lookup falls back)
    assert [(q.text, q.skill, q.competency, q.probe) for q in out] == [("Câu A?", "HR", "", ""), ("Câu B?", "HR", "", "")]


def test_qa_from_plan_keeps_required_and_labels_it_hr():
    out = voxhire.qa_from_plan({"phases": [{"kind": "qa", "questions": [
        {"text": "Câu bắt buộc?", "competency": "SQL", "probe": "gợi ý", "required": True}]}]})
    assert [(q.skill, q.required, q.competency, q.probe) for q in out] == [("HR", True, "SQL", "gợi ý")]


def test_dedup_keeps_the_must_ask_flag_of_a_dropped_duplicate():
    # M3: a v2 warm-up question with the same text as a must-ask qa question: one question, still must-ask
    out = voxhire.qa_from_plan({"phases": [
        {"kind": "intro", "questions": [{"text": "Bạn giới thiệu  về bản thân?", "competency": "Giao tiếp"}]},
        {"kind": "qa", "questions": [{"text": "bạn giới thiệu về bản thân?", "required": True},
                                     {"text": "Câu thường?", "competency": "SQL"}]}]})
    assert [(q.text, q.required, q.skill, q.competency) for q in out] == [
        ("Bạn giới thiệu về bản thân?", True, "HR", "Giao tiếp"), ("Câu thường?", False, "SQL", "SQL")]


def test_dedup_fills_competency_and_probe_from_the_dropped_must_ask_copy():
    # M8.4: the kept copy has none; the dropped must-ask copy's competency and probe are kept
    out = voxhire.qa_from_plan({"phases": [
        {"kind": "intro", "questions": [{"text": "Kể về dự án gần nhất?"}]},
        {"kind": "qa", "questions": [{"text": "Kể về dự án gần nhất?", "required": True,
                                      "competency": "Python", "probe": "vai trò của bạn"}]}]})
    assert [(q.required, q.skill, q.competency, q.probe) for q in out] == [(True, "HR", "Python", "vai trò của bạn")]


async def test_glue_session_uses_plan_questions(store):
    # structure v2 (sections): the warm-up questions open the set (R1 order, B11 channel)
    detail = {**DETAIL, "plan": _plan(PLAN_INTRO, PLAN_QA), "config": V2_CONFIG}
    await voxhire.create_from_detail(store, "v1", detail, "junior")
    ctx = (await store._open("v1")).ctx
    assert [q.text for q in ctx.request.overrides.qa_questions] == [q["text"] for q in PLAN_INTRO + PLAN_QA]
    assert [q.text for q in planned_qa(ctx)] == [q["text"] for q in PLAN_INTRO + PLAN_QA]
    assert [q.probe for q in planned_qa(ctx)][2] == "độ phức tạp tra cứu"  # R1: the follow-up hint travels
    view = await _glue_send(store, JOINED)
    assert view.state == "in_qa" and PLAN_INTRO[0]["text"] in _says(view)[-1]  # first main question the agent asks


async def test_glue_v1_plan_asks_only_its_qa_phases(store):
    # merge RULING: a v1 plan (no sections) keeps B11's rule: only the qa phases, intro left out
    detail = {**DETAIL, "plan": _plan(PLAN_INTRO, PLAN_QA)}
    await voxhire.create_from_detail(store, "v1", detail, "junior")
    ctx = (await store._open("v1")).ctx
    assert [q.text for q in planned_qa(ctx)] == [q["text"] for q in PLAN_QA]


async def test_glue_falls_back_to_templates_without_plan_questions(store, caplog):
    with caplog.at_level(logging.INFO, logger="app.orchestrator.adapters.voxhire"):
        await voxhire.create_from_detail(store, "v1", DETAIL, "junior")  # plan has briefs but no phases
        await voxhire.create_from_detail(store, "v1", DETAIL, "junior")  # existing session: no second line
    qa = (await store._open("v1")).ctx.assignment.qa_questions
    assert qa and all(q.skill != "plan" and not q.probe for q in qa)  # mock template questions
    lines = [r.getMessage() for r in caplog.records if "template fallback" in r.getMessage()]
    assert lines == ["interview_id=v1: qa questions: template fallback (no plan questions)"]


def _fallback_plan_dict():
    from app.agents.planning import agent as planning_agent

    facts = {"competencies": [{"name": "Python", "weight": 60}, {"name": "SQL", "weight": 40}]}
    phases = [p.model_dump() for p in planning_agent._fallback_phases(facts)]
    return {**DETAIL["plan"], "phases": phases}


def test_is_planning_fallback_true_for_planning_fallback_plan():
    from app.agents.planning import agent as planning_agent

    assert voxhire.is_planning_fallback(_fallback_plan_dict()) is True
    no_comp = [p.model_dump() for p in planning_agent._fallback_phases({"competencies": []})]
    assert voxhire.is_planning_fallback({"phases": no_comp}) is True  # the "Tell me about your most..." variant


def test_is_planning_fallback_false_when_any_question_is_real():
    plan = _fallback_plan_dict()
    plan["phases"][0]["questions"].append(_q("q9", "Bạn xử lý lỗi N+1 trong ORM thế nào?", "", "Python"))
    assert voxhire.is_planning_fallback(plan) is False
    mixed = _plan(PLAN_INTRO, [_q("w", "Walk me through concrete work of yours that shows your Python.", "", "Python")])
    assert voxhire.is_planning_fallback(mixed) is False  # Vietnamese intro questions are real
    assert voxhire.is_planning_fallback(_plan(PLAN_INTRO, PLAN_QA)) is False


@pytest.mark.parametrize("plan", [None, {}, {"phases": []}, {"phases": None}, {"phases": [{"kind": "qa", "questions": []}]},
                                  {"phases": ["x"]}, "plan", DETAIL["plan"]])
def test_is_planning_fallback_false_without_questions(plan):
    assert voxhire.is_planning_fallback(plan) is False


async def test_glue_planning_fallback_plan_uses_templates(store, caplog):
    detail = {**DETAIL, "plan": _fallback_plan_dict()}
    with caplog.at_level(logging.INFO, logger="app.orchestrator.adapters.voxhire"):
        await voxhire.create_from_detail(store, "v1", detail, "junior")
    ctx = (await store._open("v1")).ctx
    assert ctx.request.overrides.qa_questions is None  # not sent as the approved set
    qa = planned_qa(ctx)
    assert qa and all(q.skill != "plan" and "Walk me through" not in q.text for q in qa)  # mock templates, not English
    lines = [r.getMessage() for r in caplog.records if "template fallback" in r.getMessage()]
    assert lines == ["interview_id=v1: qa questions: template fallback (planning fallback plan)"]


async def test_glue_vietnamese_planning_fallback_is_a_normal_question_set(store):
    # main's planning words the fallback in the session language: a Vietnamese one is asked as approved
    from app.agents.planning import agent as planning_agent

    facts = {"competencies": [{"name": "Python", "weight": 100}]}
    phases = [p.model_dump() for p in planning_agent._fallback_phases(facts, vietnamese=True)]
    detail = {**DETAIL, "plan": {**DETAIL["plan"], "phases": phases}}
    assert voxhire.is_planning_fallback(detail["plan"]) is False
    await voxhire.create_from_detail(store, "v1", detail, "junior")
    ctx = (await store._open("v1")).ctx
    assert [q.text for q in planned_qa(ctx)] == [phases[0]["questions"][0]["text"]]


async def test_plan_question_text_is_not_logged(store, caplog):
    detail = {**DETAIL, "plan": _plan(PLAN_INTRO, PLAN_QA)}
    with caplog.at_level(logging.DEBUG):
        await voxhire.create_from_detail(store, "v1", detail, "junior")
    assert PLAN_QA[0]["text"] not in caplog.text and "template fallback" not in caplog.text


# ----- K4 ---------------------------------------------------------------------------------

async def _to_coding(store, clock, detail, level="intern"):
    await voxhire.create_from_detail(store, "v1", detail, level)
    await _glue_send(store, JOINED)
    clock.advance(841)  # Q&A time-up (12 min + 120 s grace)
    return await _glue_send(store, TICK)


async def test_k4_mutes_coding_says_without_voxhire_problem(store, clock):
    view = await _to_coding(store, clock, COGNITIVE)
    assert view.state == "in_coding" and {"switch_mode": "code"} in view.actions and _says(view) == []
    await _glue_send(store, SUBMIT)  # review window of item 1, then item 2, then the end
    seen = []
    for _ in range(2):
        clock.advance(121)
        view = await _glue_send(store, TICK)
        seen.append(view)
        if view.state != "in_coding":
            break
        assert _says(view) == []
        await _glue_send(store, SUBMIT)
    assert view.state != "in_coding" and THANKS in _says(view)  # the closing line is kept


async def test_k4_keeps_says_with_voxhire_problem(store, clock):
    view = await _to_coding(store, clock, DETAIL)
    assert view.state == "in_coding" and _says(view)  # problem intro is spoken


def _ui_types(view):
    return [a["ui"]["type"] for a in view.actions if "ui" in a]


async def test_k4_drops_ui_problem_without_voxhire_problem(store, clock):
    view = await _to_coding(store, clock, COGNITIVE)  # no VoxHire item: the screen must not show "Bài 1/N"
    assert view.state == "in_coding" and "ui:problem" not in _ui_types(view)
    assert {"switch_mode": "code"} in view.actions  # everything else is kept
    await _glue_send(store, SUBMIT)
    clock.advance(121)  # review window over: item 2 starts
    view = await _glue_send(store, TICK)
    assert view.state == "in_coding" and "ui:problem" not in _ui_types(view)


async def test_k4_filter_runs_before_outbox_queueing(store, clock):
    """Backend events in a session with no VoxHire problem queue no say and no ui:problem."""
    await _to_coding(store, clock, COGNITIVE)
    queued = []
    v = await _glue_send(store, SUBMIT)  # backend: the review question would be queued
    assert v.actions == []
    queued += store._outbox.get("v1", [])
    clock.advance(121)
    await _glue_send(store, TICK)  # worker: item 2 starts (drains the outbox)
    v = await _glue_send(store, {"type": "code_run", "passed": 1, "total": 2})  # backend: a comment
    queued += store._outbox.get("v1", [])
    assert not any("say" in a or a.get("ui", {}).get("type") == "ui:problem" for a in queued)


async def test_k4_keeps_ui_timer_warning_without_voxhire_problem(store, clock):
    await _to_coding(store, clock, COGNITIVE)
    deadline = (await store._open("v1")).ctx.deadline
    clock.advance(deadline - clock() - 119)  # 2 minutes before the item's deadline
    view = await _glue_send(store, TICK)
    assert _ui_types(view) == ["ui:timer_warning"]


async def test_k4_keeps_ui_problem_with_voxhire_problem(store, clock):
    view = await _to_coding(store, clock, DETAIL)
    assert view.state == "in_coding" and _ui_types(view) == ["ui:problem"]


async def test_k4_leaves_contract_sessions_alone(store, clock):
    from test.orchestrator.factories import make_request
    await store.create("v1", make_request(SeniorityLevel.junior))
    await _glue_send(store, JOINED)  # follow-up auto joins as well (glue is on for the whole server)
    clock.advance(841)
    view = await _glue_send(store, TICK)
    assert view.state == "in_coding" and _says(view)


# ----- isolation --------------------------------------------------------------------------

def _imports_glue(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name.endswith("adapters.voxhire") for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = {a.name for a in node.names}
            if module.endswith("adapters.voxhire") or (module.endswith("adapters") and "voxhire" in names):
                return True
            if node.level and (module == "voxhire" or (module == "" and "voxhire" in names)):
                return True  # from . import voxhire / from .voxhire import x
    return False


def test_glue_is_isolated():
    app_dir = Path(voxhire.__file__).resolve().parents[2]  # .../app
    allowed = {app_dir / "orchestrator" / "serve.py", Path(voxhire.__file__).resolve()}
    files = [p for p in app_dir.rglob("*.py") if "__pycache__" not in p.parts]
    assert len(files) > 20 and allowed <= set(files)
    offenders = [p for p in files if p.resolve() not in allowed and _imports_glue(ast.parse(p.read_text("utf-8")))]
    assert offenders == []
    assert _imports_glue(ast.parse("from app.orchestrator.adapters import voxhire"))  # the checker itself
    assert _imports_glue(ast.parse("import app.orchestrator.adapters.voxhire as v"))
    assert _imports_glue(ast.parse("from app.orchestrator.adapters.voxhire import follow_up"))
    assert _imports_glue(ast.parse("from . import voxhire"))
    assert _imports_glue(ast.parse("from .voxhire import follow_up"))
    assert not _imports_glue(ast.parse("from app.orchestrator.adapters.mock import mock_ports"))


# ----- serve.py wiring --------------------------------------------------------------------

def test_serve_default_level_is_validated_and_glue_off_is_unchanged(store):
    bad = {"interview_id": "v1", "voxhire_detail": DETAIL, "default_level": "boss"}
    with _glue_client(store) as client:
        assert client.post("/sessions", json=bad).status_code == 422
        too_many = {"problems": [{"title": f"P{i}", "difficulty": "easy", "statement": "s"} for i in range(3)]}
        body = {"interview_id": "v2",  # a project position: DSA would allow 3 items
                "voxhire_detail": {**DETAIL, "position": "React Developer", "assignment": too_many},
                "default_level": "mid"}
        assert client.post("/sessions", json=body).status_code == 422  # does not fit the directive
        assert client.get("/sessions/v1").status_code == 404 and client.get("/sessions/v2").status_code == 404
    with TestClient(build_app(store)) as off:  # glue off: no hooks, same 422 as before
        r = off.post("/sessions", json={"interview_id": "v3", "voxhire_detail": DETAIL})
        assert r.status_code == 422 and "ORCHESTRATOR_VOXHIRE_GLUE=1" in r.json()["detail"]


# ----- B11 (replaced glue K5) --------------------------------------------------------------

PHASED = {**DETAIL, "plan": {**DETAIL["plan"], "phases": [
    {"id": "phase-1", "kind": "intro", "title": "Mở đầu", "questions": [{"id": "intro-1", "text": "Chào bạn?"}]},
    {"id": "phase-2", "kind": "qa", "title": "Hỏi đáp", "questions": [
        {"id": "qa-1", "text": "Vì sao bạn nghỉ việc cũ?", "required": True, "competency": "Python"},
        {"id": "qa-2", "text": "Giải thích index trong PostgreSQL.", "competency": "PostgreSQL"},
        {"id": "qa-3", "text": "  ", "competency": "x"},
        {"id": "qa-4", "text": "Bạn test API thế nào?"},
    ]},
    {"id": "phase-3", "kind": "coding", "title": "Bài code", "questions": [{"id": "coding-1", "text": "Hướng làm?"}]},
]}}


def test_b11_qa_from_detail_takes_the_qa_phases_in_order():
    assert voxhire.qa_from_detail(PHASED) == [
        # merge with R1: the competency (and probe) ride along for the follow-ups
        QaQuestion(skill="HR", text="Vì sao bạn nghỉ việc cũ?", required=True, competency="Python"),  # must-ask: labelled HR
        QaQuestion(skill="PostgreSQL", text="Giải thích index trong PostgreSQL.", competency="PostgreSQL"),
        QaQuestion(skill="HR", text="Bạn test API thế nào?"),  # no competency
    ]
    assert voxhire.qa_from_detail(DETAIL) == []  # v1 plan: no question set
    assert voxhire.qa_from_detail({"plan": None}) == []
    assert voxhire.qa_from_detail({"plan": {"phases": [None, {"kind": "qa", "questions": ["x"]}]}}) == []


def test_b11_the_approved_questions_travel_in_the_request_overrides():
    req = voxhire.request_from_detail(PHASED, JUNIOR)
    assert [q.text for q in req.overrides.qa_questions] == [
        "Vì sao bạn nghỉ việc cũ?", "Giải thích index trong PostgreSQL.", "Bạn test API thế nào?"]
    assert [q.required for q in req.overrides.qa_questions] == [True, False, False]
    assert req.overrides.problems  # K2's overrides are kept alongside
    cognitive = {**COGNITIVE, "plan": PHASED["plan"]}
    only_qa = voxhire.request_from_detail(cognitive, JUNIOR).overrides
    assert only_qa.problems is None and only_qa.coding_mode is None and len(only_qa.qa_questions) == 3


async def test_b11_session_asks_the_approved_questions_first(store, caplog):
    with caplog.at_level(logging.WARNING):
        await voxhire.create_from_detail(store, "v1", PHASED, "junior")
    ctx = (await store._open("v1")).ctx
    texts = [q.text for q in planned_qa(ctx)]
    # Only the HR-approved set: the generated questions were never reviewed by a human.
    assert texts == ["Vì sao bạn nghỉ việc cũ?", "Giải thích index trong PostgreSQL.", "Bạn test API thế nào?"]
    a = ctx.assignment
    assert a.source == "voxhire" and [p.title for p in a.problems] == ["Two Sum"]  # K2 untouched
    assert "K5" not in caplog.text


async def test_b11_first_main_question_is_the_must_ask(store):
    await voxhire.create_from_detail(store, "v1", PHASED, "junior")
    view = await _glue_send(store, JOINED)
    assert view.state == "in_qa"
    assert any("Vì sao bạn nghỉ việc cũ?" in say for say in _says(view))


async def test_b11_without_a_question_set_keeps_the_generated_qa(store):
    await voxhire.create_from_detail(store, "v1", DETAIL, "junior")
    ctx = (await store._open("v1")).ctx
    assert planned_qa(ctx) == list(ctx.assignment.qa_questions)
    assert "Vì sao bạn nghỉ việc cũ?" not in [q.text for q in planned_qa(ctx)]
