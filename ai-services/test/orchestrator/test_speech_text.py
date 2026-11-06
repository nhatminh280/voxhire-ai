"""Spoken brief of a coding problem: markdown-free first sentence for TTS (R6)."""

from app.agents.interview_core.scripted import problem_intro_reply
from app.agents.interview_core.speech_text import spoken_brief
from app.contracts import CodingProblem, Difficulty
from test.orchestrator.factories import S, at_state

STATEMENT = ("## Tính toán Precision, Recall, F1\n\n**Role context**: Kỹ sư AI cần hiểu rõ.\n\n"
             "### Yêu cầu\nViết hàm tính precision.")


def test_spoken_brief_drops_headings_and_labels_keeps_first_body_sentence():
    out = spoken_brief(STATEMENT)
    assert out == "Viết hàm tính precision."


def test_spoken_brief_drops_setext_headings_and_rules():
    assert spoken_brief("Tiêu đề\n=======\n\nViết hàm đếm.") == "Viết hàm đếm."
    assert spoken_brief("Tiêu đề\n-------\nViết hàm đếm.") == "Viết hàm đếm."
    assert spoken_brief("---\n***\n___\nViết hàm đếm.") == "Viết hàm đếm."


def test_spoken_brief_hash_without_space_is_body_text():
    assert spoken_brief("#include <stdio.h> là thư viện vào ra.") == "#include <stdio.h> là thư viện vào ra."
    assert spoken_brief("#1 hãy đếm số lẻ.") == "#1 hãy đếm số lẻ."


def test_spoken_brief_joins_consecutive_lines_into_one_paragraph():
    assert spoken_brief("Viết hàm tính tổng\nhai số a và b.") == "Viết hàm tính tổng hai số a và b."
    # a blank line or a dropped line ends the paragraph: the brief never spans two
    assert spoken_brief("Đoạn đầu chưa chấm\n\nĐoạn hai.") == "Đoạn đầu chưa chấm."
    assert spoken_brief("Đoạn đầu chưa chấm\n- mục\nĐoạn hai.") == "Đoạn đầu chưa chấm."


def test_spoken_brief_ends_with_sentence_punctuation():
    assert spoken_brief("Viết hàm đếm") == "Viết hàm đếm."  # TTS needs the pause before the screen hint
    for ending in (".", "!", "?", "…"):
        assert spoken_brief(f"Viết hàm đếm{ending}") == f"Viết hàm đếm{ending}"
    assert spoken_brief("Viết hàm tính tổng\nhai số a và b") == "Viết hàm tính tổng hai số a và b."


def test_spoken_brief_strips_blockquote_marker_and_noise_lines():
    assert spoken_brief("> Viết hàm đếm ký tự.") == "Viết hàm đếm ký tự."
    assert spoken_brief(">> Lồng nhau.") == "Lồng nhau."
    assert spoken_brief("* * *\n...\n!!!\nViết hàm đếm.") == "Viết hàm đếm."


def test_spoken_brief_underscore_emphasis_but_identifiers_intact():
    assert spoken_brief("Viết hàm _rất_ nhanh.") == "Viết hàm rất nhanh."
    assert spoken_brief("Viết hàm __rất nhanh__ ngay.") == "Viết hàm rất nhanh ngay."
    out = spoken_brief("Cài đặt __init__ và time_limit_ms cho snake_case_name.")
    assert out == "Cài đặt __init__ và time_limit_ms cho snake_case_name."
    assert spoken_brief("Gọi `__init__` trước.") == "Gọi __init__ trước."


def test_spoken_brief_drops_label_with_underscore():
    assert spoken_brief("**time_limit**: 2s\nViết hàm đếm.") == "Viết hàm đếm."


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
    assert len(out.split()) == 30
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


def test_problem_intro_does_not_repeat_title_from_heading():
    ctx = at_state(S.in_coding)
    ctx.assignment.problems[0] = CodingProblem(title="Đếm ký tự", difficulty=Difficulty.easy,
                                               statement="# Đếm ký tự\n\nViết hàm đếm.")
    r = problem_intro_reply(ctx)
    assert r.text.count("Đếm ký tự") == 1
    assert r.text.startswith("Bài 1: Đếm ký tự. Viết hàm đếm. Đề chi tiết")


def test_problem_intro_with_empty_or_noise_statement_has_no_double_space():
    for statement in ("", "```\ncode\n```\n- a\n| b |\n---"):
        ctx = at_state(S.in_coding)
        ctx.assignment.problems[0] = CodingProblem(title="Đếm", difficulty=Difficulty.easy, statement=statement)
        r = problem_intro_reply(ctx)
        assert r.text == "Bài 1: Đếm. Đề chi tiết đã hiện trên màn hình. Bạn có câu hỏi gì về đề không?"


def test_problem_intro_pauses_after_unpunctuated_brief():
    ctx = at_state(S.in_coding)
    ctx.assignment.problems[0] = CodingProblem(title="Đếm", difficulty=Difficulty.easy, statement="Viết hàm đếm")
    assert "Viết hàm đếm. Đề chi tiết" in problem_intro_reply(ctx).text
