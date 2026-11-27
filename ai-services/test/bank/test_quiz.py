"""Kho quiz (`bank.quiz`: model, nạp, `check_quiz`, `summary`), lệnh `quiz-check` và phần quiz của `export-team` (`export_team.export_quiz`). Không mạng, không judge."""
import copy
import json
import unicodedata
import uuid

import pytest
from pydantic import ValidationError

from bank import cli, quiz
from bank import export_team as team
from bank.quiz import Question, QuizError, check_quiz, load_quiz, summary

from .test_export_team import out_of
from .toy import TOY_ID

CODE_A = "```python\ndef f(n):\n    total = 0\n    for i in range(n):\n        total += i\n    return total\n```"
CODE_B = "```python\ndef g(n):\n    total = 0\n    while n:\n        total += n\n        n //= 2\n    return total\n```"


def qdict(n: int = 1, area: str = "algorithms", **over) -> dict:
    """Một câu hợp lệ (dict như trong file JSON); `over` ghi đè từng trường."""
    base = {
        "id": f"q-{n:04d}", "version": 1, "area": area, "skill": "big-o", "difficulty": "easy", "level": "junior",
        "prompt": {"en": "Which statement is true? " + " ".join(f"termen{n}x{k}" for k in range(10)), "vi": "Phát biểu nào đúng? " + " ".join(f"termvi{n}x{k}" for k in range(10))},  # mỗi câu một bộ từ riêng: không gần trùng nhau
        "options": {"en": ["Lookup is O(1)", "Lookup is O(n)", "Lookup is O(log n)", "Lookup is O(n log n)"], "vi": ["Tra cứu O(1)", "Tra cứu O(n)", "Tra cứu O(log n)", "Tra cứu O(n log n)"]},
        "answer": "A", "explanation": {"en": "Hashing jumps straight to the bucket.", "vi": "Băm nhảy thẳng tới bucket."},
        "tags": ["complexity"], "est_seconds": 45, "source": {"kind": "original", "author": "opus-quiz-author"},
    }  # fmt: skip
    return {**base, **over}


def question(n: int = 1, **over) -> Question:
    return Question.model_validate(qdict(n, **over))


def with_prompt(en: str, vi: str, n: int = 1) -> Question:
    return question(n, prompt={"en": en, "vi": vi})


def write_area(root, area: str, questions: "list[dict] | None" = None, declared: "str | None" = None) -> None:
    """`<area>.json`; `declared`: `area` ghi trong file khi khác tên file."""
    root.mkdir(parents=True, exist_ok=True)
    doc = {"area": declared or area, "questions": [qdict(1, area)] if questions is None else questions}
    (root / f"{area}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")


def problems_of(questions) -> str:
    return "\n".join(check_quiz(questions))


# ---------------------------------------------------------------------------------------------------------------- model

def test_valid_question_loads_with_the_answer_index():
    q = question(answer="C", difficulty="hard", level="senior")
    assert q.answer_index == 2 and q.options.en[2] == "Lookup is O(log n)" and q.source.kind == "original"


@pytest.mark.parametrize(
    "over, why",
    [
        ({"answer": "E"}, "answer"), ({"answer": "a"}, "answer"), ({"answer": 0}, "answer"),
        ({"options": {"en": ["a", "b", "c"], "vi": ["a", "b", "c", "d"]}}, "options.en"),
        ({"options": {"en": ["a", "b", "c", "d"], "vi": ["a", "b", "c", "d", "e"]}}, "options.vi"),
        ({"options": {"en": ["a", "b", "c", "d"]}}, "options.vi"),
        ({"options": {"en": ["a", "b", "c", ""], "vi": ["a", "b", "c", "d"]}}, "options.en.3"),
        ({"options": {"en": ["a", "b", "c", " \t\n"], "vi": ["a", "b", "c", "d"]}}, "options.en.3"),  # chỉ khoảng trắng
        ({"options": {"en": ["a", "b", "c", "d"], "vi": ["a", "b", "  ", "d"]}}, "options.vi.2"),
        ({"difficulty": "medium"}, "level"),  # easy → junior, không phải mid
        ({"difficulty": "hard", "level": "junior"}, "level"),
        ({"difficulty": "expert", "level": "senior"}, "difficulty"),
        ({"source": {"kind": "web", "author": "x"}}, "source.kind"),
        ({"source": {"kind": "original"}}, "source.author"),
        ({"source": {"kind": "original", "author": "x", "url": "https://example.com"}}, "source.url"),
        ({"id": "q-1"}, "id"), ({"id": "Q-0001"}, "id"), ({"id": "q-٠٠٠١"}, "id"),
        ({"version": "1"}, "version"), ({"version": 0}, "version"),
        ({"skill": "Big O"}, "skill"), ({"tags": []}, "tags"), ({"tags": ["a", "b", "c", "d"]}, "tags"), ({"tags": ["Not A Slug"]}, "tags"),
        ({"est_seconds": "45"}, "est_seconds"), ({"est_seconds": True}, "est_seconds"),
        ({"extra": 1}, "extra"), ({"area": "Algorithms"}, "area"),
    ],
)  # fmt: skip
def test_model_rejects_what_the_guide_forbids(over, why):
    with pytest.raises(ValidationError) as e:
        question(**over)
    assert why in " ".join(".".join(str(p) for p in err["loc"]) + " " + err["msg"] for err in e.value.errors())


def test_model_rejects_a_missing_field():
    d = qdict()
    del d["explanation"]
    with pytest.raises(ValidationError, match="explanation"):
        Question.model_validate(d)


