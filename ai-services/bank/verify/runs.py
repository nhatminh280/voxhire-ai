"""Chạy MỘT lời giải qua judge cho dây chuyền kiểm định, và so đáp án theo checker của bài.

    run_solution(judge, problem, sol, tests, time_limit_ms)   # fn: /run KHÔNG `expected`; stdin: to_stdin từng test → /run_stdin → from_stdout
    run_stdin_text(judge, problem, sol, stdins, time_limit_ms) # stdin thô (input gốc của nguồn) → stdout thô
    same(problem, inputs, a, b) / same_all(problem, cases)     # checker của bài (custom: chạy cục bộ, checker.py là code tin cậy của kho)

Chia lô (mỗi lô là một request): theo số test (fn 300 / stdin 2000), theo byte của body (<= batch_bytes, gồm cả khung request), theo SỐ GIÁ TRỊ JSON của body
(`count_json_values`, như API: > 4 triệu là 413; để lề 20 %), theo cỡ OUTPUT dự kiến (số giá trị <= 80 % `MAX_OUTPUT_VALUES` cho /run; byte <= 80 % ngân sách
trả lời 32 MiB cho /run, 64 MiB cho /run_stdin). Cỡ output ước từ `expected` khi có, không thì từ cỡ input. Một test MỘT MÌNH đã vượt giới hạn nào đó thì không
được gửi: Outcome `bad_output` và `stats.oversized` đếm nó (không bao giờ sập).

Lỗi của judge (HTTP khác 200, runner sập sau khi thử lại, trả lời sai hình) KHÔNG phải kết quả của lời giải: ném `JudgeFailure` để bước kiểm định báo `StepFailed`
(dây chuyền không bao giờ ghi một lần chạy hỏng thành "lời giải trượt"). 503 / không kết nối được thì thử lại vài lần với thời gian chờ tăng dần.
"""
import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from bank.schema import Solution
from judge.checker import compare, run_custom_local
from judge.client import JudgeError, JudgeUnavailable
from judge.jsonsize import MAX_BODY_VALUES, MAX_OUTPUT_VALUES, count_json_values
from judge.types import check_value, coerce, parse_type

MiB = 1024 * 1024
FN_BATCH = 300  # judge.api.models.MAX_TESTS
STDIN_BATCH = 2000  # judge.api.models.MAX_STDIN_TESTS
BATCH_BYTES = 8 * MiB - 256 * 1024  # trần body của judge pipeline là 8 MiB; chừa lề cho đầu mục / khung JSON
VALUE_MARGIN = 0.8  # lề 20 % cho mọi ngân sách giá trị / byte của trả lời
BODY_VALUES = int(MAX_BODY_VALUES * VALUE_MARGIN)
OUTPUT_VALUES = int(MAX_OUTPUT_VALUES * VALUE_MARGIN)
RUN_RESULT_BYTES = int(32 * MiB * VALUE_MARGIN)  # judge.api.service.RUN_BUDGET
STDIN_RESULT_BYTES = int(64 * MiB * VALUE_MARGIN)  # judge.api.service.STDIN_BUDGET
RESULT_OVERHEAD = 400  # ước byte khung của một kết quả (id, status, time_ms, rss...) trong trả lời của runner
RETRY_DELAYS_S = (1.0, 3.0, 9.0)
MAX_FN_CODE_BYTES = 64 * 1024  # judge.api.service.MAX_CODE_BYTES
MAX_STDIN_CODE_BYTES = 256 * 1024  # judge.api.service.MAX_STDIN_CODE_BYTES
TIME_LIMIT_RANGE_MS = (100, 20_000)  # judge.api.models.TIME_LIMIT_MS
MEMORY_RANGE_MB = (32, 1_024)  # judge.api.models.MEMORY_MB

Status = Literal["ok", "timeout", "runtime_error", "memory", "bad_output"]


class JudgeLike(Protocol):
    def run(self, req: dict) -> dict: ...
    def run_stdin(self, req: dict) -> dict: ...


class RunError(Exception):
    """Không chạy được (khác với "lời giải chạy ra kết quả xấu")."""


class JudgeFailure(RunError):
    """Judge lỗi: HTTP khác 200, 503 sau khi thử lại, hoặc trả lời không khớp request."""


class JudgeUnavailableFailure(JudgeFailure):
    """Judge không tới được (503 / không kết nối / quá hạn) sau mọi lần thử lại: lỗi của MÔI TRƯỜNG, không phải của bài (bước kiểm định đổi thành `EnvFailure`)."""


class AdapterError(RunError):
    """`adapter.to_stdin` ném ngoại lệ (lỗi của gói bài, không phải của lời giải)."""


