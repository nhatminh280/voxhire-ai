"""Bước 1, lọc lời giải đúng của nguồn: so TỪNG CA bằng checker của bài (không so token), nên đáp án thay thế hợp lệ không bị loại nhầm."""
import json

import pytest

from bank.verify.steps import StepFailed, step1_convert

from . import toy_variants as variants
from .toy import make_ctx, put_solution

PRINT_ZEROS = variants.TEMPLATE_READ + '    print(0)\n'  # đúng số dòng, sai giá trị
GARBAGE = variants.TEMPLATE_READ + '    print("maybe")\n'  # adapter không đọc được


def ids(ctx) -> list[str]:
    return [s.id for s in ctx.correct]


# (a) checker custom chấp nhận đáp án thay thế
def test_custom_checker_keeps_alternative_answers(toy_env):
    # bài đồ chơi nhưng checker custom chấp nhận đáp án lớn hơn đúng 1 ("sai số cho phép"); lời giải 003 in best + 1
    path = toy_env.dir / "problem.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    meta["checker"] = {"type": "custom"}
    path.write_text(json.dumps(meta), encoding="utf-8")
    (toy_env.dir / "checker.py").write_text("def check(inputs, expected, got):\n    return got in (expected, expected + 1)\n", encoding="utf-8")
    body = "    best = cur = a[0]\n    for x in a[1:]:\n        cur = max(x, cur + x)\n        best = max(best, cur)\n"
    put_solution(toy_env, "correct", "003.py", variants.TEMPLATE_READ + body + "    print(best + 1)\n")  # đáp án thay thế hợp lệ
    put_solution(toy_env, "correct", "004.py", variants.TEMPLATE_READ + body + "    print(best + 2)\n")  # thực sự sai
    ctx = make_ctx(toy_env)
    report = step1_convert(ctx)
    assert "solutions/correct/003.py" in ids(ctx) and "solutions/correct/004.py" not in ids(ctx)
    assert report.source_correct_bad_ids == ["solutions/correct/004.py"] and report.source_correct_bad_reasons == {"wrong_answer": 1}


# (b) unordered: hoán vị được chấp nhận
def test_unordered_checker_keeps_permutations(toy_env):
    variants.distinct(toy_env, "unordered", extra_correct=[variants.TEMPLATE_READ + "    print(max(a))\n"])
    ctx = make_ctx(toy_env)
    report = step1_convert(ctx)
    assert ids(ctx) == ["solutions/correct/000.py", "solutions/correct/001.py", "solutions/correct/002.py"]  # giảm dần + theo thứ tự xuất hiện còn
    assert report.source_correct_total == 4 and report.source_correct_kept == 3
    assert report.source_correct_bad_ids == ["solutions/correct/003.py"] and report.source_correct_bad_reasons == {"wrong_answer": 1}


def test_exact_checker_still_drops_other_orders_and_the_report_says_why(toy_env):
    variants.distinct(toy_env, "exact")
    ctx = make_ctx(toy_env)
    report = step1_convert(ctx)  # ref_a và ref_b (tăng dần) khớp; hoán vị khác thì sai theo checker `exact`
    assert ids(ctx) == ["solutions/correct/000.py"] and report.source_correct_bad_reasons == {"wrong_answer": 2}


# (c) so không phân biệt hoa thường: adapter chuẩn hoá YES / Yes / yes
def test_case_insensitive_adapter_keeps_other_letter_cases(toy_env):
    variants.yesno(toy_env, extra_correct=[PRINT_ZEROS.replace("print(0)", 'print("YES")'), GARBAGE])
    ctx = make_ctx(toy_env)
    report = step1_convert(ctx)
    assert ids(ctx) == ["solutions/correct/000.py", "solutions/correct/001.py", "solutions/correct/002.py"]
    assert report.source_correct_bad_ids == ["solutions/correct/003.py", "solutions/correct/004.py"]
    # (d) sai thật bị loại là wrong_answer; stdout adapter không đọc được là bad_output (đếm riêng)
    assert report.source_correct_bad_reasons == {"bad_output": 1, "wrong_answer": 1}


# (d) lời giải sai thật vẫn bị loại, và lý do tách theo loại
def test_really_wrong_source_solution_is_dropped_as_wrong_answer(toy_env):
    t = variants.TEMPLATE_READ
    zeros = "import sys\nd = sys.stdin.read().split()\nprint('\\n'.join(['0'] * int(d[0])))\n"  # đúng số dòng, sai giá trị
    put_solution(toy_env, "correct", "003.py", zeros)
    put_solution(toy_env, "correct", "004.py", t + '    print("not a number")\n')  # 2 token: from_stdout lỗi
    put_solution(toy_env, "correct", "005.py", "print('only one line')\n")  # số dòng không khớp số ca → adapter không tách được
    put_solution(toy_env, "correct", "006.py", "import sys\nsys.exit(2)\n")
    ctx = make_ctx(toy_env)
    report = step1_convert(ctx)
    assert report.source_correct_bad == 4
    assert report.source_correct_bad_reasons == {"bad_output": 2, "runtime_error": 1, "wrong_answer": 1}
    assert ids(ctx) == [f"solutions/correct/00{i}.py" for i in (0, 1, 2)]


def test_ref_b_with_an_unreadable_output_fails_the_step(toy_env):
    put_solution(toy_env, "correct", "000.py", variants.TEMPLATE_READ + '    print("maybe")\n')
    with pytest.raises(StepFailed, match=r"ref_b.*000\.py.*bad_output"):
        step1_convert(make_ctx(toy_env))


def test_value_of_the_wrong_type_from_the_adapter_is_bad_output(toy_env, monkeypatch):
    put_solution(toy_env, "correct", "003.py", "import sys\nd = sys.stdin.read().split()\nprint('\\n'.join(['987'] * int(d[0])))\n")
    ctx = make_ctx(toy_env)
    real = ctx.problem.adapter.from_stdout
    monkeypatch.setattr(ctx.problem.adapter, "from_stdout", lambda text: 987.0 if text.strip() == "987" else real(text))  # float cho kiểu int
    report = step1_convert(ctx)
    assert report.source_correct_bad_ids == ["solutions/correct/003.py"] and report.source_correct_bad_reasons == {"bad_output": 1}
