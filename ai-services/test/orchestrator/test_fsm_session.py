"""Inside the session: quiz → Q&A → coding, clocks, disconnects, HR, signals.

Intern defaults (I31): quiz 8 questions / 8', Q&A 10', items easy 15' + easy 15'.
at_state times: quiz deadline T0+540; Q&A starts T0+120 (deadline T0+720);
coding starts T0+121 (first item deadline T0+1021).
"""

from app.contracts import (
    Resume,
    AgentFailed,
    AgentSpoke,
    AgentTurn,
    AssignmentReady,
    CandidateLeft,
    CandidateRejoined,
    CandidateSpoke,
    CodeRun,
    CodeSnapshot,
    EndReason,
    EpisodesDetected,
    GuardResult,
    HrChoice,
    HrDecision,
    InterviewState as S,
    LinkReady,
    PartSubmitted,
    PrecheckResult,
    ProctorEpisode,
    ProctorSignal,
    QuestionDraft,
    QuestionSource,
    QuizAnswered,
    SeniorityLevel,
    SessionPhase,
    Severity,
    SignalReceived,
    TestFailure,
    Tick,
    Variant,
    flatten_files,
)
from app.orchestrator.config import directive_for
from app.orchestrator.fsm import planned_qa, transition
from test.orchestrator.factories import RULES, T0, apply, at_state, make_assignment


def _types(step):
    return [e.type for e in step.effects]


def _signal(ts, kind="tab_switch"):
    return SignalReceived(ts=ts, signal=ProctorSignal(kind=kind, severity=Severity.high, ts=ts))


# --- quiz -------------------------------------------------------------------

def test_quiz_grading_records_missed_skills():
    ctx = apply(at_state(S.in_quiz),
                QuizAnswered(ts=T0 + 70, index=0, choice="A"),   # right (sql)
                QuizAnswered(ts=T0 + 71, index=1, choice="B"),   # wrong (docker)
                PartSubmitted(ts=T0 + 100))
    res = ctx.quiz_result
    assert (res.correct, res.total, res.early) == (1, 8, True)
    assert res.wrong_skills == ["docker", "sql"]            # first-miss order, for the report
    assert ctx.state == S.in_qa and ctx.deadline == T0 + 100 + 600  # no carry-over (#22)


def test_the_quiz_does_not_change_the_qa_questions():
    for variant in Variant:  # I13 dropped: every JD skill already has its own Q&A question
        assert [q.purpose.value for q in planned_qa(at_state(S.in_qa, variant=variant))] == ["main", "check"]


def test_quiz_timeout_moves_on_without_early_flag():
    ctx = apply(at_state(S.in_quiz), Tick(ts=T0 + 540))
    assert ctx.state == S.in_qa and ctx.quiz_result.early is False and ctx.deadline == T0 + 1140


def test_answer_outside_the_quiz_range_is_refused():
    assert transition(at_state(S.in_quiz), QuizAnswered(ts=T0 + 70, index=8, choice="A"), RULES).rejected


# --- Q&A --------------------------------------------------------------------

def test_two_minute_warning_once_and_last_question_flag():
    step = transition(at_state(S.in_qa), Tick(ts=T0 + 600), RULES)  # deadline T0+720
    assert _types(step) == ["timer_warning"] and step.ctx.qa_last_question
    assert transition(step.ctx, Tick(ts=T0 + 610), RULES).effects == []


def test_answer_asks_for_the_next_turn_and_the_question_is_logged():
    draft = QuestionDraft(source=QuestionSource.prewritten, guard=GuardResult.not_applicable)
    ctx = apply(at_state(S.in_qa), AgentTurn(ts=T0 + 130, trigger="qa_start", text="Câu 1?", log=draft))
    step = transition(ctx, CandidateSpoke(ts=T0 + 160, text="Em sẽ thêm index"), RULES)
    assert _types(step) == ["request_agent_turn"] and step.effects[0].trigger == "qa_answer"
    log = step.ctx.question_log[0]
    assert (log.turn_index, log.phase, log.variant, log.source) == (0, SessionPhase.qa, Variant.V3, QuestionSource.prewritten)
    assert [t.role for t in step.ctx.transcript.turns] == ["agent", "candidate"]


