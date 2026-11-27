"""`calibrate`: đặt giới hạn thời gian theo MÁY CHẤM THẬT (hợp đồng v2 mục 7.2): chạy `ref_a` (`hidden.ref_code`) của mọi bài trong gói trên judge của máy đó.

    calibrate(bundle, judge, reps=3) -> {bank_version, judge_version, build_id, verified_build_id, build_id_warning, host, measured_at, reps, problems, unsupported}
    problems:    [{id, version, language, ref_time_ms, time_limit_ms}]                      BE lưu `time_limit_ms` theo máy
    unsupported: [{id, version, language, ref_time_ms, formula_limit_ms, reason}]           máy này không chấm được bài / ngôn ngữ đó

Cùng công thức với `steps.measure_time` (`steps.ref_and_limit`): trung vị mỗi test của nhóm `large` qua `reps` lần chạy, lấy max qua các test, `time_limit_ms = max(1000, ceil(3 × ref))`.
Khác một điều (M4): `measure_time` đo nhóm `large` CỘNG mọi input `stress_large` (siêu tập); `calibrate` chỉ có nhóm `large` CUỐI CÙNG trong gói (input stress không nằm trong gói). Nên trên cùng một máy
giới hạn đã calibrate ≤ giới hạn đã kiểm định (chênh lệch là do tập đo, không do máy); BAO-CAO có caveat tương ứng.
Tuần tự (một bài, một ngôn ngữ, một lần chạy tại một thời điểm: đo giờ cần judge rảnh). Chạy với hạn dư dả 20 000 ms và KHÔNG gửi `expected` (chỉ đo giờ); đáp án nhận về được so với
`expected` của gói bằng checker của bài, để biết `ref_a` vẫn đúng trên máy này.

Bản judge (M8): gói ghi `judge_build_id` của bản judge đã kiểm định (đã đo `ref_time_ms`); `build_id` của kết quả là bản judge của máy này. Khác nhau (hoặc gói không ghi) thì `build_id_warning` có
nội dung và CLI in một dòng `warning:`; vẫn đo và vẫn ghi (số đo là số của máy này), chỉ để người nhập gói biết hai bên không cùng mã judge.

Giới hạn tính ra > 20 000 ms (trần của API) thì bài / ngôn ngữ đó là `unsupported` (không bao giờ kẹp: giới hạn thật ngắn hơn công thức sẽ loại nhầm lời giải đúng). Cũng `unsupported`
khi `ref_a` không chạy được trên máy này (quá hạn 20 000 ms, lỗi chạy, sai đáp án, test quá cỡ không gửi được); `reason` chỉ có mã test và số đếm. Lỗi của JUDGE (HTTP khác 200, 503 sau khi
thử lại) KHÔNG được ghi là `unsupported`: `runs.RunError` được ném ra.
"""
import json
import os
import platform
import statistics
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from pydantic import ValidationError

from bank.schema import Solution
from bank.verify import runs, steps
from bank.verify.runs import BatchLimits, JudgeLike
from judge.checker import CheckerSpec
from judge.types import Signature

LANGUAGES = ("python", "javascript")
MEASURE_LIMIT_MS = steps.MAX_TIME_LIMIT_MS  # hạn khi đo (như `gen_time_limit_ms` của dây chuyền) = trần của API


class CalibrateError(ValueError):
    """Tệp gói kho không đọc được hoặc thiếu trường cần cho `calibrate`."""


class _Problem:
    """Vừa đủ cho `runs.run_solution` / `runs.same_all` (chúng chỉ đọc `meta.signature`, `meta.memory_mb`, `checker_spec()`)."""

    def __init__(self, signature: Signature, memory_mb: int, spec: CheckerSpec):
        self.meta = SimpleNamespace(signature=signature, memory_mb=memory_mb)
        self._spec = spec

    def checker_spec(self) -> CheckerSpec:
        return self._spec


