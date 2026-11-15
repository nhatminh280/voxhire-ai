"""SOW-13 P5: an AI-led answer may get ONE LLM follow-up — pure FSM, fake clock, no LLM.

Close a base answer → ``ask_followup`` (the cursor waits, nothing is open) →
``followup_ready`` reads the follow-up with live TTS as ``<qid>#f1`` (or goes
on without one) → its answer is saved under that id → next base question.
"""

from app.contracts import (
    AgentSpoke,
    AnswerDone,
    AssignmentReady,
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    FollowupReady,
    InterviewState,
    LinkReady,
    MicSilent,
    PlanReady,
    PrecheckResult,
    Resume,
    SpeechFragment,
    SpeechStarted,
    Start,
    Tick,
    TicketRaised,
)
from app.orchestrator.fsm import new_context, transition
from app.orchestrator.progress import progress_of
from app.orchestrator.sessions import next_due
from test.orchestrator.factories import (
    RULES,
    T0,
    make_assignment,
    make_plan,
    make_request,
)

S = InterviewState
PHASES = [
    {"id": "tech", "kind": "qa", "resolved": {"question_set": {"questions": [
        {"text": "Q1?"}, {"text": "Q2?"}]}}},
    {"id": "beh", "kind": "behavioral", "resolved": {"question_set": {"questions": [
        {"text": "Q3?"}]}}},
]
SNAPSHOT = {"version": 1, "legacy": False, "followups": True, "phases": PHASES}
START = T0 + 60  # the device check passes here
FOLLOW = "Bạn đo hiệu quả của cache bằng cách nào?"


def _step(ctx, ev):
    st = transition(ctx, ev, RULES)
    assert st.rejected is None, f"{ev.type} rejected: {st.rejected}"
    return st.ctx, [e.model_dump(mode="json") for e in st.effects]


def _refused(ctx, ev) -> str:
    st = transition(ctx, ev, RULES)
    assert st.rejected is not None and st.effects == []
    return st.rejected


def started(snapshot=SNAPSHOT):
    ctx = new_context("t-1", make_request(mode="ai_led", snapshot=snapshot, language="vi"))
    for ev in (Start(ts=0), PlanReady(ts=1, plan=make_plan()),
               AssignmentReady(ts=2, assignment=make_assignment(ctx.directive)),
               LinkReady(ts=3, link="mock://t-1"), CandidateJoined(ts=T0)):
        ctx, _ = _step(ctx, ev)
    return _step(ctx, PrecheckResult(ts=START, passed=True, consent=True))


def kinds(effects):
    return [e["type"] for e in effects]


def speak(ctx, text, at, dur=2.0):
    return _step(ctx, SpeechFragment(ts=at + dur, text=text, ts_start=at, ts_end=at + dur))


def answered(snapshot=SNAPSHOT, text="Em dùng Redis làm cache", at=START + 5):
    """Q1 read and answered; the candidate pressed Done at ``at + 3``."""
    ctx, _ = started(snapshot)
    ctx, _ = _step(ctx, AgentSpoke(ts=START + 3))
    ctx, _ = speak(ctx, text, at)
    return _step(ctx, AnswerDone(ts=at + 3))


def in_followup(text=FOLLOW):
    """The follow-up of Q1 is being read (played out at START + 12)."""
    ctx, _ = answered()
    ctx, fx = _step(ctx, FollowupReady(ts=START + 9, question_id="tech:0", text=text))
    ctx, _ = _step(ctx, AgentSpoke(ts=START + 12))
    return ctx, fx


# --- asked once ----------------------------------------------------------------


def test_a_closed_answer_asks_the_llm_for_one_followup():
    ctx, fx = answered()
    assert kinds(fx) == ["save_answer", "ask_followup"]
    assert fx[0]["question_id"] == "tech:0" and fx[0]["transcript"] == "Em dùng Redis làm cache"
    assert fx[1] == {"type": "ask_followup", "question_id": "tech:0", "question": "Q1?",
                     "answer_text": "Em dùng Redis làm cache", "language": "vi"}
    assert ctx.state == S.in_phase
    assert ctx.cursor.followup_pending and ctx.cursor.question_id == "tech:0#f1"
    assert ctx.cursor.followup_of == "tech:0" and not ctx.cursor.answer_open


def test_the_followup_is_read_with_live_tts():
    ctx, fx = in_followup()
    assert fx == [{"type": "play_question", "question_id": "tech:0#f1", "text": FOLLOW,
                   "audio_key": None}]
    assert not ctx.cursor.followup_pending and ctx.cursor.question_text == FOLLOW
    assert (ctx.cursor.t_question_start, ctx.cursor.t_question_end) == (START + 9, START + 12)


