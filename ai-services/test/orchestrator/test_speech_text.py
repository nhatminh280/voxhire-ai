"""Spoken brief of a coding problem: markdown-free first sentence for TTS (R6)."""

from app.agents.interview_core.scripted import problem_intro_reply
from app.agents.interview_core.speech_text import spoken_brief
from app.contracts import CodingProblem, Difficulty
from test.orchestrator.factories import S, at_state

STATEMENT = ("## Tính toán Precision, Recall, F1\n\n**Role context**: Kỹ sư AI cần hiểu rõ.\n\n"
             "### Yêu cầu\nViết hàm tính precision.")


def test_spoken_brief_strips_markdown_and_takes_first_sentence():
    out = spoken_brief(STATEMENT)
    assert "#" not in out and "**" not in out and "Role context" not in out
    assert out.startswith("Tính toán Precision, Recall, F1")


def test_spoken_brief_drops_code_blocks_tables_and_lists():
    s = ("Viết hàm đếm ký tự trong chuỗi.\n```python\ndef f(): pass\n```\n"
         "| input | output |\n|---|---|\n| a | 1 |\n- mục một\n* mục hai\n1. mục ba\n")
    out = spoken_brief(s)
    assert out == "Viết hàm đếm ký tự trong chuỗi."
    for junk in ("```", "def f", "|", "mục", "output"):
        assert junk not in out


def test_spoken_brief_drops_list_only_statement_noise():
    out = spoken_brief("- mục một\n- mục hai\n\nĐề bài thật sự ở đây. Câu hai.")
    assert out == "Đề bài thật sự ở đây."


def test_spoken_brief_keeps_inline_text_without_markers():
    out = spoken_brief("Viết hàm `count(s)` trả về **số** ký tự theo [liên kết](http://x.y).")
    assert "`" not in out and "*" not in out and "](" not in out
    assert "count(s)" in out and "số" in out and "liên kết" in out


def test_spoken_brief_caps_words():
    out = spoken_brief("a " * 80)
    assert len(out.split()) <= 31
    assert out.endswith("…")


def test_spoken_brief_short_text_not_truncated():
    assert spoken_brief("Viết hàm đếm.") == "Viết hàm đếm."


def test_spoken_brief_empty_or_all_noise():
    assert spoken_brief("") == ""
    assert spoken_brief("```\ncode\n```\n- a\n| b |") == ""


def test_problem_intro_reads_title_brief_and_screen_hint():
    ctx = at_state(S.in_coding)
    ctx.assignment.problems[0] = CodingProblem(title="Precision, Recall", difficulty=Difficulty.easy,
                                                 statement=STATEMENT)
    r = problem_intro_reply(ctx)
    expected = (f"Bài 1: Precision, Recall. {spoken_brief(STATEMENT)} "
                "Đề chi tiết đã hiện trên màn hình. Bạn có câu hỏi gì về đề không?")
    assert r.text == expected
    assert "#" not in r.text and "**" not in r.text
