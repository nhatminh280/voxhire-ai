"""A too-short answer to the last question of a main question: the agent keeps listening once (``keep_going``).

Pure policy tests (no LLM): the follow-up quota is spent, or the last question is announced, and the candidate's
words since the agent's latest line are fewer than ``KEEP_GOING_WORDS``.
"""

from app.agents.interview_core.lines import BRIDGES, KEEP_GOING, LAST, QA_NUDGES, SILENT_BRIDGES, UNKNOWN_ACK, UNCLEAR
from app.agents.interview_core.policy import (
    KEEP_GOING_MOVE,
    KEEP_GOING_WORDS,
    Generate,
    Scripted,
    counted_followups,
    decide,
)
from app.agents.interview_core.scripted import qa_progress
from app.contracts import (
    QA_SIDE_MOVES,
    GuardResult,
    QuestionLog,
    QuestionSource,
    SessionPhase,
    TranscriptContract,
    TranscriptTurn,
    Variant,
)
from app.orchestrator.config import InterviewRules
from app.orchestrator.fsm import NON_FOLLOW_UP_MOVES
from app.orchestrator.fsm.phase2_ai import follow_up_turns
from test.orchestrator.factories import S, T0, at_state
from test.orchestrator.test_interview_policy import Q0, Q1

R = InterviewRules()
LONG = "em dùng index cho cột đang lọc rồi xem kế hoạch thực thi của truy vấn"
FOLLOW_UP = "Bạn xem kế hoạch thực thi bằng công cụ nào?"
SHORT = "Nhưng tôi... Phải"


def _log(ts, trigger, move="", main_index=None, turn_index=None, source=QuestionSource.generated):
    return QuestionLog(interview_id="t-1", variant=Variant.V3, phase=SessionPhase.qa, ts=ts, trigger=trigger,
                       text="x", source=source, move=move, guard=GuardResult.not_applicable,
                       main_index=main_index, turn_index=turn_index)


def _turn(role, text, ts):
    return TranscriptTurn(role=role, content=text, ts=ts, phase=SessionPhase.qa)


def session(*lines, follow_up_max=1, last=False, time_up=False, main=0):
    """Q&A of main question ``main`` (0 or 1): ``lines`` are ("agent", move, text) / ("cand", text), one per turn.

    Main 0 is asked first, then its lines, each one second apart after the main question."""
    ctx = at_state(S.in_qa, variant=Variant.V3)
    qs = list(ctx.assignment.qa_questions)
    qs[main] = qs[main].model_copy(update={"follow_up_max": follow_up_max})
    turns = [_turn("agent", [Q0, Q1][main], T0 + 130)]
    log = [_log(T0 + 120, "qa_start", main_index=i, source=QuestionSource.prewritten) for i in range(main)]
    log.append(_log(T0 + 130, "qa_start", main_index=main, turn_index=0, source=QuestionSource.prewritten))
    for i, line in enumerate(lines, start=1):
        ts = T0 + 130 + 10 * i
        if line[0] == "agent":
            _, move, text = line
            log.append(_log(ts, "qa_silence" if move == "nudge" else "qa_answer", move=move, turn_index=len(turns)))
            turns.append(_turn("agent", text, ts))
        else:
            turns.append(_turn("candidate", line[1], ts))
    return ctx.model_copy(update={
        "assignment": ctx.assignment.model_copy(update={"qa_questions": qs}),
        "question_log": log, "qa_last_question": last, "qa_last_asked": False, "qa_time_up": time_up,
        "transcript": TranscriptContract(interview_id="t-1", turns=turns)})


def after_followup(answer):
    """Main 0 answered at length, one follow-up asked (the quota of 1 is spent), then ``answer``."""
    return session(("cand", LONG), ("agent", "dig", FOLLOW_UP), ("cand", answer))


def _reply(d):
    assert isinstance(d, Scripted)
    return d.reply


def test_short_followup_answer_keeps_going():
    reply = _reply(decide(after_followup(SHORT), "qa_answer", R))
    assert reply.text == KEEP_GOING == "Bạn cứ nói tiếp nhé, mình đang nghe."
    assert reply.log.move == KEEP_GOING_MOVE == "keep_going" and reply.log.main_index is None  # same main question
    assert reply.log.source == QuestionSource.fixed and not reply.end_qa


