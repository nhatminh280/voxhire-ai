"""Luồng chấm của API judge, không phụ thuộc HTTP: kiểm theo chữ ký → dựng job → runner → map trạng thái → so đáp án → điểm → lọc `reveal`.

`runner` là một callable `(job: dict) -> dict` (trả `JobResult` hoặc `{"ok": true}` cho `{"op": "ping"}`); ném `RunnerUnavailable` (→ 503) hoặc
`RunnerRejected` (job do API dựng bị runner từ chối: lỗi của API → 500). Bản chạy thật là `socket_runner(path)`; test truyền runner giả.

Bộ nhớ: mọi job mang `result_budget_bytes` để runner tự cắt trả lời (test không vừa → `output_limit`), nên API không bao giờ nhận khung lớn hơn
RUN_BUDGET / STDIN_BUDGET.
"""
import json
import re
import sys
from dataclasses import dataclass
from typing import Callable

from judge import JUDGE_VERSION
from judge.checker import compare
from judge.runner.protocol import frame_length, send_job
from judge.scoring import group_counts, score
from judge.types import check_value, coerce, js_safe, parse_type

from .models import RunRequest, StdinRequest

Runner = Callable[[dict], dict]

MAX_ERRORS = 50  # số lỗi 422 tối đa trả về
MAX_CODE_BYTES = 64 * 1024
MAX_STDIN_CODE_BYTES = 256 * 1024  # /run_stdin chỉ cho dây chuyền: mã lấy từ bộ dữ liệu có thể dài hơn bài của ứng viên
ERROR_BYTES = 2048  # `error`, `stdout`, `compile_error` của /run
STDIN_COMPILE_BYTES = 4000  # thông điệp biên dịch (g++ / javac) của /run_stdin

MiB = 1024 * 1024
RUN_BUDGET = 32 * MiB  # ngân sách byte của trả lời runner cho /run
STDIN_BUDGET = 64 * MiB  # cho /run_stdin (stdout của chương trình stdin có thể lớn hơn)
CHECK_BUDGET = 1 * MiB  # job check chỉ trả một danh sách bool
CHECK_TIME_LIMIT_MS = 10_000
CHECK_MEMORY_MB = 1024

PING_TIMEOUT_S = 3.0
COMPILE_ALLOWANCE_S = 20.0  # bước biên dịch / nạp tối đa (COMPILE_TIME_MS của runner)
SLACK_S = 30.0  # runner không huỷ job đang chạy khi client bỏ đi: API đợi tới hạn này rồi mới báo 503

_LOC_OK = re.compile(r"[a-z_]{1,32}")


class JudgeInternalError(Exception):
    """Runner trả thứ không đúng hình (số kết quả không khớp số test...). → 500."""


def log(msg: str) -> None:
    print(f"judge-api: {msg}", file=sys.stderr, flush=True)


# ---- runner qua unix socket -------------------------------------------------------------------------------------------------


def job_timeout_s(job: dict) -> float:
    """Σ (time_limit_ms + 1000 ms) theo từng test + 20 s biên dịch + 30 s dự phòng; `ping` chỉ cần vài giây."""
    if job.get("op") == "ping":
        return PING_TIMEOUT_S
    per_test = job["time_limit_ms"] / 1000 + 1.0
    return per_test * len(job["tests"]) + COMPILE_ALLOWANCE_S + SLACK_S


def socket_runner(sock_path: str, send: Callable[[str, dict, float], dict] = send_job) -> Runner:
    """Runner thật. Connect tới unix socket thất bại ngay (không có file, bị từ chối, hàng đợi đầy) nên 503 tới trong vài ms, không phải chờ hạn job."""

    def run(job: dict) -> dict:
        return send(sock_path, job, job_timeout_s(job))

    return run


# ---- kiểm request theo chữ ký -----------------------------------------------------------------------------------------------


def _check_code(errors: list, loc: tuple, code: str, limit: int) -> None:
    # pydantic đã từ chối surrogate lẻ ở mọi chuỗi của JSON nên `encode` luôn thành công; số ký tự ≤ số byte nên chuỗi quá dài khỏi cần mã hoá
    if len(code) > limit or len(code.encode("utf-8")) > limit:
        _add(errors, loc, "too_long")


def _add(errors: list, loc: tuple, kind: str) -> None:
    if len(errors) < MAX_ERRORS:
        errors.append({"loc": ["body", *loc], "type": kind})


