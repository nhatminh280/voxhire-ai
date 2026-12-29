"""Sandboxed code-runner microservice (POC, no nsjail).

The runner only executes code; it never sees expected outputs.
"""
import math
import os
import pwd
import resource
import shutil
import signal
import subprocess
import threading
import time
import uuid
from typing import List, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from languages import LANGUAGES, Language

RUNS_DIR = os.environ.get("RUNS_DIR", "/tmp/runs")
MAX_CONCURRENT = 2
MAX_TESTS = 20
MAX_CODE_BYTES = 64 * 1024
MAX_STDIN_BYTES = 1024 * 1024
MAX_OUTPUT_BYTES = 64 * 1024
COMPILE_TIMEOUT_S = 10
CHILD_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

MB = 1024 * 1024

app = FastAPI(title="voxhire-code-runner")
_slots = threading.BoundedSemaphore(MAX_CONCURRENT)

# Drop to the unprivileged `runner` user when we are root and the user exists.
try:
    _pw = pwd.getpwnam("runner")
    RUN_UID, RUN_GID = (_pw.pw_uid, _pw.pw_gid) if os.getuid() == 0 else (None, None)
except KeyError:
    RUN_UID = RUN_GID = None


class TestCase(BaseModel):
    stdin: str = ""


class Limits(BaseModel):
    time_ms: int = Field(2000, ge=100, le=10000)
    memory_mb: int = Field(256, ge=32, le=1024)


class RunRequest(BaseModel):
    language: str
    code: str
    tests: List[TestCase] = Field(default_factory=list)
    limits: Limits = Field(default_factory=Limits)


def _available(lang: Language) -> bool:
    cmds = [lang.run_cmd[0]] + ([lang.compile_cmd[0]] if lang.compile_cmd else [])
    return all(c.startswith("./") or shutil.which(c) for c in cmds)


AVAILABLE = [name for name, lang in LANGUAGES.items() if _available(lang)]


def _preexec(cpu_s: Optional[int], as_bytes: Optional[int], fsize: int):
    def fn():
        os.setsid()
        if RUN_GID is not None:
            os.setgroups([])
            os.setgid(RUN_GID)
            os.setuid(RUN_UID)
        if cpu_s is not None:
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s + 1))
        if as_bytes is not None:
            resource.setrlimit(resource.RLIMIT_AS, (as_bytes, as_bytes))
        resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
        resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    return fn


def _drain(stream, buf: bytearray):
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        room = MAX_OUTPUT_BYTES - len(buf)
        if room > 0:
            buf += chunk[:room]
    stream.close()


def _feed(stream, data: bytes):
    try:
        stream.write(data)
    except (BrokenPipeError, OSError):
        pass
    try:
        stream.close()
    except OSError:
        pass


def _kill_group(pgid: int):
    """SIGKILL the whole process group and wait (briefly) until it is gone,
    so lingering children do not keep consuming the runner's NPROC budget."""
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.02)


def _execute(cmd, cwd, env, stdin: bytes, wall_s: float, cpu_s, as_bytes, fsize):
    """Run one process; returns dict with stdout/stderr/exit/time/flags."""
    start = time.monotonic()
    p = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, preexec_fn=_preexec(cpu_s, as_bytes, fsize),
        close_fds=True,
    )
    out, err = bytearray(), bytearray()
    threads = [
        threading.Thread(target=_drain, args=(p.stdout, out), daemon=True),
        threading.Thread(target=_drain, args=(p.stderr, err), daemon=True),
        threading.Thread(target=_feed, args=(p.stdin, stdin), daemon=True),
    ]
    for t in threads:
        t.start()

    timer_fired = threading.Event()

    def on_timeout():
        timer_fired.set()
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    timer = threading.Timer(wall_s, on_timeout)
    timer.start()
    _, status, rusage = os.wait4(p.pid, 0)
    elapsed_ms = int((time.monotonic() - start) * 1000)
    timer.cancel()
    p.returncode = os.waitstatus_to_exitcode(status)
    # Kill anything the program left behind in its group (forks etc.).
    _kill_group(p.pid)
    for t in threads:
        t.join(timeout=2)
    cpu_used = rusage.ru_utime + rusage.ru_stime
    return {
        "stdout": out.decode("utf-8", "replace"),
        "stderr": err.decode("utf-8", "replace"),
        "exit_code": p.returncode,
        "time_ms": elapsed_ms,
        "wall_timed_out": timer_fired.is_set(),
        "cpu_s": cpu_used,
    }


