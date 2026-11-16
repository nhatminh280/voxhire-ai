"""Mô hình request của API judge (pydantic, strict). Chỉ kiểm cấu trúc và miền giá trị; những gì phụ thuộc chữ ký (số input, kiểu, js_safe...)
nằm ở `service.validate_run`. `extra` mặc định `ignore`: khoá lạ bị bỏ qua nên tên khoá do client đặt không bao giờ xuất hiện trong `loc` của lỗi."""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from judge.checker import CheckerSpec
from judge.types import Signature

GROUPS = ("sample", "basic", "edge", "large", "custom")
SCORED_GROUPS = ("sample", "basic", "edge", "large")  # bắt buộc có `expected`; "custom" (input tự nhập) thì không
Group = Literal["sample", "basic", "edge", "large", "custom"]

MAX_TESTS = 300
MAX_STDIN_TESTS = 2000
MAX_ID_CHARS = 64
TIME_LIMIT_MS = (100, 20_000)
MEMORY_MB = (32, 1_024)


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True)  # JSON: "1500" không thành 1500, 1500.0 không thành int


class RunTest(_Strict):
    id: str = Field(min_length=1, max_length=MAX_ID_CHARS)
    group: Group
    inputs: list[Any]
    expected: Any = None  # null = vắng (BE Python phát "expected": null mặc định). Nhóm chấm điểm bắt buộc có (service.validate_run); chỉ `custom` được vắng


class RunRequest(_Strict):
    language: Literal["python", "javascript"]
    code: str
    signature: Signature
    tests: list[RunTest] = Field(min_length=1, max_length=MAX_TESTS)
    checker: CheckerSpec = Field(default_factory=lambda: CheckerSpec(type="exact"))
    time_limit_ms: int = Field(ge=TIME_LIMIT_MS[0], le=TIME_LIMIT_MS[1])
    memory_mb: int = Field(ge=MEMORY_MB[0], le=MEMORY_MB[1])
    reveal: list[Group] = Field(default_factory=list)


class StdinTest(_Strict):
    id: str = Field(min_length=1, max_length=MAX_ID_CHARS)
    stdin: str


class StdinRequest(_Strict):
    language: Literal["python3", "cpp17", "java17"]
    code: str
    tests: list[StdinTest] = Field(min_length=1, max_length=MAX_STDIN_TESTS)
    time_limit_ms: int = Field(ge=TIME_LIMIT_MS[0], le=TIME_LIMIT_MS[1])
    memory_mb: int = Field(ge=MEMORY_MB[0], le=MEMORY_MB[1])
