"""The session driver on a scripted interviewer and a fake candidate (no model, no network)."""
import pytest

from app.contracts import AgentReply
from app.llm.errors import LlmBudgetExceeded
from evaluation.sim_candidate import session as session_mod
from evaluation.sim_candidate.candidate import type_ok
from evaluation.sim_candidate.cv import cv_text
from evaluation.sim_candidate.fakes import ScriptedInterview, follow_reply, main_reply
from evaluation.sim_candidate.personas import PERSONAS, draw
from evaluation.sim_candidate.session import MAIN_INDICES, Turn, build_spec, pairs, run_session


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
    # the plan ends after the last answer: that is a reaction too, an agent turn with no text (``end_qa``)
    assert [t.speaker for t in result.turns] == ["agent", "candidate"] * 4 + ["agent"]
    assert [t.idx for t in result.turns] == list(range(9))
    assert result.main_planned == 8 and result.main_asked == 2
    assert [t.move for t in result.turns if t.speaker == "agent"] == ["main", "dig", "main", "clarify", "end_qa"]
    assert [t.is_followup for t in result.turns if t.speaker == "agent"] == [False, True, False, True, False]
    assert result.turns[-1].text == ""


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
        (cand[0].answer_type, "dig"), (cand[1].answer_type, "main"), (cand[2].answer_type, "clarify"),
        (cand[3].answer_type, "end_qa")]  # the last answer's reaction is the end of Q&A: never dropped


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
    assert [t.speaker for t in result.turns] == ["agent", "candidate", "agent"]
    assert result.turns[-1].move == "end_qa"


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
    assert {t.move for t in result.turns if t.speaker == "agent"} <= {"main", "clarify", "dig", "challenge", "end_qa"}
    assert result.evidence is not None and len(result.evidence.questions) == 8


LONG_ANSWER = ("Dạ em sẽ đo trước để biết thời gian nằm ở đâu rồi sửa từng chỗ và đo lại, vì nếu đoán mò thì dễ mất thời "
               "gian của cả nhóm mà chưa chắc đã đúng chỗ cần sửa.")


def scripted_live(persona_id, run_idx=0):
    from app.orchestrator.adapters.live import scripted_live_interview
    from app.orchestrator.scenario import LiveInterviewSpec

    port = scripted_live_interview(LiveInterviewSpec(prompt_version="v10"))  # a model that probes whenever it may
    return run_session(PERSONAS[persona_id], run_idx, port, lambda p, t, a, h: LONG_ANSWER)


def test_every_answer_has_a_reaction_with_the_real_interviewer():
    result = scripted_live("kha")
    answers = [t for t in result.turns if t.speaker == "candidate"]
    assert len(pairs(result.turns)) == len(answers) > 8  # the last answer's end_qa included
    assert result.turns[-1].move == "end_qa" and result.turns[-1].text == ""


def test_policy_lines_are_told_apart_from_the_models_own_choice():
    """A model that probes at every chance: the move-ons are forced by the follow-up quota, not chosen."""
    turns = [t for t in scripted_live("chatgpt").turns if t.speaker == "agent"]
    probes = [t for t in turns if t.move == "clarify"]
    assert probes and all(t.choice == "model" and t.final_source == "llm" for t in probes)
    forced = [t for t in turns if t.move in ("main", "end_qa") and t.quota_used is not None and t.quota_used >= 2]
    assert forced and all(t.choice == "policy" and t.reason == "quota" and t.quota_limit == 2 for t in forced)
    assert all(t.quota_used < t.quota_limit for t in probes)  # the model is asked only while the quota has room


