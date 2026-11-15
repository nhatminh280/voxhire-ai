"""AI-led answer capture (SOW-03 §5, task 3.2): read, listen, confirm, record — no LLM, no clock."""

from app.contracts import (
    AgentSpoke,
    AnswerDone,
    AssignmentReady,
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    CandidateSpoke,
    InterviewState,
    LinkReady,
    MicSilent,
    PlanReady,
    PrecheckResult,
    SpeechFragment,
    SpeechStarted,
    Start,
    Tick,
)
from app.orchestrator.fsm import new_context, transition
from app.orchestrator.sessions import next_due
from test.orchestrator.factories import (
    RULES,
    T0,
    make_assignment,
    make_plan,
    make_request,
)

S = InterviewState
SNAPSHOT = {"version": 1, "legacy": False, "phases": [
    {"id": "tech", "kind": "qa", "resolved": {"question_set": {"questions": [
        {"text": "Q1?"}, {"text": "Q2?"}]}}},
    {"id": "code", "kind": "coding", "resolved": {}},  # not a voice phase: skipped
    {"id": "beh", "kind": "behavioral", "resolved": {"question_set": {"questions": [{"text": "Q3?"}]}}},
]}
START = T0 + 60  # the device check passes here


def _step(ctx, ev):
    st = transition(ctx, ev, RULES)
    assert st.rejected is None, f"{ev.type} rejected: {st.rejected}"
    return st.ctx, [e.model_dump(mode="json") for e in st.effects]


def started(snapshot=SNAPSHOT, mode="ai_led"):
    req = make_request(mode=mode, snapshot=snapshot, language="vi")
    ctx = new_context("t-1", req)
    for ev in (Start(ts=0), PlanReady(ts=1, plan=make_plan()),
               AssignmentReady(ts=2, assignment=make_assignment(ctx.directive)),
               LinkReady(ts=3, link="mock://t-1"), CandidateJoined(ts=T0)):
        ctx, _ = _step(ctx, ev)
    return _step(ctx, PrecheckResult(ts=START, passed=True, consent=True))


def kinds(effects):
    return [e["type"] for e in effects]


def say_ids(effects):
    return [e["line_id"] for e in effects if e["type"] == "say_line"]


def speak(ctx, text, at, dur=2.0):
    return _step(ctx, SpeechFragment(ts=at + dur, text=text, ts_start=at, ts_end=at + dur))


def test_the_session_reads_the_first_question_from_the_snapshot():
    ctx, fx = started()
    assert ctx.state == S.in_phase
    assert fx == [{"type": "play_question", "question_id": "tech:0", "text": "Q1?", "audio_key": None}]


def test_a_thinking_pause_does_not_close_the_answer():
    ctx, _ = started()
    ctx, _ = _step(ctx, AgentSpoke(ts=START + 3))
    ctx, _ = speak(ctx, "Em nghĩ là", START + 5)
    ctx, fx = _step(ctx, Tick(ts=START + 7 + 3))  # 3 s quiet
    assert fx == [] and ctx.cursor.answer_open and ctx.cursor.stage == 0


def test_silence_asks_are_you_done_and_more_speech_reopens():
    ctx, _ = started()
    ctx, _ = speak(ctx, "Em sẽ dùng cache", START + 5)
    ctx, fx = _step(ctx, Tick(ts=START + 7 + 5))
    assert say_ids(fx) == ["are_you_done"]
    ctx, fx = speak(ctx, "chưa, còn nữa ạ, em sẽ thêm TTL", START + 13)
    assert fx == [] and ctx.cursor.stage == 0 and len(ctx.cursor.fragments) == 2


def test_saying_done_after_the_prompt_saves_the_answer_and_asks_the_next_question():
    ctx, _ = started()
    ctx, _ = _step(ctx, AgentSpoke(ts=START + 3))
    ctx, _ = speak(ctx, "Em sẽ dùng cache", START + 5)
    ctx, _ = _step(ctx, Tick(ts=START + 12))
    ctx, fx = speak(ctx, "xong rồi", START + 14, dur=1)
    assert kinds(fx) == ["save_answer", "play_question"]
    saved = fx[0]
    assert saved["end_reason"] == "said_done" and saved["transcript"] == "Em sẽ dùng cache"
    assert (saved["t_question_start"], saved["t_question_end"], saved["t_answer_start"]) == (START, START + 3, START + 5)
    assert fx[1]["text"] == "Q2?"


def test_the_done_button_closes_at_the_button_time():
    ctx, _ = started()
    ctx, _ = speak(ctx, "Câu trả lời", START + 5)
    ctx, fx = _step(ctx, AnswerDone(ts=START + 8))
    assert fx[0]["end_reason"] == "button" and fx[0]["t_answer_end"] == START + 7