def test_agent_with_nothing_left_ends_qa():
    step = transition(at_state(S.in_qa), AgentTurn(ts=T0 + 200, trigger="qa_answer", text=None), RULES)
    assert step.ctx.state == S.in_coding
    assert _types(step) == ["part_intro", "request_agent_turn"] and step.effects[0].items == 2


def test_time_up_while_answering_waits_for_the_answer():
    ctx = apply(at_state(S.in_qa), AgentTurn(ts=T0 + 700, trigger="qa_answer", text="Câu cuối nhé: ..."),
                Tick(ts=T0 + 720))
    assert ctx.state == S.in_qa and ctx.qa_time_up
    ctx = apply(ctx, CandidateSpoke(ts=T0 + 750, text="..."))
    assert ctx.state == S.in_coding and ctx.problem_started_at == T0 + 750


def test_filler_on_last_question_does_not_end_qa():
    ctx = at_state(S.in_qa)
    ctx.qa_last_asked = True
    step = transition(ctx, CandidateSpoke(ts=T0 + 160, text="ừm"), RULES)
    assert step.ctx.state == S.in_qa and [e.trigger for e in step.effects] == ["qa_answer"]


def test_real_answer_on_last_question_still_ends_qa():
    ctx = at_state(S.in_qa)
    ctx.qa_last_asked = True
    step = transition(ctx, CandidateSpoke(ts=T0 + 160, text="Dạ em không biết"), RULES)
    assert step.ctx.state == S.in_coding


def test_silent_candidate_cannot_stall_qa():
    ctx = apply(at_state(S.in_qa), AgentTurn(ts=T0 + 700, trigger="qa_answer", text="?"),
                Tick(ts=T0 + 720 + 120))
    assert ctx.state == S.in_coding and ctx.problem_started_at == T0 + 840


def test_time_up_on_the_agents_turn_goes_straight_to_coding():
    ctx = apply(at_state(S.in_qa), Tick(ts=T0 + 720))
    assert ctx.state == S.in_coding and ctx.problem_started_at == T0 + 720


# --- coding -------------------------------------------------------------------

def test_early_submit_asks_about_complexity_then_starts_the_next_item():
    ctx = apply(at_state(S.in_coding), CodeSnapshot(ts=T0 + 200, code="def solution(): return 1"))
    step = transition(ctx, PartSubmitted(ts=T0 + 300), RULES)
    assert step.ctx.post_problem_open and step.effects[-1].trigger == "problem_submitted"
    res = step.ctx.problem_results[0]
    assert (res.early, res.auto_submitted, res.code) == (True, False, "def solution(): return 1")
    nxt = apply(step.ctx,
                AgentTurn(ts=T0 + 301, trigger="problem_submitted", text="Độ phức tạp là gì, tối ưu được nữa không?"),
                CandidateSpoke(ts=T0 + 330, text="O(n), dùng set thì nhanh hơn"))
    assert nxt.problem_index == 1 and nxt.deadline == T0 + 330 + 15 * 60  # no carry-over (#22)


def test_timeout_submits_the_latest_saved_code():
    ctx = apply(at_state(S.in_coding), CodeSnapshot(ts=T0 + 200, code="draft"))
    step = transition(ctx, Tick(ts=T0 + 1021), RULES)
    res = step.ctx.problem_results[0]
    assert res.auto_submitted and not res.early and res.code == "draft"
    assert _types(step) == ["say", "request_agent_turn"]


def test_project_snapshot_is_what_gets_submitted():
    ctx = at_state(S.in_coding, SeniorityLevel.mid, position="React Developer")
    files = {"/src/App.js": "export default () => null", "/index.js": "import './src/App'"}
    ctx = apply(ctx, CodeSnapshot(ts=T0 + 200, files=files))
    step = transition(ctx, Tick(ts=T0 + 121 + 30 * 60), RULES)  # 30' PROJECT item runs out
    res = step.ctx.problem_results[0]
    assert res.auto_submitted and res.code == flatten_files(files)


def test_no_review_question_starts_the_next_item_now():
    ctx = apply(at_state(S.in_coding), PartSubmitted(ts=T0 + 300),
                AgentTurn(ts=T0 + 300, trigger="problem_submitted", text=None))
    assert ctx.problem_index == 1 and ctx.problem_started_at == T0 + 300