@dataclass
class Outcome:
    status: Status
    value: object  # fn: giá trị trả về; stdin: giá trị từ_stdout (run_stdin_text: stdout thô); lỗi: None
    time_ms: int
    note: str = ""  # "oversized": test (hoặc mã) quá cỡ nên KHÔNG được gửi — khác với `bad_output` do lời giải trả sai kiểu; "compile_error": mã không biên dịch / nạp được (mọi test cùng một lô)


@dataclass
class RunStats:
    """Số đếm cho báo cáo (số lần gọi judge...)."""

    judge_calls: int = 0  # kể cả lần thử lại
    batches: int = 0
    retries: int = 0
    oversized: int = 0  # test một mình đã vượt giới hạn → bad_output, không gửi


@dataclass
class BatchLimits:
    fn_batch: int = FN_BATCH
    stdin_batch: int = STDIN_BATCH
    batch_bytes: int = BATCH_BYTES
    body_values: int = BODY_VALUES
    output_values: int = OUTPUT_VALUES
    run_result_bytes: int = RUN_RESULT_BYTES
    stdin_result_bytes: int = STDIN_RESULT_BYTES
    result_overhead: int = RESULT_OVERHEAD
    retry_delays_s: tuple[float, ...] = RETRY_DELAYS_S
    sleep: Callable[[float], None] = time.sleep


# ---------------------------------------------------------------- so đáp án

def same_all(problem, cases: "Sequence[tuple[list, object, object]]") -> list[bool]:
    """`cases`: [(inputs, expected, got)]. Theo checker của bài; custom chạy `check(inputs, expected, got)` cục bộ (compile một lần cho cả lô)."""
    if not cases:
        return []
    spec = problem.checker_spec()
    if spec.type == "custom":
        return run_custom_local(spec.code, [(inputs, a, b) for inputs, a, b in cases])
    return [compare(spec, a, b) for _, a, b in cases]


def same(problem, inputs: list, a: object, b: object) -> bool:
    return same_all(problem, [(inputs, a, b)])[0]


# ---------------------------------------------------------------- kích thước và chia lô

def _dump(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))  # như JudgeClient._call


def _nbytes(text: str) -> int:
    return len(text.encode("utf-8", "surrogatepass"))


@dataclass
class _Item:
    obj: dict  # phần tử của `tests` trong request
    nbytes: int  # byte JSON của phần tử + dấu phẩy
    values: int  # số giá trị JSON của phần tử + dấu phẩy
    out_bytes: int  # ước byte trả lời của test này
    out_values: int  # ước số giá trị JSON của output (chỉ /run)


def _plan(items: list[_Item], frame_bytes: int, frame_values: int, max_tests: int, limits: BatchLimits, result_budget: int, count_values: bool) -> "tuple[list[list[int]], list[int]]":
    """(các lô — mỗi lô là danh sách chỉ số item —, chỉ số item quá cỡ). Lô nào cũng thoả mọi giới hạn; item quá cỡ không nằm trong lô nào."""
    batches: list[list[int]] = []
    oversized: list[int] = []
    cur: list[int] = []
    b, v, ob, ov = frame_bytes, frame_values, 0, 0
    for i, it in enumerate(items):
        if (
            frame_bytes + it.nbytes > limits.batch_bytes
            or (count_values and (frame_values + it.values > limits.body_values or it.out_values > limits.output_values))
            or it.out_bytes > result_budget
        ):
            oversized.append(i)
            continue
        if cur and (
            len(cur) >= max_tests
            or b + it.nbytes > limits.batch_bytes
            or (count_values and (v + it.values > limits.body_values or ov + it.out_values > limits.output_values))
            or ob + it.out_bytes > result_budget
        ):
            batches.append(cur)
            cur, b, v, ob, ov = [], frame_bytes, frame_values, 0, 0
        cur.append(i)
        b, v, ob, ov = b + it.nbytes, v + it.values, ob + it.out_bytes, ov + it.out_values
    if cur:
        batches.append(cur)
    return batches, oversized


def _call(fn: Callable[[dict], dict], req: dict, limits: BatchLimits, stats: RunStats) -> dict:
    attempt = 0
    while True:
        stats.judge_calls += 1
        try:
            return fn(req)
        except JudgeUnavailable as e:
            if attempt >= len(limits.retry_delays_s):
                raise JudgeUnavailableFailure(f"judge unavailable (HTTP {e.status or 'no answer'}) after {attempt} retries") from None
            stats.retries += 1
            limits.sleep(limits.retry_delays_s[attempt])
            attempt += 1
        except JudgeError as e:
            raise JudgeFailure(f"judge answered HTTP {e.status}: {str(e.detail)[:200]}") from None