# ---------------------------------------------------------------------------------------------------------------- load_quiz

def test_load_quiz_reads_every_file_and_keeps_the_order(tmp_path):
    write_area(tmp_path, "databases", [qdict(2, "databases"), qdict(3, "databases")])
    write_area(tmp_path, "algorithms", [qdict(1, "algorithms")])
    (tmp_path / "notes.txt").write_text("not a quiz file", encoding="utf-8")
    qs = load_quiz(tmp_path)
    assert [q.id for q in qs] == ["q-0001", "q-0002", "q-0003"] and [q.area for q in qs] == ["algorithms", "databases", "databases"]
    assert check_quiz(qs) == []


def test_load_quiz_of_an_empty_directory_is_empty(tmp_path):
    assert load_quiz(tmp_path) == []


def test_load_quiz_needs_the_directory(tmp_path):
    with pytest.raises(QuizError, match="not found"):
        load_quiz(tmp_path / "nope")


def test_load_quiz_area_must_be_the_file_name(tmp_path):
    write_area(tmp_path, "databases", [qdict(1, "databases")], declared="algorithms")  # `area` ghi trong file ≠ tên file
    with pytest.raises(QuizError, match="not the file name 'databases'"):
        load_quiz(tmp_path)


def test_load_quiz_question_area_must_be_the_area_of_the_file(tmp_path):
    write_area(tmp_path, "databases", [qdict(1, "databases"), qdict(2, "algorithms")])
    with pytest.raises(QuizError) as e:
        load_quiz(tmp_path)
    assert len(e.value.problems) == 1 and "q-0002" in e.value.problems[0] and "'algorithms'" in e.value.problems[0]


def test_load_quiz_reports_every_bad_file_and_question_at_once(tmp_path):
    write_area(tmp_path, "algorithms", [qdict(1, "algorithms", answer="E"), qdict(2, "algorithms"), qdict(3, "algorithms", level="senior")])
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "shape.json").write_text(json.dumps({"area": "shape", "questions": "x"}), encoding="utf-8")
    with pytest.raises(QuizError) as e:
        load_quiz(tmp_path)
    text = "\n".join(e.value.problems)
    assert "algorithms.json q-0001: answer" in text and "algorithms.json q-0003" in text and "q-0002" not in text
    assert "broken.json: cannot read" in text and "shape.json: questions" in text
    assert str(e.value) == "; ".join(e.value.problems)


# ---------------------------------------------------------------------------------------------------------------- check_quiz: từng luật

def test_a_clean_bank_has_no_problems():
    assert check_quiz([question(1), question(2, answer="D"), question(3, difficulty="hard", level="senior")]) == []
    assert check_quiz([]) == []


def test_duplicate_id_is_reported_once_with_both_areas():
    out = check_quiz([question(1), question(2), question(1, area="databases"), question(1, area="security")])
    dup = [p for p in out if p.startswith("duplicate id")]
    assert dup == ["duplicate id q-0001 (algorithms, databases)"]


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_options_must_be_distinct_after_strip_and_lower(lang):
    opts = {"en": ["a", "b", "c", "d"], "vi": ["a", "b", "c", "d"]}
    opts[lang] = ["Lookup is O(1)", "Lookup is O(n)", "  lookup IS o(n)  ", "Lookup is O(log n)"]
    out = check_quiz([question(1, options=opts)])
    assert out == [f"q-0001: options[{lang}] are not 4 distinct"]


@pytest.mark.parametrize(
    "lang, where, text",
    [
        ("en", "option", "All of the above"), ("en", "option", "none OF the above"), ("en", "prompt", "Pick one, or none of the above."),
        ("vi", "option", "Tất cả các đáp án trên"), ("vi", "option", "tất cả phương án trên"), ("vi", "option", "Không đáp án nào đúng"),
        ("vi", "option", "Không có phương án nào"), ("vi", "prompt", "Chọn một, hoặc không phương án nào."),
    ],
)  # fmt: skip
def test_no_all_or_none_of_the_above(lang, where, text):
    d = qdict()
    if where == "option":
        d["options"][lang][3] = text
    else:
        d["prompt"][lang] += " " + text
    out = check_quiz([Question.model_validate(d)])
    assert out == [f"q-0001: banned phrase (all / none of the above) [{lang}]"]


@pytest.mark.parametrize(
    "lang, text",
    [
        ("en", "all  of the above"), ("en", "All of\nthe above"), ("en", "NONE\tof   the above"), ("en", "all\u00a0of the above"),
        ("vi", "Tất  cả các  đáp án trên"), ("vi", "tất cả\nphương án trên"), ("vi", "Không  có\tđáp án nào"),
    ],
)  # fmt: skip
def test_banned_phrase_ignores_irregular_whitespace(lang, text):
    d = qdict()
    d["options"][lang][2] = text
    assert check_quiz([Question.model_validate(d)]) == [f"q-0001: banned phrase (all / none of the above) [{lang}]"]


def test_banned_phrase_needs_whole_words_and_does_not_span_prompt_and_option():
    d = qdict()
    d["options"]["en"][2] = "Overall of the above average"  # "overall of the above": không phải "all of the above"
    d["options"]["vi"][2] = "Không phương án nào"  # có cụm thật
    assert check_quiz([Question.model_validate(d)]) == ["q-0001: banned phrase (all / none of the above) [vi]"]
    d = qdict()
    d["prompt"]["en"] += " Pick the one that is all of"
    d["options"]["en"][0] = "the above statements"
    assert check_quiz([Question.model_validate(d)]) == []  # nửa cụm ở prompt, nửa ở phương án


