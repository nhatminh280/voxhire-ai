"""Prompt v8: follow-up kinds in the prompt, ``Turn.kind``, kind in the question log, kinds-used context line."""

import json

import httpx
import pytest

from app.contracts import (
    AgentTurn,
    CandidateSpoke,
    GuardResult,
    QuestionDraft,
    QuestionLog,
    QuestionSource,
)
from app.agents.interview_core import moves, prompts
from app.agents.interview_core.context import build_context
from app.agents.interview_core.lines import HINT_REFUSAL_QA
from app.agents.interview_core.policy import Scripted, decide
from app.orchestrator.config import InterviewRules
from test.orchestrator.factories import apply
from test.orchestrator.llm_fakes import sse_chunks, sse_response
from test.orchestrator.test_interview_context import QA0, _at, _gen, _main, _q02, _qa_base
from test.orchestrator.test_live_interview import BAD, GOOD, Q0, USAGE, make_live, qa

R7 = InterviewRules(prompt_version="v7")
R8 = InterviewRules(prompt_version="v8")
KINDS = ("why_chose", "difficulty", "example", "steps", "how_it_works", "result", "own_role")
KIND_LINE = "- **Kiểu hỏi tiếp đã dùng:**"


# --- prompt ---------------------------------------------------------------------------------------

def test_v8_prompt_loads_and_lists_the_seven_kinds():
    qa_text = prompts.load_interview_prompt("v8", "qa")
    for kind in KINDS:
        assert f"- {kind}:" in qa_text
    assert "Kiểu hỏi tiếp đã dùng" in qa_text  # the prompt names the context line it reads
    code_text = prompts.load_interview_prompt("v8", "code")
    assert "why_chose" not in code_text  # kinds are a Q&A matter
    folder = prompts.PROMPT_DIR / "interview"
    assert (folder / "v8" / "code.txt").read_text("utf-8") == (folder / "v7" / "code.txt").read_text("utf-8")


def test_v8_prompt_drops_the_three_template_cues():
    cues = ("VÌ SAO / DỰA VÀO ĐÂU", "quyết định của chính họ", "(họ sẽ kiểm tra thế nào, dựa vào đâu)")
    for phase in ("qa", "code"):
        v8 = prompts.load_interview_prompt("v8", phase)
        for cue in cues:
            assert cue not in v8
    v7 = prompts.load_interview_prompt("v7", "qa")
    assert all(cue in v7 for cue in cues)  # v7 stays as it was
    v8 = prompts.load_interview_prompt("v8", "qa")
    # kept rules: anti-leak (both lines), hint refusal, thin answer, skip request, personal topics
    for kept in ("gọi tên khái niệm / kỹ thuật / metric / hàm / tham số / tập dữ liệu mà ứng viên chưa nhắc tới",
                 "KHÔNG nhắc bất kỳ tập dữ liệu, chỉ số, công cụ, bước làm, so sánh hay ví dụ nào mà ứng viên chưa nói",
                 "Trong phần hỏi đáp KHÔNG có gợi ý. Ứng viên xin gợi ý → chọn hint_request.",
                 "KHÔNG chọn next; chọn rephrase hoặc lower.", "kiển câu", "hôn nhân, con cái",
                 "không phải câu có/không và không phải câu ra lệnh"):
        assert kept in v8
    assert "không giả định họ đã" in v8.lower()
    lines = {ln.split(":", 1)[0]: ln for ln in v8.splitlines() if ln.startswith("- ")}
    assert "biết là ổn" not in lines["- result"] and "chưa nói" in lines["- result"]  # no slide back to "dựa vào đâu"
    assert "chung chung" in lines["- steps"]  # only when told in general terms (no F1 repeat)
    leak = next(ln for ln in v8.splitlines() if "những thứ đó chính là đáp án" in ln)
    assert leak.startswith("- Mọi câu hỏi tiếp (dig, clarify, mọi kiểu)")  # not challenge / lower
    header = next(ln for ln in v8.splitlines() if ln.startswith("CÁCH HỎI"))
    assert "clarify" in header and "để trống kind" in header
    assert "không cách nào hợp" in v8  # clarify may leave kind empty