def send_run(judge: JudgeLike, req: dict, limits: "BatchLimits | None" = None, stats: "RunStats | None" = None) -> dict:
    """POST /run NGUYÊN request (kể cả `expected`) với cùng cách thử lại / đổi lỗi thành `JudgeFailure` như `run_solution`: dùng cho đường chấm thi (fairness)."""
    return _call(judge.run, req, limits or BatchLimits(), stats if stats is not None else RunStats())


def _clamp(value: int, bounds: tuple[int, int]) -> int:
    return max(bounds[0], min(bounds[1], int(value)))


def _check_ids(results: object, ids: list[str]) -> list[dict]:
    if not isinstance(results, list) or len(results) != len(ids) or not all(isinstance(r, dict) and r.get("id") == i for r, i in zip(results, ids)):
        raise JudgeFailure(f"judge reply does not match the request ({len(results) if isinstance(results, list) else 'no'} results for {len(ids)} tests)")
    return results


def _time(r: dict) -> int:
    return int(r.get("time_ms") or 0)


def _oversize(stats: RunStats, outcomes: list, indices: list[int]) -> None:
    for i in indices:
        outcomes[i] = Outcome("bad_output", None, 0, "oversized")
    stats.oversized += len(indices)


# ---------------------------------------------------------------- fn: /run

def _fn_outcome(r: dict) -> Outcome:
    st = r.get("status")
    if st in ("ran", "ok"):
        return Outcome("ok", r["got"], _time(r)) if "got" in r else Outcome("bad_output", None, _time(r))
    if st == "wrong":  # kiểu trả về sai (không có expected nên không có "sai giá trị")
        return Outcome("bad_output", None, _time(r))
    if st in ("timeout", "memory", "runtime_error"):
        return Outcome(st, None, _time(r))
    return Outcome("runtime_error", None, _time(r))


def _run_fn(judge: JudgeLike, problem, sol: Solution, tests: list, expected: "Sequence | None", time_limit_ms: int, memory_mb: int, limits: BatchLimits, stats: RunStats) -> list[Outcome]:
    n = len(tests)
    outcomes: "list[Outcome | None]" = [None] * n
    if _nbytes(sol.code) > MAX_FN_CODE_BYTES:
        _oversize(stats, outcomes, list(range(n)))
        return outcomes  # type: ignore[return-value]
    frame = {
        "language": sol.language, "code": sol.code, "signature": problem.meta.signature.model_dump(), "tests": [],
        "time_limit_ms": time_limit_ms, "memory_mb": memory_mb, "reveal": ["custom"],
    }  # fmt: skip
    frame_text = _dump(frame)
    items: list[_Item] = []
    for i, inputs in enumerate(tests):
        obj = {"id": str(i), "group": "custom", "inputs": inputs}
        text = _dump(obj)
        if expected is not None:
            out = _dump({"value": expected[i]})
            out_bytes, out_values = _nbytes(out) + limits.result_overhead, count_json_values(out)
        else:  # không biết output: ước theo cỡ input
            out_bytes, out_values = _nbytes(text) + limits.result_overhead, count_json_values(text)
        items.append(_Item(obj, _nbytes(text) + 1, count_json_values(text) + 1, out_bytes, out_values))
    batches, big = _plan(items, _nbytes(frame_text), count_json_values(frame_text), limits.fn_batch, limits, limits.run_result_bytes, count_values=True)
    _oversize(stats, outcomes, big)
    for batch in batches:
        stats.batches += 1
        reply = _call(judge.run, {**frame, "tests": [items[i].obj for i in batch]}, limits, stats)
        if reply.get("compile_error"):  # code không nạp được: mọi test runtime_error
            for i in batch:
                outcomes[i] = Outcome("runtime_error", None, 0, "compile_error")
            continue
        for i, r in zip(batch, _check_ids(reply.get("results"), [str(i) for i in batch])):
            outcomes[i] = _fn_outcome(r)
    return outcomes  # type: ignore[return-value]


# ---------------------------------------------------------------- stdin: /run_stdin

def _stdin_outcome(r: dict) -> Outcome:
    st = r.get("status")
    if st == "ok":
        return Outcome("ok", r.get("stdout") or "", _time(r))
    if st in ("timeout", "memory", "runtime_error"):
        return Outcome(st, None, _time(r))
    return Outcome("runtime_error", None, _time(r))


