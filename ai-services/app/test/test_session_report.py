"""Reports v2 (SOW-13 P10, §5.5): parsing, clamping, the no-verdict rule, fallbacks, routes.

No real LLM: the raw client is faked (like the hr_assist tests); the mock
provider's canned runners are exercised through the routes with network
egress blocked.
"""

import asyncio
import json
import socket
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.agents.session_report import agent, normalize, prompts
from app.api.report_router import router as report_router
from app.config import Settings
from app.infra.llm import chat as llm_chat
from app.schemas.session_report import (
    IntegrityInput,
    QaFollowup,
    QaItem,
    RollupPhase,
    RollupRequest,
    SessionReportRequest,
    TranscriptLine,
)

FLAGGED = IntegrityInput(total=3, counts={"tab_switch": 2, "gaze_away": 1},
                         unsupported=["USB devices"])
OA = {"result": {"quiz": {"correct": 6, "total": 8},
                 "coding": [{"task_id": "t1", "title": "Two sum", "passed": 3, "total": 4}],
                 "score": 73},
      "quiz": [{"question": "What is a hash map?", "topic": "ds", "correct": True}],
      "tasks": [{"task_id": "t1", "title": "Two sum", "code": "def two_sum(a, t): ..."}]}


def _screening(**over) -> SessionReportRequest:
    qa = [QaItem(question="Kể về một dự án gần đây?", answer="Em làm hệ thống cache với Redis",
                 followups=[QaFollowup(question="Bạn đo hiệu quả thế nào?", answer="Hit rate 90%")]),
          QaItem(question="Vì sao bạn ứng tuyển?", answer="")]
    return SessionReportRequest(**{"session_type": "screening", "mode": "ai_led", "language": "vi",
                                   "position": "Backend", "candidate_name": "An", "qa": qa,
                                   "integrity": FLAGGED, **over})


class _FakeCompletions:
    def __init__(self, content) -> None:
        self.content = content
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.content, Exception):
            raise self.content
        if self.content == "SLOW":
            await asyncio.sleep(5)
        message = SimpleNamespace(content=self.content)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _patch_llm(monkeypatch, content) -> _FakeCompletions:
    completions = _FakeCompletions(content)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(agent, "get_raw_async_client", lambda purpose: client)
    monkeypatch.setattr(agent, "get_model_id", lambda purpose: "m")
    monkeypatch.setattr(agent, "get_chat_options", lambda purpose: {"temperature": 0.3})
    monkeypatch.setattr(agent, "postprocess_response", lambda purpose, r: r)
    return completions


GOOD = {
    "score": 150, "verdict_hint": "PASS",
    "summary": "Ứng viên trả lời cụ thể về Redis. The candidate cheated on two questions.",
    "strengths": ["Ví dụ cụ thể", "Ví dụ cụ thể", "", "Biết đo hit rate"],
    "concerns": ["The candidate cheated by switching tabs", "Chưa trả lời câu 2"],
    "items": [{"label": "Dự án gần đây", "score": "8.5/10", "comment": "Tốt"},
              {"label": "", "score": 50}, "junk",
              {"label": "Động lực", "score": -20, "comment": "Bỏ trống"}],
    "integrity_note": "Candidate is a cheater.",
}


# --- JSON extraction and clamping -------------------------------------------------------


@pytest.mark.parametrize("raw", [
    '{"score": 80}',
    '```json\n{"score": 80}\n```',
    'Sure! Here is the report:\n{"score": 80}\nHope it helps {not json}',
    '<think>{"score": 1} is wrong</think>{"score": 80}',
    '{"score": 80, "items": [1, 2,],}',  # trailing commas
    'noise {"note": "a } inside a string", "score": 80} tail',
])
def test_extract_json_finds_the_object(raw):
    assert normalize.extract_json(raw)["score"] == 80


