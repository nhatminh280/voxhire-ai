"""Các bước kiểm định của dây chuyền. Task 6: `load_context`, bước 1 (chuyển đề), bước 3 (sinh test), đo giới hạn thời gian. Task 7 thêm stress, kill rate,
không loại nhầm, fairness trên cùng `VerifyContext` / `VerifyConfig`.

Mỗi bước trả một khối báo cáo (`bank.schema`); không đạt thì `raise StepFailed(reason)`. `reason` chỉ chứa mã test / mã lời giải / số đếm / thông điệp của
validator (do Claude viết), không có code hay input lớn. Lỗi của JUDGE (HTTP 500, 503 sau khi thử lại, trả lời lạ) và lỗi của adapter KHÔNG bao giờ được ghi thành
"lời giải trượt": chúng thành `StepFailed` (xem `runs.RunError`).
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
from typing import Literal, TypedDict

from pydantic import ValidationError

from bank import paths
from bank.package import PackageError, Problem, load_problem
from bank.schema import Solution, SourceLock, Step1Report, Step3Report, TimingReport
from bank.verify import runs
from bank.verify.runs import BatchLimits, JudgeLike, Outcome, RunStats
from judge.types import check_value, coerce, parse_type

MIN_TESTS = {"sample": 2, "basic": 5, "edge": 8, "large": 3}  # số test tối thiểu mỗi nhóm (spec 4.5)
GROUPS = ("sample", "basic", "edge", "large")
ORIGINAL_GROUPS = ("public", "private", "generated")
MAX_TIME_LIMIT_MS = runs.TIME_LIMIT_RANGE_MS[1]  # trần của API
MAX_STDIN_MEMORY_MB = 1024

_TEST_PATH = re.compile(r"tests/(public|private|generated)/([^/]+)\.(in|out)")


class StepFailed(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Test(TypedDict):
    id: str
    group: str
    inputs: list
    expected: object
    covers: str
    origin: Literal["example", "generator", "targeted"]


Test.__test__ = False  # không phải lớp test của pytest


@dataclass
class VerifyConfig:
    """Mọi ngưỡng của dây chuyền. Mặc định đúng spec; chỉ test truyền số nhỏ hơn, CLI không bao giờ hạ."""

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
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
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


def _run(ctx: VerifyContext, sol: Solution, tests: list[list], time_limit_ms: int, *, expected: "list | None" = None, ids: "list[str] | None" = None) -> list[Outcome]:
    """`runs.run_solution` với cấu hình của ctx; lỗi judge / adapter → StepFailed. Test quá cỡ (không gửi được) cũng → StepFailed nêu mã test: không bao giờ để nó
    lọt thành "lời giải trả sai" (`ids`: mã của từng test, mặc định là chỉ số)."""
    try:
        outs = runs.run_solution(
            ctx.judge, ctx.problem, sol, tests, time_limit_ms, expected=expected, memory_mb=ctx.stdin_memory_mb if sol.kind == "stdin" else None,
            limits=ctx.limits, stats=ctx.stats,
        )  # fmt: skip
    except runs.RunError as e:
        raise StepFailed(f"{sol.id}: {e}") from None
    for i, o in enumerate(outs):
        if o.note == "oversized":
            raise StepFailed(f"{sol.id}: oversized test {ids[i] if ids else i} cannot be sent to the judge (alone it exceeds a request limit; {ctx.stats.oversized} oversized in this run)")
    return outs


def _run_text(ctx: VerifyContext, sol: Solution, stdins: list[str], time_limit_ms: int, expected: "list[str] | None" = None) -> list[Outcome]:
    try:
        return runs.run_stdin_text(ctx.judge, ctx.problem, sol, stdins, time_limit_ms, expected=expected, memory_mb=ctx.stdin_memory_mb, limits=ctx.limits, stats=ctx.stats)
    except runs.RunError as e:
        raise StepFailed(f"{sol.id}: {e}") from None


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
    if scored:
        stdins = [c.text_in for c in scored]
        wants = [c.text_out for c in scored]
        limit = stdin_time_limit_ms(ctx)
        for sol in ctx.correct:
            outs = _run_text(ctx, sol, stdins, limit, wants)
            for c, o in zip(scored, outs):
                reason = o.status if o.status != "ok" else _source_verdict(ctx, c, ret, o.value)
                if reason:  # trạng thái của judge (timeout / runtime_error / memory / bad_output nếu không gửi được) hoặc kết luận so từng ca
                    bad[sol.id] = reason
                    break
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
    return Step1Report(
        tests={g: len(ctx.orig_tests.get(g, [])) for g in ORIGINAL_GROUPS},
        cases={g: sum(len(c.cases) for c in converted if c.group == g) for g in ORIGINAL_GROUPS},
        generated_invalid=invalid, generated_unparsable=unparsable,
        roundtrip_cases=len(flat), ref_a_cases=len(flat), ref_b_cases=len(flat),
        source_correct_total=total_correct, source_correct_kept=len(ctx.correct), source_correct_bad=len(bad),
        source_correct_bad_ids=list(bad), source_correct_bad_reasons=dict(sorted(reasons.items())), oversized_tests=ctx.stats.oversized,
    )  # fmt: skip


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

def measure_time(ctx: VerifyContext, tests: "list[Test]") -> TimingReport:
    """Đo `ref_a.py` (và `ref_a.js` nếu `javascript` ∈ languages) trên nhóm `large`: `measure_reps` lần mỗi test, trung vị mỗi test rồi max →
    `ref_time_ms[lang]`; `time_limit_ms[lang] = max(1000, ceil(3 × ref))`; `stdin_time_limit_ms = max(2000, 2 × giới hạn gốc, time_limit_ms["python"])`.

    Chạy TUẦN TỰ, không có việc nào khác của dây chuyền chạy song song (đo giờ cần judge rảnh), với hạn dư dả `gen_time_limit_ms`. Đặt `ctx.timing`."""
    large = [t for t in tests if t["group"] == "large"]
    if not large:
        raise StepFailed("no large tests to measure the reference time on")
    languages = ["python"] + (["javascript"] if "javascript" in ctx.problem.meta.languages else [])
    reps = max(1, ctx.config.measure_reps)
    inputs = [t["inputs"] for t in large]
    expected = [t["expected"] for t in large]
    ref_ms: dict[str, int] = {}
    limit_ms: dict[str, int] = {}
    for language in languages:
        sol = _ref_a(ctx, language)
        samples: list[list[int]] = [[] for _ in large]
        for _ in range(reps):
            outs = _run(ctx, sol, inputs, ctx.config.gen_time_limit_ms, expected=expected, ids=[t["id"] for t in large])
            for k, (t, o) in enumerate(zip(large, outs)):
                if o.status != "ok":
                    raise StepFailed(f"ref_a ({sol.id}) {o.status} on {t['id']} while measuring the time")
                samples[k].append(o.time_ms)
            wrong = [t["id"] for t, o, ok in zip(large, outs, runs.same_all(ctx.problem, [(t["inputs"], t["expected"], o.value) for t, o in zip(large, outs)])) if not ok]
            if wrong:
                raise StepFailed(f"ref_a ({sol.id}) gives a wrong answer on {wrong[0]} ({len(wrong)} large tests) while measuring the time")
        slowest = max(statistics.median(s) for s in samples)  # trung vị mỗi test rồi max qua test
        limit = max(1000, math.ceil(3 * slowest))
        if limit > MAX_TIME_LIMIT_MS:  # không bao giờ kẹp âm thầm: giới hạn thật sẽ ngắn hơn công thức → loại nhầm lời giải đúng
            raise StepFailed(
                f"time limit vượt 20 000 ms: the {language} reference needs {math.ceil(slowest)} ms on large, so the limit would be {limit} ms "
                "(API maximum 20 000 ms); make the large tests smaller or the reference faster"
            )
        ref_ms[language] = math.ceil(slowest)
        limit_ms[language] = limit
    report = TimingReport(
        ref_time_ms=ref_ms, time_limit_ms=limit_ms, stdin_time_limit_ms=_stdin_limit(ctx.source_time_limit_ms, limit_ms["python"]),
        source_time_limit_ms=ctx.source_time_limit_ms, reps=reps, large_tests=len(large),
    )  # fmt: skip
    ctx.timing = report
    return report