def _run_stdin(judge: JudgeLike, sol: Solution, stdins: "Sequence[str]", out_sizes: "Sequence[int] | None", time_limit_ms: int, memory_mb: int, limits: BatchLimits, stats: RunStats) -> list[Outcome]:
    n = len(stdins)
    outcomes: "list[Outcome | None]" = [None] * n
    if _nbytes(sol.code) > MAX_STDIN_CODE_BYTES:
        _oversize(stats, outcomes, list(range(n)))
        return outcomes  # type: ignore[return-value]
    frame = {"language": sol.language, "code": sol.code, "tests": [], "time_limit_ms": time_limit_ms, "memory_mb": memory_mb}
    frame_bytes = _nbytes(_dump(frame))
    items: list[_Item] = []
    for i, stdin in enumerate(stdins):
        obj = {"id": str(i), "stdin": stdin}
        size = _nbytes(_dump(obj)) + 1
        out = out_sizes[i] if out_sizes is not None else _nbytes(stdin)  # không biết output: ước theo cỡ input
        items.append(_Item(obj, size, 0, out + limits.result_overhead, 0))
    batches, big = _plan(items, frame_bytes, 0, limits.stdin_batch, limits, limits.stdin_result_bytes, count_values=False)  # /run_stdin không đếm giá trị JSON
    _oversize(stats, outcomes, big)
    for batch in batches:
        stats.batches += 1
        reply = _call(judge.run_stdin, {**frame, "tests": [items[i].obj for i in batch]}, limits, stats)
        if reply.get("compile_error"):
            for i in batch:
                outcomes[i] = Outcome("runtime_error", None, 0, "compile_error")
            continue
        for i, r in zip(batch, _check_ids(reply.get("results"), [str(i) for i in batch])):
            outcomes[i] = _stdin_outcome(r)
    return outcomes  # type: ignore[return-value]


def run_stdin_text(
    judge: JudgeLike, problem, sol: Solution, stdins: "Sequence[str]", time_limit_ms: int, *,
    expected: "Sequence[str] | None" = None, memory_mb: "int | None" = None, limits: "BatchLimits | None" = None, stats: "RunStats | None" = None,
) -> list[Outcome]:  # fmt: skip
    """Lời giải `stdin` trên văn bản stdin thô; Outcome.value = stdout thô (không qua adapter). `expected` (output mong đợi, dạng văn bản) chỉ để ước cỡ output."""
    if sol.kind != "stdin":
        raise ValueError("run_stdin_text needs a stdin solution")
    if not stdins:
        return []
    if expected is not None and len(expected) != len(stdins):
        raise ValueError("expected must have one entry per test")
    sizes = [_nbytes(e) for e in expected] if expected is not None else None
    return _run_stdin(
        judge, sol, list(stdins), sizes, _clamp(time_limit_ms, TIME_LIMIT_RANGE_MS), _clamp(memory_mb or problem.meta.memory_mb, MEMORY_RANGE_MB),
        limits or BatchLimits(), stats if stats is not None else RunStats(),
    )  # fmt: skip


def run_solution(
    judge: JudgeLike, problem, sol: Solution, tests: "list[list]", time_limit_ms: int, *,
    expected: "Sequence | None" = None, memory_mb: "int | None" = None, limits: "BatchLimits | None" = None, stats: "RunStats | None" = None,
) -> list[Outcome]:  # fmt: skip
    """Chạy `sol` trên mỗi phần tử của `tests` (danh sách `inputs`) và trả `Outcome` theo thứ tự. `expected` (một giá trị mỗi test) KHÔNG bao giờ được gửi:
    chỉ để ước cỡ output khi chia lô. `time_limit_ms` / `memory_mb` bị kẹp vào miền của API (100–20 000 ms, 32–1 024 MB)."""
    n = len(tests)
    if n == 0:
        return []
    if expected is not None and len(expected) != n:
        raise ValueError("expected must have one entry per test")
    limits = limits or BatchLimits()
    stats = stats if stats is not None else RunStats()
    tl = _clamp(time_limit_ms, TIME_LIMIT_RANGE_MS)
    mem = _clamp(memory_mb or problem.meta.memory_mb, MEMORY_RANGE_MB)
    if sol.kind == "fn":
        return _run_fn(judge, problem, sol, tests, expected, tl, mem, limits, stats)
    stdins = []
    for i, inputs in enumerate(tests):
        try:
            stdins.append(problem.adapter.to_stdin(inputs))
        except Exception as e:
            raise AdapterError(f"adapter.to_stdin failed on test {i} ({type(e).__name__})") from None
    sizes = [_nbytes(_dump(e)) for e in expected] if expected is not None else None
    raw = _run_stdin(judge, sol, stdins, sizes, tl, mem, limits, stats)
    ret = parse_type(problem.meta.signature.returns)
    outcomes = []
    for o in raw:
        if o.status != "ok":
            outcomes.append(o)
            continue
        try:
            value = problem.adapter.from_stdout(o.value)
        except Exception:
            outcomes.append(Outcome("bad_output", None, o.time_ms))
            continue
        outcomes.append(Outcome("ok", coerce(ret, value), o.time_ms) if check_value(ret, value) else Outcome("bad_output", None, o.time_ms))
    return outcomes
