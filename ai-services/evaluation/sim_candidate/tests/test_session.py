"""The session driver on a scripted interviewer and a fake candidate (no model, no network)."""
import pytest

from app.contracts import AgentReply
from app.llm.errors import LlmBudgetExceeded
from evaluation.sim_candidate import session as session_mod
from evaluation.sim_candidate.fakes import ScriptedInterview, follow_reply, main_reply
from evaluation.sim_candidate.personas import PERSONAS, draw
from evaluation.sim_candidate.session import MAIN_INDICES, build_spec, pairs, run_session


def answer_fn_recording(seen):
    def answer(persona, answer_type, agent_text, history):
        seen.append((answer_type, agent_text, len(history)))
        return f"tra loi {len(seen)} kieu {answer_type}"
    return answer


def script():
    return [main_reply(0, "Cau chinh 1?"), follow_reply("dig", "Cu the hon?"), main_reply(1, "Cau chinh 2?"),
            follow_reply("clarify", "Y ban la sao?"), AgentReply(end_qa=True)]


def test_spec_has_eight_questions_covering_five_competencies():
    spec = build_spec("kha", 0)
    assert len(MAIN_INDICES) == 8 and len(spec.screening.questions) == 8
    assert {q.competency.value for q in spec.screening.questions} == {
        "technical_depth", "problem_solving", "domain_knowledge", "communication", "collaboration"}
    assert spec.session_type.value == "screening" and spec.mode.value == "ai"


def test_session_reaches_qa_alternates_turns_and_ends_ok():
    seen = []
    result = run_session(PERSONAS["kha"], 0, ScriptedInterview(script()), answer_fn_recording(seen))
    assert result.status == "ok"
    assert [t.speaker for t in result.turns] == ["agent", "candidate"] * 4
    assert [t.idx for t in result.turns] == list(range(8))
    assert result.main_planned == 8 and result.main_asked == 2
    assert [t.move for t in result.turns if t.speaker == "agent"] == ["main", "dig", "main", "clarify"]
    assert [t.is_followup for t in result.turns if t.speaker == "agent"] == [False, True, False, True]


def test_move_attribution_is_next_agent_turn():
    seen = []
    result = run_session(PERSONAS["kha"], 3, ScriptedInterview(script()), answer_fn_recording(seen))
    cand = [t for t in result.turns if t.speaker == "candidate"]
    # every candidate turn carries the type drawn for it, and the answer function was asked for exactly that type
    assert [t.answer_type for t in cand] == [s[0] for s in seen]
    kinds = ["main", "followup", "main", "followup"]  # what the agent line before each answer was
    assert [t.answer_type for t in cand] == [draw(PERSONAS["kha"], 3, i, k) for i, k in enumerate(kinds)]
    assert [t.is_followup for t in cand] == [False, True, False, True]
    assert [(c.answer_type, a.move) for c, a in pairs(result.turns)] == [
        (cand[0].answer_type, "dig"), (cand[1].answer_type, "main"), (cand[2].answer_type, "clarify")]
    # the last answer is followed by the end of Q&A, not by an agent line: no reaction to attribute
    assert len(pairs(result.turns)) == 3


def test_answer_function_sees_the_line_it_answers_and_the_history():
    seen = []
    run_session(PERSONAS["gioi"], 0, ScriptedInterview(script()), answer_fn_recording(seen))
    assert [s[1] for s in seen] == ["Cau chinh 1?", "Cu the hon?", "Cau chinh 2?", "Y ban la sao?"]
    assert [s[2] for s in seen] == [1, 3, 5, 7]  # history holds the agent line just said, not yet the answer


def test_evidence_candidate_turns_equal_the_answers_given():
    seen = []
    result = run_session(PERSONAS["kha"], 0, ScriptedInterview(script()), answer_fn_recording(seen))
    ev = result.evidence
    assert ev is not None and ev.mode == "ai" and ev.session_type == "screening"
    said = [t.text for t in ev.transcript if t.speaker == "candidate"]
    assert said == [t.text for t in result.turns if t.speaker == "candidate"]
    assert len(ev.questions) == 8
    assert "Ứng viên giả" not in ev.model_dump_json()  # the candidate's name is never part of the evidence


