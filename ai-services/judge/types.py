"""Kiểu chữ ký hàm cho judge: int, float, bool, string, list[T], list[list[T]] (T vô hướng)."""
import keyword
import math
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

JS_MAX_SAFE = 2**53 - 1

_SCALARS = ("int", "float", "bool", "string")
_RE_SCALAR = re.compile(r"(int|float|bool|string)")
_RE_LIST = re.compile(r"list\[(int|float|bool|string)\]")
_RE_LIST2 = re.compile(r"list\[list\[(int|float|bool|string)\]\]")

_JS_RESERVED = frozenset(
    "arguments await break case catch class const continue debugger default delete do else enum eval export "
    "extends false finally for function if implements import in instanceof interface let new null package "
    "private protected public return static super switch this throw true try typeof var void while with yield".split()
)
_PY_TYPE = {"int": "int", "float": "float", "bool": "bool", "string": "str"}
_JS_TYPE = {"int": "number", "float": "number", "bool": "boolean", "string": "string"}


@dataclass(frozen=True)
class TypeNode:
    """Chỉ dựng bằng `parse_type`. kind ∈ int|float|bool|string|list; `elem` chỉ có khi kind == list."""

    kind: str
    elem: "TypeNode | None" = None

    def __str__(self) -> str:
        return f"list[{self.elem}]" if self.kind == "list" else self.kind


def parse_type(text: str) -> TypeNode:
    if not isinstance(text, str):
        raise ValueError(f"type must be a string, got {type(text).__name__}")
    if _RE_SCALAR.fullmatch(text):
        return TypeNode(text)
    if m := _RE_LIST.fullmatch(text):
        return TypeNode("list", TypeNode(m.group(1)))
    if m := _RE_LIST2.fullmatch(text):
        return TypeNode("list", TypeNode("list", TypeNode(m.group(1))))
    raise ValueError(f"unsupported type: {text!r} (allowed: {', '.join(_SCALARS)}, list[T], list[list[T]])")


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def check_value(t: TypeNode, v: object) -> bool:
    """Chặt: bool không phải int, 3.0 không phải int, int nhận cho float, NaN/inf không hợp lệ, tuple/set không phải list."""
    k = t.kind
    if k == "list":
        return isinstance(v, list) and all(check_value(t.elem, x) for x in v)
    if k == "int":
        return _is_int(v)
    if k == "bool":
        return isinstance(v, bool)
    if k == "string":
        return isinstance(v, str)
    if isinstance(v, float):
        return math.isfinite(v)
    if _is_int(v):
        try:
            float(v)
        except OverflowError:
            return False
        return True
    return False


def coerce(t: TypeNode, v: object) -> object:
    """int → float ở vị trí float (gọi sau `check_value`). Không sửa đầu vào."""
    if t.kind == "list":
        return [coerce(t.elem, x) for x in v] if isinstance(v, list) else v
    if t.kind == "float" and _is_int(v):
        return float(v)
    return v


def js_safe(v: object) -> bool:
    """Mọi int (lồng trong list) nằm trong ±(2**53 − 1)."""
    stack = [v]
    while stack:
        x = stack.pop()
        if isinstance(x, (list, tuple)):
            stack.extend(x)
        elif _is_int(x) and abs(x) > JS_MAX_SAFE:
            return False
    return True


def _check_ident(name: str) -> str:
    if keyword.iskeyword(name) or name in _JS_RESERVED:
        raise ValueError(f"reserved word: {name!r}")
    return name


class Param(BaseModel):
    name: str = Field(pattern=r"^[a-z_][a-z0-9_]{0,31}$")
    type: str

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _check_ident(v)

    @field_validator("type")
    @classmethod
    def _type(cls, v: str) -> str:
        parse_type(v)
        return v


class Signature(BaseModel):
    name: str = Field(default="solution", pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
    params: list[Param] = Field(min_length=1, max_length=8)
    returns: str

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _check_ident(v)

    @field_validator("returns")
    @classmethod
    def _returns(cls, v: str) -> str:
        parse_type(v)
        return v

    @model_validator(mode="after")
    def _unique_params(self) -> "Signature":
        names = [p.name for p in self.params]
        if len(set(names)) != len(names):
            raise ValueError("duplicate param name")
        return self


def _py_type(t: TypeNode) -> str:
    return f"list[{_py_type(t.elem)}]" if t.kind == "list" else _PY_TYPE[t.kind]


def _js_type(t: TypeNode) -> str:
    return f"{_js_type(t.elem)}[]" if t.kind == "list" else _JS_TYPE[t.kind]


def starter_code(sig: Signature, language: Literal["python", "javascript"]) -> str:
    if language == "python":
        args = ", ".join(f"{p.name}: {_py_type(parse_type(p.type))}" for p in sig.params)
        return f"def {sig.name}({args}) -> {_py_type(parse_type(sig.returns))}:\n    pass\n"
    if language == "javascript":
        doc = [f" * @param {{{_js_type(parse_type(p.type))}}} {p.name}" for p in sig.params]
        doc.append(f" * @returns {{{_js_type(parse_type(sig.returns))}}}")
        args = ", ".join(p.name for p in sig.params)
        return "/**\n" + "\n".join(doc) + f"\n */\nfunction {sig.name}({args}) {{\n  // TODO\n}}\n"
    raise ValueError(f"unsupported language: {language!r}")