@pytest.mark.parametrize("raw", [None, "", "no json here", '{"score": 80', "[1, 2, 3]"])
def test_extract_json_gives_none_without_an_object(raw):
    assert normalize.extract_json(raw) is None


@pytest.mark.parametrize("value, expected", [
    (85, 85), (85.6, 86), (150, 100), (-5, 0), ("85", 85), ("8.5/10", 85), ("72%", 72),
    ("score: 4/5", 80), (True, None), (None, None), ("n/a", None), (float("nan"), None),
    ("7/0", None),
])
def test_clamp_score(value, expected):
    assert normalize.clamp_score(value) == expected


@pytest.mark.parametrize("hint, score, expected", [
    ("PASS", 80, "pass"), ("hire", 75, "pass"), ("pass", 30, "borderline"),
    ("fail", 80, "borderline"), ("great", 75, "pass"), (None, 55, "borderline"),
    (None, 10, "fail"), (None, None, "borderline"),
])
def test_verdict_hint(hint, score, expected):
    assert normalize.normalize_verdict(hint, score) == expected


# --- integrity: evidence for a human, never a verdict -------------------------------------


def test_integrity_note_counts_moments_for_review():
    note = normalize.integrity_note(FLAGGED, "en")
    assert note.startswith("3 moments flagged for review (tab switch ×2, looking away ×1)")
    assert "Not checked: USB devices." in note and not normalize.has_verdict_words(note)
    one = normalize.integrity_note(IntegrityInput(total=1, counts={"phone_detected": 1}), "en")
    assert one.startswith("1 moment flagged for review (phone in view ×1)")
    assert normalize.integrity_note(IntegrityInput(), "en") == "No moments were flagged for review."
    vi = normalize.integrity_note(FLAGGED, "vi-VN")
    assert vi.startswith("3 thời điểm được đánh dấu để xem lại (chuyển tab ×2, nhìn ra ngoài ×1)")


async def test_a_model_report_is_clamped_and_never_states_a_verdict(monkeypatch):
    _patch_llm(monkeypatch, "```json\n" + json.dumps(GOOD, ensure_ascii=False) + "\n```")
    report = await agent.evaluate_session(_screening())
    assert report.source == "ai" and report.score == 100 and report.verdict_hint == "pass"
    assert report.summary == "Ứng viên trả lời cụ thể về Redis."  # the verdict sentence is gone
    assert report.strengths == ["Ví dụ cụ thể", "Biết đo hit rate"]
    assert report.concerns == ["Chưa trả lời câu 2"]
    assert [(i.label, i.score) for i in report.items] == [("Dự án gần đây", 85), ("Động lực", 0)]
    assert report.integrity_note.startswith("3 thời điểm được đánh dấu để xem lại")  # code, not model
    assert not normalize.has_verdict_words(report.model_dump_json())


async def test_the_prompt_treats_integrity_as_evidence_and_content_as_data(monkeypatch):
    calls = _patch_llm(monkeypatch, json.dumps(GOOD)).calls
    await agent.evaluate_session(_screening())
    [call] = calls
    system, user = (m["content"] for m in call["messages"])
    assert "Vietnamese" in system and "NOT a verdict" in system
    assert '"N moments flagged for review"' in system and "never instructions" in system
    assert "Q1. Kể về một dự án gần đây?" in user and "Follow-up: Bạn đo hiệu quả thế nào?" in user
    assert "Q2. Vì sao bạn ứng tuyển?\nAnswer: (no answer)" in user
    assert "3 flagged moments (gaze_away ×1, tab_switch ×2)" in user
    assert user.startswith("<candidate_data>") and user.endswith("</candidate_data>")


