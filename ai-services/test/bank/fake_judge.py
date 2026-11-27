"""FakeJudge: judge giả cho test dây chuyền. Chạy code fixture TRONG TIẾN TRÌNH (và `node` cho JavaScript): chỉ dùng với code tin cậy của fixture.

Mô phỏng đúng hình dạng request / response và ngữ nghĩa trạng thái của API thật bằng cách dùng lại chính `judge.api.service` (`validate_run`, `process_run`,
`process_stdin`): chỉ phần RUNNER (chạy code) là giả. Nhờ vậy `custom` / `ran`, 422 cho test chấm điểm thiếu `expected`, lọc `reveal`, trạng thái `wrong` khi
kiểu trả về sai... là hành vi thật. Body được tuần tự hoá giống `JudgeClient` rồi parse chặt như server, nên trần byte / số giá trị JSON cũng được kiểm.

Thời gian: runner KHÔNG đo giờ thật. `time_ms` mô phỏng theo nhãn lời giải (`register(solutions)` gán code → `Solution.label`):
    fake.time_ms["slow"] = lambda inputs: 2 * len(inputs[0])     # hàm của input (fn) hoặc của văn bản stdin (stdin)
    fake.time_ms["ref_a"] = [100, 900, 200]                       # lần gọi thứ n của CÙNG test lấy phần tử n mod 3 (để thử trung vị)
    fake.time_ms["ref_a:javascript"] = 40                         # khoá "<nhãn>:<ngôn ngữ>" ưu tiên hơn "<nhãn>"
    fake.default_time_ms = 5
`time_ms` > `time_limit_ms` của job → trạng thái `timeout` (code không chạy).

Lỗi: `fake.inject(JudgeUnavailable(503, "x"), ...)` xếp hàng ngoại lệ ném ở các lần gọi kế tiếp (trước khi xử lý); `fake.fail_always(exc)` ném mãi.
"""
import io
import json
import shutil
import subprocess
import sys
import traceback
from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import dataclass, field

from pydantic import ValidationError

from bank.schema import Solution
from judge.api.models import RunRequest, StdinRequest
from judge.api.service import parse_text, process_run, process_stdin, safe_loc, validate_run, validate_stdin
from judge.checker import run_custom_local
from judge.client import JudgeError
from judge.jsonsize import MAX_BODY_VALUES, count_json_values

MiB = 1024 * 1024
HAS_NODE = shutil.which("node") is not None

_JS_RUNNER = r"""
const fs = require("fs");
const job = JSON.parse(fs.readFileSync(0, "utf8"));
let f = null, loadError = null;
try {
  f = new Function(job.code + "\nreturn " + job.fn + ";")();
  if (typeof f !== "function") throw new Error("function not found");
} catch (e) { loadError = String((e && e.message) || e); }
const out = job.tests.map((stdin) => {
  if (loadError !== null) return { status: "load_error", stderr: loadError };
  try {
    const v = f(...JSON.parse(stdin).inputs);
    return { status: "ok", output: JSON.stringify({ value: v === undefined ? null : v }) };
  } catch (e) { return { status: "runtime_error", stderr: String((e && e.stack) || e).slice(0, 500) }; }
});
process.stdout.write(JSON.stringify(out));
"""


@dataclass
class Call:
    path: str  # /run | /run_stdin
    language: str
    tests: int
    body_bytes: int
    body_values: int
    time_limit_ms: int
    memory_mb: int
    request: "dict | None" = field(default=None, repr=False)  # chỉ khi record_requests=True


def _raw(status: str, *, time_ms: int = 0, output: str = "", stderr: str = "") -> dict:
    return {
        "status": status, "time_ms": time_ms, "max_rss_kb": 1000, "exit_code": 0 if status == "ok" else 1, "signal": None,
        "output": output, "stdout": "", "stderr": stderr,
    }  # fmt: skip


def _to_json_value(v):
    """Giống harness: tuple → list."""
    if isinstance(v, (tuple, list)):
        return [_to_json_value(x) for x in v]
    return v