def test_banned_vietnamese_phrase_matches_in_decomposed_unicode_too():
    d = qdict()
    d["options"]["vi"][3] = unicodedata.normalize("NFD", "Tất cả các đáp án trên")
    assert "banned phrase" in problems_of([Question.model_validate(d)])


@pytest.mark.parametrize("field, lang", [("prompt", "en"), ("prompt", "vi"), ("explanation", "en"), ("explanation", "vi")])
@pytest.mark.parametrize("blank", ["", "  \n\t"])
def test_prompt_and_explanation_are_not_empty_in_both_languages(field, lang, blank):
    d = qdict()
    d[field][lang] = blank
    assert check_quiz([Question.model_validate(d)]) == [f"q-0001: empty {field}[{lang}]"]


def test_est_seconds_must_be_positive():
    assert check_quiz([question(1, est_seconds=0)]) == ["q-0001: est_seconds 0 is not > 0"]
    assert check_quiz([question(1, est_seconds=-5)]) == ["q-0001: est_seconds -5 is not > 0"]
    assert check_quiz([question(1, est_seconds=1)]) == []


# ---------------------------------------------------------------------------------------------------------------- check_quiz: khối code en / vi

def test_identical_code_blocks_pass():
    q = with_prompt(f"What does this print?\n\n{CODE_A}\n\nThen run:\n\n{CODE_B}", f"Đoạn này in ra gì?\n\n{CODE_A}\n\nRồi chạy:\n\n{CODE_B}")
    assert check_quiz([q]) == []


def test_code_block_count_must_match():
    q = with_prompt(f"What does this print?\n\n{CODE_A}", "Đoạn này in ra gì?")
    out = check_quiz([q])
    assert len(out) == 1 and out[0].startswith("q-0001: prompt code blocks are not identical") and "1 code blocks in en, 0 in vi" in out[0]


def test_code_block_content_must_match():
    q = with_prompt(f"What does this print?\n\n{CODE_A}", f"Đoạn này in ra gì?\n\n{CODE_A.replace('range(n)', 'range(n + 1)')}")
    out = check_quiz([q])
    assert len(out) == 1 and "a code block differs" in out[0]


def test_code_block_order_and_whitespace_count():
    q = with_prompt(f"A:\n\n{CODE_A}\n\nB:\n\n{CODE_B}", f"A:\n\n{CODE_B}\n\nB:\n\n{CODE_A}")
    assert "code blocks are not identical" in problems_of([q])
    q = with_prompt(f"What does this print?\n\n{CODE_A}", f"Đoạn này in ra gì?\n\n{CODE_A.replace('    total', '  total', 1)}")
    assert "code blocks are not identical" in problems_of([q])


# ---------------------------------------------------------------------------------------------------------------- check_quiz: câu gần trùng

PROSE = "Which data structure gives the fastest average case lookup by key in a large collection of records"


def test_near_duplicate_prose_is_reported_with_both_ids_and_the_score():
    a = with_prompt(PROSE + "?", "vi một", 1)
    b = with_prompt(PROSE + " today?", "vi hai", 2)  # 15 từ chung / 16 → 0.94
    assert check_quiz([a, b]) == ["near-duplicate q-0001 / q-0002 (jaccard 0.94)"]


def test_near_duplicate_ignores_case_and_punctuation():
    a = with_prompt("Which data structure gives the fastest average lookup by key?", "một", 1)
    b = with_prompt("WHICH data-structure gives... the fastest, average lookup (by key)!", "hai", 2)
    assert "near-duplicate q-0001 / q-0002" in problems_of([a, b])


def test_near_duplicate_needs_jaccard_of_0_6_or_more():
    a = with_prompt("alpha beta gamma delta epsilon zeta eta theta", "một", 1)
    exactly = with_prompt("alpha beta gamma delta epsilon zeta iota kappa", "hai", 2)  # 6 chung / 10 = 0.60: đúng ngưỡng
    below = with_prompt("alpha beta gamma delta epsilon iota kappa lambda", "ba", 3)  # 5 chung / 11 = 0.45
    same = with_prompt("Alpha, beta; GAMMA delta epsilon zeta eta theta!", "bốn", 4)  # 1.00
    assert check_quiz([a, exactly]) == ["near-duplicate q-0001 / q-0002 (jaccard 0.60)"]
    assert check_quiz([a, below]) == []
    assert check_quiz([a, same]) == ["near-duplicate q-0001 / q-0004 (jaccard 1.00)"]
    assert quiz.NEAR_DUPLICATE == 0.6


def test_code_boilerplate_does_not_make_two_questions_near_duplicates():
    # q-0001 / q-0011 của kho thật: chung khung `total = 0` / `return total`, hỏi hai chuyện khác nhau (O(n²) và Θ(n log n)).
    nested = "def count_steps(n):\n    total = 0\n    for i in range(n):\n        for j in range(i, n):\n            total += 1\n    return total"
    harmonic = "def g(n):\n    total = 0\n    for i in range(1, n + 1):\n        j = i\n        while j <= n:\n            total += 1\n            j += i\n    return total"
    a = with_prompt(f"What is the time complexity of `count_steps(n)` (tightest Big-O bound)?\n\n```python\n{nested}\n```", f"Độ phức tạp thời gian của `count_steps(n)` là gì?\n\n```python\n{nested}\n```", 1)
    b = with_prompt(f"What is the tight (Θ) time complexity of `g(n)`?\n\n```python\n{harmonic}\n```", f"Độ phức tạp Θ của `g(n)` là gì?\n\n```python\n{harmonic}\n```", 2)
    assert quiz.jaccard(quiz._words(a.prompt.en), quiz._words(b.prompt.en)) >= quiz.NEAR_DUPLICATE  # tính cả code thì bị gắn cờ (0.67)
    assert quiz.jaccard(quiz.prose_words(a.prompt.en), quiz.prose_words(b.prompt.en)) < quiz.NEAR_DUPLICATE  # chỉ chữ: 0.47
    assert check_quiz([a, b]) == []