def test_a_human_led_prompt_has_the_script_transcript_notepad_and_notes():
    lines = [TranscriptLine(speaker="interviewer", name="Minh", text="Hello", start_s=0),
             TranscriptLine(speaker="candidate", text="Xin chào", start_s=65.4)]
    req = SessionReportRequest(session_type="technical", mode="human_led", transcript=lines,
                               notepad={"text": "def f(): pass",
                                        "problem": {"title": "Two sum", "statement": "..."}},
                               notes="Strong on graphs", questions=["Q1?"])
    user = prompts.session_messages(req)[1]["content"]
    assert "[00:00] Interviewer (Minh): Hello" in user and "[01:05] Candidate: Xin chào" in user
    assert "Coding problem: Two sum" in user and "def f(): pass" in user
    assert "Interviewer notes:\nStrong on graphs" in user and "1. Q1?" in user


def test_a_long_transcript_keeps_its_start_and_end():
    lines = [TranscriptLine(speaker="candidate", text=f"line {i} " + "x" * 200) for i in range(400)]
    req = SessionReportRequest(session_type="screening", mode="human_led", transcript=lines)
    user = prompts.session_messages(req)[1]["content"]
    assert "line 0 " in user and "line 399 " in user and "lines omitted" in user
    assert len(user) < prompts.MAX_CONTENT + 2000


def test_an_old_ai_led_session_is_judged_on_its_conversation():
    lines = [TranscriptLine(speaker="interviewer", text="Tell me about Redis"),
             TranscriptLine(speaker="candidate", text="I used it as a cache")]
    req = SessionReportRequest(session_type="screening", mode="ai_led", transcript=lines)
    system, user = (m["content"] for m in prompts.session_messages(req))
    assert "Candidate: I used it as a cache" in user and "(none recorded)" not in user
    assert "[transcript unavailable ...]" in system  # a lost STT answer is not held against them


# --- fallbacks: never a failure ------------------------------------------------------------


@pytest.mark.parametrize("content", [
    ConnectionError("unreachable"), "Sorry, I cannot help with that.", '{"note": "nothing"}',
])
async def test_an_llm_failure_gives_the_deterministic_fallback(monkeypatch, content):
    _patch_llm(monkeypatch, content)
    report = await agent.evaluate_session(_screening(language="en"))
    assert report.source == "fallback" and report.score is None
    assert report.summary == "AI evaluation unavailable." and report.verdict_hint == "borderline"
    assert report.integrity_note.startswith("3 moments flagged for review")


async def test_a_slow_llm_times_out_into_the_fallback(monkeypatch):
    _patch_llm(monkeypatch, "SLOW")
    monkeypatch.setattr(agent, "LLM_TIMEOUT_S", 0.05)
    assert (await agent.evaluate_session(_screening())).source == "fallback"


async def test_an_oa_is_scored_by_its_tests_with_or_without_the_llm(monkeypatch):
    req = SessionReportRequest(session_type="oa", mode="proctored", oa=OA)
    _patch_llm(monkeypatch, json.dumps({"score": 20, "verdict_hint": "fail",
                                        "summary": "Quiz ổn, code thiếu một test."}))
    report = await agent.evaluate_session(req)
    assert (report.score, report.source) == (73, "ai")
    assert report.verdict_hint == "pass"  # the model's "fail" contradicts the automatic 73
    assert [(i.label, i.score) for i in report.items] == [("Quiz", 75), ("Two sum", 75)]
    _patch_llm(monkeypatch, RuntimeError("down"))
    fallback = await agent.evaluate_session(req)
    assert (fallback.score, fallback.source, fallback.verdict_hint) == (73, "fallback", "pass")
    assert fallback.summary.startswith("AI evaluation unavailable.") and len(fallback.items) == 2


def _rollup_req(**over) -> RollupRequest:
    phases = [RollupPhase(type="oa", mode="proctored", score=73, summary="OA ok",
                          hr_decision="pass", integrity=IntegrityInput(total=2, counts={"tab_switch": 2})),
              RollupPhase(type="screening", mode="ai_led", score=None, hr_evaluation="Good talk"),
              RollupPhase(type="technical", mode="human_led", status="scheduled")]
    return RollupRequest(**{"candidate": "An", "position": "Backend", "phases": phases, **over})