def validate_run(req: RunRequest) -> list[dict]:
    """Lỗi 422 (chỉ `loc` + `type`, không bao giờ `input` / `msg`) của những gì pydantic không biết: kiểu theo chữ ký, js_safe, id trùng, cỡ mã."""
    errors: list[dict] = []
    _check_code(errors, ("code",), req.code, MAX_CODE_BYTES)
    if req.checker.code is not None:
        _check_code(errors, ("checker", "code"), req.checker.code, MAX_CODE_BYTES)
    params = [parse_type(p.type) for p in req.signature.params]
    ret = parse_type(req.signature.returns)
    js = req.language == "javascript"
    seen: set[str] = set()
    for i, t in enumerate(req.tests):
        if t.id in seen:
            _add(errors, ("tests", i, "id"), "duplicate_id")
        seen.add(t.id)
        if len(t.inputs) != len(params):
            _add(errors, ("tests", i, "inputs"), "wrong_arity")
        else:
            typed = True
            for j, (pt, v) in enumerate(zip(params, t.inputs)):
                if not check_value(pt, v):
                    _add(errors, ("tests", i, "inputs", j), "type_mismatch")
                    typed = False
            if typed and js and not js_safe(t.inputs):
                _add(errors, ("tests", i, "inputs"), "unsafe_integer")
        if "expected" in t.model_fields_set:
            if not check_value(ret, t.expected):
                _add(errors, ("tests", i, "expected"), "type_mismatch")
            elif js and not js_safe(t.expected):
                _add(errors, ("tests", i, "expected"), "unsafe_integer")
    return errors


def validate_stdin(req: StdinRequest) -> list[dict]:
    errors: list[dict] = []
    _check_code(errors, ("code",), req.code, MAX_STDIN_CODE_BYTES)
    seen: set[str] = set()
    for i, t in enumerate(req.tests):
        if t.id in seen:
            _add(errors, ("tests", i, "id"), "duplicate_id")
        seen.add(t.id)
    return errors


def safe_loc(loc: tuple) -> list:
    """`loc` của lỗi pydantic: chỉ giữ chỉ số và tên trường (chữ thường / gạch dưới); thứ khác (không nên xuất hiện) thành "?"."""
    return [x if isinstance(x, int) or (isinstance(x, str) and _LOC_OK.fullmatch(x)) else "?" for x in loc]


# ---- văn bản ngắn -----------------------------------------------------------------------------------------------------------


def tail(s: str, limit: int) -> str:
    b = s.encode("utf-8", "replace")
    return s if len(b) <= limit else b[-limit:].decode("utf-8", "ignore")


def head(s: str, limit: int) -> str:
    b = s.encode("utf-8", "replace")
    return s if len(b) <= limit else b[:limit].decode("utf-8", "ignore")


# ---- /run -------------------------------------------------------------------------------------------------------------------


@dataclass
class _Rec:
    status: str  # ok | wrong | timeout | runtime_error | memory | ran, hoặc "decoded" (chạy xong, chưa so)
    time_ms: int
    got: object = None
    has_got: bool = False
    error: "str | None" = None
    stdout: "str | None" = None


def _has_float(t) -> bool:
    return t.kind == "float" or (t.kind == "list" and _has_float(t.elem))


def _decode_value(output: str, t) -> "tuple[bool, object]":
    """`{"value": ...}` của fd 3 → (đúng kiểu `returns`?, giá trị đã coerce). Mọi thứ khác (không phải JSON, thiếu value, sai kiểu, NaN) là sai kiểu."""
    try:
        obj = json.loads(output)
    except (ValueError, RecursionError):
        return False, None
    if not isinstance(obj, dict) or "value" not in obj:
        return False, None
    v = obj["value"]
    if not check_value(t, v):
        return False, None
    return True, coerce(t, v)


def _interpret(r: dict, ret) -> _Rec:
    st = r.get("status")
    rec = _Rec("runtime_error", int(r.get("time_ms") or 0))
    stdout = r.get("stdout") or ""
    stderr = r.get("stderr") or ""
    if stdout:
        rec.stdout = tail(stdout, ERROR_BYTES)
    if st == "ok":
        good, value = _decode_value(r.get("output") or "", ret)
        if good:
            rec.status, rec.got, rec.has_got = "decoded", value, True
        else:
            rec.status, rec.error = "wrong", f"kiểu trả về không khớp: cần {ret}"
        return rec
    if st in ("timeout", "memory", "runtime_error"):
        rec.status = st
    # output_limit và mọi thứ lạ (load_error ở test không phải test đầu, ...) → runtime_error
    if stderr:
        rec.error = tail(stderr, ERROR_BYTES)
    elif st == "output_limit":
        rec.error = "output vượt giới hạn"
    return rec