def test_silence_through_both_prompts_closes_the_answer():
    ctx, _ = started()
    ctx, _ = speak(ctx, "Câu trả lời", START + 5)
    ctx, a = _step(ctx, Tick(ts=START + 12))
    ctx, b = _step(ctx, Tick(ts=START + 20))
    ctx, c = _step(ctx, Tick(ts=START + 28))
    assert say_ids(a) == ["are_you_done"] and say_ids(b) == ["move_on_check"]
    assert c[0]["end_reason"] == "silence_confirmed" and c[1]["text"] == "Q2?"


def test_every_question_is_asked_however_long_it_takes_then_the_session_closes():
    ctx, _ = started()
    t = START
    asked = []
    for _ in range(3):
        t += 3600  # an hour per answer: no time limit
        ctx, _ = speak(ctx, "trả lời", t)
        ctx, fx = _step(ctx, AnswerDone(ts=t + 3))
        asked += [e["text"] for e in fx if e["type"] == "play_question"]
    assert asked == ["Q2?", "Q3?"]  # the coding phase has no questions: skipped
    assert ctx.state == S.evaluating
    assert kinds(fx) == ["save_answer", "say_line", "run_evaluation"] and say_ids(fx) == ["closing"]


def test_no_speech_offers_a_reread_once_and_repeat_replays_the_question():
    ctx, _ = started()
    ctx, _ = _step(ctx, AgentSpoke(ts=START + 3))
    ctx, fx = _step(ctx, Tick(ts=START + 18))
    assert say_ids(fx) == ["reread_offer"]
    ctx, fx = _step(ctx, Tick(ts=START + 60))
    assert fx == []  # offered once only
    ctx, fx = speak(ctx, "đọc lại giúp em", START + 61, dur=1)
    assert fx == [{"type": "play_question", "question_id": "tech:0", "text": "Q1?", "audio_key": None}]


def test_a_silent_mic_asks_once_and_never_closes():
    ctx, _ = started()
    ctx, a = _step(ctx, MicSilent(ts=START + 40, since=START + 10))
    ctx, b = _step(ctx, MicSilent(ts=START + 80, since=START + 10))
    assert say_ids(a) == ["still_there"] and b == [] and ctx.state == S.in_phase


def test_a_drop_keeps_the_partial_answer_and_rejoin_reasks_the_question():
    ctx, _ = started()
    ctx, _ = _step(ctx, SpeechStarted(ts=START + 4))
    ctx, _ = speak(ctx, "nửa câu", START + 4)
    ctx, fx = _step(ctx, CandidateLeft(ts=START + 10))
    assert fx[0]["type"] == "save_answer" and fx[0]["end_reason"] == "disconnected"
    ctx, fx = _step(ctx, CandidateRejoined(ts=START + 60))
    assert say_ids(fx) == ["rejoin"] and [e["text"] for e in fx if e["type"] == "play_question"] == ["Q1?"]
    assert ctx.state == S.in_phase and not ctx.cursor.answer_open


def test_candidate_spoke_still_works_as_a_fragment():
    ctx, _ = started()
    ctx, _ = _step(ctx, CandidateSpoke(ts=START + 5, text="Em trả lời"))
    assert ctx.cursor.fragments == ["Em trả lời"]


def test_next_due_follows_the_cursor():
    ctx, _ = started()
    ctx, _ = speak(ctx, "x", START + 5)
    assert next_due(ctx, RULES) == START + 7 + RULES.answer_silence_s


def test_without_a_snapshot_the_per_part_flow_is_unchanged():
    ctx, _ = started(snapshot=None)
    assert ctx.state == S.in_quiz
    ctx, _ = started(snapshot={"legacy": True, "plan": {}})
    assert ctx.state == S.in_quiz


def test_a_question_with_cached_audio_is_played_from_it():
    """Task 3.14: the snapshot carries each question's pre-synthesised audio key."""
    snap = {"version": 1, "legacy": False, "phases": [
        {"id": "tech", "kind": "qa", "resolved": {"question_set": {"questions": [
            {"text": "Q1?", "audio_key": "tts/vi/abc.wav"}, {"text": ""}, {"text": "Q2?"}]}}}]}
    ctx, fx = started(snapshot=snap)
    [play] = [e for e in fx if e["type"] == "play_question"]
    assert (play["text"], play["audio_key"]) == ("Q1?", "tts/vi/abc.wav")
    ctx, fx = _step(ctx, AnswerDone(ts=START + 30))
    [play] = [e for e in fx if e["type"] == "play_question"]
    assert (play["text"], play["audio_key"]) == ("Q2?", None)  # empty texts are skipped
