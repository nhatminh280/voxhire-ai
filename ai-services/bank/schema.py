"""Schema của gói bài (bank/problems/<id>/), khoá nguồn, mục test, báo cáo kiểm định và `Solution`.

`bank/` chỉ import `judge.types` / `judge.checker` (không bao giờ `app/`). Task 6–7 thêm model khối của `Report` vào đây
(Task 6: `Step1Report`, `Step3Report`, `TimingReport`; Task 7: `StressReport`, `CapacityReport`, `KillReport`, `FalseRejectReport`, `FairnessReport`).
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
    """Duyệt của người, GẮN với nội dung đã kiểm định: `package_digest` = `pipeline.package_digest(report.package_files, report.tests_digest)` lúc duyệt (lệnh `approve` ghi).
    Sửa bài rồi kiểm định lại thì digest đổi và `build` không coi bài là đã duyệt nữa."""

    by: NonEmpty
    at: NonEmpty
    package_digest: Sha256


class Step6Exclusion(_Strict):
    """Loại trừ một lời giải đúng của nguồn khỏi bước 6: CHỈ qua mục đã duyệt này (kèm lý do và bằng chứng), không bao giờ tự động."""

    solution: Annotated[str, StringConstraints(pattern=r"^correct/[0-9]+$")]  # "correct/NNN": tên thư mục + tên file không đuôi của lời giải trong lock
    reason: NonEmpty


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
    step6_exclusions: list[Step6Exclusion] = Field(default_factory=list)  # lời giải đúng đã duyệt tay là KHÔNG đúng (nhãn nguồn sai): duy nhất cách loại khỏi bước 6

    @field_validator("topics", "languages")
    @classmethod
    def _unique(cls, v: list) -> list:
        if len(set(v)) != len(v):
            raise ValueError("duplicate entries")
        return v

    @field_validator("step6_exclusions")
    @classmethod
    def _unique_exclusions(cls, v: list) -> list:
        if len({e.solution for e in v}) != len(v):
            raise ValueError("duplicate step6_exclusions entries")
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

class Regen(_Strict):
    """Test có mục tiêu lấy từ luồng stress: sinh lại bằng `Random(f"<id>:<stream>")` rồi gọi `generator.stress_small` / `stress_large` đủ `index + 1` lần, lấy phần tử `index`."""

    stream: Literal["stress-small", "stress-large"]
    index: int = Field(ge=0)


class TestEntry(_Strict):
    __test__ = False  # không phải lớp test của pytest

    id: NonEmpty
    group: Literal["sample", "basic", "edge", "large"]
    sha256: Sha256  # JSON chuẩn tắc của {"inputs", "expected"}
    inputs_sha256: Sha256 | None = None  # JSON chuẩn tắc của riêng `inputs`: `build` kiểm input SINH LẠI (expected không sinh lại được nếu không chạy ref_a) bằng hash này
    bytes: int = Field(ge=0)
    covers: str
    origin: Literal["example", "generator", "targeted"]
    stored: bool  # True: nội dung nằm trong tests/<nhóm>/NNN.json (commit); False: build sinh lại (generator, hoặc `regen` từ luồng stress) và so sha256
    regen: Regen | None = None  # chỉ test có mục tiêu sinh từ luồng stress; test có mục tiêu sinh từ ca gốc KHÔNG sinh lại được nên luôn `stored`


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
    meta_sha256: Sha256 | None = None  # sha256 của work/<id>/meta.json (giới hạn thời gian / bộ nhớ của nguồn); `extract` ghi, `load_context` kiểm khi có (khoá cũ không có thì bỏ qua)


# ---------------------------------------------------------------- report.json: các khối (Task 6–7); `Report` đứng cuối khối

class Step1Report(_Strict):
    """Bước 1 (chuyển đề). Chỉ số đếm và mã lời giải, không có code / input."""

    tests: dict[str, int]  # test gốc theo nhóm public | private | generated (số file)
    cases: dict[str, int]  # số ca (lời gọi hàm) đã chuyển và giữ lại theo nhóm (generated: chỉ test hợp lệ)
    generated_invalid: int  # test generated bị bỏ vì có ca sai ràng buộc (validator) hoặc sai chữ ký
    generated_unparsable: int  # test generated bị bỏ vì adapter không đọc được (gồm số phần output không khớp số ca)
    roundtrip_cases: int  # số ca qua vòng parse_original(to_stdin(c)) == [c]
    ref_a_cases: int  # số ca ref_a (hàm) khớp output gốc (= tổng số ca: khớp 100 %)
    ref_b_cases: int  # số ca ref_b (stdin qua adapter) khớp output gốc
    source_correct_total: int  # lời giải đúng của nguồn trước khi lọc
    source_correct_kept: int
    source_correct_bad: int  # trượt test public / private gốc → loại khỏi kho (= baseline loại nhầm)
    source_correct_bad_ids: list[str]
    source_correct_bad_reasons: dict[str, int]  # wrong_answer | bad_output (CHỈ khi adapter không tách / đọc được stdout, hoặc giá trị sai kiểu) | timeout | runtime_error | memory
    oversized_tests: int  # số test / lời giải quá cỡ không gửi được (ctx.stats.oversized): với ref_a / ref_b thì bước hỏng, với lời giải nguồn thì "chưa chạy" (`source_correct_not_run`)
    source_correct_not_run: int = 0  # lời giải đúng của nguồn KHÔNG test public / private nào gửi được (mã > 256 KiB, hoặc mọi test quá cỡ): đếm riêng, khỏi cổng kho và baseline, không bị loại khỏi kho
    source_correct_not_run_ids: list[str] = Field(default_factory=list)


class Step3Report(_Strict):
    """Bước 3 (sinh test)."""

    counts: dict[str, int]  # số test mỗi nhóm sample | basic | edge | large
    total_bytes: int  # tổng cỡ JSON (inputs + expected) của mọi test
    largest_test_bytes: int
    ref_a_max_ms: int  # thời gian lớn nhất của ref_a trên một test (một lần chạy, chưa phải số đo của measure_time)


class TimingReport(_Strict):
    """Đo giới hạn thời gian: `ref_time_ms` / `time_limit_ms` theo ngôn ngữ (python | javascript)."""

    ref_time_ms: dict[str, int]
    time_limit_ms: dict[str, int]  # max(1000, ceil(3 × ref))
    stdin_time_limit_ms: int  # max(2000, 2 × giới hạn gốc, time_limit_ms["python"]), tối đa 20 000 (trần của API)
    source_time_limit_ms: int
    reps: int
    large_tests: int
    stress_large_inputs: int = 0  # số input stress lớn đo cùng nhóm large (siêu tập: giữ giới hạn đúng cho test có mục tiêu sinh từ chúng)


class StressReport(_Strict):
    """Bước 2 + 4: `ref_a` ≡ `ref_b` trên mọi test, `brute` ≡ `ref_a` trên test nhóm sample|basic|edge, rồi trên các input stress."""

    tests_cross_checked: int  # số test đã so ref_a ≡ ref_b
    brute_tests: int  # số test nhóm sample|basic|edge mà brute chạy xong và ≡ ref_a
    brute_tests_skipped: int  # số test brute quá hạn (10 000 ms) nên bị bỏ cho brute
    stress_small: int  # số input nhỏ (ba lời giải không lệch)
    stress_small_brute_skipped: int  # số input nhỏ brute quá hạn (so bằng ref_a ≡ ref_b thay)
    stress_large: int  # số input lớn (ref_a ≡ ref_b)
    seeds: dict[str, str]  # {"small": "<id>:stress-small", "large": "<id>:stress-large"}
    mismatches: int  # luôn 0 khi bước đạt (lệch thì StepFailed kèm mã input)


class CapacityReport(_Strict):
    """Cổng sức chứa của judge: bộ test ĐẦY ĐỦ như BE sẽ gửi trong một `/run` (cỡ thân đo bằng `json.dumps` mặc định như BE Python: ensure_ascii, dấu phân cách mặc định) và thời gian chấm xấu nhất của một lần thi."""

    tests: int
    expected_values: int  # Σ count_json_values(json.dumps(expected))
    body_bytes: int  # thân request thi, `json.dumps` mặc định (mã giữ chỗ 64 KiB + mọi test kèm expected)
    body_values: int
    max_tests: int
    max_expected_values: int
    max_body_bytes: int
    max_body_values: int
    exam_worst_case_ms: dict[str, int] = Field(default_factory=dict)  # theo ngôn ngữ còn mở: Σ over mọi test cuối (time_limit_ms[ngôn ngữ] + 100): chấm xấu nhất của MỘT lần thi (hợp đồng §8.1: Inspector chờ <= 2' sau closed_at)
    max_exam_worst_case_ms: int = 90_000  # gate: vượt ở BẤT KỲ ngôn ngữ nào → "chấm xấu nhất vượt 90 s (Inspector chờ 2')"


KillOutcome = Literal["killed", "survived", "equivalent", "compile_failed", "not_run"]


class KillSolution(_Strict):
    """Một lời giải trong W và số phận của nó."""

    id: str
    origin: Literal["source", "claude"]
    label: str
    outcome: KillOutcome
    round: int | None = None  # vòng diệt: 0 = bộ test ban đầu, k = vòng test có mục tiêu thứ k
    test: str | None = None  # test đầu tiên diệt nó
    status: str | None = None  # wrong_answer | timeout | runtime_error | memory | bad_output
    not_run_tests: int = 0  # test KHÔNG gửi được (quá cỡ) trong bộ test: bỏ khỏi phép tính cho lời giải này
    stress_compared: int = 0  # số input stress đã so (nhỏ + lớn)
    stress_not_run: int = 0  # input stress quá cỡ, không gửi được
    stress_differences: int = 0  # số input stress cho đáp án khác brute / ref_a (hoặc không chạy được)
    original_differences: int = 0  # số ca gốc đã chuyển (public + private + generated hợp lệ) mà nó trượt
    targeted: list[str] = Field(default_factory=list)  # mã các test có mục tiêu sinh cho nó
    baseline_original: bool | None = None  # bị diệt bởi test gốc public + private (đường adapter)
    baseline_generated: bool | None = None  # bị diệt bởi test gốc generated hợp lệ (riêng)
    baseline_not_run: int = 0  # ca gốc không gửi được


class OriginCount(_Strict):
    w: int = 0  # số lời giải thu thập
    runnable: int = 0  # biên dịch được và chạy được ít nhất một test
    compile_failed: int = 0
    not_run: int = 0  # không test nào gửi được
    equivalent: int = 0
    killed: int = 0
    survivors: int = 0  # còn sống, không tương đương (mẫu số − bị diệt)


class BaselineKill(_Strict):
    """Cùng W, cùng loại trừ "tương đương", cùng mẫu số, nhưng chỉ trên test gốc của nguồn (đã chuyển)."""

    cases: int  # số ca gốc đã chuyển dùng làm test
    killed: int
    denominator: int
    rate: float
    by_origin: dict[str, int]  # origin → số bị diệt


class SlowResult(_Strict):
    id: str
    language: Literal["python", "javascript"]
    time_limit_ms: int
    large_timeouts: int  # số test `large` bị timeout
    timeout_tests: int  # số test (mọi nhóm) bị timeout
    not_run_tests: int = 0
    died_in_large: bool


class SlowCheckReport(_Strict):
    """Bước 5 rút gọn (`VerifyConfig.measure_kill = False`): chỉ kiểm lời giải `slow` bị loại ở large và quyết JavaScript; kill rate không đo."""

    slow: list[SlowResult]
    languages: list[str]
    languages_dropped: dict[str, str]


class RoundInfo(_Strict):
    round: int  # 0 = trước mọi test có mục tiêu
    new_tests: int
    killed: int
    denominator: int
    rate: float


class KillReport(_Strict):
    """Bước 5. Mẫu số = W chạy được − "có thể tương đương"; W = lời giải sai của nguồn (biên dịch được) + `wrong/*.py` của Claude trừ `slow`."""

    threshold: float
    max_rounds: int
    w_total: int  # số lời giải thu thập (trước loại biên dịch lỗi)
    w_runnable: int
    compile_failed: list[str]
    not_run: list[str]
    equivalent: list[str]  # "có thể tương đương": giống brute (input nhỏ) và ref_a (input lớn) ở mọi input, qua mọi test VÀ mọi ca gốc đã chuyển, không thiếu bằng chứng nào
    unverified: list[str]  # sống sót nhưng không đủ bằng chứng để gọi là tương đương (input / test không gửi được, không có stress): ở lại mẫu số
    original_killers_unresolved: list[str]  # còn sống dù một ca gốc đã chuyển diệt được nó (hết `max_rounds` trước khi ca đó thành test có mục tiêu giết được nó): báo cáo, ở lại mẫu số
    denominator: int  # w_runnable − len(equivalent)
    killed: int
    survivors: list[str]
    kill_rate_round0: float  # trước mọi test có mục tiêu
    kill_rate: float  # cuối cùng
    rounds: int  # số vòng sinh test có mục tiêu đã chạy
    round_history: list[RoundInfo]
    targeted_tests: list[str]
    n_wrong: int  # mẫu số + số lời giải slow đã bị loại ở large: so với `min_wrong`
    min_wrong: int
    by_origin: dict[str, OriginCount]
    baseline_original: BaselineKill  # public + private
    baseline_generated: BaselineKill  # public + private + generated hợp lệ
    equivalent_killed_by_original: list[str]  # kiểm toán: "tương đương" nhưng test gốc diệt được (test của mình sót)
    slow: list[SlowResult]
    languages: list[str]  # ngôn ngữ còn mở cho bài sau bước này
    languages_dropped: dict[str, str]  # ngôn ngữ bị bỏ → lý do
    excluded_javascript: list[str]  # `wrong/*.js` không `slow`: không tính kill rate (spec 12b ý 3)
    solutions: list[KillSolution]


class TrulyWrong(_Strict):
    """Bằng chứng cho NHÃN `truly_wrong` (chỉ để người duyệt đọc; không loại ai khỏi tỉ lệ)."""

    id: str
    test: str  # test trượt đầu tiên có bằng chứng
    rule: Literal["brute", "corpus-majority"]  # brute ≡ ref_a trên test đó | đa số kho khớp ref_a trên test large đó
    detail: str  # ví dụ "5 of 7 correct solutions agree with ref_a on this test"


class FalseRejectItem(_Strict):
    """Một lời giải đúng của nguồn bị bộ test của mình loại (loại nhầm): MỌI verdict khác `pass` / slow_only đều vào đây."""

    id: str
    tests: list[str]  # các test trượt (tối đa 10)
    failing: int  # tổng số test trượt
    label: Literal["truly_wrong"] | None = None  # nhãn duyệt: có bằng chứng lời giải thật sự sai (test gốc bỏ sót); KHÔNG đổi việc nó tính là loại nhầm
    evidence: TrulyWrong | None = None


class ExclusionEntry(_Strict):
    solution: str  # mã lời giải (file trong lock)
    reason: str
    applied: bool  # False: lời giải không còn trong kho ở bước 6 (bị bước 1 loại hoặc không chạy được)


class FalseRejectReport(_Strict):
    """Bước 6. C = kho lời giải đúng còn lại sau bước 1 (+ `extra_correct/*` khi kho < `min_correct`).
    `false_reject_rate = len(false_reject) / evaluated`, `evaluated = corpus − slow_only − (loại trừ đã duyệt áp dụng)`."""

    corpus: int  # |C| tính vào phép toán
    source: int  # lời giải đúng của nguồn
    extra_correct: int  # số lời giải `extra_correct` đã thêm (nguồn thiếu)
    not_run: list[str]  # lời giải không test nào gửi được: bỏ khỏi |C|
    passed: list[str]
    slow_only: list[str]  # chỉ `timeout`, chỉ ở nhóm large
    false_reject: list[FalseRejectItem]
    truly_wrong: list[str]  # nhãn: mã các lời giải loại nhầm có bằng chứng thật sự sai
    exclusions: list[ExclusionEntry]  # `step6_exclusions` của problem.json (đã duyệt tay)
    evaluated: int
    false_reject_rate: float
    baseline_rejected: int  # baseline (spec 9): số lời giải đúng của nguồn bị TEST GỐC loại (bước 1, mọi lý do)
    baseline_total: int  # tổng kho lời giải đúng của nguồn trước khi lọc
    baseline_rate: float
    baseline_reasons: dict[str, int]
    min_correct: int
    false_reject_max: float
    not_run_tests: int  # tổng (lời giải, test) không gửi được
    extra_stress_inputs: int = 0  # số input stress mỗi lời giải extra_correct đã so với brute


class FairnessItem(_Strict):
    id: str
    language: Literal["python", "javascript"]
    score: int | None
    failing_groups: list[str]


class FairnessReport(_Strict):
    """Đường chấm thi: lời giải đúng chạy qua `/run` CÓ `expected` (nhóm đúng như lưu, `reveal: []`) phải được 100 điểm."""

    items: list[FairnessItem]
    requests: int  # số request cho mỗi lời giải (> 1 khi thân vượt trần body của judge đang chạy)


class JudgeInfo(_Strict):
    version: str
    build_id: str


class DatasetInfo(_Strict):
    name: str
    revision: str
    license: str
    split: str
    file_sha256: Sha256


class StepTiming(_Strict):
    seconds: float
    judge_calls: int


class Report(BaseModel):
    """`report.json`. `status` + `fail_reasons` bắt buộc; mọi khối chỉ có khi bước đó đã chạy (bước hỏng giữa chừng: các khối trước nó vẫn được ghi)."""

    model_config = ConfigDict(extra="allow")

    status: Literal["pass", "fail"]
    fail_reasons: list[str]
    problem_id: str | None = None
    version: int | None = None
    languages: list[str] | None = None  # ngôn ngữ còn mở (meta.languages trừ ngôn ngữ bị bỏ lúc đo giờ / ở bước 5); `build` dùng danh sách này
    languages_dropped: dict[str, str] | None = None  # ngôn ngữ bị bỏ → lý do
    package_files: dict[str, str] | None = None  # sha256 của mọi file của gói đã được kiểm định (problem.json, adapter, refs, gen, checker, wrong, extra_correct, variant, source.lock.json)
    tests_digest: Sha256 | None = None  # sha256 của JSON chuẩn tắc của tests/manifest.json (qua nó ghim hash của từng test); không có khi không ghi test nào. `build` / `approve` kiểm lại
    judge: JudgeInfo | None = None
    dataset: DatasetInfo | None = None
    verified_at: str | None = None  # ISO-8601 UTC
    judge_calls: dict[str, int] | None = None  # run | run_stdin | total
    steps: dict[str, StepTiming] | None = None  # giây chạy và số lần gọi judge theo bước
    wall_seconds: float | None = None
    step1: Step1Report | None = None
    step3: Step3Report | None = None
    timing: TimingReport | None = None
    capacity: CapacityReport | None = None
    stress: StressReport | None = None
    kill: KillReport | None = None
    slow_check: SlowCheckReport | None = None  # thay `kill` khi bước 5 chạy rút gọn (`measure_kill = False`)
    false_reject: FalseRejectReport | None = None
    fairness: FairnessReport | None = None
    tests: dict[str, int] | None = None  # số test cuối cùng theo nhóm
    targeted: int | None = None  # số test có mục tiêu


# ---------------------------------------------------------------- lời giải chạy trong dây chuyền

@dataclass
class Solution:
    id: str
    kind: Literal["fn", "stdin"]
    language: str  # fn: python | javascript; stdin: python3 | cpp17 | java17
    code: str
    origin: Literal["source", "claude"]
    label: str  # "ref_a", "brute", "wrong:off_by_one", "slow", "extra_correct", "variant_check", ...