def test_last_item_ends_the_session_with_thanks():
    ctx = at_state(S.in_coding)
    ctx = apply(ctx, PartSubmitted(ts=T0 + 200), AgentTurn(ts=T0 + 200, trigger="problem_submitted", text=None))
    ctx = apply(ctx, PartSubmitted(ts=T0 + 400))
    step = transition(ctx, AgentTurn(ts=T0 + 400, trigger="problem_submitted", text=None), RULES)
    assert step.ctx.state == S.evaluating and len(step.ctx.problem_results) == 2
    assert _types(step) == ["say", "run_evaluation"] and step.ctx.deadline is None


def test_snapshot_after_submit_is_refused():
    ctx = apply(at_state(S.in_coding), PartSubmitted(ts=T0 + 300))
    assert transition(ctx, CodeSnapshot(ts=T0 + 310, code="x"), RULES).rejected


def test_code_run_asks_the_agent():
    step = transition(at_state(S.in_coding), CodeRun(ts=T0 + 250, passed=2, total=5), RULES)
    assert step.effects[0].trigger == "code_run" and step.ctx.last_run.passed == 2


def test_agent_failure_during_coding_pauses_and_freezes_the_item_clock():
    """SOW-08 / D13: paused keeps the place; the item timer does not run while paused."""
    coding = at_state(S.in_coding)
    ctx = apply(coding, AgentFailed(ts=T0 + 200, agent="interview", error="boom"))
    assert ctx.state == S.paused and ctx.end_reason is None and ctx.deadline is None
    back = apply(ctx, Resume(ts=T0 + 500))
    assert back.state == S.in_coding and back.deadline == coding.deadline + 300


# --- disconnects and HR -------------------------------------------------------

def test_disconnect_keeps_the_clock_running():
    ctx = apply(at_state(S.in_coding), CandidateLeft(ts=T0 + 200))
    # the deadline while away is only HR's 10' notice; the item clock is saved and keeps running
    assert ctx.state == S.disconnected and ctx.deadline == T0 + 800 and ctx.saved_deadline == T0 + 1021
    back = apply(ctx, CandidateRejoined(ts=T0 + 320))
    assert back.state == S.in_coding and back.deadline == T0 + 1021


def test_item_expiring_while_away_is_submitted_on_rejoin():
    ctx = apply(at_state(S.in_coding), CodeSnapshot(ts=T0 + 400, code="half"), CandidateLeft(ts=T0 + 800))
    back = apply(ctx, CandidateRejoined(ts=T0 + 1050))  # item deadline T0+1021 passed while away
    res = back.problem_results[0]
    assert res.auto_submitted and res.code == "half" and res.submitted_at == T0 + 1050
    nxt = apply(back, AgentTurn(ts=T0 + 1051, trigger="problem_submitted", text="Độ phức tạp là gì?"),
                CandidateSpoke(ts=T0 + 1080, text="O(n^2)"))
    assert nxt.problem_index == 1 and nxt.problem_started_at == T0 + 1080


def test_repeated_disconnects_do_not_reset_the_clock():
    ctx = apply(at_state(S.in_coding),
                CandidateLeft(ts=T0 + 150), CandidateRejoined(ts=T0 + 210),
                CandidateLeft(ts=T0 + 260), CandidateRejoined(ts=T0 + 330))
    assert ctx.state == S.in_coding and ctx.deadline == T0 + 1021 and ctx.problem_results == []


def _away_too_long():
    return apply(at_state(S.in_coding), CandidateLeft(ts=T0 + 200), Tick(ts=T0 + 800))


def test_away_long_tells_hr_once_and_keeps_waiting():
    """SOW-08: no rejoin window — HR is told after 10', the candidate may still come back."""
    step = transition(apply(at_state(S.in_coding), CandidateLeft(ts=T0 + 200)), Tick(ts=T0 + 800), RULES)
    assert step.ctx.state == S.disconnected and [e.kind for e in step.effects] == ["still_disconnected"]
    assert step.ctx.deadline is None
    back = apply(step.ctx, CandidateRejoined(ts=T0 + 3600))
    assert back.state != S.disconnected


def test_hr_scores_what_exists():
    ctx = apply(_away_too_long(), HrDecision(ts=T0 + 900, choice=HrChoice.score_partial, actor="hr"))
    assert ctx.state == S.evaluating and ctx.complete is False and ctx.hr_auto_decided is False


