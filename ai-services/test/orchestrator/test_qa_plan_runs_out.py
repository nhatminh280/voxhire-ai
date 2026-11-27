"""R5 (final review C1): the plan runs out of main questions with Q&A time left.

The answer to the last main question may come in fragments. The reply that ends Q&A ("no main left")
must not open the coding part at once: the FSM waits for the candidate to finish, exactly as for the
"câu cuối nhé" question (R5). Real FSM + real Session + real LiveInterview policy; only the LLM endpoint
is faked (follow-up lines).
"""

from langgraph.checkpoint.memory import MemorySaver

from app.contracts import (
    AgentTurn, CandidateJoined, CandidateSpoke, Competency, InterviewState as S, JdSkill, PartSubmitted,
    PlanContract, PrecheckResult, ScoreColumn, SeniorityLevel, SessionPhase, SkillKind, Tick, Variant,
)
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import InterviewRules, TimingRules
from app.orchestrator.fsm import transition
from app.orchestrator.store.graph import Session
from test.orchestrator.factories import RULES as FSM_RULES, T0, apply, at_state, make_request
from test.orchestrator.test_live_interview import GOOD, GOOD2, Fake, make_live

RULES = TimingRules()
QUIET = RULES.qa_last_answer_quiet_s
PART_1 = "Em sẽ xem kế hoạch thực thi của truy vấn trước tiên"
PART_2 = "rồi thêm chỉ mục cho cột đang lọc nhiều nhất"


class Planning:
    """Three core skills: the mock assignment writes exactly three main questions."""

    def plan(self, request):
        return PlanContract(
            seniority_level=SeniorityLevel.intern, domain="backend",
            competencies=[Competency(name=ScoreColumn.technical_depth, weight=40),
                          Competency(name=ScoreColumn.problem_solving, weight=40),
                          Competency(name=ScoreColumn.communication, weight=20)],
            jd_skills=[JdSkill(name=n, column=ScoreColumn.technical_depth, kind=SkillKind.core)
                       for n in ("python", "postgresql", "fastapi")])


def _at_last_main() -> tuple[Session, float]:
    """A session in Q&A with the third (last) main question just asked, well before the 2' warning."""
    ports = mock_ports()
    ports.planning = Planning()
    ports.interview = make_live(Fake([("clarify", GOOD), ("clarify", GOOD2)]), InterviewRules(prompt_version="v7"))
    s = Session.create("qa-runs-out", make_request(SeniorityLevel.intern), Variant.V3, ports, RULES, MemorySaver())
    s.send(CandidateJoined(ts=T0))
    s.send(PrecheckResult(ts=T0 + 1, passed=True, consent=True))
    s.send(PartSubmitted(ts=T0 + 2))  # Q&A opens, qa_start asks main 0
    assert len(s.ctx.assignment.qa_questions) == 3
    for ts in (T0 + 10, T0 + 12, T0 + 20, T0 + 22):  # KL: the first "không biết" of a main is encouraged, the second
        s.send(CandidateSpoke(ts=ts, text="em không biết"))  # R3: moves on; so main 1, then main 2, the last one
    mains = [q.main_index for q in s.ctx.question_log if q.main_index is not None]
    assert mains == [0, 1, 2] and s.ctx.state == S.in_qa and not s.ctx.qa_last_question
    return s, T0 + 22


def _qa_answers(s: Session) -> list[str]:
    return [t.content for t in s.ctx.transcript.turns if t.role == "candidate" and t.phase == SessionPhase.qa]


def test_quota_spent_on_last_main_waits_for_the_whole_answer():
    s, t = _at_last_main()
    s.send(CandidateSpoke(ts=t + 10, text="Em sẽ đo thời gian truy vấn trước rồi mới tối ưu"))  # follow-up 1
    s.send(CandidateSpoke(ts=t + 20, text="Em dùng explain analyze để xem kế hoạch chạy"))  # follow-up 2
    t = t + 30
    s.send(CandidateSpoke(ts=t, text=PART_1))  # quota spent, no main left: the reply ends Q&A
    assert s.ctx.state == S.in_qa and s.ctx.qa_end_due == t + QUIET
    s.send(CandidateSpoke(ts=t + 1.5, text=PART_2))  # second fragment after a 1.5 s pause
    assert s.ctx.state == S.in_qa and s.ctx.qa_end_due == t + 1.5 + QUIET
    s.send(Tick(ts=t + 2.0))  # the first mark has passed, the new one has not
    assert s.ctx.state == S.in_qa
    s.send(Tick(ts=t + 1.5 + QUIET))
    assert s.ctx.state == S.in_coding
    assert _qa_answers(s)[-2:] == [PART_1, PART_2]


def test_unknown_on_last_main_waits_for_the_whole_answer():
    s, t = _at_last_main()
    t = t + 10
    s.send(CandidateSpoke(ts=t, text="em không biết"))  # KL: encouraged first, the last main stays open
    assert s.ctx.question_log[-1].move == "encourage_unknown" and s.ctx.qa_end_due is None
    t = t + 5
    s.send(CandidateSpoke(ts=t, text="em không biết"))  # R3 on the last main: no main left, Q&A ends
    assert s.ctx.state == S.in_qa and s.ctx.qa_end_due == t + QUIET
    assert s.ctx.question_log[-1].move == "admits_unknown"
    s.send(CandidateSpoke(ts=t + 1.5, text=PART_2))
    assert s.ctx.state == S.in_qa and s.ctx.qa_end_due == t + 1.5 + QUIET
    s.send(Tick(ts=t + 1.5 + QUIET))
    assert s.ctx.state == S.in_coding
    assert _qa_answers(s)[-2:] == ["em không biết", PART_2]


# --- pure FSM: which agent replies hold ------------------------------------------------------------

def _answered():
    """Q&A, one main asked and answered; the agent's reply to that answer is due."""
    return apply(at_state(S.in_qa), CandidateSpoke(ts=T0 + 160, text=PART_1))


def test_end_qa_reply_to_an_answer_holds_instead_of_opening_coding():
    step = transition(_answered(), AgentTurn(ts=T0 + 161, trigger="qa_answer", text=None, end_qa=True), FSM_RULES)
    assert step.rejected is None and step.effects == [] and step.ctx.state == S.in_qa
    assert step.ctx.qa_end_due == T0 + 160 + QUIET  # counted from the candidate's last fragment
    assert apply(step.ctx, Tick(ts=T0 + 162)).state == S.in_coding


def test_end_qa_reply_with_a_closing_line_is_kept_then_holds():
    step = transition(_answered(), AgentTurn(ts=T0 + 161, trigger="qa_answer", text="Cảm ơn bạn.", end_qa=True),
                      FSM_RULES)
    assert step.effects == [] and step.ctx.state == S.in_qa
    assert step.ctx.transcript.turns[-1].role == "agent" and step.ctx.transcript.turns[-1].content == "Cảm ơn bạn."
    assert step.ctx.qa_end_due == T0 + 160 + QUIET
    ctx = apply(step.ctx, CandidateSpoke(ts=T0 + 162, text=PART_2))  # a late fragment still extends
    assert ctx.state == S.in_qa and ctx.qa_end_due == T0 + 162 + QUIET
    assert apply(ctx, Tick(ts=T0 + 162 + QUIET)).state == S.in_coding


def test_end_qa_on_silence_still_opens_coding_at_once():
    ctx = at_state(S.in_qa)
    step = transition(ctx, AgentTurn(ts=T0 + 200, trigger="qa_silence", text=None, end_qa=True), FSM_RULES)
    assert step.ctx.state == S.in_coding and step.ctx.qa_end_due is None
