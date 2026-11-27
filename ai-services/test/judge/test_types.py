import ast

import pytest
from pydantic import ValidationError

from judge.types import Param, Signature, check_value, coerce, js_safe, parse_type, starter_code

T = parse_type


@pytest.mark.parametrize(
    "text",
    ["int", "float", "bool", "string", "list[int]", "list[float]", "list[bool]", "list[string]",
     "list[list[int]]", "list[list[float]]", "list[list[bool]]", "list[list[string]]"],
)
def test_parse_type_allowed_and_rejected(text):
    assert str(parse_type(text)) == text
    assert parse_type(text) == parse_type(text)


@pytest.mark.parametrize(
    "text",
    ["list[list[list[int]]]", "dict", "list[]", "tuple[int]", "", "List[int]", "list[int", "list[list]",
     "list[ int ]", " int", "int\n", "list[int]\n", "str", "list[dict]", "list[list[list[int]]"],
)
def test_parse_type_rejects(text):
    with pytest.raises(ValueError):
        parse_type(text)


def test_check_value_strict_types():
    assert check_value(T("int"), True) is False
    assert check_value(T("int"), 3.0) is False
    assert check_value(T("int"), 3) is True
    assert check_value(T("float"), 3) is True
    assert check_value(T("float"), 3.5) is True
    assert check_value(T("float"), True) is False
    assert check_value(T("float"), float("nan")) is False
    assert check_value(T("float"), float("inf")) is False
    assert check_value(T("float"), -float("inf")) is False
    assert check_value(T("float"), 10**400) is False  # không đổi được sang float
    assert check_value(T("bool"), True) is True
    assert check_value(T("bool"), 1) is False
    assert check_value(T("string"), "") is True
    assert check_value(T("string"), 1) is False
    assert check_value(T("string"), b"x") is False
    assert check_value(T("list[int]"), [1, "2"]) is False
    assert check_value(T("list[int]"), [1, 2]) is True
    assert check_value(T("list[int]"), [True]) is False
    assert check_value(T("list[int]"), (1, 2)) is False  # tuple phải đổi thành list trước
    assert check_value(T("list[int]"), {1, 2}) is False
    assert check_value(T("list[int]"), 5) is False
    assert check_value(T("list[float]"), [1, 2.5, float("nan")]) is False
    assert check_value(T("list[list[int]]"), [[], [1]]) is True
    assert check_value(T("list[list[int]]"), [1]) is False
    assert check_value(T("list[list[int]]"), [[1], [2.0]]) is False
    assert check_value(T("list[list[string]]"), [["a"], []]) is True


def test_coerce_int_to_float_at_float_positions():
    v = coerce(T("float"), 3)
    assert v == 3.0 and type(v) is float
    out = coerce(T("list[list[float]]"), [[1, 2.5], []])
    assert out == [[1.0, 2.5], []]
    assert all(type(x) is float for x in out[0])
    assert coerce(T("list[int]"), [1, 2]) == [1, 2]
    assert type(coerce(T("list[int]"), [1])[0]) is int
    assert coerce(T("float"), True) is True  # bool không bị đổi thành 1.0
    src = [1, 2]
    coerce(T("list[float]"), src)
    assert src == [1, 2] and type(src[0]) is int  # không sửa đầu vào


def test_js_safe():
    assert js_safe([2**53 - 1]) is True
    assert js_safe([[2**53]]) is False
    assert js_safe([-(2**53 - 1)]) is True
    assert js_safe([[-(2**53)]]) is False
    assert js_safe(2**53) is False
    assert js_safe([1, "x", 2.5, True, [], [[7]]]) is True
    assert js_safe(10**30) is False


def test_signature_validation():
    sig = Signature(params=[Param(name="nums", type="list[int]")], returns="int")
    assert sig.name == "solution"
    for bad in ("Nums", "1a", "a-b", "", "a" * 33):
        with pytest.raises(ValidationError):
            Param(name=bad, type="int")
    Param(name="a" * 32, type="int")
    Param(name="_x1", type="int")
    with pytest.raises(ValidationError):
        Param(name="x", type="list[list[list[int]]]")
    with pytest.raises(ValidationError):
        Signature(params=[], returns="int")
    with pytest.raises(ValidationError):
        Signature(params=[Param(name=f"p{i}", type="int") for i in range(9)], returns="int")
    Signature(params=[Param(name=f"p{i}", type="int") for i in range(8)], returns="int")
    with pytest.raises(ValidationError):
        Signature(params=[Param(name="a", type="int")], returns="dict")
    with pytest.raises(ValidationError):  # trùng tên tham số
        Signature(params=[Param(name="a", type="int"), Param(name="a", type="int")], returns="int")
    with pytest.raises(ValidationError):  # từ khoá
        Param(name="class", type="int")
    with pytest.raises(ValidationError):
        Param(name="lambda", type="int")
    with pytest.raises(ValidationError):  # tên hàm không phải định danh
        Signature(name="x; import os", params=[Param(name="a", type="int")], returns="int")


def _two_sum():
    return Signature(
        params=[Param(name="nums", type="list[int]"), Param(name="target", type="int")],
        returns="list[int]",
    )


def test_starter_code_python_and_js():
    py = starter_code(_two_sum(), "python")
    assert "def solution(nums: list[int], target: int) -> list[int]:" in py
    ast.parse(py)
    js = starter_code(_two_sum(), "javascript")
    assert "function solution(nums, target)" in js
    assert "@param {number[]} nums" in js
    assert "@param {number} target" in js
    assert "@returns {number[]}" in js


def test_starter_code_type_mapping():
    sig = Signature(
        name="f",
        params=[Param(name="s", type="string"), Param(name="m", type="list[list[float]]"),
                Param(name="b", type="list[bool]")],
        returns="bool",
    )
    py = starter_code(sig, "python")
    assert "def f(s: str, m: list[list[float]], b: list[bool]) -> bool:" in py
    ast.parse(py)
    js = starter_code(sig, "javascript")
    assert "@param {string} s" in js
    assert "@param {number[][]} m" in js
    assert "@param {boolean[]} b" in js
    assert "@returns {boolean}" in js
    assert "function f(s, m, b)" in js