def test_hr_silent_for_24_hours_nothing_is_decided_for_them():
    """SOW-08: no automatic scoring — the session waits for a human."""
    step = transition(_away_too_long(), Tick(ts=T0 + 800 + 86_400), RULES)
    assert step.ctx.state == S.disconnected and _types(step) == [] and not step.ctx.hr_auto_decided


def test_hr_reschedule_after_partial_keeps_the_plan_and_archives_the_attempt():
    step = transition(_away_too_long(),
                      HrDecision(ts=T0 + 900, choice=HrChoice.reschedule, actor="hr", new_scheduled_at=T0 + 90_000), RULES)
    ctx = step.ctx
    assert ctx.state == S.planned and _types(step) == ["notify_hr", "call_assignment"]
    assert ctx.assignment is None and ctx.plan is not None
    assert len(ctx.history) == 1 and ctx.history[0].quiz_result is not None
    assert ctx.quiz_result is None and ctx.problem_results == [] and ctx.transcript.turns == []
    ctx = apply(ctx, AssignmentReady(ts=T0 + 1000, assignment=make_assignment(ctx.directive)),
                LinkReady(ts=T0 + 1001, link="mock://t-1b"))
    assert ctx.state == S.scheduled and ctx.deadline == T0 + 90_000 + 300


def test_hr_can_cancel_while_waiting():
    ctx = apply(_away_too_long(), HrDecision(ts=T0 + 900, choice=HrChoice.cancel, actor="hr"))
    assert ctx.state == S.canceled and ctx.end_reason == EndReason.hr_canceled


def test_reschedule_after_a_failed_device_check_reuses_material():
    gone = apply(at_state(S.precheck), PrecheckResult(ts=T0 + 60, passed=False), Tick(ts=T0 + 900))
    assert gone.state == S.precheck  # still trying; HR decides (SOW-08)
    ctx = apply(gone, HrDecision(ts=T0 + 1000, choice=HrChoice.reschedule, actor="hr", new_scheduled_at=T0 + 7200))
    assert ctx.state == S.scheduled and ctx.assignment == gone.assignment  # nothing was seen (#23)


def test_long_fast_forward_crosses_deadlines_in_order():
    ctx = apply(at_state(S.in_quiz), Tick(ts=T0 + 1141))
    assert ctx.state == S.in_coding and ctx.quiz_result.submitted_at == T0 + 540
    assert ctx.problem_started_at == T0 + 1140 and ctx.deadline == T0 + 1140 + 900


# --- device check, signals, wrong events --------------------------------------

def test_leaving_during_the_device_check_keeps_the_15_minute_limit():
    ctx = apply(at_state(S.precheck), CandidateLeft(ts=T0 + 100), CandidateRejoined(ts=T0 + 200))
    assert ctx.state == S.precheck and ctx.deadline == T0 + 900


def test_signal_is_forwarded_with_phase_and_policy():
    fwd = transition(at_state(S.in_quiz), _signal(T0 + 100), RULES).effects[0]
    assert fwd.type == "forward_signal" and fwd.context.phase == SessionPhase.quiz
    assert not fwd.context.ai_assistant_enabled
    mid = at_state(S.in_coding, level=SeniorityLevel.mid)
    mid = mid.model_copy(update={"directive": directive_for(SeniorityLevel.mid, None, "React Developer")})  # project
    fwd = transition(mid, _signal(T0 + 200), RULES).effects[0]
    assert fwd.context.phase == SessionPhase.project and fwd.context.ai_assistant_enabled


def test_episode_notifies_hr_and_warns_without_changing_state():
    ep = ProctorEpisode(kind="phone_detected", start_ts=T0 + 100, end_ts=T0 + 105, n_signals=3)
    step = transition(at_state(S.in_quiz), EpisodesDetected(ts=T0 + 105, episodes=[ep]), RULES)
    assert step.ctx.state == S.in_quiz and _types(step) == ["notify_hr", "warn_candidate"]
    assert step.ctx.episodes == [ep]


def test_signal_outside_the_session_is_refused():
    assert transition(at_state(S.scheduled), _signal(10), RULES).rejected


def test_wrong_event_in_session_is_refused():
    qa = at_state(S.in_qa)
    for ev in (PartSubmitted(ts=T0 + 130), CandidateRejoined(ts=T0 + 130),
               AgentTurn(ts=T0 + 130, trigger="code_run", text="?")):
        step = transition(qa, ev, RULES)
        assert step.rejected and step.ctx.state == S.in_qa