def _results_of(reply: dict, n: int) -> list:
    results = reply.get("results")
    if not isinstance(results, list) or len(results) != n or not all(isinstance(r, dict) for r in results):
        raise JudgeInternalError(f"runner returned {len(results) if isinstance(results, list) else 'no'} results for {n} tests")
    return results


def _function_job(req: RunRequest, stdins: list, offset: int, budget: int = RUN_BUDGET) -> dict:
    return {
        "mode": "function",
        "language": req.language,
        "code": req.code,
        "function_name": req.signature.name,
        "tests": [{"id": f"t{offset + k}", "stdin": s} for k, s in enumerate(stdins)],
        "time_limit_ms": req.time_limit_ms,
        "memory_mb": req.memory_mb,
        "result_budget_bytes": budget,
    }


def _load_message(reply: dict, first: dict) -> "str | None":
    """Thông điệp nếu code không nạp được (runner báo lỗi biên dịch / nạp, hoặc test đầu `load_error`); không thì None."""
    ce = reply.get("compile_error")
    if ce:
        return str(ce)
    if first.get("status") == "load_error":
        return first.get("stderr") or "không nạp được code"
    return None


def _run_function_tests(req: RunRequest, stdins: list, runner: Runner) -> "tuple[str | None, list]":
    """(thông điệp nạp lỗi | None, kết quả thô từng test). Test đầu chạy một mình như "thăm dò": code không nạp được thì các test còn lại không chạy."""
    reply = runner(_function_job(req, stdins[:1], 0))
    if reply.get("compile_error"):
        return str(reply["compile_error"]), []
    first = _results_of(reply, 1)
    msg = _load_message(reply, first[0])
    if msg is not None:
        return msg, []
    results = list(first)
    if len(stdins) > 1:
        # ngân sách là của CẢ request: phần còn lại sau khi trừ trả lời của lượt thăm dò (đo theo byte đã mã hoá, như runner)
        left = max(RUN_BUDGET - frame_length(first[0]), 1)
        reply = runner(_function_job(req, stdins[1:], 1, left))
        if reply.get("compile_error"):
            return str(reply["compile_error"]), []
        results += _results_of(reply, len(stdins) - 1)
    return None, results


def _parse_bools(output: str, n: int) -> "list[bool] | None":
    try:
        v = json.loads(output)
    except (ValueError, RecursionError):
        return None
    if isinstance(v, list) and len(v) == n and all(isinstance(x, bool) for x in v):
        return v
    return None


def _run_check(req: RunRequest, runner: Runner, cases: list) -> list:
    """Một job `check` cho cả lô: danh sách bool theo `cases`. Checker lỗi / quá hạn / trả sai hình → mọi ca `False` (không ai được `ok` oan)."""
    stdin = json.dumps([{"inputs": i, "expected": e, "got": g} for i, e, g in cases])
    job = {
        "mode": "check",
        "language": "python",
        "code": req.checker.code,
        "function_name": None,
        "tests": [{"id": "check", "stdin": stdin}],
        "time_limit_ms": CHECK_TIME_LIMIT_MS,
        "memory_mb": CHECK_MEMORY_MB,
        "result_budget_bytes": CHECK_BUDGET,
    }
    reply = runner(job)
    if reply.get("compile_error"):
        return [False] * len(cases)
    (r,) = _results_of(reply, 1)
    if r.get("status") == "ok":
        verdicts = _parse_bools(r.get("output") or "", len(cases))
        if verdicts is not None:
            return verdicts
    return [False] * len(cases)