def test_prose_is_compared_without_the_code_blocks():
    words = "Which of the following statements about this recursive function is correct for every non negative input"
    a = with_prompt(f"{words}?\n\n{CODE_A}", f"vi\n\n{CODE_A}", 1)
    b = with_prompt(f"{words}?\n\n{CODE_B}", f"vi\n\n{CODE_B}", 2)  # chữ trùng, code khác: vẫn là gần trùng (cùng một câu hỏi)
    assert check_quiz([a, b]) == ["near-duplicate q-0001 / q-0002 (jaccard 1.00)"]


def test_a_prompt_that_is_all_code_is_a_duplicate_only_when_the_code_is_identical():
    # "What does this code print?" (5 từ chữ): Jaccard của chữ luôn là 1.0, nên so khối code
    a = with_prompt(f"What does this code print?\n\n{CODE_A}", f"Đoạn code này in ra gì?\n\n{CODE_A}", 1)
    b = with_prompt(f"What does this code print?\n\n{CODE_B}", f"Đoạn code này in ra gì?\n\n{CODE_B}", 2)
    assert check_quiz([a, b]) == []
    same = with_prompt(f"What does this code print?\n\n{CODE_A}", f"Đoạn code này in ra gì?\n\n{CODE_A}", 3)
    assert check_quiz([a, b, same]) == ["near-duplicate q-0001 / q-0003 (identical code)"]


def test_identical_code_is_compared_after_whitespace_normalisation():
    a = with_prompt(f"What does this Java 17 program print?\n\n{CODE_A}", f"Chương trình Java 17 này in ra gì?\n\n{CODE_A}", 1)
    spaced = CODE_A.replace("    ", "\t").replace("\n", "\n\n")
    b = with_prompt(f"What does this Java 17 program print?\n\n{spaced}", f"Chương trình Java 17 này in ra gì?\n\n{spaced}", 2)
    assert check_quiz([a, b]) == ["near-duplicate q-0001 / q-0002 (identical code)"]
    assert quiz.MIN_PROSE_WORDS > 7  # prompt mẫu có 7 từ chữ


def test_short_prose_without_code_is_still_compared_by_words():
    a = with_prompt("What is a deadlock exactly?", "Deadlock là gì?", 1)
    b = with_prompt("What is a deadlock exactly?", "Deadlock là gì vậy?", 2)
    assert check_quiz([a, b]) == ["near-duplicate q-0001 / q-0002 (jaccard 1.00)"]
    c = with_prompt("What is a mutex?", "Mutex là gì?", 3)
    assert check_quiz([a, c]) == []  # 3 chung / 6 = 0.5


def test_short_prose_with_code_against_prose_only_is_not_a_duplicate():
    a = with_prompt(f"What does this code print?\n\n{CODE_A}", f"Đoạn code này in ra gì?\n\n{CODE_A}", 1)
    b = with_prompt("What does this code print when the input is empty?", "Đoạn code này in ra gì khi đầu vào rỗng?", 2)
    assert check_quiz([a, b]) == []  # b không có khối code: so chữ (5 / 10 = 0.5)


# ---------------------------------------------------------------------------------------------------------------- summary

def test_summary_counts_by_area_difficulty_and_answer():
    qs = [
        question(1), question(2, answer="B"), question(3, difficulty="hard", level="senior", answer="B"),
        question(4, area="databases", difficulty="medium", level="mid", answer="D"), question(5, area="databases"),
    ]  # fmt: skip
    s = summary(qs)
    assert s["total"] == 5
    assert s["by_area"] == {"algorithms": {"easy": 2, "medium": 0, "hard": 1, "total": 3}, "databases": {"easy": 1, "medium": 1, "hard": 0, "total": 2}}
    assert s["by_difficulty"] == {"easy": 3, "medium": 1, "hard": 1} and s["by_answer"] == {"A": 2, "B": 2, "C": 0, "D": 1}
    assert summary([]) == {"total": 0, "by_area": {}, "by_difficulty": {"easy": 0, "medium": 0, "hard": 0}, "by_answer": {"A": 0, "B": 0, "C": 0, "D": 0}}


# ---------------------------------------------------------------------------------------------------------------- quiz-check (CLI)