def test_speaking_before_the_review_question_does_not_close_the_item():
    ctx = apply(at_state(S.in_coding), PartSubmitted(ts=T0 + 300), CandidateSpoke(ts=T0 + 301, text="xong rồi ạ"))
    assert ctx.post_problem_open and ctx.problem_index == 0  # the agent has not asked yet (I14.6)
    nxt = apply(ctx, AgentTurn(ts=T0 + 302, trigger="problem_submitted", text="Độ phức tạp là gì?"),
                CandidateSpoke(ts=T0 + 330, text="O(n)"))
    assert nxt.problem_index == 1 and nxt.problem_started_at == T0 + 330


def test_late_review_reply_after_the_window_closed_is_rejected():
    ctx = apply(at_state(S.in_coding), PartSubmitted(ts=T0 + 300), Tick(ts=T0 + 430))
    assert ctx.problem_index == 1 and not ctx.post_problem_open  # window closed after 2', item 1 started
    step = transition(ctx, AgentTurn(ts=T0 + 431, trigger="problem_submitted", text=None), RULES)
    assert step.rejected and step.ctx.problem_index == 1 and step.ctx.problem_results[-1].index == 0


def test_the_answer_to_the_last_question_ends_qa():
    ctx = at_state(S.in_qa)
    ctx = apply(ctx, Tick(ts=ctx.deadline - 120))  # 2' left: the next question is the last one (#9)
    assert ctx.qa_last_question and ctx.state == S.in_qa
    ctx = apply(ctx, AgentTurn(ts=ctx.deadline - 119, trigger="qa_answer", text="Mình hỏi câu cuối nhé: ..."))
    nxt = apply(ctx, CandidateSpoke(ts=ctx.deadline - 90, text="Em sẽ dùng cache"))
    assert nxt.state == S.in_coding and nxt.problem_index == 0  # leftover Q&A time is not carried (#22)


# --- silence, coding speech, explicit end of Q&A (Task 2) -------------------------

def _rat(step):
    return [e.trigger for e in step.effects if e.type == "request_agent_turn"]


def _asked(ts=T0 + 130, trigger="qa_start", text="Câu 1?"):
    return apply(at_state(S.in_qa), AgentTurn(ts=ts, trigger=trigger, text=text))


def test_qa_silence_fires_once_on_tick_after_20s():
    ctx = _asked()  # silence counts from the question the agent just asked
    assert ctx.silence_due == T0 + 150
    assert _rat(transition(ctx, Tick(ts=T0 + 149), RULES)) == []
    step = transition(ctx, Tick(ts=T0 + 150), RULES)
    assert _rat(step) == ["qa_silence"] and step.ctx.silence_due is None
    assert step.ctx.turn_requested_at == T0 + 150
    assert _rat(transition(step.ctx, Tick(ts=T0 + 170), RULES)) == []


def test_late_answer_does_not_fire_silence():
    step = transition(_asked(), CandidateSpoke(ts=T0 + 160, text="Em sẽ thêm index"), RULES)
    assert _rat(step) == ["qa_answer"] and step.ctx.silence_due is None


def test_long_tick_into_coding_keeps_problem_intro():
    step = transition(at_state(S.in_qa), Tick(ts=T0 + 800), RULES)  # Q&A ends at T0+720, coding silence due T0+780
    assert step.ctx.state == S.in_coding
    assert _rat(step) == ["problem_start"] and step.effects[-1].trigger == "problem_start"
    assert step.ctx.silence_due == T0 + 780  # not consumed by this step


def test_silent_reply_to_qa_silence_keeps_qa_open():
    ctx = apply(_asked(), Tick(ts=T0 + 150))
    step = transition(ctx, AgentTurn(ts=T0 + 151, trigger="qa_silence", text=None), RULES)
    assert step.rejected is None and step.ctx.state == S.in_qa and step.effects == []
    assert step.ctx.silence_due is None


def test_end_qa_flag_ends_qa_from_silence():
    ctx = apply(_asked(), Tick(ts=T0 + 150))
    step = transition(ctx, AgentTurn(ts=T0 + 151, trigger="qa_silence", text=None, end_qa=True), RULES)
    assert step.ctx.state == S.in_coding and _types(step) == ["part_intro", "request_agent_turn"]


