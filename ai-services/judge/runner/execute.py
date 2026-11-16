"""Chạy một job (chuỗi test) trong sandbox: mỗi test một tiến trình `jail`, một thư mục làm việc mới, đọc pipe có trần.

Chỉ stdlib (runner không cài pydantic). Mô hình tin cậy: ứng viên chạy cùng uid với runner nên mọi cách chạm tới runner phải bị
chặn ở `jail` (seccomp: kill / ptrace / pidfd... ) và ở đây (`harden_runner`: PR_SET_DUMPABLE=0 để /proc/<runner> thuộc root).
"""
import ctypes
import os
import selectors
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from .limits import (
    OUTPUT_CAP_FUNCTION,
    OUTPUT_CAP_STDIN,
    STDERR_TAIL,
    STDERR_TOTAL_CAP,
    STDOUT_TAIL,
    STDOUT_TOTAL_CAP,
    Limits,
    run_limits,
)

JAIL_PATH = os.environ.get("JUDGE_JAIL", "/opt/judge/bin/jail")
WORK_ROOT = os.environ.get("JUDGE_WORK", "/work")

# Môi trường tối thiểu của tiến trình con (không kế thừa gì từ runner: không khoá, không đường dẫn).
CHILD_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "PYTHONHASHSEED": "0",
    "HOME": "/nonexistent",
}

MEMORY_MARKERS = ("MemoryError", "std::bad_alloc", "JavaScript heap out of memory", "OutOfMemoryError")
REPORT_CAP = 4096
EXIT_LOAD_ERROR = 4  # harness function: lỗi nạp code
READ_CHUNK = 256 * 1024
POLL_S = 0.002  # chu kỳ thăm dò khi không có pidfd
DRAIN_GRACE_S = 2.0  # sau khi tiến trình thoát, chờ tối đa ngần này cho pipe EOF
STDIN_CHUNK = 64 * 1024
RM_ATTEMPTS = 3

_PR_SET_DUMPABLE = 4
_hardened = False


def harden_runner() -> None:
    """Runner không dumpable: ứng viên (cùng uid) không đọc/ghi được /proc/<runner>/{mem,fd,environ} dù Yama ptrace_scope = 0."""
    global _hardened
    if _hardened:
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_DUMPABLE) failed")
    _hardened = True


class _Tail:
    """Giữ N byte cuối (hoặc đầu) của một luồng, đếm tổng byte đã thấy."""

    def __init__(self, keep: int, head: bool = False):
        self.keep, self.head, self.total = keep, head, 0
        self.buf = bytearray()

    def add(self, chunk: bytes) -> None:
        self.total += len(chunk)
        if self.head:
            if len(self.buf) < self.keep:
                self.buf += chunk[: self.keep - len(self.buf)]
        else:
            self.buf += chunk
            if len(self.buf) > 2 * self.keep:
                del self.buf[: -self.keep]

    def text(self) -> str:
        data = bytes(self.buf if self.head else self.buf[-self.keep :])
        return data.decode("utf-8", "replace")


class _Full:
    """Giữ toàn bộ (tới trần); quá trần thì không giữ thêm nhưng vẫn đếm."""

    def __init__(self, cap: int):
        self.cap, self.total = cap, 0
        self.buf = bytearray()

    def add(self, chunk: bytes) -> None:
        self.total += len(chunk)
        if len(self.buf) < self.cap:
            self.buf += chunk[: self.cap - len(self.buf)]