def test_after_keep_going_next_answer_moves_on():
    ctx = session(("cand", LONG), ("agent", "dig", FOLLOW_UP), ("cand", SHORT), ("agent", KEEP_GOING_MOVE, KEEP_GOING),
                  ("cand", "Phải làm sạch dữ liệu"))
    reply = _reply(decide(ctx, "qa_answer", R))
    assert reply.text == BRIDGES[1] + Q1 and reply.log.main_index == 1 and reply.log.move != KEEP_GOING_MOVE


def test_a_second_short_answer_after_keep_going_also_moves_on():
    ctx = session(("cand", LONG), ("agent", "dig", FOLLOW_UP), ("cand", SHORT), ("agent", KEEP_GOING_MOVE, KEEP_GOING),
                  ("cand", "Ừ phải"))
    reply = _reply(decide(ctx, "qa_answer", R))
    assert reply.log.main_index == 1 and reply.text.endswith(Q1)  # once per main question


def test_encouraged_earlier_then_a_short_followup_answer_keeps_going():
    # the encouragement is not the latest line any more: the design 1 bug must not come back on this path
    ctx = session(("cand", "em không biết"), ("agent", "encourage_unknown", "Bạn cứ thử đoán xem."), ("cand", LONG),
                  ("agent", "dig", FOLLOW_UP), ("cand", SHORT))
    assert _reply(decide(ctx, "qa_answer", R)).log.move == KEEP_GOING_MOVE


def test_short_attempt_right_after_the_encouragement_keeps_its_kl_handling():
    ctx = session(("cand", "em không biết"), ("agent", "encourage_unknown", "Bạn cứ thử đoán xem."),
                  ("cand", "chắc là dùng cache ạ"), follow_up_max=0)
    d = decide(ctx, "qa_answer", R)
    assert _reply(d).log.move != KEEP_GOING_MOVE and _reply(d).log.main_index == 1


def test_long_followup_answer_moves_on():
    answer = "Em dùng công cụ explain để xem kế hoạch"  # more than 5 content words
    reply = _reply(decide(after_followup(answer), "qa_answer", R))
    assert reply.text == BRIDGES[1] + Q1 and reply.log.main_index == 1


def test_fillers_and_particles_do_not_count_as_words():
    assert KEEP_GOING_WORDS == 5
    reply = _reply(decide(after_followup("ừm em nghĩ là explain ạ nhé"), "qa_answer", R))
    assert reply.log.move == KEEP_GOING_MOVE  # em, nghĩ, là, explain: below 5 content words


def test_all_candidate_fragments_after_the_agent_line_count():
    ctx = session(("cand", LONG), ("agent", "dig", FOLLOW_UP), ("cand", SHORT), ("cand", "dùng explain để xem"))
    reply = _reply(decide(ctx, "qa_answer", R))
    assert reply.log.main_index == 1  # merged turns: 3 + 4 content words


def test_quota_left_unchanged():
    ctx = session(("cand", LONG), ("agent", "dig", FOLLOW_UP), ("cand", SHORT), follow_up_max=2)
    d = decide(ctx, "qa_answer", R)
    assert isinstance(d, Generate)  # a slot is left: the old behaviour, the model decides


def test_keep_going_not_on_unknown_or_time_up():
    d = decide(after_followup("em không biết"), "qa_answer", R)
    assert _reply(d).log.move == "encourage_unknown"  # KL: the first "không biết" is encouraged, as before
    ctx = session(("cand", LONG), ("agent", "dig", FOLLOW_UP), ("cand", "em không biết"),
                  ("agent", "encourage_unknown", "Bạn cứ thử đoán xem."), ("cand", "em vẫn không biết"))
    d = decide(ctx, "qa_answer", R)
    assert _reply(d).log.move == "admits_unknown" and _reply(d).text == UNKNOWN_ACK + Q1
    reply = _reply(decide(session(("cand", LONG), ("agent", "dig", FOLLOW_UP), ("cand", SHORT), time_up=True),
                          "qa_answer", R))
    assert reply.log.move != KEEP_GOING_MOVE and reply.log.main_index == 1


def test_keep_going_not_on_skip_request_or_question_back_or_hint_request():
    for said in ("bỏ qua câu này đi", "cho em xin gợi ý", "ý bạn là sao ạ?"):
        d = decide(after_followup(said), "qa_answer", R)
        assert not (isinstance(d, Scripted) and d.reply.log.move == KEEP_GOING_MOVE), said


