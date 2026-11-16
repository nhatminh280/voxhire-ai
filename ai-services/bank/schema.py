"""Schema của gói bài (bank/problems/<id>/), khoá nguồn, mục test, báo cáo kiểm định và `Solution`.

`bank/` chỉ import `judge.types` / `judge.checker` (không bao giờ `app/`). Task 6–7 thêm model khối của `Report` vào đây.
"""
from dataclasses import dataclass
from typing import Annotated, Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from judge.checker import CheckerSpec
from judge.types import Signature, check_value, parse_type

Topic = Literal[
    "array-string", "hash-table", "two-pointers-sliding-window", "sorting-binary-search",
    "stack-queue", "graph-bfs-dfs", "dynamic-programming", "greedy",
]  # fmt: skip
TOPICS: tuple[str, ...] = get_args(Topic)

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Number = Annotated[int | float, Field(allow_inf_nan=False)]
ProblemId = Annotated[str, StringConstraints(pattern=r"^p-[0-9]{4}$")]  # [0-9], không \d: Unicode digits không được qua
NonEmpty = Annotated[str, StringConstraints(min_length=1)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------- problem.json

class Bilingual(_Strict):
    vi: NonEmpty
    en: NonEmpty


class Limit(_Strict):
    name: NonEmpty
    min: Number
    max: Number

    @model_validator(mode="after")
    def _ordered(self) -> "Limit":
        if self.min > self.max:
            raise ValueError(f"limit {self.name!r}: min > max")
        return self


class Example(_Strict):
    inputs: list[Any]
    output: Any
    explanation: Bilingual


class CheckerDecl(_Strict):
    """`checker` trong problem.json: như `CheckerSpec` nhưng KHÔNG có `code`; `custom` → code nằm trong file `checker.py` của gói."""

    type: Literal["exact", "float", "unordered", "custom"]
    rel_tol: float = Field(default=1e-6, ge=0, allow_inf_nan=False)
    abs_tol: float = Field(default=1e-6, ge=0, allow_inf_nan=False)

    def to_spec(self, code: "str | None" = None) -> CheckerSpec:
        """`CheckerSpec` gửi judge. `custom` bắt buộc có `code` (nội dung checker.py); loại khác bỏ qua `code`."""
        return CheckerSpec(type=self.type, code=code if self.type == "custom" else None, rel_tol=self.rel_tol, abs_tol=self.abs_tol)


class ProblemSource(_Strict):
    dataset: NonEmpty
    revision: NonEmpty
    original_id: NonEmpty
    url: NonEmpty
    license: NonEmpty
    attribution: NonEmpty


class Approved(_Strict):
    by: NonEmpty
    at: NonEmpty


class ProblemMeta(_Strict):
    id: ProblemId
    version: int = Field(ge=1)
    title: Bilingual
    statement: Bilingual
    interviewer_notes: Bilingual
    level: Literal["junior", "mid", "senior"]
    difficulty: Literal["easy", "medium", "hard"]
    topics: list[Topic] = Field(min_length=1, max_length=3)
    skills: list[Slug]
    signature: Signature
    constraints: Bilingual
    limits: list[Limit]
    examples: list[Example] = Field(min_length=2)
    checker: CheckerDecl
    languages: list[Literal["python", "javascript"]] = Field(min_length=1)
    memory_mb: Literal[256] = 256
    source: ProblemSource
    provenance: dict[str, str] = Field(default_factory=dict)  # file → ai viết file đó (opus-main, sonnet-clean, ...)
    approved: Approved | None = None

    @field_validator("topics", "languages")
    @classmethod
    def _unique(cls, v: list) -> list:
        if len(set(v)) != len(v):
            raise ValueError("duplicate entries")
        return v

    @model_validator(mode="after")
    def _examples_match_signature(self) -> "ProblemMeta":
        params = [parse_type(p.type) for p in self.signature.params]
        ret = parse_type(self.signature.returns)
        for n, ex in enumerate(self.examples, 1):
            if len(ex.inputs) != len(params):
                raise ValueError(f"example {n}: expected {len(params)} inputs, got {len(ex.inputs)}")
            for p, t, v in zip(self.signature.params, params, ex.inputs, strict=True):
                if not check_value(t, v):
                    raise ValueError(f"example {n}: input {p.name!r} is not a valid {p.type}")
            if not check_value(ret, ex.output):
                raise ValueError(f"example {n}: output is not a valid {self.signature.returns}")
        return self


# ---------------------------------------------------------------- tests/manifest.json

class TestEntry(_Strict):
    __test__ = False  # không phải lớp test của pytest

    id: NonEmpty
    group: Literal["sample", "basic", "edge", "large"]
    sha256: Sha256
    bytes: int = Field(ge=0)
    covers: str
    origin: Literal["example", "generator", "targeted"]
    stored: bool  # True: nội dung nằm trong tests/<nhóm>/NNN.json (commit); False: build sinh lại từ generator và so sha256


# ---------------------------------------------------------------- source.lock.json

class LockSolution(_Strict):
    file: NonEmpty  # tương đối so với work/<id>/, ví dụ solutions/correct/000.cpp
    index: int = Field(ge=0)  # vị trí trong danh sách lời giải của nguồn
    language: Literal["python3", "cpp17", "java17"]  # tên ngôn ngữ của /run_stdin
    sha256: Sha256


class Selection(_Strict):
    seed: str
    max_correct: int
    max_incorrect: int


class SourceLock(_Strict):
    dataset: NonEmpty
    revision: NonEmpty
    license: NonEmpty
    split: NonEmpty
    file: NonEmpty  # parquet nguồn
    file_sha256: Sha256
    name: NonEmpty
    problem_id: ProblemId
    selection: Selection
    correct: list[LockSolution]
    incorrect: list[LockSolution]
    ref_b: str | None  # `file` của lời giải đúng C++ đầu tiên trong mẫu; None nếu không có
    tests: dict[str, Sha256]  # tests/<public|private|generated>/NNN.{in,out} → sha256 của file đã trích


# ---------------------------------------------------------------- report.json (tối thiểu; Task 6–7 thêm khối)

class Report(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: Literal["pass", "fail"]
    fail_reasons: list[str]


# ---------------------------------------------------------------- lời giải chạy trong dây chuyền

@dataclass
class Solution:
    id: str
    kind: Literal["fn", "stdin"]
    language: str  # fn: python | javascript; stdin: python3 | cpp17 | java17
    code: str
    origin: Literal["source", "claude"]
    label: str  # "ref_a", "brute", "wrong:off_by_one", "slow", "extra_correct", "variant_check", ...