def _killpg(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _report_value(report: "_Full", key: str) -> "int | None":
    for line in bytes(report.buf).decode("ascii", "replace").splitlines():
        k, _, v = line.partition(" ")
        if k == key and v.strip().lstrip("-").isdigit():
            return int(v)
    return None


def _kill_candidate(jail_pid: int, report: "_Full") -> None:
    """Kill nhóm tiến trình của ứng viên (C); `jail` (J, nhóm riêng) còn sống để thu xác và báo rss. Chưa biết pid C thì kill J."""
    cpid = _report_value(report, "pid")
    _killpg(cpid if cpid else jail_pid)


def _drain_report(fd: int, report: "_Full") -> None:
    """Đọc nốt những gì J đã ghi (sự kiện pidfd có thể tới trước sự kiện đọc pipe)."""
    try:
        while chunk := os.read(fd, 4096):
            report.add(chunk)
    except OSError:  # BlockingIOError: hết dữ liệu hiện có
        pass


def _cleanup(jail_pid: int, report: "_Full") -> None:
    """J đã thoát. Bình thường J đã thu hết con cháu và ghi "rss"; nếu không (J bị kill) thì dọn nhóm của C."""
    if _report_value(report, "rss") is None:
        _kill_candidate(jail_pid, report)


def _set_nonblocking(fd: int) -> None:
    os.set_blocking(fd, False)


def _close_quiet(f) -> None:
    try:
        f.close()
    except OSError:
        pass


def run_process(
    argv: list[str],
    stdin: bytes,
    limits: Limits,
    cwd: Path,
    result_fd: bool,
    *,
    env: "dict[str, str] | None" = None,
    stderr_keep: str = "tail",
) -> dict:
    """Chạy `argv` trong jail và trả một phần tử `results` của JobResult (chưa có `id`).

    result_fd=True: chế độ function/check, kết quả đọc từ fd 3 (`output`, trần 16 MB), `stdout` chỉ giữ 2 KB đuôi.
    result_fd=False: chế độ stdin, `output` là stdout (trần 64 MB), `stdout` rỗng.
    """
    jail = [
        JAIL_PATH, "--cpu-s", str(limits.cpu_s), "--as-mb", str(limits.as_mb or 0), "--fsize-mb", str(limits.fsize_mb),
        "--nofile", str(limits.nofile), "--stack-mb", str(limits.stack_mb), "--policy", limits.policy,
    ]  # fmt: skip
    rep_r, rep_w = os.pipe()
    pass_fds = [rep_w]
    jail += ["--report-fd", str(rep_w)]
    res_r = res_w = -1
    if result_fd:
        res_r, res_w = os.pipe()
        pass_fds.append(res_w)
        jail += ["--result-fd", str(res_w)]

    t0 = time.monotonic()
    try:
        proc = subprocess.Popen(
            [*jail, "--", *argv],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=cwd, env=CHILD_ENV if env is None else env,
            close_fds=True, pass_fds=pass_fds, start_new_session=True,
        )  # fmt: skip
    except BaseException:
        for fd in (rep_r, rep_w, res_r, res_w):
            if fd >= 0:
                os.close(fd)
        raise
    os.close(rep_w)
    if result_fd:
        os.close(res_w)
    pid = proc.pid

    stdout = _Tail(STDOUT_TAIL) if result_fd else _Full(OUTPUT_CAP_STDIN)
    stderr = _Tail(STDERR_TAIL, head=(stderr_keep == "head"))
    result = _Full(OUTPUT_CAP_FUNCTION)
    report = _Full(REPORT_CAP)  # jail ghi "pid N" khi fork xong và "rss N" khi C đã được thu xác

    sel = selectors.DefaultSelector()
    readers: dict[int, object] = {proc.stdout.fileno(): stdout, proc.stderr.fileno(): stderr, rep_r: report}
    if result_fd:
        readers[res_r] = result
    for fd in readers:
        _set_nonblocking(fd)
        sel.register(fd, selectors.EVENT_READ)

    # stdin: ghi không chặn (ứng viên có thể không đọc), đóng khi xong hoặc khi pipe vỡ
    stdin_fd = proc.stdin.fileno()
    view, off = memoryview(stdin), 0
    if view:
        _set_nonblocking(stdin_fd)
        sel.register(stdin_fd, selectors.EVENT_WRITE)
    else:
        _close_quiet(proc.stdin)
        stdin_fd = -1

    # pidfd báo tiến trình đã thoát ngay lập tức; nếu không có thì thăm dò mỗi vài ms
    pidfd = -1
    try:
        pidfd = os.pidfd_open(pid)
        sel.register(pidfd, selectors.EVENT_READ)
    except (OSError, AttributeError):
        pidfd = -1

    deadline = t0 + limits.time_ms / 1000
    timed_out = capped = exited = False
    exit_t = t0

    while readers or not exited:
        killed = timed_out or capped
        if exited:
            timeout = DRAIN_GRACE_S  # nhóm đã bị kill: pipe sắp EOF
        else:
            timeout = None if killed else max(0.0, deadline - time.monotonic())
            if pidfd < 0:
                timeout = POLL_S if timeout is None else min(timeout, POLL_S)
        for key, _ in sel.select(timeout):
            fd = key.fd
            if fd == pidfd:
                sel.unregister(pidfd)
                exited, exit_t = True, time.monotonic()
                _drain_report(rep_r, report)
                _cleanup(pid, report)
            elif fd == stdin_fd:
                try:
                    off += os.write(stdin_fd, view[off : off + STDIN_CHUNK])
                except BlockingIOError:
                    continue
                except OSError:  # pipe vỡ: chương trình không đọc nữa
                    off = len(view)
                if off >= len(view):
                    sel.unregister(stdin_fd)
                    _close_quiet(proc.stdin)
                    stdin_fd = -1
            else:
                sink = readers[fd]
                try:
                    chunk = os.read(fd, READ_CHUNK)
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b""
                if chunk:
                    sink.add(chunk)
                else:
                    sel.unregister(fd)
                    del readers[fd]
        if pidfd < 0 and not exited:  # không có pidfd: thăm dò mà không thu xác (WNOWAIT) để pgid còn được giữ
            if os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
                exited, exit_t = True, time.monotonic()
                _drain_report(rep_r, report)
                _cleanup(pid, report)
        if not exited and not (timed_out or capped):
            if time.monotonic() >= deadline:
                timed_out = True
                _kill_candidate(pid, report)
            elif stdout.total > STDOUT_TOTAL_CAP or stderr.total > STDERR_TOTAL_CAP or result.total > OUTPUT_CAP_FUNCTION:
                capped = True
                _kill_candidate(pid, report)
        elif exited and readers and time.monotonic() - exit_t > DRAIN_GRACE_S:
            break  # pipe không chịu đóng (không nên xảy ra): bỏ phần còn lại
        if exited and not capped and not timed_out:
            # tiến trình thoát trước khi ta kịp thấy tràn: vẫn áp trần cho phần đã đọc
            if stdout.total > STDOUT_TOTAL_CAP or stderr.total > STDERR_TOTAL_CAP or result.total > OUTPUT_CAP_FUNCTION:
                capped = True

    for fd in list(readers):
        sel.unregister(fd)
    sel.close()
    if pidfd >= 0:
        os.close(pidfd)
    if stdin_fd >= 0:
        _close_quiet(proc.stdin)
    _close_quiet(proc.stdout)
    _close_quiet(proc.stderr)
    if result_fd:
        os.close(res_r)

    _, status, ru = os.wait4(pid, 0)
    proc.returncode = 0  # đã tự wait4: tránh Popen.__del__ cảnh báo

    os.close(rep_r)
    rss_kb = _report_value(report, "rss") or 0  # 0 = không có số đo (jail bị kill trước khi báo)

    exit_code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else None
    sig = os.WTERMSIG(status) if os.WIFSIGNALED(status) else None
    cpu_s = ru.ru_utime + ru.ru_stime
    time_ms = int(round((exit_t - t0) * 1000))

    err_text = stderr.text()
    output_bytes = bytes(result.buf) if result_fd else bytes(stdout.buf)
    if timed_out:
        st_name = "timeout"
    elif capped:
        st_name = "output_limit"
        output_bytes = b""
    elif sig == signal.SIGXCPU or (sig == signal.SIGKILL and cpu_s >= limits.cpu_s):
        st_name = "timeout"  # RLIMIT_CPU: SIGXCPU mềm, SIGKILL cứng
    elif rss_kb > limits.memory_mb * 1024 or any(m in err_text for m in MEMORY_MARKERS):
        st_name = "memory"
    elif result_fd and exit_code == EXIT_LOAD_ERROR:
        st_name = "load_error"
    elif exit_code == 0:
        st_name = "ok" if (output_bytes or not result_fd) else "runtime_error"  # function: thoát sạch mà không có đáp án
    else:
        st_name = "runtime_error"

    return {
        "status": st_name,
        "time_ms": time_ms,
        "max_rss_kb": rss_kb,
        "exit_code": exit_code,
        "signal": sig,
        "output": output_bytes.decode("utf-8", "replace"),
        "stdout": stdout.text() if result_fd else "",
        "stderr": err_text,
    }


def _rmtree(path: Path) -> None:
    """Xoá thư mục làm việc kể cả khi ứng viên đã chmod / tạo cây quyền lạ (cùng uid nên chmod được)."""

    def onexc(func, p, exc):
        try:
            os.chmod(p, 0o700)
            os.chmod(os.path.dirname(p), 0o700)
            func(p)
        except OSError:
            pass

    for _ in range(RM_ATTEMPTS):
        shutil.rmtree(path, onexc=onexc)
        if not path.exists():
            return


def run_tests(job: dict) -> dict:
    """Chạy một job: chuẩn bị (biên dịch) một lần, rồi từng test tuần tự, mỗi test một thư mục làm việc mới trong /work."""
    from .languages import spec_for  # nhập muộn: languages.py dùng run_process

    harden_runner()
    spec = spec_for(job["mode"], job["language"])
    tests = job["tests"]
    memory_mb = int(job["memory_mb"])
    limits = run_limits(int(job["time_limit_ms"]), memory_mb, spec.with_as)
    result_fd = spec.mode != "stdin"
    jobdir = Path(tempfile.mkdtemp(prefix="job-", dir=WORK_ROOT))  # 0700
    try:
        err = spec.prepare(job["code"], jobdir, job.get("function_name"))
        if err:
            return {"compile_error": err, "results": []}
        argv = spec.argv(jobdir, memory_mb)
        results = []
        for t in tests:
            cwd = Path(tempfile.mkdtemp(prefix="t-", dir=WORK_ROOT))  # 0700, mới cho mỗi test
            try:
                r = run_process(argv, t["stdin"].encode("utf-8"), limits, cwd, result_fd)
            finally:
                _rmtree(cwd)
            results.append({"id": t["id"], **r})
        return {"compile_error": None, "results": results}
    finally:
        _rmtree(jobdir)