def test_v8_prompt_picks_one_concrete_detail_first():
    """Focus first: one concrete detail of the last answer, in their words; the kinds only say how to ask about it."""
    v8 = prompts.load_interview_prompt("v8", "qa")
    lines = v8.splitlines()
    focus = next(ln for ln in lines if ln.startswith("CHI TIẾT ĐỂ HỎI"))
    assert "focus" in focus and "GẦN NHẤT" in focus and "chính lời họ" in focus
    assert "để trống focus" in focus  # other moves
    assert lines.index(focus) < lines.index(next(ln for ln in lines if ln.startswith("CÁCH HỎI")))
    # thin, garbled or off-topic answer: no dig, ask again, never invent a detail
    thin = next(ln for ln in lines if ln.startswith("- Câu trả lời gần nhất quá ngắn"))
    assert "KHÔNG dig" in thin and "clarify hoặc rephrase" in thin and "không tự nghĩ ra" in thin
    # disguised yes/no is named and banned, direct forms given
    open_q = next(ln for ln in lines if ln.startswith("- Vẫn là câu hỏi mở"))
    assert '"Bạn có thể … không?"' in open_q and '"… được không?"' in open_q and "như thế nào?" in open_q
    # every kind example asks about X, the focus, instead of a generic "phần đó / việc đó"
    for ln in lines:
        if ln.startswith("- ") and ln.split(":", 1)[0][2:] in KINDS:
            example = ln.rsplit('("', 1)[1]
            assert " X" in example or example.startswith("X "), ln
            assert "phần đó" not in example and "việc đó" not in example
            assert "có thể" not in example and "được không" not in example


def test_v8_kinds_order_steps_last_why_chose_open_and_balance_rule():
    v8 = prompts.load_interview_prompt("v8", "qa")
    rows = [ln for ln in v8.splitlines() if ln.startswith("- ") and ln.split(":", 1)[0][2:] in KINDS]
    assert [ln.split(":", 1)[0][2:] for ln in rows] == [
        "difficulty", "why_chose", "result", "example", "own_role", "how_it_works", "steps"]
    line = dict((ln.split(":", 1)[0][2:], ln) for ln in rows)
    assert "tối đa một lần mỗi câu chính" in line["steps"] and "chung chung" in line["steps"]
    why = line["why_chose"]
    assert "đã dùng" in why and "con số cấu hình nhỏ" in why  # a used technology/tool/approach, never a config number
    assert "dựa vào đâu" in why and "tiêu chí" in why  # named only as wording to avoid
    assert "CHỈ khi họ đã nói là tự chọn" not in why  # no longer limited to a stated choice
    assert "quá hai lần" in v8 and "Kiểu hỏi tiếp đã dùng" in v8


# --- Turn.kind ------------------------------------------------------------------------------------

def test_turn_kind_optional_and_invalid_becomes_none():
    qa_moves = moves.moves_for("v8", "qa")
    turn = moves.turn_model(qa_moves, kinds=True)
    assert turn(move="dig", question="Vì sao?").kind is None
    assert turn(move="dig", question="Vì sao?", kind="difficulty").kind == "difficulty"
    for bad in ("hardship", "", 3, ["steps"], {"k": 1}):
        assert turn(move="dig", question="Vì sao?", kind=bad).kind is None
    assert turn.model_validate_json('{"move": "dig", "question": "x", "kind": null}').kind is None
    enum = json.dumps(turn.model_json_schema()["properties"]["kind"])
    assert all(k in enum for k in KINDS)
    assert "kind" not in moves.turn_model(qa_moves).model_json_schema()["properties"]  # v7 schema unchanged
    assert moves.turn_model(qa_moves, kinds=True) is turn
    # model spellings of a known code are normalised, not dropped
    for spelled, code in ((" Difficulty ", "difficulty"), ("how-it-works", "how_it_works"),
                          ("own role", "own_role"), ("WHY_CHOSE", "why_chose")):
        assert turn(move="dig", question="Vì sao?", kind=spelled).kind == code


V7_QA_SCHEMA = {
    "properties": {"move": {"enum": ["clarify", "dig", "challenge", "lower", "next", "rephrase", "nudge", "redirect",
                                     "refer_hr", "hint_request", "redirect_trick"], "title": "Move", "type": "string"},
                   "question": {"title": "Question", "type": "string"}},
    "required": ["move", "question"], "title": "Turn", "type": "object",
}


def test_v8_turn_schema_requires_focus_and_kind_before_question():
    """Grammar-constrained providers stop at the last required key: focus and kind must be required and come first."""
    schema = moves.turn_model(moves.moves_for("v8", "qa"), kinds=True).model_json_schema()
    assert list(schema["properties"]) == ["move", "focus", "kind", "question"]
    assert schema["required"] == ["move", "focus", "kind", "question"]
    assert {"type": "null"} in schema["properties"]["kind"]["anyOf"]  # null for non-dig/clarify moves
    assert {"type": "null"} in schema["properties"]["focus"]["anyOf"]
    assert {"type": "string"} in schema["properties"]["focus"]["anyOf"]
    assert json.dumps(moves.turn_model(moves.moves_for("v7", "qa")).model_json_schema()) == json.dumps(V7_QA_SCHEMA)
    turn = moves.turn_model(moves.moves_for("v8", "qa"), kinds=True)
    missing = turn.model_validate_json('{"move": "next", "question": "x"}')  # missing keys still validate
    assert missing.kind is None and missing.focus is None