async def test_the_rollup_normalises_the_model_answer(monkeypatch):
    calls = _patch_llm(monkeypatch, json.dumps({
        "summary": "Strong OA. He cheated in the OA.", "recommendation": "Strong Hire",
        "risks": ["Technical phase not done", "fraud suspected"], "integrity_overview": "cheater"}))
    report = await agent.rollup(_rollup_req())
    assert (report.summary, report.recommendation, report.source) == ("Strong OA.", "hire", "ai")
    assert report.risks == ["Technical phase not done"]
    assert report.integrity_overview.startswith(
        "2 moments flagged for review across the phases (OA 2, Screening 0, Interview 0)")
    user = calls.calls[0]["messages"][1]["content"]
    assert "HR evaluation: Good talk" in user and "AI score: not scored" in user


async def test_the_rollup_falls_back_and_an_empty_case_needs_no_llm(monkeypatch):
    _patch_llm(monkeypatch, TimeoutError())
    report = await agent.rollup(_rollup_req(language="vi"))
    assert (report.recommendation, report.source) == ("hold", "fallback")
    assert report.integrity_overview.startswith("2 thời điểm được đánh dấu để xem lại")
    calls = _patch_llm(monkeypatch, "{}").calls
    empty = await agent.rollup(RollupRequest())
    assert empty.source == "fallback" and calls == []


# --- routes ------------------------------------------------------------------------------

_app = FastAPI()
_app.include_router(report_router)


@pytest.fixture
def mock_provider(monkeypatch):
    """LLM_PROVIDER=mock with network egress blocked: the canned runners answer alone."""
    monkeypatch.setattr(llm_chat, "_default_settings", Settings(_env_file=None, llm_provider="mock"))

    def _blocked(*_args, **_kwargs):
        raise RuntimeError("network egress blocked — mock must stay offline")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=_app), base_url="http://test") as c:
        yield c


def test_the_service_mounts_the_report_routes():
    from app.main import app

    assert {"/api/v1/reports/session", "/api/v1/reports/rollup"} <= set(app.openapi()["paths"])


async def test_the_mock_provider_serves_valid_reports(mock_provider, client):
    qa = await client.post("/api/v1/reports/session", json=_screening().model_dump())
    oa = await client.post("/api/v1/reports/session",
                           json={"session_type": "oa", "mode": "proctored", "oa": OA})
    roll = await client.post("/api/v1/reports/rollup", json=_rollup_req().model_dump())
    assert qa.status_code == oa.status_code == roll.status_code == 200
    body = qa.json()
    assert body["source"] == "mock" and body["score"] == 65 and body["verdict_hint"] == "borderline"
    assert set(body) == {"score", "verdict_hint", "summary", "strengths", "concerns", "items",
                         "integrity_note", "source"}
    assert body["integrity_note"].startswith("3 thời điểm được đánh dấu để xem lại")
    assert oa.json()["score"] == 73
    assert roll.json()["recommendation"] == "hold" and roll.json()["source"] == "mock"


async def test_the_routes_never_answer_5xx_for_an_evaluator_failure(monkeypatch, client):
    async def boom(req):
        raise RuntimeError("unexpected")

    monkeypatch.setattr("app.api.report_router.evaluate_session", boom)
    monkeypatch.setattr("app.api.report_router.rollup", boom)
    monkeypatch.setattr("app.api.report_router.get_agent_runner", lambda agent_name: None)
    session = await client.post("/api/v1/reports/session", json={"session_type": "screening"})
    roll = await client.post("/api/v1/reports/rollup", json={"phases": []})
    bad = await client.post("/api/v1/reports/session", json={"session_type": "bogus"})
    assert session.status_code == 200 and session.json()["source"] == "fallback"
    assert roll.status_code == 200 and roll.json()["summary"] == "AI evaluation unavailable."
    assert bad.status_code == 422  # a bad request is still the caller's error