def test_the_followup_answer_is_saved_under_its_own_id_then_the_next_question():
    ctx, _ = in_followup()
    ctx, _ = speak(ctx, "Em đo hit rate", START + 14)
    ctx, fx = speak(ctx, "xong", START + 20, dur=1)
    assert kinds(fx) == ["save_answer", "play_question"]  # never a follow-up of a follow-up
    saved = fx[0]
    assert (saved["question_id"], saved["question_text"]) == ("tech:0#f1", FOLLOW)
    assert saved["transcript"] == "Em đo hit rate" and saved["end_reason"] == "said_done"
    assert (saved["t_question_start"], saved["t_question_end"], saved["t_answer_start"]) == (
        START + 9, START + 12, START + 14)
    assert (fx[1]["question_id"], fx[1]["text"]) == ("tech:1", "Q2?")
    assert ctx.cursor.followup_of is None


def test_each_base_question_gets_its_own_single_followup():
    ctx, _ = in_followup()
    ctx, _ = speak(ctx, "Em đo hit rate", START + 14)
    ctx, _ = _step(ctx, AnswerDone(ts=START + 18))  # Q2 read now
    ctx, _ = speak(ctx, "Câu trả lời Q2", START + 20)
    ctx, fx = _step(ctx, AnswerDone(ts=START + 24))
    assert kinds(fx) == ["save_answer", "ask_followup"] and fx[1]["question_id"] == "tech:1"


def test_the_progress_keeps_the_base_question_number():
    ctx, _ = in_followup()
    [tech, _beh] = progress_of(ctx)["parts"]
    assert (tech["status"], tech["index"], tech["total"]) == ("current", 1, 2)


# --- no follow-up --------------------------------------------------------------


def test_none_from_the_llm_goes_on_to_the_next_question():
    ctx, _ = answered()
    ctx, fx = _step(ctx, FollowupReady(ts=START + 9, question_id="tech:0", text=None))
    assert fx == [{"type": "play_question", "question_id": "tech:1", "text": "Q2?",
                   "audio_key": None}]
    ctx, _ = answered()
    ctx, fx = _step(ctx, FollowupReady(ts=START + 9, question_id="tech:0", text="   "))
    assert kinds(fx) == ["play_question"] and fx[0]["question_id"] == "tech:1"


def test_no_followup_when_hr_turned_them_off():
    _, fx = answered({**SNAPSHOT, "followups": False})
    assert kinds(fx) == ["save_answer", "play_question"]


def test_no_followup_for_a_snapshot_taken_before_p5():
    _, fx = answered({k: v for k, v in SNAPSHOT.items() if k != "followups"})
    assert kinds(fx) == ["save_answer", "play_question"]


def test_no_followup_for_an_empty_answer():
    ctx, _ = started()
    ctx, fx = _step(ctx, AnswerDone(ts=START + 8))  # Done without a word
    assert kinds(fx) == ["save_answer", "play_question"] and fx[0]["transcript"] == ""


def test_no_followup_outside_qa_and_behavioral_phases():
    intro = {"id": "intro", "kind": "intro", "resolved": {"question_set": {"questions": [
        {"text": "Giới thiệu bản thân?"}]}}}
    ctx, fx = started({**SNAPSHOT, "phases": [intro, *PHASES]})
    assert fx[0]["question_id"] == "intro:0"
    ctx, _ = speak(ctx, "Em là Long", START + 5)
    ctx, fx = _step(ctx, AnswerDone(ts=START + 8))
    assert kinds(fx) == ["save_answer", "play_question"] and fx[1]["question_id"] == "tech:0"


def test_a_drop_closes_the_answer_without_a_followup():
    ctx, _ = started()
    ctx, _ = speak(ctx, "Em dùng Redis", START + 5)
    ctx, fx = _step(ctx, CandidateLeft(ts=START + 9))
    assert "ask_followup" not in kinds(fx) and fx[0]["end_reason"] == "disconnected"


# --- while the LLM decides -----------------------------------------------------


def test_candidate_input_while_the_decision_is_awaited_changes_nothing():
    ctx, _ = answered()
    waiting = ctx.cursor.model_dump()
    for ev in (SpeechStarted(ts=START + 9), AnswerDone(ts=START + 9.5),
               MicSilent(ts=START + 9.6, since=START), AgentSpoke(ts=START + 9.7),
               Tick(ts=START + 600)):
        ctx, fx = _step(ctx, ev)
        assert fx == [], ev.type
    ctx, fx = speak(ctx, "xong", START + 601, dur=1)  # kept in the transcript, no close
    assert fx == [] and ctx.transcript.turns[-1].content == "xong"
    assert ctx.cursor.model_dump() == waiting and next_due(ctx, RULES) is None
    ctx, fx = _step(ctx, FollowupReady(ts=START + 603, question_id="tech:0", text=FOLLOW))
    assert kinds(fx) == ["play_question"]  # advanced exactly once


