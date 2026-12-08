"""The live Interview Agent follows the session language (R2): a v2 AI screening run end to end.

Real v2 Orchestrator (store runner, mock ports) and the real ``LiveInterview`` (prompt v10) over a fake LLM endpoint
(``httpx.MockTransport``, no network). The same script runs in an English and a Vietnamese session: the English one
must sound English everywhere (lines, prompts, context, guard), the Vietnamese one must say exactly what it said
before the language was wired in (``VI_SNAPSHOT`` was captured on the code before that change).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from itertools import cycle
from string import Formatter
from typing import Any

import httpx

from app.agents.interview_core import context as context_module
from app.agents.interview_core import lines, lines_en
from app.agents.interview_core.agent import _REGEN_REASONS_EN, LiveInterview, _regen_message
from app.agents.interview_core.context import build_context
from app.agents.interview_core.guard import GuardOutcome
from app.agents.interview_core.prompts import PROMPT_DIR
from app.agents.interview_core.scripted_llm import scripted_settings
from app.agents.interview_core.text import has_vietnamese_marks
from app.contracts import (
    CandidateJoined,
    CandidateSpoke,
    ClosingBlock,
    CodeRun,
    CodeSnapshot,
    EvaluationContract,
    EvaluationDone,
    PrecheckResult,
    ScreeningBlock,
    SessionQuestion,
    TestFailure,
    Tick,
)
from app.llm.budget import Budget
from app.llm.client import LlmClient
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import InterviewRules
from app.orchestrator.store.runner import Runner
from test.orchestrator.factories import RULES, S, V2_T0, apply, make_spec, run_turn_jobs_now, v2_ctx
from test.orchestrator.llm_fakes import fake_http, sse_chunks, sse_response
from test.orchestrator.test_report import _card

USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
GUARD_MODEL = scripted_settings().agents["guard"].model
BLOCK = {"ok": False, "types": ["F4"], "reason": "leading"}


@dataclass
class Script:
    """One language's words: HR's questions and facts, the candidate's turns and the fake model's drafts."""

    questions: tuple[str, ...]
    facts: list[str]
    unknown: str  # "I don't know": the encouragement
    answers: list[str]  # real answers (12+ words each)
    hint: str  # a hint request: refused in Q&A
    ask: str  # a question in the closing part
    done: str  # no more questions
    drafts: list[str]  # generated follow-ups, in order
    closing_answer: str


EN = Script(
    questions=("How did you find the cause of a slow API endpoint in your last project?",
               "How do you explain a technical trade-off to a teammate who disagrees?"),
    facts=["The team works hybrid, three days a week in the office."],
    unknown="I don't know",
    answers=[
        "I looked at the request logs first and then measured each database query the endpoint made.",
        "The slowest query had no index on the filter column so every request scanned the whole table.",
        "I added the index and compared the response time before and after on the staging server.",
        "I usually write down both options with their costs and then we compare them against the goal.",
        "Last time we chose the simpler queue because the team could run it without extra training.",
        "We agreed to revisit the choice after one month and we kept a short note about the reasons.",
    ],
    hint="give me a hint",
    ask="Does the team work in the office or remotely?",
    done="No, that's all from me, thank you.",
    drafts=["Which query did you measure first?", "What did the logs show for that endpoint?",
            "How did you check the index was used?", "Who made the final decision in that case?",
            "What did the note about the reasons contain?"],
    closing_answer="The team works hybrid, three days a week in the office. Do you have any other questions?",
)

VI = Script(
    questions=("Bạn đã tìm nguyên nhân một API chậm trong dự án gần nhất như thế nào?",
               "Bạn giải thích một lựa chọn kỹ thuật cho đồng đội không đồng ý ra sao?"),
    facts=["Đội làm hybrid, ba ngày một tuần ở văn phòng."],
    unknown="em không biết ạ",
    answers=[
        "em xem log của request trước rồi đo từng câu truy vấn cơ sở dữ liệu mà endpoint gọi tới",
        "câu chậm nhất không có index trên cột lọc nên mỗi request đều quét hết cả bảng dữ liệu",
        "em thêm index rồi so thời gian phản hồi trước và sau khi thêm trên máy chủ staging",
        "em thường ghi ra cả hai cách cùng chi phí của từng cách rồi cả nhóm so với mục tiêu chung",
        "lần trước nhóm chọn hàng đợi đơn giản hơn vì mọi người vận hành được mà không cần học thêm",
        "nhóm hẹn xem lại lựa chọn sau một tháng và có ghi chú ngắn về lý do đã chọn cách đó",
    ],
    hint="gợi ý cho em với",
    ask="Đội mình làm ở văn phòng hay làm từ xa ạ?",
    done="Dạ em hết câu hỏi rồi, em cảm ơn.",
    drafts=["Bạn đo câu truy vấn nào trước?", "Log của endpoint đó cho thấy điều gì?",
            "Bạn kiểm tra index đã được dùng bằng cách nào?", "Ai là người quyết định cuối cùng lúc đó?",
            "Ghi chú về lý do đó gồm những gì?"],
    closing_answer="Đội làm hybrid, ba ngày một tuần ở văn phòng. Bạn còn câu hỏi nào khác không?",
)


@dataclass
class FakeLlm:
    """The fake endpoint: generation takes ``drafts`` in order (the last repeats), the guard says ok unless
    ``guards`` has an item, the closing call answers then closes. Every request is kept."""

    drafts: list[str]
    closing_answer: str
    guards: list[dict[str, Any]] = field(default_factory=list)
    requests: list[tuple[str, list[dict[str, Any]]]] = field(default_factory=list)
    _turns: int = 0
    _closing: int = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        props = body["response_format"]["json_schema"]["schema"]["properties"]
        if body["model"] == GUARD_MODEL:
            kind, payload = "guard", self.guards.pop(0) if self.guards else {"ok": True}
        elif "answer" in props:
            self._closing += 1
            done = self._closing > 1
            kind, payload = "closing", {"answer": "" if done else self.closing_answer, "done": done}
        else:
            prop = props["move"]
            allowed = prop.get("enum") or [prop["const"]]
            text = self.drafts[min(self._turns, len(self.drafts) - 1)]
            self._turns += 1
            kind, payload = "turn", {"move": allowed[0], "question": text}
        self.requests.append((kind, body["messages"]))
        return sse_response(sse_chunks([json.dumps(payload, ensure_ascii=False)], USAGE))


def _spec(language: str, script: Script):
    columns = cycle(("problem_solving", "communication"))
    questions = [SessionQuestion(id=f"q{i}", text=text, competency=next(columns))
                 for i, text in enumerate(script.questions, 1)]
    block = ScreeningBlock(questions=questions, closing=ClosingBlock(minutes=5, facts=script.facts))
    return make_spec("screening", "ai", language=language, screening=block)


def _live(fake: FakeLlm) -> LiveInterview:
    settings = scripted_settings()
    client = LlmClient(settings, Budget(1e6), http_client=fake_http(fake),
                       env={settings.agents["interview"].api_key_env: "dummy-key-not-real"})
    return LiveInterview(client, InterviewRules(prompt_version="v10"), clock=lambda: 0.0)


@dataclass
class Run:
    ctx: Any
    fake: FakeLlm

    @property
    def agent_lines(self) -> list[str]:
        return [t.content for t in self.ctx.transcript.turns if t.role == "agent"]


def _run(language: str, script: Script, fake: FakeLlm | None = None) -> Run:
    """Drive one AI screening from the join to ``completed`` with the same script in either language."""
    fake = fake or FakeLlm(list(script.drafts), script.closing_answer, guards=[BLOCK])
    ports = mock_ports()
    ports.interview = _live(fake)
    runner = Runner(ports, RULES)

    def send(ctx, event):
        ctx, trace = runner.process(ctx, [event])
        return run_turn_jobs_now(runner, ctx, trace)[0]

    ctx = v2_ctx(_spec(language, script))
    ctx = send(ctx, CandidateJoined(ts=V2_T0))
    ctx = send(ctx, PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True))
    t = ctx.silence_due + 1
    ctx = send(ctx, Tick(ts=t))  # silence: the fixed nudge
    for text in (script.hint, script.unknown, *script.answers):
        if ctx.state != S.in_qa:
            break
        t += 20
        ctx = send(ctx, CandidateSpoke(ts=t, text=text))
    for _ in range(5):  # the Q&A end (R5) waits for a tick
        if ctx.state != S.in_qa:
            break
        t += 20
        ctx = send(ctx, Tick(ts=t))
    assert ctx.state == S.in_closing, ctx.state
    for text in (script.ask, script.done):
        t += 20
        ctx = send(ctx, CandidateSpoke(ts=t, text=text))
    assert ctx.state == S.evaluating, ctx.state
    t += RULES.evidence_wait_s + 1
    ctx = send(ctx, Tick(ts=t))
    job = next(j for j in ctx.pending_jobs if j.kind == "evaluation")
    done = EvaluationDone(ts=t + 30, job_id=job.job_id, evidence_version=job.evidence_version,
                          evaluation=EvaluationContract(interview_id=ctx.interview_id, scorecard=_card()))
    ctx = send(ctx, done)
    return Run(ctx, fake)


def _moves(run: Run) -> list[str]:
    return [q.move for q in run.ctx.question_log if q.text]


# Captured from the Vietnamese run on the code before the session language was wired in (Task 9, Step 2):
# what the AI said, and the logged move of each line.
VI_SNAPSHOT = [
    "Bạn đã tìm nguyên nhân một API chậm trong dự án gần nhất như thế nào?",
    "Bạn cứ thong thả suy nghĩ nhé, nghĩ tới đâu nói tới đó cũng được.",
    "Phần này mình không gợi ý được, mình hỏi lại nhé: "
    "Bạn đã tìm nguyên nhân một API chậm trong dự án gần nhất như thế nào?",
    "Không sao, bạn thử suy nghĩ thêm một chút, hoặc đoán theo cách bạn hiểu cũng được nhé.",
    "Được rồi, mình chuyển sang câu khác nhé. "
    "Bạn giải thích một lựa chọn kỹ thuật cho đồng đội không đồng ý ra sao?",
    "Log của endpoint đó cho thấy điều gì?",
    "Bạn kiểm tra index đã được dùng bằng cách nào?",
    "Phần cuối, bạn có câu hỏi nào cho bên mình về vị trí, đội ngũ hay các bước tiếp theo không?",
    "Đội làm hybrid, ba ngày một tuần ở văn phòng. Bạn còn câu hỏi nào khác không?",
]
VI_MOVES = ["", "nudge", "hint_request", "encourage_unknown", "", "clarify", "clarify", "closing_invite",
            "closing_answer"]


def test_english_session_completes():
    run = _run("en", EN)
    assert run.ctx.state == S.completed
    moves = _moves(run)
    for move in ("nudge", "encourage_unknown", "hint_request", "clarify", "closing_invite", "closing_answer"):
        assert move in moves, moves


def test_english_session_speaks_english():
    run = _run("en", EN)
    said = run.agent_lines
    assert said and all(not has_vietnamese_marks(line) for line in said), said
    assert lines_en.QA_NUDGES[0] in said and lines_en.ENCOURAGE_UNKNOWN[0] in said
    assert lines_en.HINT_REFUSAL_QA + EN.questions[0] in said
    assert lines_en.CLOSING_INVITE in said and EN.closing_answer in said
    common = (PROMPT_DIR / "interview" / "v10" / "en" / "common.txt").read_text(encoding="utf-8")
    guard = (PROMPT_DIR / "guard" / "v1" / "en" / "system.txt").read_text(encoding="utf-8")
    turns = [m for kind, m in run.fake.requests if kind == "turn"]
    assert turns and all(m[0]["role"] == "system" and m[0]["content"].startswith(common) for m in turns)
    assert all(m[0]["content"] == guard for kind, m in run.fake.requests if kind == "guard")
    # everything the model reads is English too: context, regeneration note, guard input, closing prompt
    for kind, messages in run.fake.requests:
        for message in messages:
            assert not has_vietnamese_marks(message["content"]), (kind, message["content"][:300])
    assert any(kind == "guard" for kind, _ in run.fake.requests)
    assert any(kind == "closing" for kind, _ in run.fake.requests)


def test_english_regeneration_note_is_english():
    run = _run("en", EN)
    regen = [m[-1]["content"] for kind, m in run.fake.requests if kind == "turn" and len(m) > 2]
    assert regen and all(text.startswith("Your last line was blocked because:") for text in regen), regen
    assert _REGEN_REASONS_EN["llm"] in regen[0]


def test_regeneration_reasons_cover_every_code_in_both_languages():
    assert set(_REGEN_REASONS_EN) == set(lines.REGEN_REASONS)
    assert "wrong_language" in lines.REGEN_REASONS
    assert all(not has_vietnamese_marks(text) for text in _REGEN_REASONS_EN.values())
    outcome = GuardOutcome(ok=False, reasons=["wrong_language", "too_long"])
    assert _regen_message(outcome, "en") == (
        f"Your last line was blocked because: {_REGEN_REASONS_EN['wrong_language']}; "
        f"{_REGEN_REASONS_EN['too_long']}. "
        "Choose your move again and write a different line that avoids these problems.")
    assert _regen_message(outcome) == (
        f"Câu vừa rồi bị chặn vì: {lines.REGEN_REASONS['wrong_language']}; {lines.REGEN_REASONS['too_long']}. "
        "Hãy chọn lại nước đi và viết câu khác tránh các lỗi đó.")


def _all_safe_lines() -> set[str]:
    out: set[str] = set()
    for name in (n for n in dir(lines_en) if n.isupper()):
        value = getattr(lines_en, name)
        if isinstance(value, str):
            out.add(value)
        elif isinstance(value, tuple):
            out.update(v for v in value if isinstance(v, str))
    return out


def test_english_turn_falls_back_to_english_safe_line():
    script = replace(EN, questions=EN.questions + ("What would you change if you did that project again?",))
    vietnamese = ["Bạn có kinh nghiệm Redis không?"]
    fake = FakeLlm(vietnamese, EN.closing_answer)  # every draft is Vietnamese: the guard blocks both
    run = _run("en", script, fake)
    assert run.ctx.state == S.completed
    said = run.agent_lines
    assert all(not has_vietnamese_marks(line) for line in said), said
    fallbacks = [q for q in run.ctx.question_log if q.final_source == "safe_fallback" and q.text]
    assert fallbacks
    for q in fallbacks:
        assert q.guard_reasons == ["wrong_language", "wrong_language"]  # the draft and its regeneration
        assert q.text in said and q.text not in vietnamese
        bare = next(m for m in script.questions if q.text.endswith(m))  # the next main question, behind ...
        assert q.text[: len(q.text) - len(bare)] in _all_safe_lines(), q.text  # ... an English line from lines_en
    assert lines_en.BRIDGES[2] + script.questions[2] in [q.text for q in fallbacks]


def test_english_coding_turn_falls_back_to_english_safe_line():
    from test.orchestrator.test_live_interview import Fake, code, make_live

    ctx = code(speech="I think a dictionary works here, is that right?")
    ctx = ctx.model_copy(update={"spec": make_spec("screening", "ai", language="en")})
    fake = Fake(gen=["Bạn có kinh nghiệm Redis không?"])
    reply = make_live(fake, InterviewRules(prompt_version="v10")).next_turn(ctx, "coding_speech")
    assert reply.text == lines_en.CODING_SAFE_LINE
    assert "wrong_language" in reply.log.guard_reasons
    (first, regen) = fake.gen_requests
    assert "Always reply in English" in first["messages"][0]["content"]
    assert regen["messages"][-1]["content"].startswith("Your last line was blocked because:")


def test_vietnamese_session_unchanged():
    run = _run("vi", VI)
    assert run.ctx.state == S.completed
    assert run.agent_lines == VI_SNAPSHOT
    assert _moves(run) == VI_MOVES
    assert lines.CLOSING_INVITE in run.agent_lines


def _en(ctx):
    """The same context as an English session (set last: a spec also switches the FSM to v2)."""
    return ctx.model_copy(update={"spec": make_spec("screening", "ai", language="en")})


def test_context_labels_match_in_both_languages():
    vi, en = context_module._TEXT["vi"], context_module._TEXT["en"]
    assert set(vi) == set(en)
    for key in vi:
        fields = {f for _, f, _, _ in Formatter().parse(vi[key]) if f}
        assert fields == {f for _, f, _, _ in Formatter().parse(en[key]) if f}, key
        assert not has_vietnamese_marks(en[key]), key


def test_english_coding_context():
    from test.orchestrator.test_interview_context import RULES as CTX_RULES, _at, _coding, _gen, _hint

    ctx = _coding()
    s = ctx.problem_started_at
    first = build_context(_en(_at(apply(ctx, CodeSnapshot(ts=s + 30, code="def f(s):\n    pass")), s + 40, 300)),
                          "coding_silence", CTX_RULES)
    assert first.startswith("- **Part:** coding interview, problem 1/2 (easy, ")
    assert ", running for 0:40 · Python · Backend Intern.\n" in first
    for line in ("- **Test:** not run yet.\n", "- **Candidate said:** (nothing)",
                 "**Asked in this problem:** none yet.", "- **Think-aloud reminders used:** 0/2\n",
                 "- **Event:** long silence.\n"):
        assert line in first
    ctx = apply(
        ctx,
        CodeSnapshot(ts=s + 10, code='def reverse_words(s):\n    return " ".join(s.split(" ")[::-1])'),
        _gen(s + 50, "How will you split the words?", move="ask_approach", trigger="coding_speech"),
        CandidateSpoke(ts=s + 60, text="I split on spaces and reverse the list."),
        _hint(s + 250, "If you only look at the first element, which one must come first?"),
        CandidateSpoke(ts=s + 262, text="the smaller one."),
        CodeRun(ts=s + 270, passed=2, total=3,
                failures=[TestFailure(input='reverse_words("  a  b ")', expected='"b a"', got='" b  a  "')]),
        CandidateSpoke(ts=s + 280, text="why did that fail..."),
    )
    out = build_context(_en(_at(ctx, s + 281, 100)), "code_run", CTX_RULES)
    assert out.splitlines()[1:] == [
        "- **Problem:** reverse_words(s): đảo thứ tự các từ. Một dấu cách giữa các từ.",  # HR's own text
        "- **Code:**",
        "  ```python",
        "  def reverse_words(s):",
        '      return " ".join(s.split(" ")[::-1])',
        "  ```",
        '- **Test (just run):** 2/3 pass. Fail: reverse_words("  a  b ") expected "b a", got " b  a  ".',
        '- **Hints used:** 1/2 — (4:10) Agent: "If you only look at the first element, which one must come '
        'first?" → Candidate: "the smaller one." · **Asked in this problem:** (0:50) "How will you split the words?" '
        '→ Candidate: "I split on spaces and reverse the list.".',
        "- **Event:** test fail.",
        "- **Candidate said:** why did that fail...",
    ]
    hint = apply(ctx, CandidateSpoke(ts=s + 300, text="could you give me a hint please?"))
    out = build_context(_en(_at(hint, s + 301, 80)), "coding_speech", CTX_RULES)
    assert "- **Test (4:30):** 2/3 pass." in out and "- **Event:** candidate asks for a hint." in out
    passed = _en(_at(apply(ctx, CodeRun(ts=s + 310, passed=3, total=3)), s + 311, 60))
    assert "- **Event:** just ran the code, all tests passed." in build_context(passed, "code_run", CTX_RULES)