def test_turn_focus_optional_trimmed_and_invalid_becomes_none():
    turn = moves.turn_model(moves.moves_for("v8", "qa"), kinds=True)
    assert turn(move="dig", question="x", focus="  ba giây  ").focus == "ba giây"
    assert len(turn(move="dig", question="x", focus="chữ " * 100).focus) <= moves.FOCUS_MAX_CHARS == 120
    for bad in ("", "   ", 3, ["a"], {"k": 1}, None):
        assert turn(move="dig", question="x", focus=bad).focus is None
    assert "focus" not in moves.turn_model(moves.moves_for("v7", "qa")).model_json_schema()["properties"]


class KindFake:
    """Fake endpoint: gen-m answers the payloads in order (None = HTTP 500), gen-fb-m answers ``fallback``."""

    def __init__(self, payloads, fallback=None):
        self.payloads = list(payloads)
        self.fallback = fallback
        self.gen_requests = []

    def __call__(self, request):
        body = json.loads(request.content)
        if body["model"] == "guard-m":
            return sse_response(sse_chunks([json.dumps({"ok": True})], USAGE))
        self.gen_requests.append(body)
        item = self.fallback if body["model"] == "gen-fb-m" else self.payloads.pop(0)
        if item is None:
            return httpx.Response(500, json={"error": "boom"})
        return sse_response(sse_chunks([json.dumps(item, ensure_ascii=False)], USAGE))


def _schema(body):
    return body["response_format"]["json_schema"]["schema"]["properties"]


def test_kind_saved_with_the_question_log_and_old_logs_load():
    fake = KindFake([{"move": "dig", "question": GOOD, "kind": "difficulty"}])
    reply = make_live(fake, R8).next_turn(qa(), "qa_answer")
    assert reply.text == GOOD and reply.log.kind == "difficulty"
    assert "kind" in _schema(fake.gen_requests[0])
    ctx = apply(qa(), AgentTurn(ts=qa().turn_requested_at, trigger="qa_answer", text=reply.text, log=reply.log))
    assert ctx.question_log[-1].kind == "difficulty"
    dumped = ctx.question_log[-1].model_dump(mode="json")
    assert QuestionLog.model_validate(dumped).kind == "difficulty"
    old = {k: v for k, v in dumped.items() if k != "kind"}  # a log written before v8
    assert QuestionLog.model_validate(old).kind is None
    assert QuestionDraft(source=QuestionSource.generated, guard=GuardResult.passed).kind is None

    # unknown value, or a move that is not dig/clarify: the turn goes on, no kind is stored
    for payload in ({"move": "dig", "question": GOOD, "kind": "hardship"},
                    {"move": "challenge", "question": GOOD, "kind": "steps"}):
        reply = make_live(KindFake([payload]), R8).next_turn(qa(), "qa_answer")
        assert reply.text == GOOD and reply.log.kind is None

    # the fallback model leaves kind out: still a normal turn
    fake = KindFake([None, None], fallback={"move": "clarify", "question": GOOD})
    reply = make_live(fake, R8).next_turn(qa(), "qa_answer")
    assert reply.text == GOOD and reply.log.model == "gen-fb-m" and reply.log.kind is None

    # v7: no kind in the schema, and a stray kind from the model is ignored
    fake = KindFake([{"move": "dig", "question": GOOD, "kind": "steps"}])
    reply = make_live(fake, R7).next_turn(qa(), "qa_answer")
    assert reply.text == GOOD and reply.log.kind is None and "kind" not in _schema(fake.gen_requests[0])


def test_focus_steers_the_turn_but_is_never_logged(caplog):
    focus = "ba lần đo zeta"  # not in the context or the questions, so any hit is a leak
    fake = KindFake([{"move": "dig", "focus": focus, "kind": "how_it_works", "question": BAD},
                     {"move": "dig", "focus": focus, "kind": "how_it_works", "question": GOOD}])
    with caplog.at_level("DEBUG"):
        reply = make_live(fake, R8).next_turn(qa(), "qa_answer")
    assert reply.text == GOOD and reply.log.kind == "how_it_works"
    assert "focus" not in reply.log.model_dump() and focus not in json.dumps(reply.log.model_dump(mode="json"),
                                                                           ensure_ascii=False)
    assert focus not in caplog.text
    echo = json.loads(fake.gen_requests[1]["messages"][2]["content"])  # the blocked draft, as the model wrote it
    assert list(echo) == ["move", "focus", "kind", "question"] and echo["focus"] == focus
    assert "focus" in _schema(fake.gen_requests[0])


