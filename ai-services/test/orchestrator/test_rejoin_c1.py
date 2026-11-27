"""C1 (R5): rejoin after silence pushed a main question forward re-asks that open main question.

Ported from the debug repro of sessions 87601e34 / a07417a6. Real FSM + Session + LiveInterview policy;
only the LLM endpoint is faked. Helpers come from test_qa_silence_flow.
"""

from app.agents.interview_core.lines import AUDIO_OK
from app.agents.interview_core.scripted import qa_progress
from app.contracts import CandidateLeft, CandidateRejoined, CandidateSpoke, Tick
from app.orchestrator.fsm import REJOIN, planned_qa
from test.orchestrator.test_qa_silence_flow import RULES, T0, _session, _silence_rounds, says


def _last_main_text(ctx) -> str:
    """Bare plan text of the newest logged main question (what a rejoin re-asks, S6)."""
    q = [q for q in ctx.question_log if q.main_index is not None][-1]
    return planned_qa(ctx)[q.main_index].text


def _agent_count(s) -> int:
    return sum(1 for t in s.ctx.transcript.turns if t.role == "agent")


def test_rejoin_after_silence_pushed_main_reasks_open_main():
    s = _session()
    t = _silence_rounds(s, 3)  # nudge, mic check, then main 2 pushed by silence: main 2 is open
    k2 = _last_main_text(s.ctx)
    assert [q.main_index for q in s.ctx.question_log if q.main_index is not None] == [0, 1]
    s.send(CandidateLeft(ts=t + 5))
    assert says(s.send(CandidateRejoined(ts=t + 60))) == [REJOIN, k2]
    assert qa_progress(s.ctx).current_index == 1


def test_rejoin_after_many_silence_rounds_reasks_the_last_main():
    s = _session()
    t = _silence_rounds(s, 6)  # (nudge, mic check, next main) twice: main 3 is open
    k3 = _last_main_text(s.ctx)
    s.send(CandidateLeft(ts=t + 5))
    assert says(s.send(CandidateRejoined(ts=t + 60))) == [REJOIN, k3]
    assert qa_progress(s.ctx).current_index == 2


def test_three_rejoins_keep_open_main():
    s = _session()
    t = _silence_rounds(s, 3)
    k2 = _last_main_text(s.ctx)
    asked, agent_before = qa_progress(s.ctx).asked_main, _agent_count(s)
    for _ in range(3):  # a07417a6: three drops, each rejoined within ~10 s
        s.send(CandidateLeft(ts=t + 5))
        assert says(s.send(CandidateRejoined(ts=t + 15))) == [REJOIN, k2]
        t += 20
    assert _agent_count(s) == agent_before + 3
    assert qa_progress(s.ctx).asked_main == asked
    assert [q.move for q in s.ctx.question_log[-3:]] == ["reask"] * 3


def test_answer_after_rejoin_follows_the_reask():
    s = _session()
    t = _silence_rounds(s, 3)
    k2 = _last_main_text(s.ctx)
    s.send(CandidateLeft(ts=t + 5))
    s.send(CandidateRejoined(ts=t + 60))
    s.send(CandidateSpoke(ts=t + 70, text="Tôi đã dùng PostgreSQL để lưu dữ liệu đơn hàng"))
    turns = s.ctx.transcript.turns
    assert turns[-2].role == "candidate" or turns[-1].role == "candidate"
    cand = max(i for i, x in enumerate(turns) if x.role == "candidate")
    before = [x for x in turns[:cand] if x.role == "agent"][-1]
    assert before.content == k2 and before.ts == t + 60


def test_followup_then_silence_pushed_main_is_reasked():
    s = _session()
    s.send(CandidateSpoke(ts=T0 + 10, text="Mình dùng Python để viết script xử lý dữ liệu"))
    t, n = T0 + 10, len(s.ctx.question_log)
    while qa_progress(s.ctx).asked_main < 2 and t < T0 + 600:  # silence until the next main is asked
        t += RULES.qa_silence_s + 1
        s.send(Tick(ts=t))
    assert qa_progress(s.ctx).asked_main == 2 and len(s.ctx.question_log) > n
    k2 = _last_main_text(s.ctx)
    assert s.ctx.question_log[-1].main_index == 1  # the open line is main 2, pushed by silence
    s.send(CandidateLeft(ts=t + 5))
    assert says(s.send(CandidateRejoined(ts=t + 60))) == [REJOIN, k2]


def test_silence_after_rejoin_starts_over_with_a_nudge():  # M5: a pre-leave check is not carried over
    s = _session()
    t = _silence_rounds(s, 2)  # nudge, then the mic check
    s.send(CandidateLeft(ts=t + 5))
    s.send(CandidateRejoined(ts=t + 60))
    s.send(Tick(ts=t + 60 + RULES.qa_silence_s + 1))
    assert [(q.move or "-", q.main_index) for q in s.ctx.question_log][-2:] == [("reask", None), ("nudge", None)]
    assert qa_progress(s.ctx).asked_main == 1  # still main 1: silence did not jump to the next main


def test_rejoin_after_audio_ok_reasks_the_bare_main_question():  # M5
    s = _session()
    t = _silence_rounds(s, 2)  # nudge, mic check
    s.send(CandidateSpoke(ts=t + 5, text="alo, bạn nghe mình rõ không"))  # AUDIO_OK + main is said
    k = _last_main_text(s.ctx)
    assert s.ctx.transcript.turns[-1].content == AUDIO_OK + k
    s.send(CandidateLeft(ts=t + 10))
    assert says(s.send(CandidateRejoined(ts=t + 60))) == [REJOIN, k]
    assert s.ctx.transcript.turns[-1].content == k  # the logged reask is bare too
