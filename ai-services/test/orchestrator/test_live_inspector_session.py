"""LiveInspector.evaluate_session: the v2 path with a fake LLM client (no network, no .env, no real budget spend)."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from app.agents.inspector.domain.session_eval import SessionSheet, SheetColumn
from app.contracts import (
    EvidenceCoding,
    EvidenceJob,
    EvidenceJudge,
    EvidenceJudgeGroup,
    EvidenceQuiz,
    EvidenceTurn,
    ScoreColumn,
    SessionEvidence,
)
from app.llm.errors import LlmBudgetExceeded, LlmConfigError, LlmTransportError
from app.orchestrator.adapters.live import inspector as live_inspector
from app.orchestrator.adapters.live.inspector import LiveInspector
from app.orchestrator.ports import ProviderUnavailable, RateLimited


@pytest.fixture(autouse=True)
def _real_path(monkeypatch):
    """The tests here are the real path: a machine with LLM_PROVIDER=mock must not switch them to the mock."""
    from app.orchestrator.adapters.live import inspector as live

    monkeypatch.setattr(live, "get_agent_runner", lambda agent: None)


class FakeLlm:
    """Stands in for LlmClient: records the call, returns a fixed sheet or raises."""

    def __init__(self, sheet: SessionSheet | None = None, error: BaseException | None = None) -> None:
        self.sheet = sheet or SessionSheet(headline="h", summary="tóm tắt")
        self.error = error
        self.calls: list[dict] = []
        self.settings = SimpleNamespace(
            for_agent=lambda agent: SimpleNamespace(model="google/gemma-4-31b-it")
        )

    def call_with_record(self, agent, messages, result_type, *, interview_id=None):
        self.calls.append({"agent": agent, "messages": messages, "interview_id": interview_id})
        if self.error is not None:
            raise self.error
        return self.sheet, None


def screening(text: str = "Toi do log truoc va chay lai test") -> SessionEvidence:
    return SessionEvidence(
        evidence_version=1, session_id="s-1", application_id="a-1", session_type="screening", mode="ai",
        language="vi", job=EvidenceJob(position="Backend", level="junior", jd_text="Python"), t0=0.0,
        transcript=[
            EvidenceTurn(turn=0, speaker="agent", text="Ban da xu ly the nao?", start_s=1, end_s=1, section="qa"),
            EvidenceTurn(turn=1, speaker="candidate", text=text, start_s=2, end_s=9, section="qa"),
        ],
    )


def oa() -> SessionEvidence:
    return SessionEvidence(
        evidence_version=1, session_id="s-oa", application_id="a-1", session_type="oa", language="en",
        job=EvidenceJob(position="Backend", level="junior", jd_text="Python"), t0=0.0,
        quiz=EvidenceQuiz(correct=1, total=2),
        coding=[EvidenceCoding(
            problem_id="p1", version=1, title="Bai 1", closed_reason="submitted", final_code="print(1)",
            judge=EvidenceJudge(status="ok", groups={"sample": EvidenceJudgeGroup(passed=2, total=2)}, score=88,
                                judge_version="1.0.0"),
        )],
    )


def _sheet(*columns: SheetColumn) -> SessionSheet:
    return SessionSheet(headline="h", summary="tóm tắt", columns=list(columns))


def test_screening_grades_through_the_llm_and_returns_five_columns():
    llm = FakeLlm(_sheet(SheetColumn(name=ScoreColumn.problem_solving, score=4, assessed=True,
                                     rationale="ro", evidence="chay lai test")))
    contract = LiveInspector(llm=llm).evaluate_session(screening())
    assert [c.name for c in contract.scorecard.competencies] == [c.value for c in ScoreColumn]
    assert contract.scorecard.competencies[2].evidence == "chay lai test"
    assert contract.model == "google/gemma-4-31b-it"
    assert contract.prompt_version != "unknown"
    assert contract.interview_id == "s-1"
    assert llm.calls[0]["agent"] == "inspector" and llm.calls[0]["interview_id"] == "s-1"


def test_oa_never_takes_llm_numbers_and_still_gets_a_comment():
    liar = SessionSheet(summary="Quiz 1/2.", code_review="Code gọn.", columns=[
        SheetColumn(name=ScoreColumn.technical_depth, score=5, assessed=True, rationale="x"),
        SheetColumn(name=ScoreColumn.collaboration, score=5, assessed=True, rationale="x"),
    ])
    llm = FakeLlm(liar)
    contract = LiveInspector(llm=llm, code_review=False).evaluate_session(oa())  # the code review: its own tests
    cols = {c.name: c for c in contract.scorecard.competencies}
    assert cols["technical_depth"].score == pytest.approx(2.5)
    assert cols["problem_solving"].score == pytest.approx(4.4)
    assert not cols["collaboration"].assessed
    assert contract.scorecard.summary == "Code gọn."
    assert len(llm.calls) == 1  # one call: the comment


def test_prompt_is_identical_when_only_integrity_differs():
    from app.contracts import EvidenceCheckpoint, EvidenceIntegrity

    marked = screening().model_copy(update={"integrity": EvidenceIntegrity(
        checkpoints=[EvidenceCheckpoint(checkpoint_id="cp-XYZ", kind="tab_leave", start_s=3, end_s=5)],
        counts={"tab_leaves": 4},
    )})
    first, second = FakeLlm(), FakeLlm()
    LiveInspector(llm=first).evaluate_session(screening())
    LiveInspector(llm=second).evaluate_session(marked)
    assert first.calls[0]["messages"] == second.calls[0]["messages"]


def test_provider_429_becomes_rate_limited():
    llm = FakeLlm(error=LlmTransportError("HTTP 429: slow down", status_code=429))
    with pytest.raises(RateLimited):
        LiveInspector(llm=llm).evaluate_session(screening())


@pytest.mark.parametrize("status", [401, 402])
def test_provider_refusing_every_call_becomes_provider_unavailable(status):
    # I5: no credit / a bad key: every session would be refused, so the queue must wait, not count an attempt.
    original = LlmTransportError(f"HTTP {status}: refused", status_code=status)
    with pytest.raises(ProviderUnavailable) as info:
        LiveInspector(llm=FakeLlm(error=original)).evaluate_session(screening())
    assert info.value.__cause__ is original
    assert not isinstance(info.value, RateLimited)


def test_403_is_a_per_session_refusal_and_stays_the_original_error():
    # On OpenRouter 403 means this input was flagged by moderation: one session's problem, not a provider outage.
    original = LlmTransportError("HTTP 403: input flagged", status_code=403)
    with pytest.raises(LlmTransportError) as info:
        LiveInspector(llm=FakeLlm(error=original)).evaluate_session(screening())
    assert info.value is original


def test_missing_api_key_becomes_provider_unavailable():
    original = LlmConfigError("environment variable for the API key is not set")
    with pytest.raises(ProviderUnavailable) as info:
        LiveInspector(llm=FakeLlm(error=original)).evaluate_session(screening())
    assert info.value.__cause__ is original


def test_429_stays_rate_limited_and_500_stays_the_original_error():
    with pytest.raises(RateLimited):
        LiveInspector(llm=FakeLlm(error=LlmTransportError("x", status_code=429))).evaluate_session(screening())
    original = LlmTransportError("HTTP 500: boom", status_code=500)
    with pytest.raises(LlmTransportError) as info:
        LiveInspector(llm=FakeLlm(error=original)).evaluate_session(screening())
    assert info.value is original


def test_provider_unavailable_logs_one_warning_with_the_session_id_and_status_only(caplog):
    secret = "sk-SECRET-KEY-VALUE"
    error = LlmTransportError(f"HTTP 401: bad key {secret}", status_code=401)
    with caplog.at_level(logging.INFO, logger="app.orchestrator.adapters.live.inspector"):
        with pytest.raises(ProviderUnavailable):
            LiveInspector(llm=FakeLlm(error=error)).evaluate_session(screening())
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    assert "s-1" in text and "401" in text and secret not in text


def test_other_transport_error_stays_an_ordinary_error():
    llm = FakeLlm(error=LlmTransportError("connection failed: x", status_code=None))
    with pytest.raises(LlmTransportError) as info:
        LiveInspector(llm=llm).evaluate_session(screening())
    assert not isinstance(info.value, RateLimited)


def test_spent_session_budget_is_not_a_rate_limit():
    llm = FakeLlm(error=LlmBudgetExceeded("budget spent"))
    with pytest.raises(LlmBudgetExceeded):
        LiveInspector(llm=llm).evaluate_session(screening())


def test_real_path_needs_budget_and_logger():
    with pytest.raises(ValueError):
        LiveInspector().evaluate_session(screening())


def test_log_has_ids_and_counts_only(caplog):
    secret = "bi mat ung vien ABC123"
    answer = SessionSheet(headline=secret, summary=secret, columns=[
        SheetColumn(name=ScoreColumn.problem_solving, score=3, assessed=True, rationale=secret),
    ])
    llm = FakeLlm(answer)
    with caplog.at_level(logging.INFO, logger="app.orchestrator.adapters.live.inspector"):
        LiveInspector(llm=llm).evaluate_session(screening(text=secret))
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "s-1" in text
    assert secret not in text
    assert "rec=" not in text  # the v2 log shows no 5-level label


def test_mock_provider_grades_with_the_mock_and_makes_no_call(monkeypatch):
    from app.orchestrator.adapters.live import inspector as live

    monkeypatch.setattr(live, "get_agent_runner", lambda agent: object())  # LLM_PROVIDER=mock
    llm = FakeLlm(error=AssertionError("the real model must not be called in mock mode"))
    contract = LiveInspector(llm=llm).evaluate_session(screening())
    assert contract.interview_id == "s-1"
    assert llm.calls == []


# ---- one re-grade when the answer leaves asked-for columns unscored


class SeqLlm(FakeLlm):
    """Answers each call from a list: a sheet is returned, an exception is raised."""

    def __init__(self, *answers: SessionSheet | BaseException) -> None:
        super().__init__()
        self.answers = list(answers)

    def call_with_record(self, agent, messages, result_type, *, interview_id=None):
        self.calls.append({"agent": agent, "messages": messages, "interview_id": interview_id})
        answer = self.answers[len(self.calls) - 1]
        if isinstance(answer, BaseException):
            raise answer
        return answer, None


def _with_question(*competencies: str) -> SessionEvidence:
    """A screening session (ai) where one question per given competency was asked; the candidate answered."""
    from app.contracts import EvidenceQuestion

    questions = [
        EvidenceQuestion(id=f"q{i}", text=f"Cau {i}", competency=c, source="hr", asked=True)
        for i, c in enumerate(competencies, start=1)
    ]
    return screening().model_copy(update={"questions": questions})


def _scored(*names: ScoreColumn) -> SessionSheet:
    return _sheet(*(SheetColumn(name=n, score=3, assessed=True, rationale="r") for n in names))


_DEADLINE = 240.0  # what the grading loop passes with its default 300 s watchdog
_EMPTY = SessionSheet(headline="h", summary="tom tat")
_PS, _CM, _TD = ScoreColumn.problem_solving, ScoreColumn.communication, ScoreColumn.technical_depth


def _assessed(contract) -> set[str]:
    return {c.name for c in contract.scorecard.competencies if c.assessed}


def test_an_incomplete_answer_is_graded_once_more_and_the_complete_one_kept():
    llm = SeqLlm(_EMPTY, _scored(_PS))
    contract = LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(screening())
    assert len(llm.calls) == 2
    assert llm.calls[0]["messages"] == llm.calls[1]["messages"]
    assert _assessed(contract) == {"problem_solving"}


def test_two_incomplete_answers_keep_the_one_with_fewer_columns_missing():
    evidence = _with_question("problem_solving", "technical_depth")
    evidence = evidence.model_copy(update={"weights": {}})
    llm = SeqLlm(_EMPTY, _scored(_TD))  # first misses both, second misses one
    contract = LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(evidence)
    assert len(llm.calls) == 2
    assert _assessed(contract) == {"technical_depth"}


def test_a_tie_keeps_the_first_answer():
    evidence = _with_question("problem_solving", "technical_depth").model_copy(update={"weights": {}})
    llm = SeqLlm(_scored(_TD), _scored(_CM))  # both miss one asked column
    contract = LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(evidence)
    assert len(llm.calls) == 2
    assert _assessed(contract) == {"technical_depth"}


def test_two_equally_incomplete_answers_raise_nothing_and_stop_at_two_calls():
    llm = SeqLlm(_EMPTY, _EMPTY, _scored(_PS))
    contract = LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(screening())
    assert len(llm.calls) == 1 + live_inspector._REGRADE_CALLS == 2
    assert _assessed(contract) == set()


def test_a_complete_first_answer_is_one_call():
    llm = SeqLlm(_scored(_PS), _EMPTY)
    LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(screening())
    assert len(llm.calls) == 1


def test_a_failing_second_call_keeps_the_first_answer():
    first = _scored(_CM)  # misses problem_solving, which was asked
    llm = SeqLlm(first, LlmTransportError("HTTP 500: boom", status_code=500))
    contract = LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(_with_question("problem_solving"))
    assert len(llm.calls) == 2
    assert _assessed(contract) == {"communication"}


@pytest.mark.parametrize("error", [LlmBudgetExceeded("cap"), ValueError("bad sheet")])
def test_a_spent_budget_or_any_ordinary_error_on_the_second_call_keeps_the_first_answer(error):
    llm = SeqLlm(_EMPTY, error)
    contract = LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(screening())
    assert _assessed(contract) == set()


def test_a_429_on_the_second_call_still_means_rate_limited():
    llm = SeqLlm(_EMPTY, LlmTransportError("HTTP 429", status_code=429))
    with pytest.raises(RateLimited):
        LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(screening())


@pytest.mark.parametrize("error", [LlmTransportError("HTTP 402", status_code=402), LlmConfigError("no key")])
def test_a_provider_refusal_on_the_second_call_still_means_provider_unavailable(error):
    llm = SeqLlm(_EMPTY, error)
    with pytest.raises(ProviderUnavailable):
        LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(screening())


def _timed(monkeypatch, *ticks: float) -> None:
    """Fake clock for the module under test; replaces its ``time``, not ``time.monotonic`` (asyncio reads that too)."""
    clock = iter(ticks)
    monkeypatch.setattr(live_inspector, "time", SimpleNamespace(monotonic=lambda: next(clock)))


def _with_limit(llm: SeqLlm, timeout_s: float) -> SeqLlm:
    llm.settings = SimpleNamespace(for_agent=lambda agent: SimpleNamespace(model="m", timeout_s=timeout_s))
    return llm


def test_no_second_call_when_the_first_was_too_slow_to_fit_the_deadline(monkeypatch):
    _timed(monkeypatch, 0.0, 100.0, 100.0, 100.0)
    llm = _with_limit(SeqLlm(_EMPTY, _scored(_PS)), 180)
    LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(screening())
    assert len(llm.calls) == 1  # 100 s + the 180 s call limit would pass the deadline


def test_a_second_call_is_made_when_it_fits_the_deadline(monkeypatch):
    _timed(monkeypatch, 0.0, 50.0, 50.0, 60.0, 60.0)
    llm = _with_limit(SeqLlm(_EMPTY, _scored(_PS)), 180)
    LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(screening())
    assert len(llm.calls) == 2  # 50 s + 180 s fits 240 s


def test_the_deadline_is_the_callers_not_a_fixed_one(monkeypatch):
    """The bridge route gives 170 s and caps the call at 150 s: a first call of 20 s must not get a second one."""
    from app.agents.bridge.evaluate import REGRADE_DEADLINE_S

    _timed(monkeypatch, 0.0, 20.0, 20.0, 20.0)
    llm = _with_limit(SeqLlm(_EMPTY, _scored(_PS)), 150)
    LiveInspector(llm=llm, regrade_deadline_s=REGRADE_DEADLINE_S).evaluate_session(screening())
    assert len(llm.calls) == 1


def test_a_lowered_attempt_watchdog_lowers_the_deadline(monkeypatch):
    from app.orchestrator.adapters.live import session_ports

    monkeypatch.delenv("GRADER_LEASE_S", raising=False)
    monkeypatch.setenv("GRADER_ATTEMPT_TIMEOUT_S", "200")
    low = session_ports._grading_deadline_s()
    monkeypatch.delenv("GRADER_ATTEMPT_TIMEOUT_S")
    assert low == 140.0 and session_ports._grading_deadline_s() == 240.0


def test_the_grading_ports_hand_the_inspector_its_deadline(monkeypatch):
    """Dropping ``regrade_deadline_s`` from ``live_session_ports`` would silently turn the re-grade off."""
    from app.orchestrator.adapters.live import session_ports

    monkeypatch.delenv("GRADER_ATTEMPT_TIMEOUT_S", raising=False)
    monkeypatch.delenv("GRADER_LEASE_S", raising=False)
    monkeypatch.setattr(session_ports, "shared_call_logger", lambda: object())
    assert session_ports.live_session_ports().inspector._regrade_deadline_s == 240.0
    monkeypatch.setenv("GRADER_ATTEMPT_TIMEOUT_S", "200")
    assert session_ports.live_session_ports().inspector._regrade_deadline_s == 140.0


def test_a_refused_re_grade_with_nothing_usable_is_logged_as_raised(caplog):
    llm = SeqLlm(_EMPTY, LlmTransportError("HTTP 429", status_code=429))
    with caplog.at_level(logging.WARNING, logger="app.orchestrator.adapters.live.inspector"):
        with pytest.raises(RateLimited):
            LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(screening())
    assert "nothing usable in hand, raised" in " ".join(r.getMessage() for r in caplog.records)


def test_without_a_deadline_the_answer_is_never_graded_twice():
    llm = SeqLlm(_EMPTY, _scored(_PS))
    LiveInspector(llm=llm).evaluate_session(screening())
    assert len(llm.calls) == 1


def test_a_429_on_the_second_call_keeps_a_first_answer_the_loop_would_accept():
    llm = SeqLlm(_scored(_CM), LlmTransportError("HTTP 429", status_code=429))  # asked problem_solving is missing
    contract = LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(_with_question("problem_solving"))
    assert len(llm.calls) == 2
    assert _assessed(contract) == {"communication"}


@pytest.mark.parametrize("error", [LlmTransportError("HTTP 402", status_code=402), LlmConfigError("no key")])
def test_a_provider_refusal_on_the_second_call_keeps_a_first_answer_the_loop_would_accept(error):
    llm = SeqLlm(_scored(_CM), error)
    contract = LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(_with_question("problem_solving"))
    assert _assessed(contract) == {"communication"}


def test_a_429_with_a_first_answer_of_zero_weight_columns_only_still_raises():
    """Only a weight-0 column assessed: ``column_check`` counts nothing, so the loop refuses it; wait instead."""
    evidence = screening().model_copy(update={"weights": {"communication": 1.0}})
    llm = SeqLlm(_scored(ScoreColumn.collaboration), LlmTransportError("HTTP 429", status_code=429))
    with pytest.raises(RateLimited):
        LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(evidence)


def test_regrade_log_has_ids_and_column_names_only(caplog):
    secret = "bi mat ung vien ABC123"
    llm = SeqLlm(_EMPTY, _scored(_PS))
    with caplog.at_level(logging.WARNING, logger="app.orchestrator.adapters.live.inspector"):
        LiveInspector(llm=llm, regrade_deadline_s=_DEADLINE).evaluate_session(screening(text=secret))
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "s-1" in text and "problem_solving" in text and "fixed" in text
    assert secret not in text