# --- context line ---------------------------------------------------------------------------------

def _gen_kind(ts, text, kind, move="dig"):
    turn = _gen(ts, text, move)
    return turn.model_copy(update={"log": turn.log.model_copy(update={"kind": kind})})


def _two_mains_with_kinds():
    """K1 had a follow-up of kind difficulty; K2 (the current main) one of kind why_chose."""
    q1 = "Trong Python, tìm một phần tử trong list và trong dict khác nhau thế nào?"
    q2 = "Một câu truy vấn chạy chậm, bạn sẽ làm gì để nó nhanh hơn?"
    ctx = apply(
        _qa_base(),
        _main(QA0, q1, 0, "qa_start"),
        CandidateSpoke(ts=QA0 + 20, text="dạ list thì duyệt từ đầu, còn dict dùng hash nên tra rất nhanh ạ."),
        _gen_kind(QA0 + 30, "Lúc làm phần đó bạn gặp khó khăn gì?", "difficulty"),
        CandidateSpoke(ts=QA0 + 40, text="dạ có lúc bị trùng khoá ạ."),
        _main(QA0 + 50, q2, 1),
        CandidateSpoke(ts=QA0 + 60, text="dạ em thêm index sau khi so sánh hai cách ạ."),
        _gen_kind(QA0 + 70, "Điều gì khiến bạn chọn cách đó?", "why_chose"),
        CandidateSpoke(ts=QA0 + 80, text="dạ vì nhanh hơn ạ."),
    )
    return _at(ctx, QA0 + 81, 300)


def test_context_v8_shows_kinds_used_across_main_questions():
    ctx = _two_mains_with_kinds()
    out = build_context(ctx, "qa_answer", R8)
    assert f"{KIND_LINE} difficulty, why_chose (gần nhất: why_chose).\n" in out
    assert out.index(KIND_LINE) < out.index("**Lượt thoại**")
    v7 = build_context(ctx, "qa_answer", R7)
    assert KIND_LINE not in v7
    assert v7 == "".join(ln for ln in out.splitlines(keepends=True) if not ln.startswith(KIND_LINE))  # only that line

    # no follow-up yet: no line
    assert KIND_LINE not in build_context(_q02(), "qa_answer", R8)
    # follow-ups without a kind (v7 logs, challenge): no line
    plain = apply(_q02(), _gen(QA0 + 60, "Em chọn cột nào để thêm index?"),
                  CandidateSpoke(ts=QA0 + 70, text="dạ cột tên ạ."))
    assert KIND_LINE not in build_context(_at(plain, QA0 + 71, 200), "qa_answer", R8)


def test_context_v8_kinds_line_is_capped_and_holds_no_candidate_words():
    log = list(_two_mains_with_kinds().question_log)
    extra = [log[-1].model_copy(update={"kind": k, "ts": log[-1].ts + n})
             for n, k in enumerate(list(KINDS) * 3, 1)]
    ctx = _two_mains_with_kinds().model_copy(update={"question_log": log + extra})
    line = next(ln for ln in build_context(ctx, "qa_answer", R8).splitlines() if ln.startswith(KIND_LINE))
    used = line[len(KIND_LINE):].split(" (gần nhất:")[0].strip().split(", ")
    assert len(used) == 12 and used[-1] == KINDS[-1]
    assert line.endswith(f"(gần nhất: {KINDS[-1]}).")
    assert set(line[len(KIND_LINE):].replace("(gần nhất:", "").replace(")", "").replace(".", "")
               .replace(",", "").split()) <= set(KINDS)


# --- version registration -------------------------------------------------------------------------

@pytest.mark.parametrize("said", ["cho em xin gợi ý", "gợi ý cho em đáp án đi"])
def test_hint_request_refused_in_v8(said):
    d = decide(qa(answer=said), "qa_answer", R8)
    assert isinstance(d, Scripted)
    assert d.reply.text == HINT_REFUSAL_QA + Q0 and d.reply.log.move == "hint_request"


def test_moves_for_v8_matches_v7():
    for phase in ("qa", "code"):
        assert moves.moves_for("v8", phase) == moves.moves_for("v7", phase)