def test_only_a_main_question_is_the_last_question():
    ctx = apply(at_state(S.in_qa), Tick(ts=T0 + 600))  # 2' warning: the agent should say "câu cuối"
    assert ctx.qa_last_question
    follow_up = QuestionDraft(source=QuestionSource.generated, guard=GuardResult.passed, move="clarify")
    side = apply(ctx, AgentTurn(ts=T0 + 610, trigger="qa_answer", text="Rõ hơn được không?", log=follow_up))
    assert not side.qa_last_asked
    main = follow_up.model_copy(update={"main_index": 1})
    last = apply(ctx, AgentTurn(ts=T0 + 610, trigger="qa_answer", text="Câu cuối nhé: ...?", log=main))
    assert last.qa_last_asked and last.question_log[0].main_index == 1


def test_coding_speech_requests_a_turn():
    step = transition(at_state(S.in_coding), CandidateSpoke(ts=T0 + 200, text="Em định dùng dict"), RULES)
    assert _rat(step) == ["coding_speech"]
    assert step.ctx.last_candidate_at == T0 + 200 and step.ctx.silence_due == T0 + 260


def test_review_answer_is_not_coding_speech():
    ctx = apply(at_state(S.in_coding), PartSubmitted(ts=T0 + 300),
                AgentTurn(ts=T0 + 301, trigger="problem_submitted", text="Độ phức tạp là gì?"))
    step = transition(ctx, CandidateSpoke(ts=T0 + 330, text="O(n)"), RULES)
    assert step.ctx.problem_index == 1 and _rat(step) == ["problem_start"]


def test_speech_before_review_question_is_ignored():
    ctx = apply(at_state(S.in_coding), PartSubmitted(ts=T0 + 300))
    step = transition(ctx, CandidateSpoke(ts=T0 + 305, text="À em nộp rồi"), RULES)
    assert step.effects == [] and step.ctx.post_problem_open and step.ctx.problem_index == 0


def test_coding_silence_after_60s():
    ctx = at_state(S.in_coding)  # item starts at T0+121
    assert ctx.silence_due == T0 + 181
    assert _rat(transition(ctx, Tick(ts=T0 + 180), RULES)) == []
    step = transition(ctx, Tick(ts=T0 + 181), RULES)
    assert _rat(step) == ["coding_silence"] and step.ctx.turn_requested_at == T0 + 181
    assert _rat(transition(step.ctx, Tick(ts=T0 + 300), RULES)) == []
    # the agent's answer to the nudge restarts the silence clock
    again = apply(step.ctx, AgentTurn(ts=T0 + 182, trigger="coding_silence", text="Bạn đang nghĩ gì?"))
    assert again.silence_due == T0 + 242


def test_blocked_silent_turn_is_logged():
    blocked = QuestionDraft(source=QuestionSource.generated, guard=GuardResult.passed, move="nudge",
                            final_source="silent_fallback")
    ctx = apply(at_state(S.in_coding),
                AgentTurn(ts=T0 + 200, trigger="coding_silence", text=None, log=blocked))
    log = ctx.question_log[0]
    assert (log.turn_index, log.text, log.trigger, log.final_source) == (None, "", "coding_silence", "silent_fallback")
    assert ctx.transcript.turns == []


def test_code_run_keeps_failures():
    fail = TestFailure(input="[1]", expected="1", got="0")
    ctx = apply(at_state(S.in_coding), CodeRun(ts=T0 + 250, passed=1, total=2, failures=[fail]))
    assert ctx.last_run.failures == [fail]


def test_snapshot_records_its_time():
    ctx = apply(at_state(S.in_coding), CodeSnapshot(ts=T0 + 200, code="x"))
    assert ctx.latest_code_at == T0 + 200


def test_end_qa_from_the_port_reaches_the_fsm_through_the_runner():
    from app.orchestrator.adapters.mock import mock_ports
    from app.contracts import AgentReply
    from app.orchestrator.runner import Runner

    class EndQa:
        def next_turn(self, ctx, trigger):
            return AgentReply(end_qa=True)

    ports = mock_ports()
    ports.interview = EndQa()
    # a silent nudge reply cannot end Q&A by ``text=None``: only the flag can
    ctx, _ = Runner(ports, RULES).process(_asked(), [Tick(ts=T0 + 150)])
    assert ctx.state == S.in_coding