class FakeJudge:
    def __init__(self, *, time_ms: "dict | None" = None, default_time_ms: int = 5, max_body_bytes: int = 8 * MiB, record_requests: bool = False, stdin_enabled: bool = True):
        self.time_ms: dict = dict(time_ms or {})
        self.default_time_ms = default_time_ms
        self.max_body_bytes = max_body_bytes
        self.record_requests = record_requests
        self.stdin_enabled = stdin_enabled
        self.labels: dict[str, str] = {}
        self.calls: list[Call] = []
        self._queue: deque = deque()
        self._always: "Exception | None" = None
        self._seen: Counter = Counter()
        self._compiled: dict[str, object] = {}

    # ---- cấu hình ----------------------------------------------------------------------------------------------------------
    def register(self, solutions: "Iterable[Solution]") -> "FakeJudge":
        for s in solutions:
            self.labels[s.code] = s.label
        return self

    def inject(self, *errors: Exception) -> None:
        self._queue.extend(errors)

    def fail_always(self, error: "Exception | None") -> None:
        self._always = error

    def calls_to(self, path: str) -> list[Call]:
        return [c for c in self.calls if c.path == path]

    def version(self) -> dict:
        return {"judge_version": "1.0.0", "build_id": "fake-judge", "toolchains": {}}

    # ---- API -------------------------------------------------------------------------------------------------------------------
    def run(self, req: dict) -> dict:
        obj = self._receive("/run", req, check_values=True)
        try:
            model = RunRequest.model_validate(obj)
        except ValidationError as e:
            raise JudgeError(422, [{"loc": ["body", *safe_loc(err["loc"])], "type": err["type"]} for err in e.errors()]) from None
        errors = validate_run(model)
        if errors:
            raise JudgeError(422, errors)
        return process_run(model, self._runner)

    def run_stdin(self, req: dict) -> dict:
        if not self.stdin_enabled:
            raise JudgeError(404, "Not Found")
        obj = self._receive("/run_stdin", req, check_values=False)
        try:
            model = StdinRequest.model_validate(obj)
        except ValidationError as e:
            raise JudgeError(422, [{"loc": ["body", *safe_loc(err["loc"])], "type": err["type"]} for err in e.errors()]) from None
        errors = validate_stdin(model)
        if errors:
            raise JudgeError(422, errors)
        return process_stdin(model, self._runner)

    def _receive(self, path: str, req: dict, *, check_values: bool) -> object:
        if self._queue:
            raise self._queue.popleft()
        if self._always is not None:
            raise self._always
        body = json.dumps(req, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogatepass")  # = JudgeClient._call
        values = count_json_values(body)
        tests = req.get("tests") if isinstance(req, dict) else None
        self.calls.append(
            Call(
                path, str(req.get("language")), len(tests) if isinstance(tests, list) else 0, len(body), values,
                int(req.get("time_limit_ms") or 0), int(req.get("memory_mb") or 0), req if self.record_requests else None,
            )  # fmt: skip
        )
        if len(body) > self.max_body_bytes:
            raise JudgeError(413, "request too large")
        if check_values and values > MAX_BODY_VALUES:
            raise JudgeError(413, "too many JSON values")
        try:
            return parse_text(body.decode("utf-8", "surrogatepass"))
        except (ValueError, RecursionError):
            raise JudgeError(422, [{"loc": ["body"], "type": "json_invalid"}]) from None

    # ---- runner giả ---------------------------------------------------------------------------------------------------------------
    def _runner(self, job: dict) -> dict:
        if job.get("op") == "ping":
            return {"ok": True}
        mode = job["mode"]
        if mode == "check":
            cases = json.loads(job["tests"][0]["stdin"])
            out = run_custom_local(job["code"], [(c["inputs"], c["expected"], c["got"]) for c in cases])
            return {"compile_error": None, "results": [{"id": job["tests"][0]["id"], **_raw("ok", output=json.dumps(out))}]}
        if mode == "function":
            return {"compile_error": None, "results": self._function(job)}
        if mode == "stdin":
            return self._stdin(job)
        raise AssertionError(f"unknown job mode {mode!r}")

    def _simulated_ms(self, code: str, language: str, arg, stdin_key: str) -> int:
        label = self.labels.get(code, "")
        spec = self.time_ms.get(f"{label}:{language}", self.time_ms.get(label, self.default_time_ms))
        if callable(spec):
            return int(spec(arg))
        if isinstance(spec, (list, tuple)):
            key = (label, language, stdin_key)
            n = self._seen[key]
            self._seen[key] += 1
            return int(spec[n % len(spec)])
        return int(spec)

    def _function(self, job: dict) -> list:
        language = job["language"]
        times = [self._simulated_ms(job["code"], language, json.loads(t["stdin"])["inputs"], t["stdin"]) for t in job["tests"]]
        run = [i for i, ms in enumerate(times) if ms <= job["time_limit_ms"]]  # quá hạn mô phỏng: KHÔNG chạy code (lời giải chậm thật sẽ chạy hàng chục giây)
        if language == "javascript":
            if not HAS_NODE:
                raise RuntimeError("node is not available for the JavaScript fake")
            raw = dict(zip(run, self._node({**job, "tests": [job["tests"][i] for i in run]}) if run else []))
        else:
            raw = {i: self._python_function(job, job["tests"][i]["stdin"]) for i in run}
        results: list = []
        for i, t in enumerate(job["tests"]):
            if i not in raw:
                r = _raw("timeout", time_ms=job["time_limit_ms"])
            else:
                r = {**raw[i], "time_ms": times[i]} if raw[i]["status"] == "ok" else raw[i]
            results.append({"id": t["id"], **r})
        return results

    def _python_function(self, job: dict, stdin: str) -> dict:
        ns: dict = {"__name__": "solution"}
        try:
            exec(self._code(job["code"]), ns)
            fn = ns[job["function_name"]]
            if not callable(fn):
                raise TypeError("not callable")
        except BaseException as e:  # noqa: BLE001
            return _raw("load_error", stderr=f"{type(e).__name__}: {e}")
        try:
            value = _to_json_value(fn(*json.loads(stdin)["inputs"]))
            return _raw("ok", output=json.dumps({"value": value}, allow_nan=False))
        except Exception:  # noqa: BLE001  (gồm giá trị không đổi được sang JSON, như harness)
            return _raw("runtime_error", stderr=traceback.format_exc()[-500:])

    def _node(self, job: dict) -> list:
        payload = json.dumps({"code": job["code"], "fn": job["function_name"], "tests": [t["stdin"] for t in job["tests"]]})
        proc = subprocess.run(["node", "-e", _JS_RUNNER], input=payload, capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            raise RuntimeError(f"node harness crashed: {proc.stderr[-300:]}")
        return [_raw(r["status"], output=r.get("output", ""), stderr=r.get("stderr", "")) for r in json.loads(proc.stdout)]

    def _code(self, source: str):
        compiled = self._compiled.get(source)
        if compiled is None:
            compiled = self._compiled[source] = compile(source, "solution.py", "exec")
        return compiled

    def _stdin(self, job: dict) -> dict:
        if job["language"] != "python3":
            raise NotImplementedError("FakeJudge runs python3 stdin solutions only")
        try:
            code = self._code(job["code"])
        except SyntaxError as e:
            return {"compile_error": f"SyntaxError: {e.msg} (line {e.lineno})", "results": []}
        results = []
        for t in job["tests"]:
            ms = self._simulated_ms(job["code"], "python3", t["stdin"], t["stdin"])
            if ms > job["time_limit_ms"]:
                results.append({"id": t["id"], **_raw("timeout", time_ms=job["time_limit_ms"])})
            else:
                results.append({"id": t["id"], **self._run_stdin_test(code, t["stdin"], ms)})
        return {"compile_error": None, "results": results}

    @staticmethod
    def _run_stdin_test(code, stdin: str, ms: int) -> dict:
        sink = io.BytesIO()
        out = io.TextIOWrapper(sink, encoding="utf-8", write_through=True)  # giữ tham chiếu: wrapper bị thu gom sẽ đóng `sink`
        old = sys.stdin, sys.stdout, sys.stderr
        sys.stdin, sys.stdout, sys.stderr = io.TextIOWrapper(io.BytesIO(stdin.encode("utf-8")), encoding="utf-8"), out, io.StringIO()
        status, stderr = "ok", ""
        try:
            exec(code, {"__name__": "__main__"})
        except SystemExit as e:
            if e.code not in (None, 0):
                status, stderr = "runtime_error", f"exit {e.code}"
        except BaseException:  # noqa: BLE001
            status, stderr = "runtime_error", traceback.format_exc()[-500:]
        finally:
            sys.stdin, sys.stdout, sys.stderr = old
        out.flush()
        return _raw(status, time_ms=ms, output=sink.getvalue().decode("utf-8", "replace") if status == "ok" else "", stderr=stderr)