def process_run(req: RunRequest, runner: Runner) -> dict:
    sig = req.signature
    ret = parse_type(sig.returns)
    params = [parse_type(p.type) for p in sig.params]
    convert = [(pt, _has_float(pt)) for pt in params]
    inputs = [[coerce(pt, v) if fl else v for (pt, fl), v in zip(convert, t.inputs)] for t in req.tests]
    stdins = [json.dumps({"inputs": ins}) for ins in inputs]  # ASCII thuần (escape \uXXXX): khung gọn, không phụ thuộc mã hoá
    revealed = set(req.reveal)
    has_expected = ["expected" in t.model_fields_set for t in req.tests]
    ret_float = _has_float(ret)
    expected = [(coerce(ret, t.expected) if ret_float else t.expected) if h else None for t, h in zip(req.tests, has_expected)]

    custom = req.checker.type == "custom"
    if not custom:  # chỉ checker custom còn cần `inputs` (gửi lại cho job check); các bản đã parse lớn gấp ~4-9 lần body: thả trước khi chờ runner
        for t in req.tests:
            t.inputs = []
        inputs = None

    msg, raws = _run_function_tests(req, stdins, runner)
    compile_error = None
    if msg is not None:
        compile_error = head(msg, ERROR_BYTES)
        recs = [_Rec("runtime_error", 0) for _ in req.tests]
    else:
        recs = []
        for k in range(len(raws)):
            recs.append(_interpret(raws[k], ret))
            raws[k] = None  # thả `output` thô ngay khi đã giải mã
        pending = []
        for i, rec in enumerate(recs):
            if rec.status != "decoded":
                continue
            if not has_expected[i]:
                rec.status = "ran"
            elif custom:
                pending.append(i)
                continue
            else:
                rec.status = "ok" if compare(req.checker, expected[i], rec.got) else "wrong"
            if req.tests[i].group not in revealed:
                rec.got = None  # không ai cần `got` này nữa (nhóm ẩn, không phải ca của checker custom)
        if pending:
            verdicts = _run_check(req, runner, [(inputs[i], expected[i], recs[i].got) for i in pending])
            for i, v in zip(pending, verdicts):
                recs[i].status = "ok" if v else "wrong"
    results = []
    for i, (t, rec) in enumerate(zip(req.tests, recs)):
        item = {"id": t.id, "group": t.group, "status": rec.status, "time_ms": rec.time_ms}
        if t.group in revealed:
            if rec.has_got:
                item["got"] = rec.got
            if has_expected[i]:
                item["expected"] = expected[i]
            if rec.error:
                item["error"] = rec.error
            if rec.stdout:
                item["stdout"] = rec.stdout
        results.append(item)
        rec.got = None  # `got` lớn không giữ lâu hơn cần
    groups = group_counts(results)
    return {"judge_version": JUDGE_VERSION, "results": results, "groups": groups, "score": score(groups), "compile_error": compile_error}


# ---- /run_stdin -------------------------------------------------------------------------------------------------------------


def process_stdin(req: StdinRequest, runner: Runner) -> dict:
    job = {
        "mode": "stdin",
        "language": req.language,
        "code": req.code,
        "function_name": None,
        "tests": [{"id": f"t{i}", "stdin": t.stdin} for i, t in enumerate(req.tests)],
        "time_limit_ms": req.time_limit_ms,
        "memory_mb": req.memory_mb,
        "result_budget_bytes": STDIN_BUDGET,
    }
    reply = runner(job)
    msg = reply.get("compile_error")
    if msg:
        results = [{"id": t.id, "status": "runtime_error", "time_ms": 0, "stdout": "", "stderr": ""} for t in req.tests]
        return {"judge_version": JUDGE_VERSION, "compile_error": head(str(msg), STDIN_COMPILE_BYTES), "results": results}
    raws = _results_of(reply, len(req.tests))
    results = []
    for t, r in zip(req.tests, raws):
        st = r.get("status")
        status = st if st in ("ok", "timeout", "memory", "runtime_error") else "runtime_error"  # output_limit → runtime_error
        results.append(
            {
                "id": t.id, "status": status, "time_ms": int(r.get("time_ms") or 0),
                "stdout": (r.get("output") or "") if st == "ok" else "", "stderr": r.get("stderr") or "",
            }  # fmt: skip
        )
    return {"judge_version": JUDGE_VERSION, "compile_error": None, "results": results}


# ---- ghi log (chỉ số đếm) ----------------------------------------------------------------------------------------------------


def summarize_run(out: dict, language: str, tests: int, secs: float) -> str:
    counts: dict = {}
    for r in out["results"]:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return f"run language={language} tests={tests} statuses={counts} score={out['score']} compile_error={out['compile_error'] is not None} ms={secs * 1000:.0f}"


def summarize_stdin(out: dict, language: str, tests: int, secs: float) -> str:
    counts: dict = {}
    for r in out["results"]:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return f"run_stdin language={language} tests={tests} statuses={counts} compile_error={out['compile_error'] is not None} ms={secs * 1000:.0f}"
