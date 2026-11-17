"""Các bước kiểm định của dây chuyền. Task 6: `load_context`, bước 1 (chuyển đề), bước 3 (sinh test), đo giới hạn thời gian. Task 7: cổng kho lời giải đúng và cổng sức
chứa của judge, bước 2/4 (`step24_cross_check`: stress), bước 5 (`step5_kill`: kill rate), bước 6 (`step6_false_reject`), `fn_fairness` (đường chấm thi), trên cùng
`VerifyContext` / `VerifyConfig`.

Mỗi bước trả một khối báo cáo (`bank.schema`); không đạt thì `raise StepFailed(reason)`. `reason` chỉ chứa mã test / mã lời giải / số đếm / thông điệp của
validator (do Claude viết), không có code hay input lớn. Lỗi của JUDGE (HTTP 500, 503 sau khi thử lại, trả lời lạ) và lỗi của adapter KHÔNG bao giờ được ghi thành
"lời giải trượt": chúng thành `StepFailed` (xem `runs.RunError`). Bước đã tính được khối báo cáo rồi mới thấy không đạt thì gắn nó vào `StepFailed.partial` để
`pipeline.verify` vẫn ghi được số liệu.

Cách đếm của bước 5 / 6 (số liệu luận văn, phải kiểm được):
  * Lời giải của kho (nguồn / `wrong/*`) chạy qua `runs.run_solution` và KHÔNG qua `_run`: test quá cỡ (không gửi được) là "chưa chạy" cho lời giải đó, bị loại khỏi
    phép tính diệt / trượt của riêng nó và được đếm; `_run` (ném `StepFailed` khi có test quá cỡ) chỉ dành cho ref_a / ref_b / brute / đo giờ.
  * "Bị diệt" = có một test mà kết quả KHÔNG `ok` (timeout / runtime_error / memory / bad_output) hoặc `ok` nhưng giá trị không qua checker so với `expected`.
"""
import copy
import hashlib
import json
import math
import random
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal, NotRequired, TypedDict

from pydantic import ValidationError

from bank import paths
from bank.package import PackageError, Problem, load_problem
from bank.schema import (
    BaselineKill, CapacityReport, ExclusionEntry, FairnessItem, FairnessReport, FalseRejectItem, FalseRejectReport, KillReport, KillSolution, OriginCount, RoundInfo, SlowCheckReport, SlowResult,
    Solution, SourceLock, Step1Report, Step3Report, StressReport, TimingReport, TrulyWrong,
)
from bank.verify import runs
from bank.verify.runs import BatchLimits, JudgeLike, Outcome, RunStats
from judge.jsonsize import count_json_values
from judge.scoring import group_counts, score as exam_score
from judge.types import check_value, coerce, js_safe, parse_type

MIN_TESTS = {"sample": 2, "basic": 5, "edge": 8, "large": 3}  # số test tối thiểu mỗi nhóm (spec 4.5)
GROUPS = ("sample", "basic", "edge", "large")
ORIGINAL_GROUPS = ("public", "private", "generated")
MAX_TIME_LIMIT_MS = runs.TIME_LIMIT_RANGE_MS[1]  # trần của API
MAX_STDIN_MEMORY_MB = 1024

_TEST_PATH = re.compile(r"tests/(public|private|generated)/([^/]+)\.(in|out)")


class StepFailed(Exception):
    def __init__(self, reason: str, partial: object = None):
        super().__init__(reason)
        self.reason = reason
        self.partial = partial  # khối báo cáo (bank.schema) đã tính được trước khi thấy bước không đạt, hoặc None


class EnvFailure(StepFailed):
    """Lỗi của MÔI TRƯỜNG, không phải kết luận về bài: judge không tới được (503 sau khi thử lại, /version), hoặc gói / dữ liệu nguồn không nạp được (thiếu file, lệch sha256).
    `pipeline.verify` ném nó ra ngoài mà KHÔNG ghi gì (không report.json, không xoá test đã commit); CLI thoát mã 2."""


class Test(TypedDict):
    id: str
    group: str
    inputs: list
    expected: object
    covers: str
    origin: Literal["example", "generator", "targeted"]
    regen: NotRequired[dict]  # chỉ test có mục tiêu sinh từ luồng stress: {"stream": "stress-small" | "stress-large", "index": k}


Test.__test__ = False  # không phải lớp test của pytest


@dataclass
class VerifyConfig:
    """Mọi ngưỡng của dây chuyền. Mặc định đúng spec; chỉ test truyền số nhỏ hơn, CLI không bao giờ hạ ngưỡng (CLI chỉ bật / tắt `measure_kill`)."""

    stress_small: int = 2000
    stress_large: int = 50
    min_wrong: int = 10
    min_correct: int = 5
    kill_threshold: float = 0.95
    max_rounds: int = 3
    false_reject_max: float = 0.01
    stored_max_bytes: int = 65536
    fn_batch: int = runs.FN_BATCH
    stdin_batch: int = runs.STDIN_BATCH
    batch_bytes: int = runs.BATCH_BYTES  # 8 MiB (trần body của judge pipeline) trừ lề
    gen_time_limit_ms: int = 20_000  # hạn khi sinh test / đo giờ (trần của API)
    measure_reps: int = 3
    retry_delays_s: tuple[float, ...] = runs.RETRY_DELAYS_S  # chờ giữa các lần thử lại 503 (test đặt () để khỏi chờ)
    brute_time_limit_ms: int = 10_000  # hạn của brute; quá hạn thì bỏ test / input đó cho brute (có đếm)
    corpus_bad_max: float = 0.10  # cổng kho lời giải đúng: (wrong_answer + bad_output) / tổng > ngưỡng → bài hỏng
    exam_max_tests: int = 300  # judge.api.models.MAX_TESTS: BE gửi cả bộ trong MỘT /run
    exam_max_values: int = 3_000_000  # trần giá trị JSON của Σ expected và của thân request thi
    exam_max_body_bytes: int = 12 * 1024 * 1024  # trần byte của thân request thi
    exam_max_worst_case_ms: int = 90_000  # trần chấm xấu nhất của một lần thi: Σ (time_limit_ms + 100) over mọi test; Inspector chờ 2' sau closed_at (hợp đồng §8.1), chừa 30 s
    measure_kill: bool = True  # False: bước 5 chỉ kiểm `slow` bị loại ở large (`step5_slow_only`), không đo kill rate — người dùng chọn cách B, 17/11/2026


@dataclass
class VerifyContext:
    problem: Problem
    judge: JudgeLike
    data_dir: Path
    lock: SourceLock
    orig_tests: dict[str, list[tuple[str, str]]]  # public | private | generated → (input, output) gốc
    correct: list[Solution]  # kho lời giải đúng của nguồn (bước 1 loại những lời giải trượt test gốc)
    incorrect: list[Solution]
    ref_b: "Solution | None"  # một phần tử của `correct` (nhãn "ref_b"); None nếu nguồn không có C++ đúng
    config: VerifyConfig
    timing: "TimingReport | None" = None  # `measure_time` đặt
    source_time_limit_ms: int = 0  # giới hạn thời gian của bài gốc (meta.json)
    source_memory_mb: int = 0
    valid_orig: dict[str, list[tuple[str, str]]] = field(default_factory=dict)  # như orig_tests nhưng chỉ test hợp lệ (bước 1 đặt)
    stats: RunStats = field(default_factory=RunStats)
    languages: "list[str] | None" = None  # ngôn ngữ còn mở (đo giờ / bước 5 có thể bỏ javascript); None = chưa quyết = meta.languages
    languages_dropped: dict[str, str] = field(default_factory=dict)  # ngôn ngữ bị bỏ → lý do
    step1: "Step1Report | None" = None  # `step1_convert` đặt: bước 6 lấy baseline loại nhầm (test gốc vs kho trước khi lọc) từ đây
    stress_inputs: "tuple[list, list] | None" = None  # (input stress nhỏ, input stress lớn): sinh + kiểm validator MỘT lần, dùng cho đo giờ, bước 2/4, 5
    stress: "StressData | None" = None  # input stress + đáp án tham chiếu: tính MỘT lần mỗi lần verify, dùng chung bước 2/4, 5, 6
    brute_values: dict[str, object] = field(default_factory=dict)  # mã test → giá trị brute (đã ≡ ref_a lúc tính): bằng chứng "brute đồng ý" của bước 6
    brute_skipped: set[str] = field(default_factory=set)  # mã test brute quá hạn

    @property
    def open_languages(self) -> list[str]:
        return list(self.languages if self.languages is not None else self.problem.meta.languages)

    @property
    def stdin_memory_mb(self) -> int:
        """Bộ nhớ cho lời giải stdin: max(bộ nhớ của bài, giới hạn của nguồn), tối đa 1024."""
        return min(MAX_STDIN_MEMORY_MB, max(self.problem.meta.memory_mb, self.source_memory_mb))

    @property
    def limits(self) -> BatchLimits:
        c = self.config
        return BatchLimits(fn_batch=c.fn_batch, stdin_batch=c.stdin_batch, batch_bytes=c.batch_bytes, retry_delays_s=c.retry_delays_s)


# ---------------------------------------------------------------- nạp ngữ cảnh

def _safe_read(work: Path, rel: str, sha: str) -> bytes:
    parts = PurePosixPath(rel).parts
    if not parts or PurePosixPath(rel).is_absolute() or ".." in parts:
        raise StepFailed(f"{rel}: path leaves the work directory (outside)")
    path = work / rel
    try:
        path.resolve().relative_to(work.resolve())
    except ValueError:
        raise StepFailed(f"{rel}: path leaves the work directory (outside)") from None
    if not path.is_file():
        raise StepFailed(f"{rel}: file is missing from the work directory (run extract again)")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise StepFailed(f"{rel}: sha256 does not match source.lock.json (the data changed; run extract again)")
    return data


def _text(data: bytes, rel: str) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise StepFailed(f"{rel}: not valid UTF-8") from None