def test_scripted_probing_model_scores_full_marks_over_free_choices_only():
    """C1: sach_vo answered by a model that always probes. Counting the forced move-ons gave 70%; free choices only: 100%."""
    from evaluation.sim_candidate.metrics import Record, reactions, summarize

    result = scripted_live("chatgpt")
    rec = Record(persona="chatgpt", run_idx=0, status="ok", main_planned=8, main_asked=result.main_asked,
                 reactions=reactions(result.turns), overall=3.0)
    o = summarize([rec])["overall"]
    assert o["by_type"]["sach_vo"]["rate"] == 1.0 and o["by_type"]["sach_vo"]["wrong"] == 0
    assert o["followup_after_thin"]["rate"] == 1.0
    assert o["excluded"]["policy"]["quota"] >= 7  # the forced move-ons, counted apart with their reason


def test_a_guard_fallback_that_moves_on_is_a_move_on_not_a_probe():
    from app.contracts import AgentReply, GuardResult, QuestionDraft, QuestionSource

    fallback = AgentReply(text="Câu chính 2?", log=QuestionDraft(
        source=QuestionSource.generated, guard=GuardResult.fallback, move="dig", main_index=1,
        final_source="safe_fallback"))
    result = run_session(PERSONAS["kha"], 0, ScriptedInterview([main_reply(0, "Cau 1?"), fallback]),
                         answer_fn_recording([]))
    line = result.turns[2]
    assert (line.move, line.attempted_move, line.choice, line.is_followup) == ("main", "dig", "fallback", False)


def test_candidate_turns_carry_type_check_du_count_and_detector_hits():
    answers = iter(["Dạ em không biết ạ.", LONG_ANSWER, LONG_ANSWER, LONG_ANSWER])
    persona = PERSONAS["kha"]
    result = run_session(persona, 0, ScriptedInterview(script()), lambda *a: next(answers))
    cand = [t for t in result.turns if t.speaker == "candidate"]
    assert cand[0].hits and "admits_unknown" in cand[0].hits
    assert [t.type_ok for t in cand] == [type_ok(t.answer_type, t.text) for t in cand]
    assert [t.du_on_main for t in cand][0] == (1 if cand[0].answer_type == "du" else 0)


def test_du_on_main_counts_du_answers_since_the_last_main_question():
    from evaluation.sim_candidate.session import _du_on_main

    turns = [Turn(idx=0, speaker="agent", text="q", move="main", main_index=0),
             Turn(idx=1, speaker="candidate", text="a", answer_type="du", du_on_main=1),
             Turn(idx=2, speaker="agent", text="f", move="dig")]
    assert _du_on_main(turns, "du") == 2 and _du_on_main(turns, "mong") == 1
    turns += [Turn(idx=3, speaker="agent", text="q2", move="main", main_index=1)]
    assert _du_on_main(turns, "du") == 1


def test_the_cv_plan_reaches_the_interviewer_before_the_candidate_joins():
    seen = {}

    class Spy(ScriptedInterview):
        def next_turn(self, ctx, trigger):
            seen.setdefault("plan", ctx.plan)
            seen.setdefault("cv", ctx.request.cv)
            return super().next_turn(ctx, trigger)

    run_session(PERSONAS["yeu"], 0, Spy(script()), answer_fn_recording([]))
    assert seen["plan"] is not None and [s.name for s in seen["plan"].jd_skills][:3] == ["FastAPI", "PostgreSQL", "Docker"]
    assert seen["cv"] == cv_text("yeu") and seen["plan"].skill_evidence[0].name == "Python"
    assert cv_text("gioi") != cv_text("yeu")


def test_an_unexpected_exception_keeps_the_partial_turns_as_an_error():
    class Boom(ScriptedInterview):
        def next_turn(self, ctx, trigger):
            if self.calls >= 1:
                self.calls += 1
                raise KeyboardInterrupt  # not an Exception: must not be swallowed
            return super().next_turn(ctx, trigger)

    with pytest.raises(KeyboardInterrupt):
        run_session(PERSONAS["kha"], 0, Boom(script()), answer_fn_recording([]))

    def bad(persona, answer_type, agent_text, history):
        return None  # .strip() on None: an unexpected AttributeError inside the session
    result = run_session(PERSONAS["kha"], 0, ScriptedInterview(script()), bad)
    assert result.status == "error" and result.error == "AttributeError" and len(result.turns) == 1


