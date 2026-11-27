"""Chạy một job (chuỗi test) trong sandbox: mỗi test một tiến trình `jail`, một thư mục làm việc mới, đọc pipe có trần.

Chỉ stdlib (runner không cài pydantic). Mô hình tin cậy: ứng viên chạy cùng uid với runner nên mọi cách chạm tới runner phải bị
chặn ở `jail` (seccomp: kill / ptrace / pidfd / SIGIO / sched ... ) và ở đây (`harden_runner`: PR_SET_DUMPABLE=0 để /proc/<runner>
thuộc root; /work chỉ đọc trong lúc ứng viên chạy để không tạo / đổi tên / xoá được gì ngoài thư mục của nó).
"""
import contextlib
import ctypes
import os
import selectors
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .limits import (
    JOB_OUTPUT_BUDGET,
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
ABORT_GRACE_S = 2.0  # khi dọn do ngoại lệ: chờ jail tự thoát ngần này trước khi SIGKILL nó
STDIN_CHUNK = 64 * 1024
RM_ATTEMPTS = 3

WORK_OPEN = 0o750  # /work lúc rảnh: runner tạo / xoá thư mục
WORK_LOCKED = 0o550  # /work trong lúc ứng viên chạy: không ai (cùng uid) tạo, đổi tên, xoá được gì trong đó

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


class _Fd:
    """Một fd đóng được đúng một lần (đóng hai lần có thể đóng nhầm fd của chỗ khác đã tái dùng số đó)."""

    def __init__(self, fd: int):
        self.fd = fd

    def close(self) -> None:
        fd, self.fd = self.fd, -1
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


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


def _abort(jail_pid: int, report: "_Full", report_fd: int) -> None:
    """Dọn khi runner gặp ngoại lệ giữa chừng: kill nhóm ứng viên (đợi J báo pid của nó nếu chưa), cho J thu xác rồi tự thoát; quá hạn
    thì kill luôn J. Luôn thu xác J, nên không để lại zombie hay mồ côi."""
    deadline = time.monotonic() + ABORT_GRACE_S
    while _report_value(report, "pid") is None and time.monotonic() < deadline:
        _drain_report(report_fd, report)
        if _report_value(report, "pid") is not None:
            break
        try:
            if os.waitpid(jail_pid, os.WNOHANG)[0] == jail_pid:
                return  # J đã tự thoát (và kéo C theo qua PDEATHSIG hoặc báo lỗi dựng jail)
        except ChildProcessError:
            return
        time.sleep(0.002)
    _kill_candidate(jail_pid, report)
    deadline = time.monotonic() + ABORT_GRACE_S
    while time.monotonic() < deadline:
        try:
            if os.waitpid(jail_pid, os.WNOHANG)[0] == jail_pid:
                return
        except ChildProcessError:
            return
        time.sleep(0.005)
    try:
        os.kill(jail_pid, signal.SIGKILL)
        os.waitpid(jail_pid, 0)
    except (ProcessLookupError, ChildProcessError):
        pass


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
    with contextlib.ExitStack() as stack:
        rep_r, rep_w = (_Fd(fd) for fd in os.pipe())
        stack.callback(rep_r.close)
        stack.callback(rep_w.close)
        res_r = res_w = _Fd(-1)
        jail = [
            JAIL_PATH, "--cpu-s", str(limits.cpu_s), "--as-mb", str(limits.as_mb or 0), "--fsize-mb", str(limits.fsize_mb),
            "--nofile", str(limits.nofile), "--stack-mb", str(limits.stack_mb), "--policy", limits.policy,
            "--report-fd", str(rep_w.fd),
        ]  # fmt: skip
        pass_fds = [rep_w.fd]
        if result_fd:
            res_r, res_w = (_Fd(fd) for fd in os.pipe())
            stack.callback(res_r.close)
            stack.callback(res_w.close)
            pass_fds.append(res_w.fd)
            jail += ["--result-fd", str(res_w.fd)]

        t0 = time.monotonic()
        proc = subprocess.Popen(
            [*jail, "--", *argv],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=cwd, env=CHILD_ENV if env is None else env,
            close_fds=True, pass_fds=pass_fds, start_new_session=True,
        )  # fmt: skip
        stack.callback(_close_quiet, proc.stderr)
        stack.callback(_close_quiet, proc.stdout)
        stack.callback(_close_quiet, proc.stdin)
        rep_w.close()
        res_w.close()
        pid = proc.pid
        _set_nonblocking(rep_r.fd)  # _abort đọc báo cáo của jail mà không được treo

        stdout = _Tail(STDOUT_TAIL) if result_fd else _Full(OUTPUT_CAP_STDIN)
        stderr = _Tail(STDERR_TAIL, head=(stderr_keep == "head"))
        result = _Full(OUTPUT_CAP_FUNCTION)
        report = _Full(REPORT_CAP)  # jail ghi "pid N" khi fork xong và "rss N" khi C đã được thu xác
        reaped = False
        try:
            sel = stack.enter_context(contextlib.closing(selectors.DefaultSelector()))
            readers: dict[int, object] = {proc.stdout.fileno(): stdout, proc.stderr.fileno(): stderr, rep_r.fd: report}
            if result_fd:
                readers[res_r.fd] = result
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
            pidfd = _Fd(-1)
            try:
                pidfd = _Fd(os.pidfd_open(pid))
                stack.callback(pidfd.close)
                sel.register(pidfd.fd, selectors.EVENT_READ)
            except (OSError, AttributeError):
                pidfd.close()
                pidfd = _Fd(-1)

            deadline = t0 + limits.time_ms / 1000
            timed_out = capped = exited = False
            exit_t = t0

            while readers or not exited:
                killed = timed_out or capped
                if exited:
                    timeout = DRAIN_GRACE_S  # nhóm đã bị kill: pipe sắp EOF
                else:
                    timeout = None if killed else max(0.0, deadline - time.monotonic())
                    if pidfd.fd < 0:
                        timeout = POLL_S if timeout is None else min(timeout, POLL_S)
                for key, _ in sel.select(timeout):
                    fd = key.fd
                    if fd == pidfd.fd:
                        sel.unregister(fd)
                        exited, exit_t = True, time.monotonic()
                        _drain_report(rep_r.fd, report)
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
                if pidfd.fd < 0 and not exited:  # không có pidfd: thăm dò mà không thu xác (WNOWAIT) để pgid còn được giữ
                    if os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
                        exited, exit_t = True, time.monotonic()
                        _drain_report(rep_r.fd, report)
                        _cleanup(pid, report)
                over = stdout.total > STDOUT_TOTAL_CAP or stderr.total > STDERR_TOTAL_CAP or result.total > OUTPUT_CAP_FUNCTION
                if not exited and not (timed_out or capped):
                    if time.monotonic() >= deadline:
                        timed_out = True
                        _kill_candidate(pid, report)
                    elif over:
                        capped = True
                        _kill_candidate(pid, report)
                elif exited and readers and time.monotonic() - exit_t > DRAIN_GRACE_S:
                    break  # pipe không chịu đóng (không nên xảy ra): bỏ phần còn lại
                if exited and over and not timed_out:
                    capped = True  # tiến trình thoát trước khi ta kịp thấy tràn: phần đã đọc vẫn bị áp trần

            for fd in list(readers):
                sel.unregister(fd)
            pidfd.close()
            _close_quiet(proc.stdin)
            _close_quiet(proc.stdout)
            _close_quiet(proc.stderr)
            res_r.close()

            _, status, ru = os.wait4(pid, 0)
            reaped = True
            proc.returncode = 0  # đã tự wait4: tránh Popen.__del__ cảnh báo
            _drain_report(rep_r.fd, report)
        except BaseException:
            if not reaped:
                _abort(pid, report, rep_r.fd)
                proc.returncode = 0
            raise

    rss_kb = _report_value(report, "rss") or 0  # 0 = không có số đo (jail bị kill trước khi báo)
    exit_code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else None
    sig = os.WTERMSIG(status) if os.WIFSIGNALED(status) else None
    cpu_s = ru.ru_utime + ru.ru_stime
    time_ms = int(round((exit_t - t0) * 1000))

    err_text = stderr.text()
    output_bytes = bytes(result.buf) if result_fd else bytes(stdout.buf)
    abnormal = exit_code != 0  # thoát khác 0 hoặc chết vì tín hiệu (exit_code là None)
    if timed_out:
        st_name = "timeout"
    elif capped:
        st_name = "output_limit"
        output_bytes = b""
    elif sig == signal.SIGXCPU or (sig == signal.SIGKILL and cpu_s >= limits.cpu_s):
        st_name = "timeout"  # RLIMIT_CPU: SIGXCPU mềm, SIGKILL cứng
    elif rss_kb > limits.memory_mb * 1024 or (abnormal and any(m in err_text for m in MEMORY_MARKERS)):
        st_name = "memory"  # dấu hiệu ở stderr chỉ tính khi chết bất thường: chương trình tự bắt MemoryError rồi thoát 0 vẫn đúng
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


# ---- /work: thư mục làm việc ----------------------------------------------------------------------------------------------
#
# Ứng viên cùng uid với runner nên quyền thư mục là hàng rào duy nhất quanh /work: trong lúc ứng viên chạy, /work là 0550 (không tạo,
# đổi tên, xoá được gì trong đó), thư mục job và file mã là chỉ đọc, chỉ thư mục của test (0700) ghi được; chmod / chown / xattr bị
# seccomp chặn nên ứng viên không tự mở khoá. Runner (chủ /work, tmpfs uid=<runner>,mode=0750) mở lại giữa các test.
# Khoá chỉ có hiệu lực trong một tiến trình runner; nhiều job song song trong tiến trình (JUDGE_ALLOW_PARALLEL) chỉ để lại khe ngắn
# lúc tạo / xoá thư mục và không dọn dư thừa khi còn job khác chạy.

_ws_lock = threading.RLock()
_ws_running = 0
_ws_active: set[str] = set()


def _check_work_root() -> None:
    st = os.stat(WORK_ROOT)
    if st.st_uid != os.geteuid():
        raise RuntimeError(
            f"{WORK_ROOT} phải thuộc uid của runner ({os.geteuid()}), hiện thuộc uid {st.st_uid}: "
            f"mount tmpfs với uid={os.geteuid()},mode=0750 (xem scripts/test-sandbox.sh)"
        )


def _set_work_mode(mode: int) -> None:
    os.chmod(WORK_ROOT, mode)


@contextlib.contextmanager
def _candidate_running():
    """Trong khối này ứng viên (hoặc bước biên dịch) đang chạy: /work chỉ đọc."""
    global _ws_running
    with _ws_lock:
        _ws_running += 1
        _set_work_mode(WORK_LOCKED)
    try:
        yield
    finally:
        with _ws_lock:
            _ws_running -= 1
            if _ws_running == 0:
                _set_work_mode(WORK_OPEN)


def _new_dir(prefix: str) -> Path:
    with _ws_lock:
        _set_work_mode(WORK_OPEN)
        try:
            path = Path(tempfile.mkdtemp(prefix=prefix, dir=WORK_ROOT))  # 0700
            _ws_active.add(path.name)
            return path
        finally:
            if _ws_running > 0:
                _set_work_mode(WORK_LOCKED)


def _unlock_tree(path: "str | Path") -> None:
    """Đưa mọi thư mục thật dưới `path` về 0700 (ứng viên có thể đã tạo thư mục quyền 0; không theo symlink)."""
    stack = [str(path)]
    while stack:
        d = stack.pop()
        try:
            os.chmod(d, 0o700)
            with os.scandir(d) as it:
                stack.extend(e.path for e in it if e.is_dir(follow_symlinks=False))
        except OSError:
            continue


def _rmtree(path: "str | Path") -> None:
    """Xoá cây thư mục kể cả khi ứng viên đã tạo cây quyền lạ (cùng uid nên chmod lại được)."""
    for _ in range(RM_ATTEMPTS):
        if os.path.islink(path) or not os.path.isdir(path):
            with contextlib.suppress(FileNotFoundError, OSError):
                os.unlink(path)
        else:
            _unlock_tree(path)
            shutil.rmtree(path, ignore_errors=True)
        if not os.path.lexists(path):
            return


def _remove_dir(path: Path) -> None:
    with _ws_lock:
        _set_work_mode(WORK_OPEN)
        try:
            _rmtree(path)
        finally:
            _ws_active.discard(path.name)
            if _ws_running > 0:
                _set_work_mode(WORK_LOCKED)


def _sweep() -> None:
    """Xoá mọi mục trong /work không thuộc job / test đang chạy (thứ ứng viên để lại, thư mục dở dang của lần trước)."""
    with _ws_lock:
        if _ws_running > 0:
            return
        _set_work_mode(WORK_OPEN)
        with os.scandir(WORK_ROOT) as it:
            stale = [e.path for e in it if e.name not in _ws_active]
        for p in stale:
            _rmtree(p)


def _seal(jobdir: Path) -> None:
    """Mã và file đã biên dịch thành chỉ đọc (file 0400, file chạy được 0500, thư mục 0500): ứng viên không sửa / xoá / đổi tên được."""
    for root, dirs, files in os.walk(jobdir, topdown=False, followlinks=False):
        for f in files:
            p = os.path.join(root, f)
            st = os.lstat(p)
            if stat.S_ISREG(st.st_mode):
                os.chmod(p, 0o500 if st.st_mode & 0o100 else 0o400)
        os.chmod(root, 0o500)


def run_tests(job: dict) -> dict:
    """Chạy một job: chuẩn bị (biên dịch) một lần, rồi từng test tuần tự, mỗi test một thư mục làm việc mới trong /work."""
    from .languages import spec_for  # nhập muộn: languages.py dùng run_process

    harden_runner()
    spec = spec_for(job["mode"], job["language"])
    tests = job["tests"]
    memory_mb = int(job["memory_mb"])
    limits = run_limits(int(job["time_limit_ms"]), memory_mb, spec.with_as)
    result_fd = spec.mode != "stdin"
    _check_work_root()
    _sweep()
    jobdir = _new_dir("job-")
    try:
        with _candidate_running():
            err = spec.prepare(job["code"], jobdir, job.get("function_name"))
        if err:
            return {"compile_error": err, "results": []}
        _seal(jobdir)
        argv = spec.argv(jobdir, memory_mb)
        budget = JOB_OUTPUT_BUDGET  # tổng `output` giữ lại cho cả job; hết thì test sau có output là `output_limit`
        results = []
        for t in tests:
            _sweep()
            cwd = _new_dir("t-")  # 0700, mới cho mỗi test
            try:
                with _candidate_running():
                    r = run_process(argv, t["stdin"].encode("utf-8"), limits, cwd, result_fd)
            finally:
                _remove_dir(cwd)
            if r["status"] != "ok":
                r["output"] = ""  # chỉ test `ok` mới giữ output (stderr đuôi vẫn còn để chẩn đoán)
            elif len(r["output"]) > budget:
                r["status"], r["output"] = "output_limit", ""
            else:
                budget -= len(r["output"])
            results.append({"id": t["id"], **r})
        return {"compile_error": None, "results": results}
    finally:
        _remove_dir(jobdir)
