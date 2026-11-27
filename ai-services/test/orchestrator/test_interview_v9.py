"""Prompt v9 = v7 + minimal edits: no "dựa vào đâu" cues, one concrete detail first, misheard STT words understood."""

import json

import pytest

from app.agents.interview_core import moves, prompts
from app.agents.interview_core.context import build_context
from app.agents.interview_core.lines import HINT_REFUSAL_QA
from app.agents.interview_core.policy import Scripted, decide
from app.orchestrator.config import InterviewRules
from test.orchestrator.test_interview_v8 import KIND_LINE, KINDS, KindFake, _schema, _two_mains_with_kinds
from test.orchestrator.test_live_interview import GOOD, Q0, make_live, qa

R7 = InterviewRules(prompt_version="v7")
R9 = InterviewRules(prompt_version="v9")
FOLDER = prompts.PROMPT_DIR / "interview"
CUES = ("VÌ SAO / DỰA VÀO ĐÂU", "quyết định của chính họ", "(họ sẽ kiểm tra thế nào, dựa vào đâu)")


def _words(version):
    return len(prompts.load_interview_prompt(version, "qa").split())


def test_v9_is_v7_with_small_edits_and_stays_short():
    assert (FOLDER / "v9" / "code.txt").read_text("utf-8") == (FOLDER / "v7" / "code.txt").read_text("utf-8")
    assert _words("v9") - _words("v7") < 150
    v7_qa = (FOLDER / "v7" / "qa.txt").read_text("utf-8").splitlines()
    v9_qa = (FOLDER / "v9" / "qa.txt").read_text("utf-8").splitlines()
    kept = [ln for ln in v7_qa if ln in v9_qa]
    assert len(kept) >= len(v7_qa) - 2  # only the dig line and the open-question line change; the rest is added
    assert v9_qa[: len(v7_qa)][0] == v7_qa[0]


def test_v9_drops_the_template_cues_and_keeps_the_rules():
    for phase in ("qa", "code"):
        text = prompts.load_interview_prompt("v9", phase)
        assert all(cue not in text for cue in CUES)
        assert "không hỏi lý do của một con số cấu hình nhỏ" in text and "Không giả định họ đã cân nhắc" in text
    v9 = prompts.load_interview_prompt("v9", "qa")
    for kept in ("gọi tên khái niệm / kỹ thuật / metric / hàm / tham số / tập dữ liệu mà ứng viên chưa nhắc tới",
                 "KHÔNG nhắc bất kỳ tập dữ liệu, chỉ số, công cụ, bước làm, so sánh hay ví dụ nào mà ứng viên chưa nói",
                 "Trong phần hỏi đáp KHÔNG có gợi ý. Ứng viên xin gợi ý → chọn hint_request.",
                 "KHÔNG chọn next; chọn rephrase hoặc lower.", "kiển câu", "hôn nhân, con cái",
                 "không phải câu có/không và không phải câu ra lệnh", "tối đa khoảng 25 từ", "hỏi đúng MỘT điều"):
        assert kept in v9
    assert '"Bạn có thể … không?"' in v9 and '"… được không?"' in v9


def test_v9_focus_step_and_kinds_as_one_line_without_examples():
    lines = prompts.load_interview_prompt("v9", "qa").splitlines()
    focus = next(ln for ln in lines if "focus" in ln and "MỘT chi tiết cụ thể" in ln)
    assert "gần nhất" in focus and "để trống focus" in focus
    kinds = [ln for ln in lines if all(k in ln for k in KINDS)]
    assert len(kinds) == 1  # the seven codes on one line
    assert '"' not in kinds[0] and "?" not in kinds[0]  # no example sentence to copy
    assert "kind" in kinds[0] and "không dùng lại kiểu của câu hỏi tiếp ngay trước" in kinds[0].lower()


def test_v9_misheard_words_are_understood_not_copied():
    v9 = prompts.load_interview_prompt("v9", "qa")
    stt = next(ln for ln in v9.splitlines() if ln.startswith("- Lặp lại chữ nghe nhầm"))
    for part in ("câu chính", "CV", "đọc gần giống", "nói lại", "chữ vô nghĩa"):
        assert part in stt, part
    focus = next(ln for ln in v9.splitlines() if "focus" in ln and "MỘT chi tiết cụ thể" in ln)
    assert "đã hiểu đúng" in focus and "không chép chữ nghe nhầm" in focus
    assert "không hỏi lại nghĩa của chữ đó" not in v9  # unsure → they may be asked to say it again
    assert stt in prompts.load_interview_prompt("v9", "code")  # common rule: the coding phase hears STT too


def test_v9_registered_like_v8():
    assert moves.moves_for("v9", "qa") == moves.moves_for("v7", "qa")
    assert moves.moves_for("v9", "code") == moves.moves_for("v7", "code")
    assert moves.has_kinds("v9", "qa") and not moves.has_kinds("v9", "code")
    schema = moves.turn_model(moves.moves_for("v9", "qa"), moves.has_kinds("v9", "qa")).model_json_schema()
    assert list(schema["properties"]) == schema["required"] == ["move", "focus", "kind", "question"]


@pytest.mark.parametrize("said", ["cho em xin gợi ý", "gợi ý cho em đáp án đi"])
def test_hint_request_refused_in_v9(said):
    d = decide(qa(answer=said), "qa_answer", R9)
    assert isinstance(d, Scripted) and d.reply.text == HINT_REFUSAL_QA + Q0


def test_v9_turn_keeps_kind_and_never_logs_focus():
    fake = KindFake([{"move": "dig", "focus": "ba lần đo zeta", "kind": "difficulty", "question": GOOD}])
    reply = make_live(fake, R9).next_turn(qa(), "qa_answer")
    assert reply.text == GOOD and reply.log.kind == "difficulty" and reply.log.prompt_version == "v9"
    assert "focus" in _schema(fake.gen_requests[0])
    assert "ba lần đo zeta" not in json.dumps(reply.log.model_dump(mode="json"), ensure_ascii=False)


def test_context_v9_shows_the_kinds_line():
    ctx = _two_mains_with_kinds()
    out = build_context(ctx, "qa_answer", R9)
    assert f"{KIND_LINE} difficulty, why_chose (gần nhất: why_chose).\n" in out
    assert KIND_LINE not in build_context(ctx, "qa_answer", R7)
