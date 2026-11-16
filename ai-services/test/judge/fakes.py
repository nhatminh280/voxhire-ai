"""Đồ dùng chung của test API judge: runner giả (`LocalRunner`), dựng request, khoá giả. Khoá dưới đây chỉ là chuỗi giả của test."""
import json
import threading
import time
import traceback

from fastapi.testclient import TestClient

from judge.api.app import create_app
from judge.checker import run_custom_local

KEY = "unit-test-key-0123456789abcdef"
HDR = {"X-Service-Key": KEY}
MiB = 1024 * 1024

TWO_SUM = {
    "name": "solution",
    "params": [{"name": "nums", "type": "list[int]"}, {"name": "target", "type": "int"}],
    "returns": "list[int]",
}
GOOD = (
    "def solution(nums, target):\n"
    "    seen = {}\n"
    "    for i, x in enumerate(nums):\n"
    "        if target - x in seen:\n"
    "            return [seen[target - x], i]\n"
    "        seen[x] = i\n"
)
ECHO_SIG = {"name": "solution", "params": [{"name": "x", "type": "int"}], "returns": "int"}


# ---------------------------------------------------------------------------------------------------------------- runner giả


def raw(status="ok", value=None, *, time_ms=5, stderr="", stdout="", output=None, exit_code=None, signal=None, has_value=True):
    """Một phần tử `results` của JobResult (thiếu `id`)."""
    if output is None:
        output = json.dumps({"value": value}) if (status == "ok" and has_value) else ""
    if exit_code is None:
        exit_code = 0 if status == "ok" else (4 if status == "load_error" else 1)
    return {
        "status": status, "time_ms": time_ms, "max_rss_kb": 1000, "exit_code": exit_code, "signal": signal,
        "output": output, "stdout": stdout, "stderr": stderr,
    }  # fmt: skip


class LocalRunner:
    """Runner giả: mode function (chỉ Python) exec code ngay trong tiến trình test; mode check chạy `run_custom_local`; mode stdin trả `stdin_result`.
    `overrides`: {"t3": {...}} (id test theo vị trí trong request) trộn đè lên kết quả thật. `jobs` ghi lại mọi job đã nhận."""

    def __init__(self, overrides=None, stdin_result=None, check_result=None, delay=0.0):
        self.jobs: list = []
        self.overrides = overrides or {}
        self.stdin_result = stdin_result
        self.check_result = check_result
        self.delay = delay
        self._lock = threading.Lock()

    def __call__(self, job: dict) -> dict:
        with self._lock:
            self.jobs.append(job)
        if job.get("op") == "ping":
            return {"ok": True, "workers": 1, "busy": 0}
        if self.delay:
            time.sleep(self.delay)
        if job["mode"] == "check":
            return self._check(job)
        if job["mode"] == "stdin":
            return self.stdin_result(job) if self.stdin_result else {"compile_error": None, "results": []}
        return self._function(job)

    def _function(self, job: dict) -> dict:
        ns: dict = {"__name__": "solution"}
        try:
            exec(compile(job["code"], "solution.py", "exec"), ns)
            fn = ns[job["function_name"]]
            if not callable(fn):
                raise TypeError("not callable")
            loaded = None
        except BaseException as e:  # noqa: BLE001
            loaded = f"{type(e).__name__}: {e}"
        results = []
        for t in job["tests"]:
            if loaded is not None:
                r = raw("load_error", stderr=loaded)
            else:
                try:
                    r = raw("ok", fn(*json.loads(t["stdin"])["inputs"]))
                except Exception:  # noqa: BLE001
                    r = raw("runtime_error", stderr=traceback.format_exc()[-600:])
            r.update(self.overrides.get(t["id"], {}))
            results.append({"id": t["id"], **r})
        return {"compile_error": None, "results": results}

    def _check(self, job: dict) -> dict:
        if self.check_result is not None:
            return self.check_result(job)
        cases = json.loads(job["tests"][0]["stdin"])
        out = run_custom_local(job["code"], [(c["inputs"], c["expected"], c["got"]) for c in cases])
        return {"compile_error": None, "results": [{"id": job["tests"][0]["id"], **raw("ok", output=json.dumps(out))}]}

    @property
    def function_jobs(self) -> list:
        return [j for j in self.jobs if j.get("mode") == "function"]


def make_client(runner=None, *, allow_stdin=False, **kw) -> TestClient:
    return TestClient(create_app(runner or LocalRunner(), KEY, allow_stdin, **kw))


def case(i, group="basic", inputs=None, **kw):
    t = {"id": f"{group}/{i:03d}", "group": group, "inputs": inputs if inputs is not None else [[2, 7, 11, 15], 9]}
    if "expected" in kw:
        t["expected"] = kw["expected"]
    return t


def req(tests, *, code=GOOD, signature=TWO_SUM, language="python", checker=None, time_limit_ms=1500, memory_mb=256, reveal=()):
    r = {
        "language": language, "code": code, "signature": signature, "tests": tests,
        "time_limit_ms": time_limit_ms, "memory_mb": memory_mb, "reveal": list(reveal),
    }  # fmt: skip
    if checker is not None:
        r["checker"] = checker
    return r


def post(c, body, headers=HDR, path="/run"):
    return c.post(path, content=json.dumps(body), headers={**headers, "Content-Type": "application/json"})


def paths(resp) -> list:
    return [(tuple(e["loc"]), e["type"]) for e in resp.json()["detail"]]