def load_context(problem_dir: Path, judge: JudgeLike, data_dir: Path, config: "VerifyConfig | None" = None) -> VerifyContext:
    """Dựng `VerifyContext`: nạp gói bài, đọc `source.lock.json`, kiểm sha256 MỌI file nguồn được lock nhắc tới (test, lời giải) trong
    <data_dir>/work/<id>/, rồi dựng test gốc và kho lời giải (`origin="source"`, `kind="stdin"`). Lệch / thiếu file → StepFailed. Gói bài hỏng → PackageError."""
    config = config or VerifyConfig()
    problem_dir = Path(problem_dir)
    problem = load_problem(problem_dir)
    lock_path = problem_dir / "source.lock.json"
    if not lock_path.is_file():
        raise StepFailed("source.lock.json: file not found (run extract first)")
    try:
        lock = SourceLock.model_validate_json(lock_path.read_bytes())
    except ValidationError as e:
        raise StepFailed("source.lock.json: invalid (" + "; ".join(f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors(include_input=False))[:300] + ")") from None
    if lock.problem_id != problem.meta.id:
        raise StepFailed(f"source.lock.json is for {lock.problem_id}, but the package is {problem.meta.id}")
    work = paths.work_dir(data_dir, lock.problem_id)
    if not work.is_dir():
        raise StepFailed(f"work directory for {lock.problem_id} not found (run extract first)")

    pairs: dict[tuple[str, str], dict[str, str]] = {}
    for rel, sha in lock.tests.items():
        m = _TEST_PATH.fullmatch(rel)
        if not m:
            raise StepFailed(f"{rel}: not a test file path (tests/<public|private|generated>/<name>.<in|out>)")
        pairs.setdefault((m.group(1), m.group(2)), {})[m.group(3)] = _text(_safe_read(work, rel, sha), rel)
    orig: dict[str, list[tuple[str, str]]] = {g: [] for g in ORIGINAL_GROUPS}
    for (group, stem), files in sorted(pairs.items()):
        if set(files) != {"in", "out"}:
            raise StepFailed(f"tests/{group}/{stem}: needs both .in and .out")
        orig[group].append((files["in"], files["out"]))

    def build(entries, label: str) -> list[Solution]:
        return [Solution(id=e.file, kind="stdin", language=e.language, code=_text(_safe_read(work, e.file, e.sha256), e.file), origin="source", label=label) for e in entries]

    correct = build(lock.correct, "source_correct")
    incorrect = build(lock.incorrect, "source_incorrect")
    ref_b = None
    if lock.ref_b is not None:
        ref_b = next((s for s in correct if s.id == lock.ref_b), None)
        if ref_b is None:
            raise StepFailed(f"source.lock.json: ref_b {lock.ref_b} is not in the correct list")
        ref_b.label = "ref_b"

    meta_path = work / "meta.json"
    try:
        # khoá có `meta_sha256` (extract ghi từ #29) thì meta.json phải khớp như mọi file nguồn khác; khoá cũ không có thì đọc như trước
        raw = _safe_read(work, "meta.json", lock.meta_sha256) if lock.meta_sha256 else meta_path.read_bytes()
        meta = json.loads(raw.decode("utf-8"))
        time_limit, memory = int(meta.get("time_limit_ms") or 0), int(meta.get("memory_mb") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        raise StepFailed("meta.json: missing or invalid in the work directory (run extract again)") from None
    return VerifyContext(
        problem=problem, judge=judge, data_dir=Path(data_dir), lock=lock, orig_tests=orig, correct=correct, incorrect=incorrect, ref_b=ref_b, config=config,
        source_time_limit_ms=time_limit, source_memory_mb=memory,
    )  # fmt: skip


# ---------------------------------------------------------------- tiện ích dùng chung

def stdin_time_limit_ms(ctx: VerifyContext) -> int:
    """Hạn cho lời giải stdin: max(2000, 2 × giới hạn gốc, giới hạn python của bài) — chưa đo giờ thì bỏ vế cuối — và tối đa 20 000 (trần của API)."""
    python = ctx.timing.time_limit_ms.get("python", 0) if ctx.timing else 0
    return _stdin_limit(ctx.source_time_limit_ms, python)


def _stdin_limit(source_ms: int, python_limit_ms: int) -> int:
    return min(MAX_TIME_LIMIT_MS, max(2000, 2 * source_ms, python_limit_ms))


def _run_each(ctx: VerifyContext, sol: Solution, tests: list[list], time_limit_ms: int, *, expected: "list | None" = None) -> list[Outcome]:
    """`runs.run_solution` với cấu hình của ctx; lỗi judge / adapter → StepFailed. Test quá cỡ trả `Outcome(note="oversized")` (người gọi đếm), không ném."""
    try:
        return runs.run_solution(
            ctx.judge, ctx.problem, sol, tests, time_limit_ms, expected=expected, memory_mb=ctx.stdin_memory_mb if sol.kind == "stdin" else None,
            limits=ctx.limits, stats=ctx.stats,
        )  # fmt: skip
    except runs.RunError as e:
        raise _failure(sol.id, e) from None


def _failure(who: str, e: runs.RunError) -> StepFailed:
    """Judge không tới được sau mọi lần thử lại → `EnvFailure` (môi trường); mọi lỗi chạy khác (HTTP khác 200, adapter hỏng) là lỗi mức bài."""
    return (EnvFailure if isinstance(e, runs.JudgeUnavailableFailure) else StepFailed)(f"{who}: {e}")


def _run(ctx: VerifyContext, sol: Solution, tests: list[list], time_limit_ms: int, *, expected: "list | None" = None, ids: "list[str] | None" = None) -> list[Outcome]:
    """`_run_each` cho ref_a / ref_b / brute / đo giờ: test quá cỡ (không gửi được) → StepFailed nêu mã test: không bao giờ để nó lọt thành "lời giải trả sai"
    (`ids`: mã của từng test, mặc định là chỉ số). Lời giải của kho (bước 5 / 6) dùng `_run_each` và đếm test quá cỡ theo từng lời giải."""
    outs = _run_each(ctx, sol, tests, time_limit_ms, expected=expected)
    for i, o in enumerate(outs):
        if o.note == "oversized":
            raise StepFailed(f"{sol.id}: oversized test {ids[i] if ids else i} cannot be sent to the judge (alone it exceeds a request limit; {ctx.stats.oversized} oversized in this run)")
    return outs


def _run_text(ctx: VerifyContext, sol: Solution, stdins: list[str], time_limit_ms: int, expected: "list[str] | None" = None) -> list[Outcome]:
    try:
        return runs.run_stdin_text(ctx.judge, ctx.problem, sol, stdins, time_limit_ms, expected=expected, memory_mb=ctx.stdin_memory_mb, limits=ctx.limits, stats=ctx.stats)
    except runs.RunError as e:
        raise _failure(sol.id, e) from None


def _fn_solutions(ctx: VerifyContext) -> list[Solution]:
    try:
        return ctx.problem.fn_solutions()  # đọc lại file mỗi lần: thấy bản sửa mới nhất
    except PackageError as e:
        raise StepFailed(str(e)) from None


def _ref_a(ctx: VerifyContext, language: str) -> Solution:
    for s in _fn_solutions(ctx):
        if s.label == "ref_a" and s.language == language:
            return s
    raise StepFailed(f"refs/ref_a.{'py' if language == 'python' else 'js'}: file not found")


def _first_line(msg: object, limit: int = 160) -> str:
    return " ".join(str(msg).split())[:limit]


# ---------------------------------------------------------------- bước 1: chuyển đề

class _Fault(Exception):
    """Một hàm của adapter ném ngoại lệ (hoặc trả hình dạng sai)."""

    def __init__(self, fn: str, kind: str):
        super().__init__(f"{fn}: {kind}")
        self.fn, self.kind = fn, kind


def _adapter(name: str, fn, *args):
    try:
        return fn(*args)
    except Exception as e:
        raise _Fault(name, type(e).__name__) from None


@dataclass
class _Converted:
    group: str
    name: str  # "<nhóm>/<NNN>"
    text_in: str
    text_out: str
    cases: list[list]  # inputs của từng ca
    expected: list  # giá trị trả về của từng ca


_NO_VALUE = object()  # "chưa có giá trị mong đợi" (sinh test: expected lấy sau từ ref_a)


def _case_problem(ctx: VerifyContext, params, ret, inputs: object, expected: object) -> "str | None":
    """Lý do một ca không hợp lệ (sai chữ ký hoặc sai ràng buộc theo validator), hoặc None."""
    sig = ctx.problem.meta.signature
    if not isinstance(inputs, list) or len(inputs) != len(params):
        return f"does not match the signature (expected {len(params)} inputs)"
    for p, t, v in zip(sig.params, params, inputs):
        if not check_value(t, v):
            return f"does not match the signature (input {p.name!r} is not a valid {p.type})"
    if expected is not _NO_VALUE and not check_value(ret, expected):
        return f"does not match the signature (output is not a valid {sig.returns})"
    try:
        ctx.problem.validator.validate(inputs)
    except Exception as e:
        return "rejected by the validator" + (f" ({_first_line(e)})" if isinstance(e, ValueError) and str(e) else f" ({type(e).__name__})")
    return None



def _convert_original(ctx: VerifyContext, group: str, k: int, text_in: str, text_out: str, params, ret) -> "_Converted | str | _Fault":
    """Chuyển một test gốc. Trả `_Converted`, hoặc `str` (lý do ca sai ràng buộc), hoặc `_Fault` (adapter không đọc được)."""
    ad = ctx.problem.adapter
    name = f"{group}/{k:03d}"
    try:
        cases = _adapter("parse_original", ad.parse_original, text_in)
        if not isinstance(cases, list):
            raise _Fault("parse_original", "returned a non-list")
        outs = _adapter("split_original_output", ad.split_original_output, text_out, cases)
        if not isinstance(outs, list) or len(outs) != len(cases):
            raise _Fault("split_original_output", "wrong number of parts")
        expected = [_adapter("from_stdout", ad.from_stdout, o) for o in outs]
    except _Fault as f:
        return f
    for j, (c, e) in enumerate(zip(cases, expected)):
        reason = _case_problem(ctx, params, ret, c, e)
        if reason:
            return f"{name} case {j + 1}: {reason}"
    return _Converted(group, name, text_in, text_out, cases, expected)


def _same_typed(a: object, b: object) -> bool:
    """Bằng nhau VÀ cùng kiểu (1 ≠ 1.0 ≠ True), đệ quy qua list. `judge.checker` `exact` coi 1 == 1.0, nên vòng đi-về cần chặt hơn."""
    if isinstance(a, list) or isinstance(b, list):
        return isinstance(a, list) and isinstance(b, list) and len(a) == len(b) and all(map(_same_typed, a, b))
    return type(a) is type(b) and a == b


def _source_verdict(ctx: VerifyContext, conv: _Converted, ret, stdout: str) -> "str | None":
    """Output đầy đủ của một lời giải nguồn trên một test gốc: None nếu đúng; `bad_output` nếu adapter không tách / đọc được stdout (hoặc giá trị sai kiểu
    trả về); `wrong_answer` nếu có ca sai. LUÔN so từng ca bằng checker của bài (`same(problem, inputs, expected_gốc, got)`), không bao giờ so token: bài `unordered` /
    `float` / `custom` / không phân biệt hoa thường (adapter chuẩn hoá) chấp nhận đáp án khác chữ nhưng đúng nghĩa."""
    ad = ctx.problem.adapter
    try:
        parts = ad.split_original_output(stdout, conv.cases)
        if not isinstance(parts, list) or len(parts) != len(conv.cases):
            return "bad_output"
        values = [ad.from_stdout(p) for p in parts]
    except Exception:
        return "bad_output"
    if not all(check_value(ret, v) for v in values):
        return "bad_output"
    verdicts = runs.same_all(ctx.problem, [(c, e, coerce(ret, v)) for c, e, v in zip(conv.cases, conv.expected, values)])
    return None if all(verdicts) else "wrong_answer"


def _require_all_match(ctx: VerifyContext, label: str, sol: Solution, outs: list[Outcome], flat: "list[tuple[_Converted, int]]", expected: list, how: str) -> None:
    triples = [(flat[i][0].cases[flat[i][1]], expected[i], o.value) for i, o in enumerate(outs) if o.status == "ok"]
    verdict = iter(runs.same_all(ctx.problem, triples))
    bad: Counter = Counter()
    first = None
    for i, o in enumerate(outs):
        kind = "wrong_answer" if (o.status == "ok" and not next(verdict)) else (o.status if o.status != "ok" else None)
        if kind:
            bad[kind] += 1
            first = first or (flat[i][0].name, flat[i][1] + 1)
    if bad:
        detail = ", ".join(f"{k}: {v}" for k, v in sorted(bad.items()))
        raise StepFailed(f"{label} ({sol.id}{how}) differs from the original output on {sum(bad.values())} of {len(outs)} converted cases ({detail}; first: {first[0]} case {first[1]})")


def step1_convert(ctx: VerifyContext) -> Step1Report:
    """Bước 1. Chuyển test gốc qua adapter, kiểm ràng buộc / vòng round-trip, lọc kho lời giải đúng theo output gốc, và buộc `ref_a` (fn) và `ref_b` (stdin
    qua adapter) khớp 100 % các ca đã chuyển. Đặt `ctx.valid_orig` và thu gọn `ctx.correct` (lời giải trượt test public/private gốc bị loại)."""
    problem = ctx.problem
    ad = problem.adapter
    if ctx.ref_b is None:
        raise StepFailed("ref_b: the source has no correct C++ solution to serve as ref_b (source.lock.json: ref_b is null)")
    params = [parse_type(p.type) for p in problem.meta.signature.params]
    ret = parse_type(problem.meta.signature.returns)

    converted: list[_Converted] = []
    valid_orig: dict[str, list[tuple[str, str]]] = {g: [] for g in ORIGINAL_GROUPS}
    invalid = unparsable = 0
    for group in ORIGINAL_GROUPS:
        for k, (text_in, text_out) in enumerate(ctx.orig_tests.get(group, [])):
            res = _convert_original(ctx, group, k, text_in, text_out, params, ret)
            if isinstance(res, _Converted):
                converted.append(res)
                valid_orig[group].append((text_in, text_out))
            elif group == "generated":  # test sinh tự động sai ràng buộc / không đọc được: bỏ và đếm
                if isinstance(res, _Fault):
                    unparsable += 1
                else:
                    invalid += 1
            elif isinstance(res, _Fault):
                raise StepFailed(f"adapter.{res.fn} failed on {group}/{k:03d} ({res.kind})")
            else:
                raise StepFailed(res)
    ctx.valid_orig = valid_orig

    flat = [(c, j) for c in converted for j in range(len(c.cases))]
    if not flat:
        raise StepFailed("no original test case could be converted: the adapter has nothing to be checked against")
    inputs_all = [c.cases[j] for c, j in flat]
    expected_all = [c.expected[j] for c, j in flat]
    for c, j in flat:  # vòng đi-về: parse_original(to_stdin(case)) == [case]
        try:
            back = _adapter("parse_original", ad.parse_original, _adapter("to_stdin", ad.to_stdin, c.cases[j]))
        except _Fault as f:
            raise StepFailed(f"adapter.{f.fn} failed in the round-trip check on {c.name} case {j + 1} ({f.kind})") from None
        if not _same_typed(back, [c.cases[j]]):
            raise StepFailed(f"adapter round-trip mismatch on {c.name} case {j + 1}: parse_original(to_stdin(case)) != [case]")

    # lời giải đúng của nguồn trên input gốc nguyên khối (public + private)
    scored = [c for c in converted if c.group in ("public", "private")]
    bad: dict[str, str] = {}
    not_run: list[str] = []
    if scored:
        stdins = [c.text_in for c in scored]
        wants = [c.text_out for c in scored]
        limit = stdin_time_limit_ms(ctx)
        for sol in ctx.correct:
            outs = _run_text(ctx, sol, stdins, limit, wants)
            checked = 0
            for c, o in zip(scored, outs):
                if o.note == "oversized":  # #31 / #32: mã > 256 KiB hoặc test quá cỡ một request: KHÔNG gửi được → chưa chạy, không phải bad_output
                    continue
                checked += 1
                reason = o.status if o.status != "ok" else _source_verdict(ctx, c, ret, o.value)
                if reason:  # trạng thái của judge (timeout / runtime_error / memory) hoặc kết luận so từng ca (wrong_answer / bad_output: adapter không đọc được stdout)
                    bad[sol.id] = reason
                    break
            if not checked:
                not_run.append(sol.id)
        if ctx.ref_b.id in bad:
            raise StepFailed(f"ref_b ({ctx.ref_b.id}) fails the original tests ({bad[ctx.ref_b.id]})")
    total_correct = len(ctx.correct)
    ctx.correct = [s for s in ctx.correct if s.id not in bad]

    # ref_a (fn) và ref_b (stdin qua adapter) khớp 100 % các ca đã chuyển
    ref_a = _ref_a(ctx, "python")
    names = [f"{c.name} case {j + 1}" for c, j in flat]
    outs_a = _run(ctx, ref_a, inputs_all, ctx.config.gen_time_limit_ms, expected=expected_all, ids=names)
    _require_all_match(ctx, "ref_a", ref_a, outs_a, flat, expected_all, "")
    outs_b = _run(ctx, ctx.ref_b, inputs_all, stdin_time_limit_ms(ctx), expected=expected_all, ids=names)
    _require_all_match(ctx, "ref_b", ctx.ref_b, outs_b, flat, expected_all, ", stdin via the adapter")

    reasons = Counter(bad.values())
    ctx.step1 = report = Step1Report(
        tests={g: len(ctx.orig_tests.get(g, [])) for g in ORIGINAL_GROUPS},
        cases={g: sum(len(c.cases) for c in converted if c.group == g) for g in ORIGINAL_GROUPS},
        generated_invalid=invalid, generated_unparsable=unparsable,
        roundtrip_cases=len(flat), ref_a_cases=len(flat), ref_b_cases=len(flat),
        source_correct_total=total_correct, source_correct_kept=len(ctx.correct), source_correct_bad=len(bad),
        source_correct_bad_ids=list(bad), source_correct_bad_reasons=dict(sorted(reasons.items())), oversized_tests=ctx.stats.oversized,
        source_correct_not_run=len(not_run), source_correct_not_run_ids=not_run,
    )  # fmt: skip
    return report


# ---------------------------------------------------------------- bước 3: sinh test

def _test_bytes(t: Test) -> int:
    return len(json.dumps(t, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def step3_generate(ctx: VerifyContext) -> "tuple[list[Test], Step3Report]":
    """Bước 3. `sample` = các ví dụ của đề; `basic|edge|large` do `generator.generate(group, Random(f"{id}:{version}:{group}"))` (tất định). Validator kiểm MỌI input;
    `expected` = ref_a (hạn `gen_time_limit_ms`); ref_a phải được checker của chính bài chấp nhận; đủ số test tối thiểu mỗi nhóm."""
    problem, meta = ctx.problem, ctx.problem.meta
    params = [parse_type(p.type) for p in meta.signature.params]
    ret = parse_type(meta.signature.returns)
    tests: list[Test] = []

    def add(group: str, n: int, inputs: object, covers: str, origin: str, expected: object = None) -> None:
        tid = f"{group}/{n:03d}"
        reason = _case_problem(ctx, params, ret, inputs, _NO_VALUE)
        if reason:
            raise StepFailed(f"{tid}: generated input {reason}")
        tests.append(Test(id=tid, group=group, inputs=inputs, expected=expected, covers=covers, origin=origin))  # type: ignore[typeddict-item]

    for n, ex in enumerate(meta.examples, 1):
        add("sample", n, copy.deepcopy(ex.inputs), f"example:{n}", "example", copy.deepcopy(ex.output))
    for group in ("basic", "edge", "large"):
        rng = random.Random(f"{meta.id}:{meta.version}:{group}")
        try:
            items = problem.generator.generate(group, rng)
        except Exception as e:
            raise StepFailed(f"generator.generate({group!r}) raised {type(e).__name__}") from None
        if not isinstance(items, list):
            raise StepFailed(f"generator.generate({group!r}) must return a list")
        for n, item in enumerate(items, 1):
            tid = f"{group}/{n:03d}"
            if not isinstance(item, dict) or not isinstance(item.get("inputs"), list):
                raise StepFailed(f"{tid}: a generator item must be a dict with an 'inputs' list")
            covers = item.get("covers", "")
            if not isinstance(covers, str):
                raise StepFailed(f"{tid}: 'covers' must be a string")
            if group == "edge" and not covers.strip():
                raise StepFailed(f"{tid}: edge tests need a non-empty 'covers'")
            add(group, n, item["inputs"], covers, "generator")
    counts = Counter(t["group"] for t in tests)
    for group in GROUPS:
        if counts[group] < MIN_TESTS[group]:
            raise StepFailed(f"group {group} has {counts[group]} tests, needs at least {MIN_TESTS[group]}")

    ref_a = _ref_a(ctx, "python")
    outs = _run(ctx, ref_a, [t["inputs"] for t in tests], ctx.config.gen_time_limit_ms, ids=[t["id"] for t in tests])
    failed = Counter(o.status for o in outs if o.status != "ok")
    if failed:
        status, n_bad = failed.most_common(1)[0]
        first = next(t["id"] for t, o in zip(tests, outs) if o.status == status)
        raise StepFailed(f"ref_a ({ref_a.id}) {status} on {n_bad} of {len(tests)} tests (first: {first})")
    for t, o in zip(tests, outs):
        if t["origin"] == "example":
            if not runs.same(problem, t["inputs"], t["expected"], o.value):
                raise StepFailed(f"{t['id']}: ref_a's answer differs from the example output of the statement (checker: {meta.checker.type})")
        else:
            t["expected"] = o.value
    own = [t["id"] for t in tests if t["origin"] != "example"]
    verdicts = runs.same_all(problem, [(t["inputs"], t["expected"], t["expected"]) for t in tests if t["origin"] != "example"])
    rejected = [tid for tid, ok in zip(own, verdicts) if not ok]
    if rejected:
        raise StepFailed(f"the checker ({meta.checker.type}) rejects ref_a's own answer on {len(rejected)} tests (first: {rejected[0]})")

    sizes = [_test_bytes(t) for t in tests]
    return tests, Step3Report(counts={g: counts[g] for g in GROUPS}, total_bytes=sum(sizes), largest_test_bytes=max(sizes), ref_a_max_ms=max(o.time_ms for o in outs))


# ---------------------------------------------------------------- đo giới hạn thời gian

def js_unsafe_reason(tests: "list[Test]", stress_small: "list | tuple" = (), stress_large: "list | tuple" = ()) -> "str | None":
    """Lý do (một dòng, có mã test / input) JavaScript không chấm được bộ này, hoặc None: một số nguyên ngoài ±(2^53 − 1) trong `inputs` / `expected` của test hoặc trong input stress.
    Judge từ chối MỌI request JavaScript chứa số đó (422 `unsafe_integer`), kể cả request chỉ có một test như vậy giữa các test khác, và `JudgeFailure` ở bước 5 sẽ làm hỏng cả bài
    (bài vẫn mở được cho Python). Nên kiểm TRƯỚC mọi lần chạy JavaScript (đo giờ, bước 5, fairness) và bỏ javascript kèm lý do này."""
    what = "JavaScript cannot represent it (the judge answers 422 unsafe_integer)"
    for t in tests:
        if not js_safe(t["inputs"]):
            return f"test {t['id']} has an integer beyond ±(2^53 − 1) in its inputs: {what}"
        if not js_safe(t["expected"]):
            return f"test {t['id']} has an integer beyond ±(2^53 − 1) in its expected output: {what}"
    for kind, inputs in (("small", stress_small), ("large", stress_large)):
        for k, case in enumerate(inputs):
            if not js_safe(case):
                return f"{_stress_name(kind, k)} has an integer beyond ±(2^53 − 1): {what}"
    return None


def ref_and_limit(slowest: float) -> "tuple[int, int]":
    """(`ref_time_ms`, `time_limit_ms`) từ thời gian của test chậm nhất (trung vị mỗi test qua các lần đo, rồi max): `(ceil(slowest), max(1000, ceil(3 × slowest)))`.
    MỘT chỗ định nghĩa công thức: `measure_time` (máy kiểm định) và `bank.calibrate` (máy chấm) cùng dùng. Không kẹp: người gọi tự so với `MAX_TIME_LIMIT_MS`."""
    return math.ceil(slowest), max(1000, math.ceil(3 * slowest))


def measure_time(ctx: VerifyContext, tests: "list[Test]") -> TimingReport:
    """Đo `ref_a.py` (và `ref_a.js` nếu `javascript` ∈ languages) trên nhóm `large` CỘNG mọi input `stress_large` (siêu tập: test có mục tiêu sinh từ input stress lớn vào nhóm
    large nên giới hạn phải đúng cho chúng): `measure_reps` lần mỗi input, trung vị mỗi input rồi max → `ref_time_ms[lang]`; `time_limit_ms[lang] = max(1000, ceil(3 × ref))`;
    `stdin_time_limit_ms = max(2000, 2 × giới hạn gốc, time_limit_ms["python"])`.

    Chạy TUẦN TỰ, không có việc nào khác của dây chuyền chạy song song (đo giờ cần judge rảnh), với hạn dư dả `gen_time_limit_ms`. Đặt `ctx.timing`, `ctx.languages`.
    Python hỏng (ref_a sai / quá hạn / giới hạn > 20 000 ms) → StepFailed. JavaScript hỏng (thiếu / sai ref_a.js, giới hạn > 20 000 ms) KHÔNG làm hỏng bài: bỏ `javascript` khỏi
    `ctx.languages` và ghi lý do vào `ctx.languages_dropped`. Có số nguyên ngoài ±(2^53 − 1) ở BẤT KỲ test / input stress nào (không chỉ large) thì cũng bỏ javascript (`js_unsafe_reason`), không chạy ref_a.js."""
    large = [t for t in tests if t["group"] == "large"]
    if not large:
        raise StepFailed("no large tests to measure the reference time on")
    stress_small, stress_large = _gen_stress_inputs(ctx)
    languages = ["python"] + (["javascript"] if "javascript" in ctx.problem.meta.languages else [])
    unsafe = js_unsafe_reason(tests, stress_small, stress_large) if "javascript" in languages else None  # M3: kiểm MỌI test và input stress, không chỉ large
    reps = max(1, ctx.config.measure_reps)
    inputs = [t["inputs"] for t in large] + stress_large
    names = [t["id"] for t in large] + [_stress_name("large", k) for k in range(len(stress_large))]
    sizing = [t["expected"] for t in large] + stress_large  # cỡ output ước: expected của test; input stress chưa có đáp án nên ước theo cỡ input
    ref_ms: dict[str, int] = {}
    limit_ms: dict[str, int] = {}

    def measure(language: str) -> "tuple[int, int]":
        sol = _ref_a(ctx, language)
        samples: list[list[int]] = [[] for _ in inputs]
        for _ in range(reps):
            outs = _run(ctx, sol, inputs, ctx.config.gen_time_limit_ms, expected=sizing, ids=names)
            for k, (name, o) in enumerate(zip(names, outs)):
                if o.status != "ok":
                    raise StepFailed(f"ref_a ({sol.id}) {o.status} on {name} while measuring the time")
                samples[k].append(o.time_ms)
            verdicts = runs.same_all(ctx.problem, [(t["inputs"], t["expected"], o.value) for t, o in zip(large, outs)])
            wrong = [t["id"] for t, ok in zip(large, verdicts) if not ok]
            if wrong:
                raise StepFailed(f"ref_a ({sol.id}) gives a wrong answer on {wrong[0]} ({len(wrong)} large tests) while measuring the time")
        slowest = max(statistics.median(s) for s in samples)  # trung vị mỗi input rồi max qua input
        ref, limit = ref_and_limit(slowest)
        if limit > MAX_TIME_LIMIT_MS:  # không bao giờ kẹp âm thầm: giới hạn thật sẽ ngắn hơn công thức → loại nhầm lời giải đúng
            raise StepFailed(
                f"time limit vượt 20 000 ms: the {language} reference needs {ref} ms on large, so the limit would be {limit} ms "
                "(API maximum 20 000 ms); make the large tests smaller or the reference faster"
            )
        return ref, limit

    kept = list(ctx.problem.meta.languages)
    for language in languages:
        if language == "javascript" and unsafe:
            kept.remove(language)
            ctx.languages_dropped[language] = unsafe
            continue
        try:
            ref_ms[language], limit_ms[language] = measure(language)
        except EnvFailure:
            raise
        except StepFailed as e:
            if language == "python":
                raise
            kept.remove(language)
            ctx.languages_dropped[language] = e.reason
    report = TimingReport(
        ref_time_ms=ref_ms, time_limit_ms=limit_ms, stdin_time_limit_ms=_stdin_limit(ctx.source_time_limit_ms, limit_ms["python"]),
        source_time_limit_ms=ctx.source_time_limit_ms, reps=reps, large_tests=len(large), stress_large_inputs=len(stress_large),
    )  # fmt: skip
    ctx.timing = report
    ctx.languages = kept
    return report


# ---------------------------------------------------------------- cổng: kho lời giải đúng của bước 1 và sức chứa của judge

def gate_corpus(ctx: VerifyContext, step1: Step1Report) -> None:
    """Cổng sau bước 1: kho lời giải đúng của nguồn mà trượt test GỐC theo `wrong_answer` / `bad_output` quá `corpus_bad_max` (10 %) là dấu hiệu nhãn sai hoặc adapter /
    checker sai (ví dụ bài nhiều đáp án chấm `exact`), hoặc không ca public / private nào được kiểm → bài hỏng. `timeout` / `runtime_error` / `memory` KHÔNG tính."""
    label = "kho lời giải đúng nghi sai nhãn hoặc adapter/checker sai"
    if step1.cases.get("public", 0) + step1.cases.get("private", 0) == 0:
        raise StepFailed(f"{label}: no public/private test case was checked, so no source-correct solution was ever compared with an original output")
    total = step1.source_correct_total - step1.source_correct_not_run  # lời giải chưa chạy (quá cỡ) không có phán quyết nên không vào mẫu số
    bad = step1.source_correct_bad_reasons.get("wrong_answer", 0) + step1.source_correct_bad_reasons.get("bad_output", 0)
    if total and bad / total > ctx.config.corpus_bad_max:
        raise StepFailed(
            f"{label}: {bad} of {total} source-correct solutions give wrong_answer / bad_output on the original public/private tests "
            f"({bad / total:.0%} > {ctx.config.corpus_bad_max:.0%})"
        )  # fmt: skip


def _json(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))  # như JudgeClient._call


def _nbytes(text: str) -> int:
    return len(text.encode("utf-8", "surrogatepass"))


def _exam_test(t: Test) -> dict:
    return {"id": t["id"], "group": t["group"], "inputs": t["inputs"], "expected": t["expected"]}


def _exam_frame(ctx: VerifyContext, code: str, language: str, time_limit_ms: int) -> dict:
    """Khung request THI (`/run` có `expected`, `reveal: []`): đúng hình dạng BE sẽ gửi, chưa có test."""
    problem = ctx.problem
    return {
        "language": language, "code": code, "signature": problem.meta.signature.model_dump(), "tests": [],
        "checker": problem.checker_spec().model_dump(mode="json", exclude_none=True),
        "time_limit_ms": time_limit_ms, "memory_mb": problem.meta.memory_mb, "reveal": [],
    }  # fmt: skip


EXAM_TEST_OVERHEAD_MS = 100  # cộng thêm mỗi test khi tính chấm xấu nhất (khởi động process, so đáp án)


def capacity_check(ctx: VerifyContext, tests: "list[Test]") -> CapacityReport:
    """Bộ test ĐẦY ĐỦ (mọi nhóm, kể cả test có mục tiêu) phải gửi được trong MỘT `/run` của BE: số test <= 300, Σ `count_json_values(json.dumps(expected))` <= 3 000 000,
    và thân request thi (mã giữ chỗ 64 KiB — mã lớn nhất API nhận — + mọi test kèm expected) <= 12 MiB và <= 3 000 000 giá trị JSON. Thân đo bằng `json.dumps` MẶC ĐỊNH
    (ensure_ascii, dấu phân cách mặc định) như BE Python gửi: chữ không ASCII thành `\\uXXXX` (6 byte), dấu cách thừa cũng là byte. Không thì "test large quá lớn cho judge".

    Thêm (I3): chấm xấu nhất của MỘT lần thi, `exam_worst_case_ms[ngôn ngữ] = Σ over mọi test (time_limit_ms[ngôn ngữ] + 100)` cho mỗi ngôn ngữ còn mở, phải <= `exam_max_worst_case_ms`
    (90 000 ms; Inspector chờ 2' sau closed_at, hợp đồng §8.1): lời giải chậm hết giờ ở MỌI test cũng phải chấm xong trong hạn đó. Chưa đo giờ (lần kiểm ngay sau bước 3) thì dùng
    cận dưới 1000 ms (giới hạn thật >= 1000) nên bộ test quá nhiều hỏng sớm; lần kiểm cuối (sau bước 5) dùng giới hạn đã đo."""
    cfg = ctx.config
    expected_values = sum(count_json_values(json.dumps(t["expected"])) for t in tests)
    limit = ctx.timing.time_limit_ms.get("python", 1000) if ctx.timing else 1000
    frame = _exam_frame(ctx, "x" * runs.MAX_FN_CODE_BYTES, "python", limit)
    frame["tests"] = [_exam_test(t) for t in tests]
    body = json.dumps(frame)  # mặc định, như BE
    nbytes, nvalues = _nbytes(body), count_json_values(body)
    measured = ctx.timing.time_limit_ms if ctx.timing else {}
    worst = {lang: len(tests) * (measured.get(lang, 1000) + EXAM_TEST_OVERHEAD_MS) for lang in ctx.open_languages}
    report = CapacityReport(
        tests=len(tests), expected_values=expected_values, body_bytes=nbytes, body_values=nvalues, max_tests=cfg.exam_max_tests,
        max_expected_values=cfg.exam_max_values, max_body_bytes=cfg.exam_max_body_bytes, max_body_values=cfg.exam_max_values,
        exam_worst_case_ms=worst, max_exam_worst_case_ms=cfg.exam_max_worst_case_ms,
    )  # fmt: skip
    problems = []
    if len(tests) > cfg.exam_max_tests:
        problems.append(f"{len(tests)} tests (a single /run takes at most {cfg.exam_max_tests})")
    if expected_values > cfg.exam_max_values:
        problems.append(f"the expected outputs hold {expected_values} JSON values (limit {cfg.exam_max_values})")
    if nbytes > cfg.exam_max_body_bytes:
        problems.append(f"the exam request body is {nbytes} bytes (limit {cfg.exam_max_body_bytes})")
    if nvalues > cfg.exam_max_values:
        problems.append(f"the exam request body holds {nvalues} JSON values (limit {cfg.exam_max_values})")
    reasons = ["test large quá lớn cho judge: " + "; ".join(problems)] if problems else []
    over = [
        f"{lang} {ms} ms = {len(tests)} tests x ({measured.get(lang, 1000)} + {EXAM_TEST_OVERHEAD_MS}) ms"
        for lang, ms in worst.items() if ms > cfg.exam_max_worst_case_ms
    ]  # fmt: skip
    if over:
        floor = "" if ctx.timing else " (even at the minimum time limit 1000 ms)"
        reasons.append(f"chấm xấu nhất vượt 90 s (Inspector chờ 2'){floor}: " + "; ".join(over) + f" (limit {cfg.exam_max_worst_case_ms} ms): fewer or smaller tests, or a faster reference")
    if reasons:
        raise StepFailed(". ".join(reasons), partial=report)
    return report


# ---------------------------------------------------------------- phán quyết từng (lời giải, test), dữ liệu stress dùng chung

def _verdicts(ctx: VerifyContext, inputs: list, expected: list, outs: "list[Outcome]") -> list[str]:
    """Phán quyết của từng test: `pass` | `not_run` (quá cỡ, không gửi được) | `compile_error` | `wrong_answer` | `timeout` | `runtime_error` | `memory` | `bad_output`.
    `ok` chỉ khi giá trị qua checker của bài so với `expected` (custom: `check(inputs, expected, got)`)."""
    at = [i for i, o in enumerate(outs) if o.status == "ok" and not o.note]
    flags = iter(runs.same_all(ctx.problem, [(inputs[i], expected[i], outs[i].value) for i in at]))
    verdicts: list[str] = []
    for o in outs:
        if o.note == "oversized":
            verdicts.append("not_run")
        elif o.note == "compile_error":
            verdicts.append("compile_error")
        elif o.status == "ok":
            verdicts.append("pass" if next(flags) else "wrong_answer")
        else:
            verdicts.append(o.status)
    return verdicts


def _verdicts_on(ctx: VerifyContext, sol: Solution, inputs: list, expected: list, time_limit_ms: int) -> list[str]:
    return _verdicts(ctx, inputs, expected, _run_each(ctx, sol, inputs, time_limit_ms, expected=expected))


def _need_timing(ctx: VerifyContext) -> TimingReport:
    if ctx.timing is None:
        raise StepFailed("time limits were not measured yet (measure_time must run before this step)")
    return ctx.timing


def _time_limit(ctx: VerifyContext, sol: Solution) -> int:
    """Giới hạn thời gian cho một lời giải của kho: stdin → `stdin_time_limit_ms`; fn → `time_limit_ms[ngôn ngữ]` (cả hai từ TimingReport)."""
    timing = _need_timing(ctx)
    if sol.kind == "stdin":
        return timing.stdin_time_limit_ms
    try:
        return timing.time_limit_ms[sol.language]
    except KeyError:
        raise StepFailed(f"{sol.id}: no measured time limit for {sol.language}") from None


def _key(inputs: object) -> str:
    return json.dumps(inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass
class StressData:
    """Input stress (sinh MỘT lần, seed `<id>:stress-small` / `<id>:stress-large`) và đáp án tham chiếu của chúng."""

    small: list[list]
    small_ref_a: list
    small_truth: list  # giá trị brute nếu brute chạy xong ở input đó, không thì ref_a (đã ≡ ref_b khi step24 chạy)
    small_brute_ran: list[bool]
    large: list[list]
    large_ref_a: list

    @property
    def small_brute_skipped(self) -> int:
        return self.small_brute_ran.count(False)


def _stress_name(kind: str, k: int) -> str:
    return f"stress-{kind}/{k + 1:04d}"


def _brute(ctx: VerifyContext) -> Solution:
    for s in _fn_solutions(ctx):
        if s.label == "brute" and s.language == "python":
            return s
    raise StepFailed("refs/brute.py: file not found")


def _differs(ctx: VerifyContext, inputs: list, expected: list, outs: "list[Outcome]") -> "list[tuple[int, str]]":
    return [(i, v) for i, v in enumerate(_verdicts(ctx, inputs, expected, outs)) if v != "pass"]


def _diff_reason(who: str, sol: Solution, against: str, names: list[str], bad: "list[tuple[int, str]]", total: int, unit: str) -> str:
    kinds = ", ".join(f"{k}: {n}" for k, n in sorted(Counter(v for _, v in bad).items()))
    first = ", ".join(names[i] for i, _ in bad[:5])
    return f"{who} ({sol.id}) differs from {against} on {len(bad)} of {total} {unit} ({kinds}; first: {first})"


def _ok_values(ctx: VerifyContext, sol: Solution, who: str, inputs: list, names: list[str], time_limit_ms: int) -> list:
    outs = _run(ctx, sol, inputs, time_limit_ms, ids=names)
    bad = [i for i, o in enumerate(outs) if o.status != "ok"]
    if bad:
        raise StepFailed(f"{who} ({sol.id}) {outs[bad[0]].status} on {len(bad)} of {len(inputs)} inputs (first: {names[bad[0]]})")
    return [o.value for o in outs]


BRUTE_SKIP_ON_TESTS = ("timeout", "memory")  # brute vượt tài nguyên trên một test lưu: bỏ test đó cho brute (đếm), không làm hỏng bài


def _brute_on_tests(ctx: VerifyContext, tests: "list[Test]") -> "tuple[int, int]":
    """brute trên test nhóm sample|basic|edge (bỏ test có mục tiêu: input của chúng thường lớn, brute có bằng chứng riêng từ stress). Quá `brute_time_limit_ms` hoặc hết bộ nhớ
    (brute liệt kê thẳng theo định nghĩa: test lớn vượt sức nó là bình thường) thì bỏ test đó cho brute (đếm); input stress nhỏ vẫn bắt buộc chạy xong. Điền `ctx.brute_values` / `ctx.brute_skipped` (idempotent). Trả (số test brute ≡ ref_a, số test bị bỏ). brute lệch ref_a → StepFailed."""
    todo = [t for t in tests if t["group"] in ("sample", "basic", "edge") and t["origin"] != "targeted" and t["id"] not in ctx.brute_values and t["id"] not in ctx.brute_skipped]
    if todo:
        brute = _brute(ctx)
        inputs, expected, names = [t["inputs"] for t in todo], [t["expected"] for t in todo], [t["id"] for t in todo]
        outs = _run(ctx, brute, inputs, ctx.config.brute_time_limit_ms, expected=expected, ids=names)
        ran = [(i, o) for i, o in enumerate(outs) if o.status not in BRUTE_SKIP_ON_TESTS]
        for i, o in enumerate(outs):
            if o.status in BRUTE_SKIP_ON_TESTS:
                ctx.brute_skipped.add(names[i])
        hard = [(i, o.status) for i, o in ran if o.status != "ok"]
        if hard:
            raise StepFailed(f"brute ({brute.id}) {hard[0][1]} on {len(hard)} of {len(todo)} tests (first: {names[hard[0][0]]})")
        bad = _differs(ctx, [inputs[i] for i, _ in ran], [expected[i] for i, _ in ran], [o for _, o in ran])
        if bad:
            raise StepFailed(_diff_reason("brute", brute, "ref_a", [names[i] for i, _ in ran], bad, len(ran), "tests"))
        for i, o in ran:
            ctx.brute_values[names[i]] = o.value
    ids = {t["id"] for t in tests}
    return len(ids & ctx.brute_values.keys()), len(ids & ctx.brute_skipped)


def _gen_stress_inputs(ctx: VerifyContext) -> "tuple[list, list]":
    """Sinh `stress_small` input nhỏ (seed `<id>:stress-small`, MỘT rng cho mọi lần gọi) và `stress_large` input lớn (`<id>:stress-large`); validator + chữ ký trên MỌI input.
    Cache trong `ctx.stress_inputs` (đo giờ, bước 2/4 và bước 5 dùng chung)."""
    if ctx.stress_inputs is not None:
        return ctx.stress_inputs
    cfg, problem = ctx.config, ctx.problem
    pid = problem.meta.id
    params = [parse_type(p.type) for p in problem.meta.signature.params]
    ret = parse_type(problem.meta.signature.returns)

    def generate(kind: str, count: int) -> list[list]:
        rng = random.Random(f"{pid}:stress-{kind}")
        make = getattr(problem.generator, f"stress_{kind}")
        out = []
        for k in range(count):
            try:
                inputs = make(rng)
            except Exception as e:
                raise StepFailed(f"generator.stress_{kind}() raised {type(e).__name__} at input {k + 1}") from None
            reason = _case_problem(ctx, params, ret, inputs, _NO_VALUE)
            if reason:
                raise StepFailed(f"{_stress_name(kind, k)}: stress input {reason}")
            out.append(inputs)
        return out

    ctx.stress_inputs = (generate("small", cfg.stress_small), generate("large", cfg.stress_large))
    return ctx.stress_inputs


def _ensure_stress(ctx: VerifyContext) -> StressData:
    """Sinh (xem `_gen_stress_inputs`), chạy ref_a (nhỏ + lớn) và brute (nhỏ), kiểm brute ≡ ref_a trên input nhỏ; lưu `ctx.stress` để bước 2/4, 5, 6 dùng lại.
    brute quá hạn ở BẤT KỲ input stress nhỏ nào → StepFailed ("stress_small phải đủ nhỏ cho brute"): bỏ input đó thì chân lý chỉ còn ref_a, không còn là bằng chứng độc lập."""
    if ctx.stress is not None:
        return ctx.stress
    cfg, problem = ctx.config, ctx.problem
    small, large = _gen_stress_inputs(ctx)
    small_names = [_stress_name("small", k) for k in range(len(small))]
    large_names = [_stress_name("large", k) for k in range(len(large))]
    ref_a = _ref_a(ctx, "python")
    small_a = _ok_values(ctx, ref_a, "ref_a", small, small_names, cfg.gen_time_limit_ms) if small else []
    large_a = _ok_values(ctx, ref_a, "ref_a", large, large_names, cfg.gen_time_limit_ms) if large else []

    truth, ran = list(small_a), [True] * len(small)
    if small:
        brute = _brute(ctx)
        outs = _run(ctx, brute, small, cfg.brute_time_limit_ms, expected=small_a, ids=small_names)
        slow = [i for i, o in enumerate(outs) if o.status == "timeout"]
        if slow:
            raise StepFailed(
                f"stress_small phải đủ nhỏ cho brute: brute ({brute.id}) timed out on {len(slow)} of {len(small)} stress inputs (first: {small_names[slow[0]]}); "
                f"make the stress_small inputs smaller (limit {cfg.brute_time_limit_ms} ms)"
            )  # fmt: skip
        hard = [i for i, o in enumerate(outs) if o.status != "ok"]
        if hard:
            raise StepFailed(f"brute ({brute.id}) {outs[hard[0]].status} on {len(hard)} of {len(small)} stress inputs (first: {small_names[hard[0]]})")
        bad = _differs(ctx, small, small_a, outs)
        if bad:
            raise StepFailed(_diff_reason("brute", brute, "ref_a", small_names, bad, len(small), "stress inputs"))
        truth = [o.value for o in outs]
    ctx.stress = StressData(small=small, small_ref_a=small_a, small_truth=truth, small_brute_ran=ran, large=large, large_ref_a=large_a)
    return ctx.stress


# ---------------------------------------------------------------- bước 2 + 4: so chéo và stress

def step24_cross_check(ctx: VerifyContext, tests: "list[Test]") -> StressReport:
    """Bước 2 + 4. (1) Mọi test: ref_b (stdin qua adapter) ≡ ref_a (`expected`). (2) Test sample|basic|edge: brute ≡ ref_a (brute quá hạn: bỏ test đó, đếm). (3) `stress_small` input nhỏ
    (`generator.stress_small(Random(f"{id}:stress-small"))`, validator mọi input): ref_a, ref_b, brute không lệch. (4) `stress_large` input lớn: ref_a ≡ ref_b. Lệch → StepFailed
    kèm mã test / mã input. Đặt `ctx.stress` và `ctx.brute_values` cho bước 5 / 6."""
    cfg = ctx.config
    if ctx.ref_b is None:
        raise StepFailed("ref_b: the source has no correct C++ solution to serve as ref_b (source.lock.json: ref_b is null)")
    limit = stdin_time_limit_ms(ctx)
    inputs, expected, names = [t["inputs"] for t in tests], [t["expected"] for t in tests], [t["id"] for t in tests]
    outs = _run(ctx, ctx.ref_b, inputs, limit, expected=expected, ids=names)
    bad = _differs(ctx, inputs, expected, outs)
    if bad:
        raise StepFailed(_diff_reason("ref_b", ctx.ref_b, "ref_a", names, bad, len(tests), "tests"))
    brute_tests, brute_skipped = _brute_on_tests(ctx, tests)
    sd = _ensure_stress(ctx)
    for kind, stress_inputs, ref_values in (("small", sd.small, sd.small_ref_a), ("large", sd.large, sd.large_ref_a)):
        if not stress_inputs:
            continue
        stress_names = [_stress_name(kind, k) for k in range(len(stress_inputs))]
        outs = _run(ctx, ctx.ref_b, stress_inputs, limit, expected=ref_values, ids=stress_names)
        bad = _differs(ctx, stress_inputs, ref_values, outs)
        if bad:
            raise StepFailed(_diff_reason("ref_b", ctx.ref_b, "ref_a", stress_names, bad, len(stress_inputs), "stress inputs"))
    pid = ctx.problem.meta.id
    return StressReport(
        tests_cross_checked=len(tests), brute_tests=brute_tests, brute_tests_skipped=brute_skipped, stress_small=len(sd.small),
        stress_small_brute_skipped=sd.small_brute_skipped, stress_large=len(sd.large),
        seeds={"small": f"{pid}:stress-small", "large": f"{pid}:stress-large"}, mismatches=0,
    )  # fmt: skip


# ---------------------------------------------------------------- bước 5: kill rate

TARGETS_PER_ROUND = 3  # tối đa 3 input phân biệt cho mỗi lời giải sống sót mỗi vòng
KIND_ORDER = {"small": 0, "orig": 1, "large": 2}  # cùng cỡ thì ưu tiên input stress nhỏ, rồi ca gốc, rồi input stress lớn


@dataclass
class _Cand:
    """Một lời giải của W và trạng thái của nó trong bước 5."""

    sol: Solution
    origin: str  # source | claude
    state: str = "alive"  # alive | killed | compile_failed | not_run
    round: "int | None" = None
    test: "str | None" = None
    status: "str | None" = None
    not_run_tests: int = 0
    stress_compared: int = 0
    stress_not_run: int = 0
    diffs: list = field(default_factory=list)  # (cỡ JSON của input, "small" | "large", chỉ số, trạng thái): mỗi input stress cho đáp án khác / không chạy ok
    orig_diffs: list = field(default_factory=list)  # (cỡ JSON của ca, "orig", chỉ số trong public + private + generated hợp lệ, trạng thái): mỗi ca gốc đã chuyển nó trượt
    equivalent: bool = False
    targeted: list[str] = field(default_factory=list)
    base_orig: "bool | None" = None
    base_gen: "bool | None" = None
    base_not_run: int = 0

    @property
    def runnable(self) -> bool:
        return self.state in ("alive", "killed")


def _wrong_candidates(ctx: VerifyContext) -> list[_Cand]:
    """W = lời giải sai của nguồn (mọi cái) + `wrong/*.py` của Claude trừ `slow` (JS không tính kill rate: spec 12b ý 3). Biên dịch lỗi bị loại sau khi chạy."""
    cands = [_Cand(s, "source") for s in ctx.incorrect]
    cands += [_Cand(s, "claude") for s in _fn_solutions(ctx) if s.label.startswith("wrong:") and s.language == "python"]
    return cands


def _apply_verdicts(cand: _Cand, names: list[str], verdicts: list[str], rnd: int) -> None:
    if rnd == 0:
        if "compile_error" in verdicts:
            cand.state = "compile_failed"
            return
        if verdicts and all(v == "not_run" for v in verdicts):
            cand.state = "not_run"
            return
    cand.not_run_tests += verdicts.count("not_run")
    for name, v in zip(names, verdicts):
        if v not in ("pass", "not_run"):
            cand.state, cand.round, cand.test, cand.status = "killed", rnd, name, v
            return


def _stress_diffs(ctx: VerifyContext, cand: _Cand, sd: StressData) -> None:
    """Lời giải còn sống chạy trên input stress: so với brute (nhỏ) và ref_a (lớn). Input quá cỡ không gửi được: đếm (`stress_not_run`), không so."""
    limit = _time_limit(ctx, cand.sol)
    for kind, inputs, truth in (("small", sd.small, sd.small_truth), ("large", sd.large, sd.large_ref_a)):
        if not inputs:
            continue
        for k, v in enumerate(_verdicts_on(ctx, cand.sol, inputs, truth, limit)):
            if v == "not_run":
                cand.stress_not_run += 1
                continue
            cand.stress_compared += 1
            if v != "pass":
                cand.diffs.append((len(_key(inputs[k])), kind, k, v))


def _original_cases(ctx: VerifyContext) -> "dict[str, tuple[list, list]]":
    """Ca gốc đã chuyển (test hợp lệ) theo nhóm public | private | generated → (inputs của từng ca, giá trị mong đợi). Chạy qua `run_solution`: lời giải stdin đi đường adapter
    (`to_stdin` từng ca, `from_stdout`), lời giải hàm chạy thẳng."""
    params = [parse_type(p.type) for p in ctx.problem.meta.signature.params]
    ret = parse_type(ctx.problem.meta.signature.returns)
    out: dict[str, tuple[list, list]] = {}
    for group in ORIGINAL_GROUPS:
        cases: list = []
        expected: list = []
        for k, (text_in, text_out) in enumerate(ctx.orig_tests.get(group, [])):
            res = _convert_original(ctx, group, k, text_in, text_out, params, ret)
            if isinstance(res, _Converted):
                cases += res.cases
                expected += res.expected
        out[group] = (cases, expected)
    return out


def _baseline(ctx: VerifyContext, cand: _Cand, original: "dict[str, tuple[list, list]]") -> None:
    """Chạy lời giải trên MỌI ca gốc đã chuyển (public + private, rồi generated): `base_orig` / `base_gen` cho baseline, `orig_diffs` cho C1 (ca gốc diệt được nó là bằng chứng
    nó không tương đương và là input phân biệt cho test có mục tiêu). Chỉ số trong `orig_diffs` đánh theo public + private + generated nối nhau."""
    limit = _time_limit(ctx, cand.sol)
    offset = 0
    for attr, groups in (("base_orig", ("public", "private")), ("base_gen", ("generated",))):
        cases = [c for g in groups for c in original[g][0]]
        expected = [e for g in groups for e in original[g][1]]
        if not cases:
            setattr(cand, attr, False)
            continue
        verdicts = _verdicts_on(ctx, cand.sol, cases, expected, limit)
        cand.base_not_run += verdicts.count("not_run")
        failing = [(i, v) for i, v in enumerate(verdicts) if v not in ("pass", "not_run")]
        setattr(cand, attr, bool(failing))
        cand.orig_diffs += [(len(_key(cases[i])), "orig", offset + i, v) for i, v in failing]
        offset += len(cases)


def _slow_results(ctx: VerifyContext, tests: "list[Test]", language: str) -> "tuple[list[SlowResult], list[str]]":
    """Lời giải `slow` (đúng nhưng chậm) của một ngôn ngữ trên MỌI test: chỉ được `pass` hoặc `timeout`; phải `timeout` ở >= 1 test `large`."""
    inputs, expected = [t["inputs"] for t in tests], [t["expected"] for t in tests]
    results: list[SlowResult] = []
    problems: list[str] = []
    for sol in (s for s in _fn_solutions(ctx) if s.label == "slow" and s.language == language):
        limit = _time_limit(ctx, sol)
        verdicts = _verdicts_on(ctx, sol, inputs, expected, limit)
        wrong = [(t["id"], v) for t, v in zip(tests, verdicts) if v not in ("pass", "timeout", "not_run")]
        if wrong:
            problems.append(f"{sol.id} must be correct but slow, yet it gives {wrong[0][1]} on {len(wrong)} tests (first: {wrong[0][0]})")
        large = sum(1 for t, v in zip(tests, verdicts) if t["group"] == "large" and v == "timeout")
        results.append(SlowResult(
            id=sol.id, language=language, time_limit_ms=limit, large_timeouts=large, timeout_tests=verdicts.count("timeout"),
            not_run_tests=verdicts.count("not_run"), died_in_large=large > 0,
        ))  # fmt: skip
    return results, problems


def _rate(killed: int, denominator: int) -> float:
    return killed / denominator if denominator else 0.0


def _slow_check(ctx: VerifyContext, tests: "list[Test]") -> "tuple[list[str], list[SlowResult], list[SlowResult]]":
    """Phần "test large đủ lớn" của bước 5: `slow.py` phải `timeout` ở một test `large`; JavaScript bị bỏ (lý do ghi vào `ctx.languages_dropped`) khi không có `slow.js`,
    `slow.js` sai hoặc không bị loại ở large, hay test mang số ngoài ±(2^53 − 1). Trả (vấn đề, slow_py, slow_js)."""
    problems: list[str] = []
    slow_py, bad = _slow_results(ctx, tests, "python")
    problems += bad
    if not slow_py:
        problems.append("wrong/slow.py: no correct-but-slow python solution in the package (kind: slow)")
    elif not all(r.died_in_large for r in slow_py):
        problems.append("test large chưa đủ lớn: " + ", ".join(r.id for r in slow_py if not r.died_in_large) + f" does not time out on any large test (limit {slow_py[0].time_limit_ms} ms)")
    languages = ctx.open_languages
    dropped = dict(ctx.languages_dropped)
    slow_js: list[SlowResult] = []
    if "javascript" in languages:  # M4 / I4: mọi vấn đề của JS chỉ bỏ javascript (bài vẫn mở cho Python), không làm hỏng bài
        reason = js_unsafe_reason(tests)  # M3: test có mục tiêu vừa thêm (ca gốc, input stress) có thể mang số mà JS không biểu diễn được → không chạy slow.js
        if reason is None:
            slow_js, bad_js = _slow_results(ctx, tests, "javascript")
            if not slow_js:
                reason = "no wrong/slow.js: nothing proves the large tests are big enough for JavaScript"
            elif bad_js:
                reason = "; ".join(bad_js)
            elif not all(r.died_in_large for r in slow_js):
                reason = "test large chưa đủ lớn cho JavaScript: " + ", ".join(r.id for r in slow_js if not r.died_in_large) + " does not time out on any large test"
        if reason:
            languages.remove("javascript")
            dropped["javascript"] = reason
    ctx.languages, ctx.languages_dropped = languages, dropped
    return problems, slow_py, slow_js


def step5_slow_only(ctx: VerifyContext, tests: "list[Test]") -> SlowCheckReport:
    """Bước 5 rút gọn (`VerifyConfig.measure_kill = False`; người dùng chọn cách B, 17/11/2026): KHÔNG đo kill rate / baseline, không sinh test có mục tiêu;
    chỉ giữ phần "test large đủ lớn" (`_slow_check`). Không đạt → StepFailed (`partial` = báo cáo)."""
    _need_timing(ctx)
    problems, slow_py, slow_js = _slow_check(ctx, tests)
    report = SlowCheckReport(slow=slow_py + slow_js, languages=list(ctx.languages), languages_dropped=dict(ctx.languages_dropped))
    if problems:
        raise StepFailed("; ".join(problems), partial=report)
    return report


def step5_kill(ctx: VerifyContext, tests: "list[Test]") -> "tuple[list[Test], KillReport]":
    """Bước 5. W = lời giải sai của nguồn chạy được (biên dịch được; lỗi biên dịch đếm và bỏ) ∪ `wrong/*.py` của Claude trừ `slow`. Bị diệt = có test KHÔNG `ok` hoặc sai theo checker.
    "Có thể tương đương" (loại khỏi mẫu số, ghi mã) CHỈ khi còn sống sau bộ test VÀ khớp brute ở mọi input stress nhỏ VÀ khớp ref_a ở mọi input stress lớn VÀ qua mọi ca gốc đã chuyển
    (public + private + generated hợp lệ) VÀ không thiếu bằng chứng nào (không input stress / test / ca gốc nào quá cỡ, có ít nhất một input stress so được); thiếu bằng chứng thì ở lại
    mẫu số (`unverified`). Sống sót mà có input phân biệt (input stress lệch hoặc ca gốc trượt): tối đa 3 input (ưu tiên nhỏ) thành test `targeted`, validator + chữ ký, expected từ ref_a,
    `covers = "targeted:<mã>"` (stress) hoặc `"targeted:orig:<mã>"` (ca gốc). Nhóm theo cỡ: input stress nhỏ / ca gốc không lớn hơn input stress nhỏ lớn nhất → `edge`; input stress lớn / ca gốc
    lớn hơn → `large`. Test từ luồng stress mang `regen` (stream, index). Lặp tới `max_rounds` vòng cho đến khi kill rate >= `kill_threshold`.
    `kill_rate = killed / (|W chạy được| − tương đương)`, báo cả `kill_rate_round0`. Baseline: cùng W / cùng loại trừ / cùng mẫu số trên test gốc đã chuyển. `slow.py` phải `timeout`
    ở một test `large` (không thì "test large chưa đủ lớn"), không được sai ở đâu. JavaScript bị bỏ khỏi `languages` (không sửa problem.json, lý do ghi lại) khi: không có `slow.js`,
    `slow.js` sai, hoặc `slow.js` không bị loại ở large.

    Thêm test có mục tiêu vào CHÍNH `tests` (tại chỗ) rồi trả nó cùng báo cáo. Không đạt → StepFailed (`partial` = báo cáo)."""
    cfg, problem = ctx.config, ctx.problem
    _need_timing(ctx)
    sd = _ensure_stress(ctx)
    params = [parse_type(p.type) for p in problem.meta.signature.params]
    ret = parse_type(problem.meta.signature.returns)

    cands = _wrong_candidates(ctx)
    names = [t["id"] for t in tests]
    inputs, expected = [t["inputs"] for t in tests], [t["expected"] for t in tests]
    for cand in cands:  # vòng 0: bộ test ban đầu
        _apply_verdicts(cand, names, _verdicts_on(ctx, cand.sol, inputs, expected, _time_limit(ctx, cand.sol)), 0)
    runnable = [c for c in cands if c.runnable]
    for cand in runnable:
        if cand.state == "alive":
            _stress_diffs(ctx, cand, sd)
    original = _original_cases(ctx)
    original_all = [c for g in ORIGINAL_GROUPS for c in original[g][0]]  # cùng thứ tự với chỉ số `orig_diffs`
    for cand in runnable:
        _baseline(ctx, cand, original)
    for cand in runnable:  # C1 + I2: tương đương cần bằng chứng ĐỦ và không một input / ca nào diệt được
        cand.equivalent = (
            cand.state == "alive" and cand.stress_compared > 0 and not cand.diffs and not cand.orig_diffs
            and cand.stress_not_run == 0 and cand.not_run_tests == 0 and cand.base_not_run == 0
        )  # fmt: skip

    equivalent = [c for c in runnable if c.equivalent]
    denominator = len(runnable) - len(equivalent)

    def killed_now() -> int:
        return sum(1 for c in runnable if c.state == "killed")

    rate0 = _rate(killed_now(), denominator)
    history = [RoundInfo(round=0, new_tests=0, killed=killed_now(), denominator=denominator, rate=rate0)]
    existing = {_key(t["inputs"]) for t in tests}
    large_floor = min((len(_key(t["inputs"])) for t in tests if t["group"] == "large"), default=0)  # m3: ca gốc cỡ này trở lên đi vào nhóm large
    next_n = {g: 1 + max((int(t["id"].split("/")[1]) for t in tests if t["group"] == g), default=0) for g in ("edge", "large")}
    ref_a = _ref_a(ctx, "python")
    targeted_ids: list[str] = []
    rounds = 0
    while rounds < cfg.max_rounds:
        below = _rate(killed_now(), denominator) < cfg.kill_threshold
        # m1: ca gốc diệt được một lời giải sống sót LUÔN thành test có mục tiêu (kể cả khi đã đạt ngưỡng: vòng đó chỉ có các ca gốc); input stress lệch chỉ khi còn dưới ngưỡng
        pending = [c for c in runnable if c.state == "alive" and (c.orig_diffs or (below and c.diffs))]
        if not pending:
            break
        fresh: dict[str, Test] = {}
        for cand in pending:
            picked = 0
            pool = sorted(cand.orig_diffs, key=lambda d: (d[0], d[2])) + (sorted(cand.diffs, key=lambda d: (d[0], KIND_ORDER[d[1]], d[2])) if below else [])  # ca gốc trước, mỗi loại nhỏ trước
            for size, kind, k, _status in pool:
                point = {"small": sd.small, "large": sd.large, "orig": original_all}[kind][k]
                key = _key(point)
                if key in existing:
                    continue
                if key not in fresh:
                    if kind == "orig":  # expected luôn từ ref_a (step 1 đã buộc ref_a khớp output gốc theo checker)
                        value = _ok_values(ctx, ref_a, "ref_a", [point], [f"original case {k}"], cfg.gen_time_limit_ms)[0]
                    else:
                        value = copy.deepcopy(sd.small_ref_a[k] if kind == "small" else sd.large_ref_a[k])
                    if _case_problem(ctx, params, ret, point, value):
                        continue
                    group = {"small": "edge", "large": "large"}.get(kind) or ("large" if size >= large_floor else "edge")
                    test = Test(
                        id=f"{group}/{next_n[group]:03d}", group=group, inputs=copy.deepcopy(point), expected=value, origin="targeted",
                        covers=f"targeted:orig:{cand.sol.id}" if kind == "orig" else f"targeted:{cand.sol.id}",
                    )  # fmt: skip
                    next_n[group] += 1
                    if kind != "orig":
                        test["regen"] = {"stream": f"stress-{kind}", "index": k}
                    if kind == "small":
                        ctx.brute_values[test["id"]] = sd.small_truth[k]  # brute đã chạy trên đúng input này (bước 2/4 kiểm ≡ ref_a): bằng chứng cho nhãn của bước 6
                    fresh[key] = test
                cand.targeted.append(fresh[key]["id"])
                picked += 1
                if picked == TARGETS_PER_ROUND:
                    break
        if not fresh:
            break
        rounds += 1
        new = list(fresh.values())
        tests.extend(new)
        existing |= set(fresh)
        targeted_ids += [t["id"] for t in new]
        new_inputs, new_expected, new_names = [t["inputs"] for t in new], [t["expected"] for t in new], [t["id"] for t in new]
        for cand in pending:
            _apply_verdicts(cand, new_names, _verdicts_on(ctx, cand.sol, new_inputs, new_expected, _time_limit(ctx, cand.sol)), rounds)
        history.append(RoundInfo(round=rounds, new_tests=len(new), killed=killed_now(), denominator=denominator, rate=_rate(killed_now(), denominator)))

    killed = killed_now()
    rate = _rate(killed, denominator)
    counted = [c for c in runnable if not c.equivalent]  # mẫu số

    def outcome(c: _Cand) -> str:
        if c.state != "alive":
            return c.state
        return "equivalent" if c.equivalent else "survived"

    by_origin = {}
    for origin in ("source", "claude"):
        mine = [c for c in cands if c.origin == origin]
        by_origin[origin] = OriginCount(
            w=len(mine), runnable=sum(c.runnable for c in mine), compile_failed=sum(c.state == "compile_failed" for c in mine), not_run=sum(c.state == "not_run" for c in mine),
            equivalent=sum(outcome(c) == "equivalent" for c in mine), killed=sum(c.state == "killed" for c in mine), survivors=sum(outcome(c) == "survived" for c in mine),
        )  # fmt: skip

    def baseline(use_generated: bool) -> BaselineKill:
        groups = ("public", "private") + (("generated",) if use_generated else ())
        n_killed = {"source": 0, "claude": 0}
        for c in counted:
            if c.base_orig or (use_generated and c.base_gen):
                n_killed[c.origin] += 1
        return BaselineKill(cases=sum(len(original[g][0]) for g in groups), killed=sum(n_killed.values()), denominator=denominator, rate=_rate(sum(n_killed.values()), denominator), by_origin=n_killed)

    problems, slow_py, slow_js = _slow_check(ctx, tests)
    languages, dropped = ctx.languages, ctx.languages_dropped

    n_wrong = denominator + sum(r.died_in_large for r in slow_py)
    if n_wrong < cfg.min_wrong:
        problems.append(f"only {n_wrong} usable wrong solutions (need at least {cfg.min_wrong}: {denominator} measured + slow ones killed in large)")
    if rate < cfg.kill_threshold:
        problems.append(f"kill rate {rate:.1%} ({killed}/{denominator}) is below {cfg.kill_threshold:.0%} after {rounds} targeted rounds (survivors: {', '.join(c.sol.id for c in counted if c.state == 'alive') or 'none'})")

    solutions = [
        KillSolution(
            id=c.sol.id, origin=c.origin, label=c.sol.label, outcome=outcome(c), round=c.round, test=c.test, status=c.status, not_run_tests=c.not_run_tests,
            stress_compared=c.stress_compared, stress_not_run=c.stress_not_run, stress_differences=len(c.diffs), original_differences=len(c.orig_diffs), targeted=c.targeted,
            baseline_original=c.base_orig, baseline_generated=c.base_gen, baseline_not_run=c.base_not_run,
        )
        for c in cands
    ]  # fmt: skip
    report = KillReport(
        threshold=cfg.kill_threshold, max_rounds=cfg.max_rounds, w_total=len(cands), w_runnable=len(runnable),
        compile_failed=[c.sol.id for c in cands if c.state == "compile_failed"], not_run=[c.sol.id for c in cands if c.state == "not_run"],
        equivalent=[c.sol.id for c in equivalent], unverified=[c.sol.id for c in counted if c.state == "alive" and not c.diffs and not c.orig_diffs],
        original_killers_unresolved=[c.sol.id for c in counted if c.state == "alive" and c.orig_diffs],
        denominator=denominator, killed=killed, survivors=[c.sol.id for c in counted if c.state == "alive"],
        kill_rate_round0=rate0, kill_rate=rate, rounds=rounds, round_history=history, targeted_tests=targeted_ids, n_wrong=n_wrong, min_wrong=cfg.min_wrong,
        by_origin=by_origin, baseline_original=baseline(False), baseline_generated=baseline(True),
        equivalent_killed_by_original=[c.sol.id for c in equivalent if c.base_orig or c.base_gen], slow=slow_py + slow_js,
        languages=languages, languages_dropped=dropped, excluded_javascript=sorted(s.id for s in _fn_solutions(ctx) if s.label.startswith("wrong:") and s.language == "javascript"),
        solutions=solutions,
    )  # fmt: skip
    if problems:
        raise StepFailed("; ".join(problems), partial=report)
    return tests, report


# ---------------------------------------------------------------- bước 6: không loại nhầm lời giải đúng

def _check_extra(ctx: VerifyContext, extras: list[Solution]) -> int:
    """`extra_correct/*` (Claude viết, thay cho kho nguồn thiếu) phải qua stress với brute (spec 12b ý 2) trước khi được tính vào C. Trả số input stress nhỏ đã so."""
    sd = _ensure_stress(ctx)
    names = [_stress_name("small", k) for k in range(len(sd.small))]
    for sol in extras:
        outs = _run(ctx, sol, sd.small, _time_limit(ctx, sol), expected=sd.small_truth, ids=names)
        bad = _differs(ctx, sd.small, sd.small_truth, outs)
        if bad:
            raise StepFailed(_diff_reason("extra_correct", sol, "brute", names, bad, len(sd.small), "stress inputs"))
    return len(sd.small)


WEAK_LABEL = "KHÔNG phải bằng chứng lời giải sai — chỉ loại trừ bằng step6_exclusions có lý do"  # chữ cố định trong báo cáo cho nhãn `truly_wrong`


def _lock_name(file: str) -> str:
    """"solutions/correct/004.cpp" → "correct/004": cách `problem.json` `step6_exclusions` gọi một lời giải của kho."""
    path = PurePosixPath(file)
    return f"{path.parent.name}/{path.stem}"


def check_step6_exclusions(ctx: VerifyContext) -> dict[str, str]:
    """`step6_exclusions` của problem.json → {mã lời giải trong lock: lý do}. Tên không có trong kho lời giải đúng của lock → StepFailed (kết luận mức bài).
    `pipeline.verify` gọi ngay sau khi nạp gói để hỏng nhanh, trước các bước tốn kém; `step6_false_reject` kiểm lại."""
    known = {_lock_name(e.file): e.file for e in ctx.lock.correct}
    for ex in ctx.problem.meta.step6_exclusions:
        if ex.solution not in known:
            raise StepFailed(f"step6_exclusions: unknown solution {ex.solution} (the lock has {', '.join(sorted(known)) or 'no correct solutions'})")
    return {known[ex.solution]: ex.reason for ex in ctx.problem.meta.step6_exclusions}


def step6_false_reject(ctx: VerifyContext, tests: "list[Test]") -> FalseRejectReport:
    """Bước 6 (spec 12b ý 2). C = kho lời giải đúng còn lại sau bước 1 (+ `extra_correct/*.py` khi kho < `min_correct`). Mỗi lời giải chạy trên mọi test (stdin: giới hạn stdin của
    TimingReport; hàm: `time_limit_ms[ngôn ngữ]`); test quá cỡ là "chưa chạy" của lời giải đó (đếm, bỏ khỏi phép tính).
      pass         mọi test `ok`.
      slow_only    mọi lần trượt đều là `timeout` ở test nhóm `large` (đúng nhưng chậm: không tính vào tỉ lệ).
      false_reject MỌI trường hợp còn lại, kể cả timeout / runtime_error / memory ở test KHÔNG phải large: bộ test của mình loại một lời giải mà nguồn gán nhãn đúng.
    Chỉ một cách loại một lời giải khỏi phép tính: mục đã duyệt tay `step6_exclusions` trong problem.json (kèm lý do); tên không có trong lock → lỗi.
    Nhãn `truly_wrong` là NHÃN trên loại nhầm (không loại khỏi tỉ lệ): có một test trượt (không tính timeout ở large) mà (a) brute chạy xong ở test đó và ≡ ref_a ("brute"), hoặc
    (b) test large mà quá nửa số lời giải chạy được của C khớp ref_a ("corpus-majority"); bằng chứng (mã test + quy tắc) được lưu. Brute ≡ ref_a ở mọi test sample|basic|edge do bước 2/4
    đã kiểm, nên bằng chứng này KHÔNG phân biệt lời giải sai với lời giải đúng cho một đáp án khác: người duyệt phải đọc.
    Đạt khi `evaluated = |C| − slow_only − |loại trừ| >= min_correct` và `false_reject / evaluated <= false_reject_max`; không thì StepFailed (`partial` = báo cáo).
    Baseline (spec 9) = số lời giải đúng của nguồn bị TEST GỐC loại ở bước 1 / tổng kho trước khi lọc (`ctx.step1`).
    brute lấy bằng chứng từ `ctx.brute_values` (bước 2/4 và 5 điền; thiếu thì tính lại cho test sample|basic|edge không phải test có mục tiêu)."""
    cfg, problem = ctx.config, ctx.problem
    _need_timing(ctx)
    excluded = check_step6_exclusions(ctx)
    _brute_on_tests(ctx, tests)
    source = list(ctx.correct)
    extras = [s for s in _fn_solutions(ctx) if s.label == "extra_correct"]
    use_extra = len(source) < cfg.min_correct and bool(extras)
    extra_inputs = _check_extra(ctx, extras) if use_extra else 0
    corpus = source + (extras if use_extra else [])
    inputs, expected = [t["inputs"] for t in tests], [t["expected"] for t in tests]
    matrix = [_verdicts_on(ctx, sol, inputs, expected, _time_limit(ctx, sol)) for sol in corpus]
    ran = [i for i, row in enumerate(matrix) if not all(v == "not_run" for v in row)]
    large = [t["group"] == "large" for t in tests]
    ran_at = [sum(matrix[i][j] != "not_run" for i in ran) for j in range(len(tests))]  # số lời giải của C chạy được ở test j
    pass_at = [sum(matrix[i][j] == "pass" for i in ran) for j in range(len(tests))]

    passed: list[str] = []
    slow_only: list[str] = []
    false_rej: list[FalseRejectItem] = []
    applied = 0
    for i in ran:
        sol, row = corpus[i], matrix[i]
        if sol.id in excluded:
            applied += 1
            continue
        fails = [j for j, v in enumerate(row) if v not in ("pass", "not_run")]
        if not fails:
            passed.append(sol.id)
        elif all(row[j] == "timeout" and large[j] for j in fails):
            slow_only.append(sol.id)
        else:
            proof = None
            for j in fails:
                t = tests[j]
                if row[j] == "timeout" and large[j]:
                    continue  # chậm ở large là "đúng nhưng chậm", không phải bằng chứng sai
                if t["id"] in ctx.brute_values and runs.same(problem, t["inputs"], t["expected"], ctx.brute_values[t["id"]]):
                    proof = TrulyWrong(id=sol.id, test=t["id"], rule="brute", detail=f"nhãn tham khảo: brute ≡ ref_a theo cách dựng (bước 2/4 buộc như vậy), {WEAK_LABEL}")
                elif large[j] and pass_at[j] * 2 > ran_at[j]:
                    proof = TrulyWrong(id=sol.id, test=t["id"], rule="corpus-majority", detail=f"{pass_at[j]} of {ran_at[j]} correct solutions agree with ref_a on this test; nhãn tham khảo (đa số kho cũng có thể cùng sai), {WEAK_LABEL}")
                if proof:
                    break
            false_rej.append(FalseRejectItem(id=sol.id, tests=[tests[j]["id"] for j in fails[:10]], failing=len(fails), label="truly_wrong" if proof else None, evidence=proof))
    evaluated = len(ran) - len(slow_only) - applied
    fr_rate = len(false_rej) / evaluated if evaluated else (1.0 if false_rej else 0.0)
    step1 = ctx.step1
    base_total = step1.source_correct_total - step1.source_correct_not_run if step1 else 0  # baseline chỉ tính lời giải test gốc THỰC SỰ chạy được
    base_bad = step1.source_correct_bad if step1 else 0
    report = FalseRejectReport(
        corpus=len(ran), source=len(source), extra_correct=len(extras) if use_extra else 0, not_run=[corpus[i].id for i in range(len(corpus)) if i not in ran],
        passed=passed, slow_only=slow_only, false_reject=false_rej, truly_wrong=[f.id for f in false_rej if f.label], evaluated=evaluated, false_reject_rate=fr_rate,
        exclusions=[ExclusionEntry(solution=sid, reason=reason, applied=any(corpus[i].id == sid for i in ran)) for sid, reason in excluded.items()],
        baseline_rejected=base_bad, baseline_total=base_total, baseline_rate=base_bad / base_total if base_total else 0.0,
        baseline_reasons=dict(step1.source_correct_bad_reasons) if step1 else {},
        min_correct=cfg.min_correct, false_reject_max=cfg.false_reject_max, not_run_tests=sum(row.count("not_run") for row in matrix), extra_stress_inputs=extra_inputs,
    )  # fmt: skip
    problems = []
    if evaluated < cfg.min_correct:
        problems.append(f"only {evaluated} usable correct solutions after dropping {len(slow_only)} slow_only and {applied} excluded from {len(ran)} (need at least {cfg.min_correct})")
    if fr_rate > cfg.false_reject_max:
        problems.append(
            f"{len(false_rej)} of {evaluated} correct solutions are falsely rejected ({fr_rate:.1%} > {cfg.false_reject_max:.0%}; the tests, the checker or the time limit may be wrong): "
            + ", ".join(f"{f.id} on {f.tests[0]}" for f in false_rej[:5])
        )  # fmt: skip
    if problems:
        raise StepFailed("; ".join(problems), partial=report)
    return report


# ---------------------------------------------------------------- fairness: đường chấm thi

def _drop_javascript(ctx: VerifyContext, reason: str) -> None:
    ctx.languages = [lang for lang in ctx.open_languages if lang != "javascript"]
    ctx.languages_dropped["javascript"] = reason


def fn_fairness(ctx: VerifyContext, tests: "list[Test]") -> FairnessReport:
    """`ref_a.py`, `ref_a.js` (nếu javascript còn mở), `variant/solution_check.py`, `extra_correct/*.py` chạy qua `/run` CÓ `expected` (nhóm như lưu, `reveal: []`, hạn thời gian và bộ
    nhớ của bài): phải được `score == 100` và không nhóm nào trượt (kể cả `sample`, nhóm không tính điểm). Thân request vượt `batch_bytes` của judge đang chạy (pipeline 8 MiB,
    nhỏ hơn trần BE 12 MiB) thì chia thành nhiều request và tính điểm bằng chính `judge.scoring`. Python không đạt → StepFailed kèm mã lời giải và nhóm trượt; `ref_a.js`
    không đạt (hoặc judge từ chối request JS ở mức bài) → bỏ javascript khỏi `ctx.languages` kèm lý do, không làm hỏng bài."""
    timing = _need_timing(ctx)
    cfg = ctx.config
    if "javascript" in ctx.open_languages and (unsafe := js_unsafe_reason(tests)):  # M3: test có mục tiêu sinh sau đo giờ có thể mang số JS không biểu diễn được
        _drop_javascript(ctx, f"exam path: {unsafe}")
    languages = ctx.open_languages
    sols = [s for s in _fn_solutions(ctx) if s.label in ("ref_a", "variant_check", "extra_correct") and s.language in languages]
    objs = [(_exam_test(t), t["id"]) for t in tests]
    sizes = [_nbytes(_json(obj)) + 1 for obj, _ in objs]

    def chunks_for(frame: dict) -> "list[list[dict]]":
        """Chia test theo byte của thân request (khung của lời giải này + test) và theo số test: mỗi request vừa `batch_bytes` của judge đang chạy."""
        frame_bytes = _nbytes(_json(frame))
        out: list[list[dict]] = []
        cur: list[dict] = []
        size = frame_bytes
        for (obj, tid), nb in zip(objs, sizes):
            if frame_bytes + nb > cfg.batch_bytes:
                raise StepFailed(f"oversized test {tid} cannot be sent to the judge in an exam request (alone it exceeds {cfg.batch_bytes} bytes)")
            if cur and (size + nb > cfg.batch_bytes or len(cur) >= cfg.fn_batch):
                out.append(cur)
                cur, size = [], frame_bytes
            cur.append(obj)
            size += nb
        if cur:
            out.append(cur)
        return out

    items: list[FairnessItem] = []
    failed: list[str] = []
    requests = 1
    for sol in sols:
        js = sol.language == "javascript"  # m2: JavaScript hỏng ở đường chấm thi chỉ bỏ javascript (như `measure_time`), Python hỏng thì làm hỏng bài
        try:
            limit = timing.time_limit_ms[sol.language]
        except KeyError:
            raise StepFailed(f"{sol.id}: no measured time limit for {sol.language}") from None
        frame = _exam_frame(ctx, sol.code, sol.language, limit)
        chunks = chunks_for(frame)
        requests = max(requests, len(chunks))
        try:
            replies = [runs.send_run(ctx.judge, {**frame, "tests": chunk}, ctx.limits, ctx.stats) for chunk in chunks]
        except runs.RunError as e:
            err = _failure(sol.id, e)
            if js and not isinstance(err, EnvFailure):
                _drop_javascript(ctx, f"exam path: {err.reason}")
                continue
            raise err from None
        if len(replies) == 1:
            groups, score = replies[0].get("groups") or {}, replies[0].get("score")
        else:
            groups = group_counts([r for reply in replies for r in reply.get("results") or []])
            score = exam_score(groups)
        failing = sorted(g for g, c in groups.items() if c["passed"] < c["total"])
        items.append(FairnessItem(id=sol.id, language=sol.language, score=score, failing_groups=failing))
        if score != 100 or failing:
            message = f"{sol.id} scores {score} (failing groups: {', '.join(failing) or 'none'})"
            if js:
                _drop_javascript(ctx, f"exam path: {message}")
            else:
                failed.append(message)
    report = FairnessReport(items=items, requests=requests)
    if failed:
        raise StepFailed("exam path: " + "; ".join(failed), partial=report)
    return report
