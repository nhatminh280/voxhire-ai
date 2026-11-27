"""Q&A with nobody speaking: nudge, then a mic check, then the next main question (R6, B2).

Real FSM + real Session + real LiveInterview policy; only the LLM endpoint is faked (nudge lines).
Helpers are shared with test_qa_rejoin* (Task 5).
"""

from langgraph.checkpoint.memory import MemorySaver

from app.agents.interview_core.lines import AUDIO_CHECK, MOVE_ON_CHECK
from app.contracts import (
    CandidateJoined, CandidateSpoke, Competency, JdSkill, PartSubmitted, PlanContract, PrecheckResult,
    ScoreColumn, SeniorityLevel, SkillKind, Tick, Variant,
)
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import InterviewRules, TimingRules
from app.orchestrator.store.graph import Session
from test.orchestrator.factories import T0, make_request
from test.orchestrator.test_live_interview import Fake, make_live

RULES = TimingRules(qa_silence_s=40)  # this flow's own window (the live default is 30 s, serve.py)
NUDGES = ["Bạn có thể chia sẻ về một dự án cụ thể mà bạn từng làm không?",
          "Bạn có thể bắt đầu từ một lỗi nhỏ mà bạn nhớ nhất không?",
          "Bạn cứ thoải mái suy nghĩ rồi chia sẻ với mình nhé?"]


class Planning:
    def plan(self, request):
        return PlanContract(
            seniority_level=SeniorityLevel.intern, domain="backend",
            competencies=[Competency(name=ScoreColumn.technical_depth, weight=40),
                          Competency(name=ScoreColumn.problem_solving, weight=40),
                          Competency(name=ScoreColumn.communication, weight=20)],
            jd_skills=[JdSkill(name=n, column=ScoreColumn.technical_depth, kind=SkillKind.verify_cv)
                       for n in ("python", "postgresql", "fastapi")])


def says(trace):
    """The lines the agent says in a list of steps."""
    return [e["text"] for st in trace for e in st["effects"] if e["type"] == "say"]


def _session() -> Session:
    """A session in Q&A, main question 0 already asked."""
    ports = mock_ports()
    ports.planning = Planning()
    ports.interview = make_live(Fake([("nudge", t) for t in NUDGES]), InterviewRules(prompt_version="v7"))
    s = Session.create("qa-silence", make_request(SeniorityLevel.intern), Variant.V3, ports, RULES,
                       MemorySaver())
    s.send(CandidateJoined(ts=T0))
    s.send(PrecheckResult(ts=T0 + 1, passed=True, consent=True))
    s.send(PartSubmitted(ts=T0 + 2))  # quiz done: Q&A opens, qa_start asks main 0
    return s


def _silence_rounds(s: Session, n: int) -> float:
    """``n`` ticks, each one past a silence window; returns the last ts."""
    t = T0 + 2
    for _ in range(n):
        t += RULES.qa_silence_s + 1
        s.send(Tick(ts=t))
    return t


def test_silent_candidate_gets_a_mic_check_before_each_next_main():
    s = _session()
    _silence_rounds(s, 6)
    assert [(q.move or "-", q.main_index) for q in s.ctx.question_log] == [
        ("-", 0), ("nudge", None), ("audio_check", None), ("-", 1), ("nudge", None),
        ("audio_check", None), ("-", 2)]


def test_mic_check_line_is_said_once_per_main():
    s = _session()
    _silence_rounds(s, 2)
    assert [t.content for t in s.ctx.transcript.turns if t.role == "agent"][-1] == AUDIO_CHECK


def test_filler_then_silence_gets_move_on_check_not_next_main():
    s = _session()
    s.send(CandidateSpoke(ts=T0 + 10, text="ừm"))  # unclear line; the silence clock restarts
    t = T0 + 10
    for _ in range(2):
        t += RULES.qa_silence_s + 1
        s.send(Tick(ts=t))
    log = [(q.move or "-", q.main_index) for q in s.ctx.question_log]
    assert log == [("-", 0), ("unclear", None), ("nudge", None), ("move_on_check", None)]
    assert [x.content for x in s.ctx.transcript.turns if x.role == "agent"][-1] == MOVE_ON_CHECK