def test_a_stale_or_unexpected_followup_answer_is_refused():
    ctx, _ = answered()
    assert "tech:1" in _refused(ctx, FollowupReady(ts=START + 9, question_id="tech:1", text="?"))
    ctx, _ = in_followup()  # already decided: a duplicate answer must not read it twice
    _refused(ctx, FollowupReady(ts=START + 13, question_id="tech:0", text=FOLLOW))
    ctx, _ = started()  # nothing awaited at all
    _refused(ctx, FollowupReady(ts=START + 1, question_id="tech:0", text=FOLLOW))


def test_a_drop_while_waiting_skips_the_followup_on_rejoin():
    ctx, _ = answered()
    ctx, _ = _step(ctx, CandidateLeft(ts=START + 9))
    _refused(ctx, FollowupReady(ts=START + 9, question_id="tech:0", text=FOLLOW))  # too late
    ctx, fx = _step(ctx, CandidateRejoined(ts=START + 30))
    assert [e.get("line_id") or e.get("question_id") for e in fx
            if e["type"] in ("say_line", "play_question")] == ["rejoin", "tech:1"]


def test_a_pause_while_waiting_resumes_with_the_next_question():
    ctx, _ = answered()
    ctx, _ = _step(ctx, TicketRaised(ts=START + 9, ticket_id="t1", category="audio", blocking=True))
    assert ctx.state == S.paused
    ctx, fx = _step(ctx, Resume(ts=START + 60, by="candidate"))
    assert [e["question_id"] for e in fx if e["type"] == "play_question"] == ["tech:1"]


# --- re-reading a follow-up ----------------------------------------------------


def test_asking_to_repeat_rereads_the_followup_not_the_base_question():
    ctx, _ = in_followup()
    ctx, fx = speak(ctx, "nhắc lại câu hỏi", START + 14)
    assert fx == [{"type": "play_question", "question_id": "tech:0#f1", "text": FOLLOW,
                   "audio_key": None}]
    assert ctx.cursor.followup_of == "tech:0"


def test_a_drop_during_the_followup_answer_rereads_the_followup():
    ctx, _ = in_followup()
    ctx, _ = speak(ctx, "Em đo", START + 14)
    ctx, fx = _step(ctx, CandidateLeft(ts=START + 18))
    assert (fx[0]["question_id"], fx[0]["end_reason"]) == ("tech:0#f1", "disconnected")
    ctx, fx = _step(ctx, CandidateRejoined(ts=START + 40))
    [play] = [e for e in fx if e["type"] == "play_question"]
    assert (play["question_id"], play["text"]) == ("tech:0#f1", FOLLOW)
    ctx, _ = speak(ctx, "Em đo hit rate", START + 45)
    ctx, fx = _step(ctx, AnswerDone(ts=START + 49))
    assert kinds(fx) == ["save_answer", "play_question"] and fx[1]["question_id"] == "tech:1"


def test_a_question_reasked_after_a_drop_still_gets_one_followup():
    ctx, _ = started()
    ctx, _ = speak(ctx, "Em dùng", START + 5)
    ctx, _ = _step(ctx, CandidateLeft(ts=START + 8))  # saved as disconnected, no follow-up
    ctx, _ = _step(ctx, CandidateRejoined(ts=START + 30))  # Q1 read again
    ctx, _ = speak(ctx, "Em dùng Redis", START + 35)
    ctx, fx = _step(ctx, AnswerDone(ts=START + 38))
    assert kinds(fx) == ["save_answer", "ask_followup"]


def test_the_last_question_followup_then_the_session_ends():
    ctx, _ = started()
    for qid, at in (("tech:0", START + 5), ("tech:1", START + 20)):
        ctx, _ = speak(ctx, f"trả lời {qid}", at)
        ctx, _ = _step(ctx, AnswerDone(ts=at + 3))
        ctx, _ = _step(ctx, FollowupReady(ts=at + 4, question_id=qid, text=None))
    assert ctx.cursor.question_id == "beh:0"
    ctx, _ = speak(ctx, "Em từng bất đồng với đồng đội", START + 40)
    ctx, fx = _step(ctx, AnswerDone(ts=START + 44))
    assert kinds(fx) == ["save_answer", "ask_followup"] and fx[1]["question"] == "Q3?"
    ctx, _ = _step(ctx, FollowupReady(ts=START + 45, question_id="beh:0", text="Kết quả ra sao?"))
    ctx, _ = speak(ctx, "Cả nhóm thống nhất", START + 50)
    ctx, fx = _step(ctx, AnswerDone(ts=START + 54))
    assert kinds(fx) == ["save_answer", "say_line", "run_evaluation"]
    assert fx[0]["question_id"] == "beh:0#f1" and fx[1]["line_id"] == "closing"
    assert ctx.state == S.evaluating