def test_filler_only_answer_is_still_unclear():
    d = decide(after_followup("ừm"), "qa_answer", R)
    assert _reply(d).text == UNCLEAR


def test_silence_after_keep_going_moves_on_at_the_first_tick():
    ctx = session(("cand", LONG), ("agent", "dig", FOLLOW_UP), ("cand", SHORT), ("agent", KEEP_GOING_MOVE, KEEP_GOING))
    reply = _reply(decide(ctx, "qa_silence", R))
    assert reply.text == SILENT_BRIDGES[1] + Q1 and reply.log.main_index == 1
    assert reply.log.move != "nudge" and QA_NUDGES[0] not in reply.text


def test_silence_after_keep_going_when_the_candidate_then_spoke_is_not_special():
    ctx = session(("cand", LONG), ("agent", "dig", FOLLOW_UP), ("cand", SHORT), ("agent", KEEP_GOING_MOVE, KEEP_GOING),
                  ("cand", "Phải làm sạch dữ liệu"))
    assert _reply(decide(ctx, "qa_silence", R)).log.move == "nudge"  # it answered: the normal ladder, as before


def test_silence_without_keep_going_still_nudges_first():
    ctx = session(("cand", LONG), ("agent", "dig", FOLLOW_UP))
    assert _reply(decide(ctx, "qa_silence", R)).log.move == "nudge"


def test_keep_going_is_not_a_followup():
    assert KEEP_GOING_MOVE in QA_SIDE_MOVES and KEEP_GOING_MOVE in NON_FOLLOW_UP_MOVES
    ctx = session(("cand", LONG), ("agent", "dig", FOLLOW_UP), ("cand", SHORT), ("agent", KEEP_GOING_MOVE, KEEP_GOING))
    assert [q.move for q in counted_followups(qa_progress(ctx).since_main)] == ["dig"]
    assert follow_up_turns(ctx, -1, len(ctx.transcript.turns)) == [2]  # the dig line only, not "mình đang nghe"


def test_last_question_short_answer_keeps_going_then_ends():
    # main question 1 is the last planned one and announced as the last
    ctx = session(("cand", "Rồi, em dùng Docker trong hai dự án ở trường"), ("agent", "dig", FOLLOW_UP),
                  ("cand", SHORT), main=1, last=True)
    reply = _reply(decide(ctx, "qa_answer", R))
    assert reply.text == KEEP_GOING and reply.log.move == KEEP_GOING_MOVE
    ctx = session(("cand", "Rồi, em dùng Docker trong hai dự án ở trường"), ("agent", "dig", FOLLOW_UP),
                  ("cand", SHORT), ("agent", KEEP_GOING_MOVE, KEEP_GOING), ("cand", "Phải làm sạch dữ liệu"),
                  main=1, last=True)
    assert _reply(decide(ctx, "qa_answer", R)).end_qa  # no next main: the Q&A ends as before
    ctx = session(("cand", "Rồi, em dùng Docker trong hai dự án ở trường"), ("agent", "dig", FOLLOW_UP),
                  ("cand", SHORT), ("agent", KEEP_GOING_MOVE, KEEP_GOING), main=1, last=True)
    assert _reply(decide(ctx, "qa_silence", R)).end_qa  # silent after it on the last question: ends at once


def test_last_question_announced_before_it_is_asked_says_last_after_keep_going():
    ctx = session(("cand", LONG), ("agent", "dig", FOLLOW_UP), ("cand", SHORT), ("agent", KEEP_GOING_MOVE, KEEP_GOING),
                  ("cand", "Phải làm sạch dữ liệu"), last=True)
    assert _reply(decide(ctx, "qa_answer", R)).text == LAST + Q1


def test_a_thin_first_answer_keeps_its_reask():
    # no content yet on a main question with no follow-up: the re-ask (Q2) is better than "keep going"
    ctx = session(("cand", "dạ có"), follow_up_max=0)
    assert _reply(decide(ctx, "qa_answer", R)).log.move == "answer_reask"


def test_v1_never_keeps_going():
    ctx = after_followup(SHORT).model_copy(update={"variant": Variant.V1})
    d = decide(ctx, "qa_answer", R)
    assert not (isinstance(d, Scripted) and d.reply.log and d.reply.log.move == KEEP_GOING_MOVE)


# --- through the real v2 Orchestrator (screening / ai) ---------------------------------------------------------

