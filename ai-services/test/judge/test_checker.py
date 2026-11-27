import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from judge.checker import CheckerSpec, compare, run_custom_local

EXACT = CheckerSpec(type="exact")
FLOAT = CheckerSpec(type="float")
UNORDERED = CheckerSpec(type="unordered")


def test_compare_exact_float_unordered():
    # exact: thứ tự có nghĩa, bool khác int
    assert compare(EXACT, [1, 2], [1, 2]) is True
    assert compare(EXACT, [1, 2], [2, 1]) is False
    assert compare(EXACT, [[1], [2]], [[1], [2]]) is True
    assert compare(EXACT, [1], [1, 1]) is False
    assert compare(EXACT, 1, True) is False
    assert compare(EXACT, [True], [1]) is False
    assert compare(EXACT, "a", "a") is True
    assert compare(EXACT, "1", 1) is False
    assert compare(EXACT, [], []) is True
    assert compare(EXACT, [], [[]]) is False
    # float: sai số tương đối / tuyệt đối 1e-6, kể cả lồng trong list
    assert compare(FLOAT, 1.0, 1.0000001) is True
    assert compare(FLOAT, 1.0, 1.001) is False
    assert compare(FLOAT, [1.0, [2.0]], [1.0000001, [2.0000001]]) is True
    assert compare(FLOAT, [1.0, [2.0]], [1.0, [2.001]]) is False
    assert compare(FLOAT, [1.0], [1.0, 1.0]) is False
    assert compare(FLOAT, 1e9, 1e9 + 500) is True  # tương đối
    assert compare(FLOAT, 1e9, 1e9 + 5000) is False
    assert compare(FLOAT, 0.0, 5e-7) is True  # tuyệt đối
    assert compare(FLOAT, 0.0, 2e-6) is False
    assert compare(FLOAT, 3, 3.0) is True
    assert compare(FLOAT, float("nan"), float("nan")) is False
    assert compare(FLOAT, 1.0, True) is False
    assert compare(FLOAT, "a", "a") is True
    assert compare(FLOAT, 10**400, 10**400) is True  # không đổi được sang float → so chính xác
    assert compare(FLOAT, 10**400, 10**400 + 1) is False
    tight = CheckerSpec(type="float", rel_tol=0.0, abs_tol=1e-9)
    assert compare(tight, 1.0, 1.0000001) is False
    assert compare(tight, 1.0, 1.0 + 1e-10) is True
    # unordered: chỉ tầng ngoài, phần tử so chính xác
    assert compare(UNORDERED, [[1, 2], [3]], [[3], [1, 2]]) is True
    assert compare(UNORDERED, [[2, 1]], [[1, 2]]) is False
    assert compare(UNORDERED, [1, 2, 2], [2, 1, 2]) is True
    assert compare(UNORDERED, [1, 2, 2], [1, 1, 2]) is False  # multiset
    assert compare(UNORDERED, [1, 2], [1, 2, 2]) is False
    assert compare(UNORDERED, [], []) is True
    assert compare(UNORDERED, [True, 2], [2, 1]) is False
    assert compare(UNORDERED, ["b", "a"], ["a", "b"]) is True
    assert compare(UNORDERED, 5, 5) is True  # không phải list → so chính xác
    assert compare(UNORDERED, 5, [5]) is False
    # custom không đi đường này
    with pytest.raises(ValueError):
        compare(CheckerSpec(type="custom", code="def check(i, e, g): return True"), 1, 1)


def test_checker_spec_validation():
    with pytest.raises(ValidationError):
        CheckerSpec(type="custom")
    with pytest.raises(ValidationError):
        CheckerSpec(type="custom", code="")
    with pytest.raises(ValidationError):
        CheckerSpec(type="regex")
    with pytest.raises(ValidationError):
        CheckerSpec(type="float", rel_tol=-1.0)
    with pytest.raises(ValidationError):
        CheckerSpec(type="float", abs_tol=float("nan"))
    spec = CheckerSpec(type="exact")
    assert spec.code is None and spec.rel_tol == 1e-6 and spec.abs_tol == 1e-6


CODE = "def check(inputs, expected, got):\n    return sum(got) == inputs[1]\n"


def test_run_custom_local():
    cases = [([[1, 2], 3], [0, 1], [1, 2]), ([[1, 2], 3], [0, 1], [1, 1])]
    assert run_custom_local(CODE, cases) == [True, False]
    # checker ném lỗi → False
    boom = "def check(inputs, expected, got):\n    raise RuntimeError('x')\n"
    assert run_custom_local(boom, cases) == [False, False]
    # lỗi ở một ca không ảnh hưởng ca khác
    assert run_custom_local(CODE, [([[1], 1], 0, "bad"), ([[1], 1], 0, [1])]) == [False, True]
    # code hỏng / thiếu check / check không gọi được → tất cả False
    assert run_custom_local("def check(:", cases) == [False, False]
    assert run_custom_local("x = 1", cases) == [False, False]
    assert run_custom_local("check = 5", cases) == [False, False]
    assert run_custom_local("raise ValueError('at import')", cases) == [False, False]
    assert run_custom_local("import sys\nsys.exit(0)", cases) == [False, False]
    assert run_custom_local(CODE, []) == []


def test_run_custom_local_requires_true():
    # chỉ `True` mới tính là đạt: truthy khác bool không đủ
    for ret in ("1", "'yes'", "[1]", "None", "0"):
        code = f"def check(i, e, g):\n    return {ret}\n"
        assert run_custom_local(code, [([], 0, 0)]) == [False]
    assert run_custom_local("def check(i, e, g):\n    return True\n", [([], 0, 0)]) == [True]


def test_run_custom_local_fresh_namespace():
    # trạng thái toàn cục của lần chạy trước không rò sang lần sau
    code = "COUNT = globals().get('COUNT', 0) + 1\ndef check(i, e, g):\n    return COUNT == 1\n"
    assert run_custom_local(code, [([], 0, 0)]) == [True]
    assert run_custom_local(code, [([], 0, 0)]) == [True]


def test_custom_check_is_stdlib_only():
    # py_checker.py chạy bằng `python3 -I -S -B` (không site-packages): module phải nạp được không cần pydantic
    root = Path(__file__).resolve().parents[2]
    code = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "from judge.custom_check import run_custom_local\n"
        "src = 'def check(inputs, expected, got):\\n    return sum(got) == inputs[1]\\n'\n"
        "res = run_custom_local(src, [([[1, 2], 3], 0, [1, 2]), ([[1, 2], 3], 0, [1, 1])])\n"
        "print(res, 'pydantic' in sys.modules, 'judge.checker' in sys.modules, 'judge.types' in sys.modules)\n"
    )
    out = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", code, str(root)], capture_output=True, text=True, timeout=30
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[True, False] False False False"


def test_checker_reexports_run_custom_local():
    from judge import custom_check

    assert run_custom_local is custom_check.run_custom_local


def test_load_check_raises_for_checkers_the_harness_must_report_as_load_errors():
    from judge.custom_check import load_check, run_check_cases

    assert load_check(CODE)([[1], 1], 0, [1]) is True
    for broken in ("def check(:", "x = 1", "check = 5", "raise ValueError('at import')", "import sys\nsys.exit(0)"):
        with pytest.raises((Exception, SystemExit)):
            load_check(broken)
    check = load_check("def check(inputs, expected, got):\n    raise RuntimeError('x')\n")
    assert run_check_cases(check, [([1], 0, 0), ([1], 0, 1)]) == [False, False]