def scripted_model_says(move, persona_id, answer):
    """The real LiveInterview (prompt v10) over a scripted model that answers every turn with ``move``."""
    from app.orchestrator.adapters.live import scripted_live_interview
    from app.orchestrator.scenario import LiveInterviewSpec

    spec = LiveInterviewSpec(prompt_version="v10", turns=[{"move": move, "question": "Bạn nói thêm nhé?"}] * 60)
    return run_session(PERSONAS[persona_id], 0, scripted_live_interview(spec), lambda p, t, a, h: answer)


def test_a_model_next_replaced_by_the_thin_answer_rule_is_scored_as_the_models_move_on():
    """N1: the model says ``next`` after a 5-word answer; the policy swaps in a fixed re-ask. The model's choice is a
    move-on (wrong after a thin answer), so the line must stay in the scored set as ``next``."""
    from evaluation.sim_candidate.metrics import Record, classify, reactions, summarize

    result = scripted_model_says("next", "kha", "Dạ em dùng index ạ.")
    line = next(t for t in result.turns if t.speaker == "agent" and t.said_move == "answer_reask")
    assert (line.move, line.choice, line.attempted_move) == ("next", "model", "next")
    assert classify("mong", line.move) == "sai" and classify("khong_biet", line.move) == "dung"
    rec = Record(persona="kha", run_idx=0, status="ok", main_planned=8, reactions=reactions(result.turns), overall=3.0)
    o = summarize([rec])["overall"]
    assert o["by_type"]["mong"]["wrong"] >= 1 and o["by_type"]["mong"]["correct"] == 0  # the wrong move-on is counted
    assert "answer_reask" not in o["excluded"]["policy"]


def test_a_model_hint_request_turned_into_a_fixed_line_is_still_the_models_choice():
    result = scripted_model_says("hint_request", "kha", LONG_ANSWER)
    lines = [t for t in result.turns if t.speaker == "agent" and t.move == "hint_request"]
    assert lines and all(t.choice == "model" for t in lines)


def test_policy_lines_without_a_model_call_stay_policy_lines():
    result = scripted_live("kha")  # scripted model that probes; the pre-written mains carry no model call
    mains = [t for t in result.turns if t.speaker == "agent" and t.move == "main"]
    assert mains and all(t.choice == "policy" for t in mains)


def test_the_model_that_wrote_the_line_is_recorded():
    lines = [t for t in scripted_live("chatgpt").turns if t.speaker == "agent" and t.move == "clarify"]
    assert lines and {t.model for t in lines} == {"scripted/interview"}
    assert all(t.model is None for t in scripted_live("chatgpt").turns if t.speaker == "agent" and t.move == "main"
               and t.choice == "policy")


@pytest.mark.parametrize("choice,move,attempted,used,limit,reason", [
    ("policy", "main", "admits_unknown", 2, 2, "admits_unknown"),  # the "không biết" rule runs before the quota
    ("policy", "main", "no_answer", 0, 2, "no_answer"),
    ("policy", "main", None, 2, 2, "quota"),
    ("policy", "end_qa", None, 2, 2, "quota"),
    ("policy", "main", None, 1, 2, "next_main"),
    ("policy", "encourage_unknown", None, 0, 2, "encourage_unknown"),
    ("model", "dig", None, 0, 2, None),
])
def test_reason_of_a_policy_line(choice, move, attempted, used, limit, reason):
    from evaluation.sim_candidate.session import _reason

    assert _reason(choice, move, attempted, used, limit) == reason


def test_every_persona_cv_is_realistic_and_chatgpt_gets_the_kha_cv():
    from evaluation.sim_candidate.cv import cv_plan

    assert cv_text("chatgpt") == cv_text("kha") and cv_plan("chatgpt") == cv_plan("kha")
    for pid in PERSONAS:  # no CV may say what the answers are supposed to reveal
        assert "chưa ghi dự án" not in cv_text(pid).casefold() and "khóa học" not in cv_text(pid).casefold()