def _load(bundle: Path) -> dict:
    try:
        data = json.loads(Path(bundle).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CalibrateError(f"bank file not found: {bundle}") from None
    except (OSError, ValueError) as e:
        raise CalibrateError(f"cannot read the bank file {bundle} ({type(e).__name__})") from None
    if not isinstance(data, dict) or not isinstance(data.get("bank_version"), str) or not isinstance(data.get("problems"), list):
        raise CalibrateError(f"{bundle} is not a bank bundle (needs bank_version and problems)")
    return data


def _problem(p: object) -> "tuple[_Problem, list[dict], dict]":
    """(problem cho run_solution, test nhóm large, ref_code) của một bài trong gói."""
    try:
        pid = p["id"]  # type: ignore[index]
        large = p["tests"]["large"]  # type: ignore[index]
        ref_code = p["hidden"]["ref_code"]  # type: ignore[index]
        if not isinstance(large, list) or not large or not isinstance(ref_code, dict) or not isinstance(p["languages"], list):  # type: ignore[index]
            raise ValueError
        model = _Problem(Signature.model_validate(p["signature"]), int(p.get("memory_mb", 256)), CheckerSpec.model_validate(p["checker"]))  # type: ignore[index, union-attr]
    except (KeyError, TypeError, ValueError, ValidationError):
        shown = p.get("id") if isinstance(p, dict) else None
        raise CalibrateError(f"problem {shown!r} in the bank is malformed (needs id, signature, checker, languages, tests.large and hidden.ref_code)") from None
    if not isinstance(pid, str):
        raise CalibrateError("a problem in the bank has no id")
    return model, large, ref_code


def _measure(judge: JudgeLike, problem: _Problem, language: str, code: str, large: list[dict], reps: int, limits: "BatchLimits | None") -> "tuple[int, int] | str":
    """(ref_time_ms, giới hạn theo công thức) hoặc lý do `ref_a` không chạy được."""
    sol = Solution(id=f"ref_a.{language}", kind="fn", language=language, code=code, origin="claude", label="ref_a")
    inputs, expected, names = [t["inputs"] for t in large], [t["expected"] for t in large], [t["id"] for t in large]
    samples: list[list[int]] = [[] for _ in large]
    for _ in range(reps):
        outs = runs.run_solution(judge, problem, sol, inputs, MEASURE_LIMIT_MS, expected=expected, limits=limits)  # không gửi expected: chỉ để ước cỡ output khi chia lô
        for k, (name, o) in enumerate(zip(names, outs)):
            if o.note == "oversized":
                return f"test {name} is too large to send to the judge"
            if o.status == "timeout":
                return f"timeout on {name} (more than {MEASURE_LIMIT_MS} ms)"
            if o.status != "ok":
                return f"{o.status} on {name}"
            samples[k].append(o.time_ms)
        verdicts = runs.same_all(problem, [(t["inputs"], t["expected"], o.value) for t, o in zip(large, outs)])
        wrong = [name for name, ok in zip(names, verdicts) if not ok]
        if wrong:
            return f"wrong answer on {wrong[0]} ({len(wrong)} of {len(names)} large tests)"
    return steps.ref_and_limit(max(statistics.median(s) for s in samples))


def calibrate(bundle: Path, judge: JudgeLike, reps: int = 3, *, limits: "BatchLimits | None" = None) -> dict:
    """Đo `ref_a` của mọi bài / ngôn ngữ trong gói trên `judge` (xem docstring của module). `limits`: cách chia lô / thử lại 503 (test đặt không chờ)."""
    if reps < 1:
        raise ValueError("reps must be at least 1")
    data = _load(bundle)
    version = getattr(judge, "version", None)
    info = version() if callable(version) else {}
    done: list[dict] = []
    unsupported: list[dict] = []
    for p in data["problems"]:
        problem, large, ref_code = _problem(p)
        languages = [lang for lang in LANGUAGES if lang in p["languages"]]
        for language in languages:
            code = ref_code.get(language)
            if not isinstance(code, str) or not code.strip():
                raise CalibrateError(f"{p['id']}: hidden.ref_code has no {language} reference")
        for language in languages:
            row = {"id": p["id"], "version": p.get("version", 1), "language": language}
            result = _measure(judge, problem, language, ref_code[language], large, reps, limits)
            if isinstance(result, str):
                unsupported.append({**row, "ref_time_ms": None, "formula_limit_ms": None, "reason": result})
                continue
            ref, limit = result
            if limit > steps.MAX_TIME_LIMIT_MS:
                unsupported.append({**row, "ref_time_ms": ref, "formula_limit_ms": limit, "reason": f"time limit would be {limit} ms, above the API maximum {steps.MAX_TIME_LIMIT_MS} ms (ref_a needs {ref} ms on large)"})
            else:
                done.append({**row, "ref_time_ms": ref, "time_limit_ms": limit})
    build_id = str(info.get("build_id", "unknown"))
    verified = data.get("judge_build_id")
    verified = verified if isinstance(verified, str) and verified else None
    warning = None
    if verified is None:
        warning = "the bank file does not record the judge build it was verified with (judge_build_id), so this judge cannot be compared with the verification judge"
    elif verified != build_id:
        warning = f"this judge is build {build_id} but the bank was measured in its verification with build {verified}: the reference times were taken on different judge code"
    return {
        "bank_version": data["bank_version"],
        "judge_version": str(info.get("judge_version", "unknown")),
        "build_id": build_id,
        "verified_build_id": verified,
        "build_id_warning": warning,
        "host": {"name": platform.node() or "unknown", "platform": platform.platform(), "cpus": os.cpu_count() or 1},
        "measured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reps": reps,
        "problems": done,
        "unsupported": unsupported,
    }  # fmt: skip