def _one_followup(ctx):
    """The backend's setting: one follow-up per main question (``follow_up.max = 1``)."""
    ov = ctx.request.overrides
    qs = [q.model_copy(update={"follow_up_max": 1}) for q in ov.qa_questions]
    request = ctx.request.model_copy(update={"overrides": ov.model_copy(update={"qa_questions": qs})})
    return ctx.model_copy(update={"request": request})


def _agent_lines(ctx):
    return [t.content for t in ctx.transcript.turns if t.role == "agent"]


def _runner_to_followup():
    from app.contracts import CandidateJoined, CandidateSpoke, PrecheckResult
    from app.orchestrator.adapters.live import scripted_live_interview
    from app.orchestrator.adapters.mock import mock_ports
    from app.orchestrator.scenario import LiveInterviewSpec
    from app.orchestrator.store.runner import Runner
    from test.orchestrator.factories import RULES, V2_T0, run_turn_jobs_now, v2_ctx

    ports = mock_ports()
    ports.interview = scripted_live_interview(LiveInterviewSpec(turns=[], guards=[], prompt_version="v5"))
    runner = Runner(ports, RULES)

    def send(ctx, event):
        ctx, trace = runner.process(ctx, [event])
        return run_turn_jobs_now(runner, ctx, trace)[0]

    ctx = _one_followup(v2_ctx())
    for e in (CandidateJoined(ts=V2_T0), PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)):
        ctx = send(ctx, e)
    ctx = send(ctx, CandidateSpoke(ts=V2_T0 + 100, text=LONG))  # the answer, then the one follow-up
    assert ctx.question_log[-1].main_index is None and ctx.question_log[-1].move not in QA_SIDE_MOVES
    return runner, send, ctx, V2_T0 + 100


def test_orchestrator_short_followup_answer_keeps_going_then_silence_moves_on_at_the_first_tick():
    from app.contracts import CandidateSpoke, Tick
    from app.orchestrator.background.webhooks import answers_finished

    runner, send, ctx, t = _runner_to_followup()
    ctx = send(ctx, CandidateSpoke(ts=t + 10, text=SHORT))
    assert _agent_lines(ctx)[-1] == KEEP_GOING and ctx.question_log[-1].move == KEEP_GOING_MOVE
    assert ctx.question_log[-1].main_index is None and answers_finished(ctx) == 0  # still question 0
    assert ctx.silence_due is not None
    ctx = send(ctx, Tick(ts=ctx.silence_due + 1))
    log = ctx.question_log[-1]
    assert log.main_index == 1 and log.trigger == "qa_silence" and "nudge" not in [q.move for q in ctx.question_log]
    assert answers_finished(ctx) == 1


def test_orchestrator_answer_after_keep_going_moves_on_and_the_line_is_no_followup_in_the_evidence():
    from app.contracts import CandidateSpoke
    from app.orchestrator.background.webhooks import answer_record

    runner, send, ctx, t = _runner_to_followup()
    ctx = send(ctx, CandidateSpoke(ts=t + 10, text=SHORT))
    ctx = send(ctx, CandidateSpoke(ts=t + 20, text="Phải làm sạch dữ liệu trước khi nạp"))
    assert ctx.question_log[-1].main_index == 1
    record = answer_record(ctx, 0)
    assert len(record["follow_ups"]) == 1 and KEEP_GOING not in str(record)


def test_orchestrator_merged_long_continuation_retracts_keep_going_and_moves_on():
    from app.contracts import CandidateSpoke

    runner, send, ctx, t = _runner_to_followup()
    ctx = send(ctx, CandidateSpoke(ts=t + 10, text=SHORT))
    assert _agent_lines(ctx)[-1] == KEEP_GOING
    ctx = send(ctx, CandidateSpoke(ts=t + 12, text="làm sạch dữ liệu trước khi nạp vào kho", merge=True))
    assert KEEP_GOING_MOVE not in [q.move for q in ctx.question_log]
    assert ctx.question_log[-1].main_index == 1


def test_orchestrator_merged_short_continuation_says_keep_going_once_again():
    from app.contracts import CandidateSpoke

    runner, send, ctx, t = _runner_to_followup()
    ctx = send(ctx, CandidateSpoke(ts=t + 10, text=SHORT))
    ctx = send(ctx, CandidateSpoke(ts=t + 12, text="ừ", merge=True))
    assert [q.move for q in ctx.question_log].count(KEEP_GOING_MOVE) == 1
    assert _agent_lines(ctx)[-1] == KEEP_GOING
