"""So đáp án: exact | float | unordered (thuần Python) và checker custom chạy cục bộ."""
import math
from collections import Counter
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class CheckerSpec(BaseModel):
    type: Literal["exact", "float", "unordered", "custom"]
    code: str | None = None
    rel_tol: float = Field(default=1e-6, ge=0, allow_inf_nan=False)
    abs_tol: float = Field(default=1e-6, ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _custom_needs_code(self) -> "CheckerSpec":
        if self.type == "custom" and not self.code:
            raise ValueError("custom checker requires code")
        return self


def _is_num(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _exact(a: object, b: object) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, list) or isinstance(b, list):
        return isinstance(a, list) and isinstance(b, list) and len(a) == len(b) and all(map(_exact, a, b))
    return a == b


def _close(a: object, b: object, rel: float, abs_: float) -> bool:
    if _is_num(a) and _is_num(b):
        try:
            return math.isclose(a, b, rel_tol=rel, abs_tol=abs_)
        except OverflowError:  # int quá lớn cho float → so chính xác
            return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_close(x, y, rel, abs_) for x, y in zip(a, b))
    return _exact(a, b)


def _key(v: object) -> tuple:
    """Khoá băm khớp với `_exact` (bool tách khỏi số, 1 == 1.0), dùng để đếm multiset."""
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", v)
    if isinstance(v, str):
        return ("s", v)
    if isinstance(v, list):
        return ("l", tuple(_key(x) for x in v))
    return ("o", repr(v))


def _unordered(a: object, b: object) -> bool:
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and Counter(map(_key, a)) == Counter(map(_key, b))
    return _exact(a, b)


def compare(spec: CheckerSpec, expected: object, got: object) -> bool:
    if spec.type == "exact":
        return _exact(expected, got)
    if spec.type == "float":
        return _close(expected, got, spec.rel_tol, spec.abs_tol)
    if spec.type == "unordered":
        return _unordered(expected, got)
    raise ValueError("custom checker runs via run_custom_local / a check job, not compare")


def run_custom_local(code: str, cases: list[tuple[list, object, object]]) -> list[bool]:
    """Chạy `check(inputs, expected, got)` của `code` cho từng ca. Lỗi → False; chỉ `True` mới đạt.

    Thực thi code tuỳ ý: chỉ gọi với code tin cậy hoặc bên trong sandbox của judge.
    """
    ns: dict = {}
    try:
        exec(compile(code, "<checker>", "exec"), ns)
        check = ns["check"]
        if not callable(check):
            raise TypeError("check is not callable")
    except (Exception, SystemExit):
        return [False] * len(cases)
    out = []
    for inputs, expected, got in cases:
        try:
            out.append(check(inputs, expected, got) is True)
        except (Exception, SystemExit):
            out.append(False)
    return out