def test_cli_quiz_check_clean_bank(tmp_path, capsys):
    write_area(tmp_path, "algorithms", [qdict(1), qdict(2, answer="C", difficulty="medium", level="mid")])
    write_area(tmp_path, "databases", [qdict(3, "databases", answer="D")])
    assert cli.main(["quiz-check", "--quiz-root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "3 questions in 2 areas" in out and "algorithms" in out and "databases" in out
    assert "difficulty: easy 2, medium 1, hard 0" in out and "answer: A 1, B 0, C 1, D 1" in out and "quiz-check: clean" in out and "PROBLEM" not in out


def test_cli_quiz_check_lists_every_problem_and_exits_1(tmp_path, capsys):
    bad = qdict(2, est_seconds=0)
    bad["options"]["en"][1] = bad["options"]["en"][0]
    write_area(tmp_path, "algorithms", [qdict(1), bad, qdict(9, "algorithms", id="q-0001")])
    assert cli.main(["quiz-check", "--quiz-root", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "duplicate id q-0001" in out and "q-0002: est_seconds 0" in out and "q-0002: options[en] are not 4 distinct" in out and "3 problems" in out


def test_cli_quiz_check_reports_a_bank_that_does_not_load(tmp_path, capsys):
    write_area(tmp_path, "algorithms", [qdict(1, answer="E")])
    assert cli.main(["quiz-check", "--quiz-root", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "PROBLEM algorithms.json q-0001: answer" in out and "no question could be loaded" in out
    assert cli.main(["quiz-check", "--quiz-root", str(tmp_path / "missing")]) == 1


def test_cli_quiz_check_empty_bank_is_a_problem(tmp_path, capsys):
    assert cli.main(["quiz-check", "--quiz-root", str(tmp_path)]) == 1
    assert "no quiz question" in capsys.readouterr().out


def test_cli_quiz_check_defaults_to_the_bank_quiz_directory(monkeypatch, tmp_path, capsys):
    write_area(tmp_path, "algorithms")
    monkeypatch.setattr(quiz, "default_root", lambda: tmp_path)
    assert cli.main(["quiz-check"]) == 0 and "1 questions in 1 areas" in capsys.readouterr().out


# ---------------------------------------------------------------------------------------------------------------- export (quiz.json)

ITEM_KEYS = {
    "id", "bank_id", "kind", "language", "question", "options", "answer", "explanation", "topic", "difficulty", "tags", "est_seconds", "level", "source",
}  # fmt: skip


def two_area_bank(root):
    write_area(root, "algorithms", [qdict(1, tags=["complexity", "big-o"], answer="B"), qdict(2, answer="D", difficulty="hard", level="senior", est_seconds=120)])
    write_area(root, "databases", [qdict(3, "databases", skill="sql-joins", tags=["sql"], answer="C", difficulty="medium", level="mid", est_seconds=75)])


def read(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_export_quiz_writes_two_items_per_question(tmp_path):
    two_area_bank(tmp_path / "quiz")
    out = tmp_path / "team" / "quiz.json"
    rep = team.export_quiz(tmp_path / "quiz", out)
    assert rep.written and rep.problems == [] and rep.questions == 3 and rep.items == 6 and rep.file_bytes == out.stat().st_size
    doc = read(out)
    assert list(doc) == ["description", "admin_only_fields", "items"]
    assert doc["admin_only_fields"] == ["answer", "explanation", "source", "tags"]
    assert "ADMIN ONLY" in doc["description"] and "en, vi" in doc["description"]
    items = doc["items"]
    assert [(i["bank_id"], i["language"]) for i in items] == [("q-0001", "en"), ("q-0001", "vi"), ("q-0002", "en"), ("q-0002", "vi"), ("q-0003", "en"), ("q-0003", "vi")]
    assert all(set(i) == ITEM_KEYS and i["kind"] == "quiz" for i in items)
    assert len({i["id"] for i in items}) == 6


def test_export_quiz_item_fields(tmp_path):
    two_area_bank(tmp_path / "quiz")
    out = tmp_path / "quiz.json"
    team.export_quiz(tmp_path / "quiz", out)
    by = {(i["bank_id"], i["language"]): i for i in read(out)["items"]}
    en, vi = by[("q-0001", "en")], by[("q-0001", "vi")]
    src = qdict(1, tags=["complexity", "big-o"], answer="B")
    assert en["question"] == src["prompt"]["en"] and vi["question"] == src["prompt"]["vi"]
    assert en["options"] == src["options"]["en"] and vi["options"] == src["options"]["vi"]
    assert en["explanation"] == src["explanation"]["en"] and vi["explanation"] == src["explanation"]["vi"]
    assert en["answer"] == vi["answer"] == 1 and isinstance(en["answer"], int) and not isinstance(en["answer"], bool)  # B → chỉ số 1
    assert by[("q-0002", "en")]["answer"] == 3 and by[("q-0003", "vi")]["answer"] == 2
    assert en["topic"] == "algorithms" and by[("q-0003", "en")]["topic"] == "databases"  # topic = area
    assert en["tags"] == ["big-o", "complexity"]  # [skill] + tags
    assert (en["difficulty"], en["level"], en["est_seconds"]) == ("easy", "junior", 45)
    assert (by[("q-0002", "en")]["difficulty"], by[("q-0002", "en")]["level"], by[("q-0002", "en")]["est_seconds"]) == ("hard", "senior", 120)
    assert by[("q-0003", "en")]["tags"] == ["sql-joins", "sql"] and by[("q-0003", "en")]["level"] == "mid"
    assert en["source"] == {"kind": "original", "author": "opus-quiz-author"}
    assert en["id"] != vi["id"]


def test_export_quiz_answer_index_matches_the_correct_option_for_every_letter(tmp_path):
    root = tmp_path / "quiz"
    write_area(root, "algorithms", [qdict(n, answer=letter, options={"en": [f"en {k}" for k in "ABCD"], "vi": [f"vi {k}" for k in "ABCD"]}) for n, letter in enumerate("ABCD", 1)])
    team.export_quiz(root, tmp_path / "quiz.json")
    for i in read(tmp_path / "quiz.json")["items"]:
        letter = "ABCD"[i["answer"]]
        assert i["options"][i["answer"]] == f"{i['language']} {letter}" and i["bank_id"] == f"q-000{'ABCD'.index(letter) + 1}"


def test_export_quiz_tags_have_no_duplicates(tmp_path):
    root = tmp_path / "quiz"
    write_area(root, "algorithms", [qdict(1, skill="big-o", tags=["big-o", "complexity", "sorting"])])
    team.export_quiz(root, tmp_path / "quiz.json")
    assert {tuple(i["tags"]) for i in read(tmp_path / "quiz.json")["items"]} == {("big-o", "complexity", "sorting")}


def test_export_quiz_ids_are_stable_uuid5_of_the_bank_id_and_language(tmp_path):
    two_area_bank(tmp_path / "quiz")
    team.export_quiz(tmp_path / "quiz", tmp_path / "a.json")
    team.export_quiz(tmp_path / "quiz", tmp_path / "b.json")
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()  # xuất lại: từng byte như cũ
    ids = {(i["bank_id"], i["language"]): i["id"] for i in read(tmp_path / "a.json")["items"]}
    assert ids[("q-0001", "en")] == str(uuid.uuid5(team.QUIZ_NAMESPACE, "voxhire-quiz:q-0001:en")) == team.quiz_item_id("q-0001", "en")
    assert ids[("q-0001", "vi")] == str(uuid.uuid5(team.QUIZ_NAMESPACE, "voxhire-quiz:q-0001:vi"))
    assert team.QUIZ_NAMESPACE != team.NAMESPACE and team.quiz_item_id("p-0001", "en") != team.item_id("p-0001", "en")
    # ghim giá trị: đổi namespace / công thức sẽ đổi id của mọi item quiz đã giao cho team
    assert team.QUIZ_NAMESPACE == uuid.UUID("900aa082-3b34-4a51-813b-b7934e50abd3")
    assert team.quiz_item_id("q-0001", "en") == "491bce8e-f5eb-51fb-adac-ed396e1769eb" and team.quiz_item_id("q-0001", "vi") == "acdcb9eb-4d83-509e-b8e3-df9210167565"


def test_export_quiz_ids_do_not_depend_on_the_content(tmp_path):
    root = tmp_path / "quiz"
    write_area(root, "algorithms", [qdict(1)])
    team.export_quiz(root, tmp_path / "a.json")
    write_area(root, "algorithms", [qdict(1, answer="C", est_seconds=99, prompt={"en": "A totally different prompt about stacks.", "vi": "Một câu hỏi khác hẳn về stack."})])
    team.export_quiz(root, tmp_path / "b.json")
    assert [i["id"] for i in read(tmp_path / "a.json")["items"]] == [i["id"] for i in read(tmp_path / "b.json")["items"]]


@pytest.mark.parametrize("lang, expected", [("en", ["en"]), ("vi", ["vi"]), ("both", ["en", "vi"])])
def test_export_quiz_lang_selects_the_items(tmp_path, lang, expected):
    two_area_bank(tmp_path / "quiz")
    rep = team.export_quiz(tmp_path / "quiz", tmp_path / "quiz.json", lang=lang)
    assert rep.items == 3 * len(expected)
    assert sorted({i["language"] for i in read(tmp_path / "quiz.json")["items"]}) == sorted(expected)


def test_export_quiz_rejects_an_unknown_language(tmp_path):
    two_area_bank(tmp_path / "quiz")
    with pytest.raises(team.ExportError, match="en | vi | both"):
        team.export_quiz(tmp_path / "quiz", tmp_path / "quiz.json", lang="fr")


def test_export_quiz_does_not_write_when_check_quiz_finds_a_problem(tmp_path):
    root = tmp_path / "quiz"
    bad = qdict(2)
    bad["options"]["vi"][3] = "Tất cả các đáp án trên"
    write_area(root, "algorithms", [qdict(1), bad])
    out = tmp_path / "team" / "quiz.json"
    rep = team.export_quiz(root, out)
    assert not rep.written and rep.items == 0 and rep.questions == 2 and rep.problems == ["q-0002: banned phrase (all / none of the above) [vi]"]
    assert not out.exists() and not out.parent.exists()  # không tạo cả thư mục


def test_export_quiz_removes_the_stale_file_when_there_is_a_problem(tmp_path):
    root = tmp_path / "quiz"
    write_area(root, "algorithms", [qdict(1)])
    out = tmp_path / "quiz.json"
    assert team.export_quiz(root, out).written and out.is_file()
    write_area(root, "algorithms", [qdict(1), qdict(1)])  # id trùng
    rep = team.export_quiz(root, out)
    assert not rep.written and rep.problems and rep.removed and not out.exists()  # file lỗi thời không được ở lại
    assert list(tmp_path.glob("*.json")) == [] and not [p for p in tmp_path.iterdir() if p.is_file()]  # không sót file tạm
    rep = team.export_quiz(root, out)  # chạy lại khi không còn file cũ
    assert not rep.written and not rep.removed and not out.exists()


def test_export_quiz_removes_the_stale_file_when_the_bank_does_not_load_or_is_empty(tmp_path):
    out = tmp_path / "quiz.json"
    out.write_text("{}", encoding="utf-8")
    write_area(tmp_path / "bad", "algorithms", [qdict(1, answer="E")])
    assert team.export_quiz(tmp_path / "bad", out).removed and not out.exists()
    out.write_text("{}", encoding="utf-8")
    (tmp_path / "empty").mkdir()
    assert team.export_quiz(tmp_path / "empty", out).removed and not out.exists()
    out.write_text("{}", encoding="utf-8")
    assert team.export_quiz(tmp_path / "missing-dir", out).removed and not out.exists()


def test_export_quiz_does_not_write_when_the_bank_does_not_load(tmp_path):
    write_area(tmp_path / "quiz", "algorithms", [qdict(1, answer="E")])
    rep = team.export_quiz(tmp_path / "quiz", tmp_path / "quiz.json")
    assert not rep.written and rep.questions == 0 and "answer" in rep.problems[0] and not (tmp_path / "quiz.json").exists()


def test_export_quiz_of_an_empty_bank_writes_nothing(tmp_path):
    (tmp_path / "quiz").mkdir()
    rep = team.export_quiz(tmp_path / "quiz", tmp_path / "quiz.json")
    assert not rep.written and rep.problems == [f"no quiz question in {tmp_path / 'quiz'}"] and not (tmp_path / "quiz.json").exists()


def test_quiz_out_is_next_to_the_coding_file():
    assert team.quiz_out(team.default_out()).name == "quiz.json" and team.quiz_out(team.default_out()).parent == team.default_out().parent
    assert str(team.quiz_out("/tmp/x/coding.json")) == "/tmp/x/quiz.json" and str(team.quiz_out("/tmp/x/other.json")) == "/tmp/x/quiz.json"


def test_quiz_out_refuses_a_coding_file_that_would_collide():
    with pytest.raises(team.ExportError, match="would overwrite the coding export"):
        team.quiz_out("/tmp/x/quiz.json")


def test_quiz_items_do_not_alias_the_loaded_questions():
    q = question(1)
    items = team.quiz_items([q], ["en"])
    items[0]["options"].append("mutated")
    items[0]["tags"].append("mutated")
    assert len(q.options.en) == 4 and q.tags == ["complexity"]


# ---------------------------------------------------------------------------------------------------------------- export-team (CLI)

def cli_export(env, quiz_root, *extra) -> list[str]:
    out = out_of(env)
    return ["export-team", "--problems-root", str(env.problems_root), "--data-dir", str(env.data_dir), "--out", str(out), "--quiz-root", str(quiz_root), "--include-unapproved", *extra]


def test_cli_export_team_writes_quiz_json_next_to_coding_json(verified_env, tmp_path, capsys):
    two_area_bank(tmp_path / "quiz")
    assert cli.main(cli_export(verified_env, tmp_path / "quiz")) == 0
    printed = capsys.readouterr().out
    out = out_of(verified_env)
    assert (out.parent / "coding.json").is_file() and (out.parent / "quiz.json").is_file()
    assert f"{out.parent / 'quiz.json'}: 6 items from 3 questions" in printed and " MB" in printed and f"{TOY_ID} ->" in printed
    assert all("quiz" not in i["kind"] for i in read(out)["items"]) and len(read(out.parent / "quiz.json")["items"]) == 6
    assert "def " not in printed and "Hashing jumps" not in printed  # đếm, không in nội dung


def test_cli_export_team_lang_applies_to_the_quiz_too(verified_env, tmp_path):
    two_area_bank(tmp_path / "quiz")
    assert cli.main(cli_export(verified_env, tmp_path / "quiz", "--lang", "vi")) == 0
    assert {i["language"] for i in read(out_of(verified_env).parent / "quiz.json")["items"]} == {"vi"}


def test_cli_export_team_with_quiz_problems_still_exports_coding_and_exits_1(verified_env, tmp_path, capsys):
    root = tmp_path / "quiz"
    write_area(root, "algorithms", [qdict(1, est_seconds=0)])
    assert cli.main(cli_export(verified_env, root)) == 1
    printed = capsys.readouterr().out
    out = out_of(verified_env)
    assert out.is_file() and not (out.parent / "quiz.json").exists()
    assert "quiz: q-0001: est_seconds 0 is not > 0" in printed and "quiz.json: NOT written, 1 problems" in printed and "run quiz-check" in printed
    assert "removed" not in printed  # không có file cũ để xoá
    assert "items from 1 problems" in printed


def test_cli_export_team_removes_an_old_quiz_json_when_the_quiz_has_problems(verified_env, tmp_path, capsys):
    root = tmp_path / "quiz"
    write_area(root, "algorithms", [qdict(1)])
    assert cli.main(cli_export(verified_env, root)) == 0
    old = out_of(verified_env).parent / "quiz.json"
    assert old.is_file()
    write_area(root, "algorithms", [qdict(1, est_seconds=0)])
    capsys.readouterr()
    assert cli.main(cli_export(verified_env, root)) == 1
    printed = capsys.readouterr().out
    assert "the previous quiz.json was removed" in printed and not old.exists()
    assert out_of(verified_env).is_file()  # coding vẫn xuất
    assert sorted(p.name for p in old.parent.iterdir()) == ["coding.export.json", "coding.json"]


def test_cli_export_team_refuses_an_out_file_named_quiz_json(verified_env, tmp_path, capsys):
    two_area_bank(tmp_path / "quiz")
    argv = cli_export(verified_env, tmp_path / "quiz")
    clash = out_of(verified_env).with_name("quiz.json")
    argv[argv.index("--out") + 1] = str(clash)
    assert cli.main(argv) == 1
    assert "would overwrite the coding export" in capsys.readouterr().err
    assert not clash.exists() and not clash.parent.exists()  # không ghi gì


def test_cli_export_team_exports_the_quiz_even_when_no_problem_can_be_exported(verified_env, tmp_path, capsys):
    two_area_bank(tmp_path / "quiz")
    argv = cli_export(verified_env, tmp_path / "quiz")
    argv.remove("--include-unapproved")  # bài đồ chơi chưa duyệt: coding không xuất được gì
    assert cli.main(argv) == 1
    captured = capsys.readouterr()
    assert "no problem could be exported" in captured.err and "6 items from 3 questions" in captured.out
    out = out_of(verified_env)
    assert not out.exists() and (out.parent / "quiz.json").is_file()


def test_the_description_of_the_coding_export_is_untouched_by_the_quiz_part(verified_env, tmp_path):
    two_area_bank(tmp_path / "quiz")
    assert cli.main(cli_export(verified_env, tmp_path / "quiz")) == 0
    doc = read(out_of(verified_env))
    assert list(doc) == ["description", "admin_only_fields", "items"] and doc["admin_only_fields"] == team.ADMIN_ONLY_FIELDS
    assert "reference_solution" in doc["admin_only_fields"] and "answer" not in doc["admin_only_fields"]
    assert sorted(p.name for p in out_of(verified_env).parent.iterdir()) == ["coding.export.json", "coding.json", "quiz.json"]


def test_check_quiz_does_not_mutate_its_input():
    qs = [question(1), question(2)]
    before = copy.deepcopy([q.model_dump() for q in qs])
    check_quiz(qs)
    assert [q.model_dump() for q in qs] == before



# ---------------------------------------------------------------------------------------------------------------- trường chỉ cho admin (không lộ đáp án / cách giải)

QUIZ_CANDIDATE_FIELDS = {"id", "bank_id", "kind", "language", "question", "options", "topic", "difficulty", "est_seconds", "level"}


def test_quiz_admin_only_fields_include_tags_and_the_description_says_so(tmp_path):
    two_area_bank(tmp_path / "quiz")
    team.export_quiz(tmp_path / "quiz", tmp_path / "quiz.json")
    doc = read(tmp_path / "quiz.json")
    assert doc["admin_only_fields"] == ["answer", "explanation", "source", "tags"] == team.QUIZ_ADMIN_ONLY_FIELDS
    d = doc["description"]
    assert all(f"`{f}`" in d for f in doc["admin_only_fields"]) and "ADMIN ONLY" in d and "Meant for candidates" in d
    assert all(f"`{f}`" in d.split("Meant for candidates")[1] for f in ("question", "options", "difficulty", "est_seconds", "topic"))
    assert {k for i in doc["items"] for k in i} - set(doc["admin_only_fields"]) == QUIZ_CANDIDATE_FIELDS  # chỉ chừng này tới được trình duyệt


def test_quiz_candidate_fields_do_not_name_the_answer(tmp_path):
    root = tmp_path / "quiz"
    d = qdict(1, skill="adapter-pattern", tags=["adapter", "structural"], answer="C",
              prompt={"en": "A class exposes the wrong interface for a client. Which pattern fixes that?", "vi": "Một lớp có giao diện không khớp với client. Mẫu thiết kế nào xử lý?"},
              options={"en": ["Singleton: one instance", "Observer: notify listeners", "Adapter: wrap it to the expected interface", "Factory: create objects"], "vi": ["Singleton: một thể hiện", "Observer: báo người nghe", "Adapter: bọc lại thành giao diện mong đợi", "Factory: tạo đối tượng"]})  # fmt: skip
    write_area(root, "algorithms", [d])
    team.export_quiz(root, tmp_path / "quiz.json")
    doc = read(tmp_path / "quiz.json")
    for item in doc["items"]:
        visible = {k: v for k, v in item.items() if k not in doc["admin_only_fields"]}
        assert set(visible) == QUIZ_CANDIDATE_FIELDS
        outside_options = json.dumps({k: v for k, v in visible.items() if k not in ("question", "options")}, ensure_ascii=False).lower()
        assert "adapter" not in outside_options and "structural" not in outside_options
        assert item["tags"] == ["adapter-pattern", "adapter", "structural"]  # vẫn có trong file, chỉ là trường admin


def test_coding_admin_only_fields_include_topic_and_tags(verified_env, tmp_path):
    env = verified_env
    two_area_bank(tmp_path / "quiz")
    assert cli.main(cli_export(env, tmp_path / "quiz")) == 0
    doc = read(out_of(env))
    assert team.ADMIN_ONLY_FIELDS == doc["admin_only_fields"] == ["reference_solution", "source", "tests[hidden=true]", "topic", "tags"]
    d = doc["description"]
    assert "`topic` and `tags`" in d and "Meant for candidates" in d
    assert all(f"`{f}`" in d.split("Meant for candidates")[1] for f in ("title", "statement", "starter_code", "limits", "languages", "difficulty", "est_minutes"))
    meta = json.loads((env.dir / "problem.json").read_text(encoding="utf-8"))
    names = [*meta["topics"], *meta["skills"]]
    assert names
    for item in doc["items"]:
        assert item["topic"] in meta["topics"] and set(names) <= set(item["tags"])  # vẫn có trong file, chỉ là trường admin
        visible = json.dumps({k: item[k] for k in ("title", "statement", "starter_code", "limits", "languages", "difficulty", "est_minutes")}, ensure_ascii=False)
        assert not any(n in visible for n in names)


def test_tests_never_read_the_live_quiz_bank():
    # conftest (autouse): `quiz.default_root()` là kho nhỏ của test, nên `export-team` / `quiz-check` không đọc bank/quiz thật khi không có --quiz-root
    from bank import paths

    assert quiz.default_root() != paths.AI_SERVICES / "bank" / "quiz"
    assert [q.id for q in load_quiz(quiz.default_root())] == ["q-0001"]