OOM_MARKERS = ("MemoryError", "std::bad_alloc", "OutOfMemoryError",
               "JavaScript heap out of memory", "Array buffer allocation failed")


def _classify(r: dict, cpu_limit_s: int) -> dict:
    code = r["exit_code"]
    # SIGXCPU only comes from RLIMIT_CPU; a SIGKILL near the CPU budget is the hard limit.
    cpu_killed = code == -signal.SIGXCPU or (
        code == -signal.SIGKILL and r["cpu_s"] >= cpu_limit_s - 0.05)
    timed_out = r["wall_timed_out"] or cpu_killed
    memory_exceeded = (not timed_out) and (
        any(m in r["stderr"] for m in OOM_MARKERS) or code == -signal.SIGKILL
    )
    return {
        "stdout": r["stdout"],
        "stderr": r["stderr"],
        "exit_code": code,
        "time_ms": r["time_ms"],
        "timed_out": timed_out,
        "memory_exceeded": memory_exceeded,
    }


@app.get("/health")
def health():
    return {"ok": True, "languages": AVAILABLE}


@app.post("/run")
def run(req: RunRequest):
    lang = LANGUAGES.get(req.language)
    if lang is None or req.language not in AVAILABLE:
        raise HTTPException(501, f"language not supported: {req.language}")
    if len(req.tests) > MAX_TESTS:
        raise HTTPException(422, f"at most {MAX_TESTS} tests")
    if len(req.code.encode()) > MAX_CODE_BYTES:
        raise HTTPException(422, "code exceeds 64 KB")
    if any(len(t.stdin.encode()) > MAX_STDIN_BYTES for t in req.tests):
        raise HTTPException(422, "stdin exceeds 1 MB")
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, "runner busy")
    try:
        return _run(lang, req)
    finally:
        _slots.release()


def _run(lang: Language, req: RunRequest) -> dict:
    run_id = uuid.uuid4().hex
    workdir = os.path.join(RUNS_DIR, run_id)
    os.makedirs(workdir, mode=0o700)
    try:
        if RUN_UID is not None:
            os.chown(workdir, RUN_UID, RUN_GID)
        src = os.path.join(workdir, lang.file_name)
        with open(src, "w", encoding="utf-8") as f:
            f.write(req.code)
        if RUN_UID is not None:
            os.chown(src, RUN_UID, RUN_GID)

        env = {"PATH": CHILD_PATH, "HOME": workdir, "LANG": "C.UTF-8"}
        memory_mb = lang.memory_override_mb or req.limits.memory_mb

        compile_res = {"ok": True, "stderr": "", "time_ms": 0}
        if lang.compile_cmd:
            r = _execute(lang.compile_cmd, workdir, env, b"", COMPILE_TIMEOUT_S,
                         cpu_s=COMPILE_TIMEOUT_S + 1, as_bytes=None, fsize=64 * MB)
            stderr = r["stderr"] if not r["wall_timed_out"] else r["stderr"] + "\ncompile timed out"
            compile_res = {"ok": r["exit_code"] == 0 and not r["wall_timed_out"],
                           "stderr": stderr, "time_ms": r["time_ms"]}
            if not compile_res["ok"]:
                return {"compile": compile_res, "results": [
                    {"stdout": "", "stderr": "compile error", "exit_code": None,
                     "time_ms": 0, "timed_out": False, "memory_exceeded": False}
                    for _ in req.tests]}

        time_s = req.limits.time_ms * lang.time_mult / 1000
        cpu_s = math.ceil(time_s) + 1
        wall_s = time_s * 2 + 1
        as_bytes = (lang.address_space_mb or memory_mb) * MB
        cmd = [c.replace("{memory_mb}", str(memory_mb)) for c in lang.run_cmd]

        results = []
        for t in req.tests:
            r = _execute(cmd, workdir, env, t.stdin.encode(), wall_s,
                         cpu_s=cpu_s, as_bytes=as_bytes, fsize=1 * MB)
            results.append(_classify(r, cpu_s))
        return {"compile": compile_res, "results": results}
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