def test_log_less_turn_still_marks_the_last_question():
    ctx = apply(at_state(S.in_qa), Tick(ts=T0 + 600))
    last = apply(ctx, AgentTurn(ts=T0 + 610, trigger="qa_answer", text="Câu cuối nhé: ...?"))
    assert last.qa_last_asked


def test_new_problem_resets_latest_code_time():
    ctx = apply(at_state(S.in_coding), CodeSnapshot(ts=T0 + 200, code="x"), PartSubmitted(ts=T0 + 300),
                AgentTurn(ts=T0 + 301, trigger="problem_submitted", text=None))
    assert ctx.problem_index == 1 and ctx.latest_code_at is None


def test_speech_past_a_deadline_keeps_problem_intro():
    # Q&A runs out inside the same step as the candidate's sentence
    step = transition(at_state(S.in_qa), CandidateSpoke(ts=T0 + 800, text="Em nghĩ là..."), RULES)
    assert step.ctx.state == S.in_coding and _rat(step) == ["problem_start"]
    # the review window closes inside the same step: the next item's intro stays
    ctx = apply(at_state(S.in_coding), PartSubmitted(ts=T0 + 300))
    step = transition(ctx, CandidateSpoke(ts=T0 + 430, text="À vâng"), RULES)
    assert step.ctx.problem_index == 1 and _rat(step) == ["problem_start"]


# --- agent_spoke: the silence clock counts from the end of playout (R6) -----------------------

def test_agent_spoke_restarts_qa_silence_from_playout_end():
    draft = QuestionDraft(source=QuestionSource.prewritten, guard=GuardResult.not_applicable)
    ctx = apply(at_state(S.in_qa), AgentTurn(ts=T0 + 130, trigger="qa_start", text="Câu 1?", log=draft),
                AgentSpoke(ts=T0 + 142))
    assert ctx.silence_due == T0 + 142 + RULES.qa_silence_s
    assert _types(transition(ctx, Tick(ts=T0 + 142 + RULES.qa_silence_s - 1), RULES)) == []
    due = transition(ctx, Tick(ts=T0 + 143 + RULES.qa_silence_s), RULES)
    assert [e.trigger for e in due.effects] == ["qa_silence"]


def test_agent_spoke_restarts_coding_silence():
    ctx = apply(at_state(S.in_coding), AgentSpoke(ts=T0 + 150))
    assert ctx.silence_due == T0 + 150 + RULES.coding_silence_s
    assert _types(transition(ctx, Tick(ts=T0 + 150 + RULES.coding_silence_s - 1), RULES)) == []
    step = transition(ctx, Tick(ts=T0 + 151 + RULES.coding_silence_s), RULES)
    assert [e.trigger for e in step.effects] == ["coding_silence"]


def test_agent_spoke_after_candidate_answer_keeps_clock_off():
    ctx = apply(at_state(S.in_qa), CandidateSpoke(ts=T0 + 160, text="Em sẽ thêm index"))
    assert ctx.silence_due is None
    step = transition(ctx, AgentSpoke(ts=T0 + 170), RULES)
    assert step.ctx.silence_due is None and step.effects == [] and step.rejected is None


def test_agent_spoke_outside_session_is_a_noop():
    ctx = at_state(S.scheduled)
    step = transition(ctx, AgentSpoke(ts=T0 + 5), RULES)
    assert step.effects == [] and step.rejected is None
    assert step.ctx.silence_due == ctx.silence_due and step.ctx.state == ctx.state


def test_agent_spoke_fires_the_qa_deadline_like_a_tick():
    # _advance runs on every event: agent_spoke after the Q&A deadline (T0+720) starts the time-up
    ctx = apply(at_state(S.in_qa), AgentTurn(ts=T0 + 700, trigger="qa_answer", text="Câu cuối nhé: ..."))
    by_tick = transition(ctx, Tick(ts=T0 + 725), RULES)
    by_spoke = transition(ctx, AgentSpoke(ts=T0 + 725), RULES)
    assert by_spoke.rejected is None
    assert by_spoke.ctx.qa_time_up and by_spoke.ctx.deadline == by_tick.ctx.deadline
    assert _types(by_spoke) == _types(by_tick)