def test_turn_cap_stops_a_session_that_never_ends():
    interviewer = ScriptedInterview([follow_reply("dig", "Noi them?")], repeat_last=True)
    result = run_session(PERSONAS["kha"], 0, interviewer, answer_fn_recording([]), max_agent_turns=60)
    assert result.status == "turn_cap"
    assert sum(t.speaker == "agent" for t in result.turns) == 60
    assert result.evidence is None


def test_silent_reply_to_an_answer_means_no_question_left_and_ends_ok():
    result = run_session(PERSONAS["kha"], 0, ScriptedInterview([main_reply(0, "Cau 1?"), AgentReply()]),
                         answer_fn_recording([]))
    assert result.status == "ok" and result.main_asked == 1
    assert [t.speaker for t in result.turns] == ["agent", "candidate"]


def test_no_agent_turn_pending_is_stalled(monkeypatch):
    monkeypatch.setattr(session_mod, "_pending_job", lambda driver: None)
    result = run_session(PERSONAS["kha"], 0, ScriptedInterview(script()), answer_fn_recording([]))
    assert result.status == "stalled" and result.evidence is None


def test_qa_that_ends_before_any_question_is_stalled():
    result = run_session(PERSONAS["kha"], 0, ScriptedInterview([AgentReply(end_qa=True)]), answer_fn_recording([]))
    assert result.status == "stalled" and result.turns == []


def test_qa_never_reached_is_stalled(monkeypatch):
    monkeypatch.setattr(session_mod, "PRECHECK_CONSENT", False)  # the device check never passes: no Q&A
    interviewer = ScriptedInterview(script())
    result = run_session(PERSONAS["kha"], 0, interviewer, answer_fn_recording([]))
    assert result.status == "stalled" and result.turns == [] and interviewer.calls == 0


def test_candidate_failure_keeps_the_partial_turns():
    def failing(persona, answer_type, agent_text, history):
        if len(history) > 1:
            raise RuntimeError("model down")
        return "mot cau tra loi"
    result = run_session(PERSONAS["kha"], 0, ScriptedInterview(script()), failing)
    assert result.status == "error" and result.evidence is None
    assert [t.speaker for t in result.turns] == ["agent", "candidate", "agent"]


def test_candidate_budget_stop_is_a_budget_status():
    def broke(persona, answer_type, agent_text, history):
        raise LlmBudgetExceeded("cap")
    result = run_session(PERSONAS["kha"], 0, ScriptedInterview(script()), broke)
    assert result.status == "budget"


def test_interviewer_failure_is_an_error_status():
    interviewer = ScriptedInterview(script(), fail_at=2)
    result = run_session(PERSONAS["kha"], 0, interviewer, answer_fn_recording([]))
    assert result.status == "error" and result.evidence is None
    assert [t.speaker for t in result.turns] == ["agent", "candidate", "agent", "candidate"]  # calls 0, 1 worked


def test_empty_candidate_answer_is_an_error():
    result = run_session(PERSONAS["kha"], 0, ScriptedInterview(script()), lambda *a: "   ")
    assert result.status == "error"


@pytest.mark.parametrize("pid", ["gioi", "chatgpt"])
def test_same_inputs_give_the_same_session(pid):
    a = run_session(PERSONAS[pid], 1, ScriptedInterview(script()), answer_fn_recording([]))
    b = run_session(PERSONAS[pid], 1, ScriptedInterview(script()), answer_fn_recording([]))
    assert [t.model_dump() for t in a.turns] == [t.model_dump() for t in b.turns]


def test_real_live_interview_on_a_scripted_model_covers_the_plan():
    """The real LiveInterview (prompt v10, real policy) over the repo's scripted fake LLM: no network."""
    from app.orchestrator.adapters.live import scripted_live_interview
    from app.orchestrator.scenario import LiveInterviewSpec

    port = scripted_live_interview(LiveInterviewSpec(prompt_version="v10"))
    long = "Dạ em nghĩ là nên đo trước rồi mới sửa, vì nếu đoán thì dễ sai và mất thời gian của cả nhóm."
    result = run_session(PERSONAS["kha"], 0, port, lambda p, t, a, h: long)
    assert result.status == "ok" and result.main_asked == result.main_planned == 8
    assert {t.move for t in result.turns if t.speaker == "agent"} <= {"main", "clarify", "dig", "challenge"}
    assert result.evidence is not None and len(result.evidence.questions) == 8
