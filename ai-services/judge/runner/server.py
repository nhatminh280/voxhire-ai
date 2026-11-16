"""Runner server: nghe unix socket `/run/judge/runner.sock`, nhận job (khung của `protocol.py`) và chạy bằng `run_tests`.

    python -m judge.runner.server          # cấu hình qua JUDGE_SOCKET, JUDGE_WORKERS, JUDGE_ALLOW_PARALLEL (không đọc biến nào khác)

Mô hình tin cậy (xem execute.py): ứng viên chạy cùng uid với runner, nên
  * `PR_SET_DUMPABLE=0` (dùng lại `harden_runner`): /proc/<runner>/{mem,fd,environ} thuộc root;
  * `PR_SET_CHILD_SUBREAPER`: tiến trình mồ côi của job về tay server, không trôi lên PID 1 (nơi không ai thu xác);
  * mặc định MỘT worker: ứng viên của hai job song song cùng uid nên không cô lập được nhau, chấm thật phải tuần tự. Nhiều worker
    chỉ khi `JUDGE_ALLOW_PARALLEL=1` (overlay pipeline: dây chuyền kiểm định chạy mã trong bộ dữ liệu, không phải bài nộp của người dùng);
  * thư mục socket bị khoá 0550 sau khi bind: ứng viên (cùng uid, không chmod được vì seccomp) không xoá / đổi tên / thay socket được.

`PR_SET_PDEATHSIG` của `jail` gắn với *luồng* đã spawn nó, nên `run_tests` chạy trong luồng worker sống suốt đời server, không dùng luồng
dùng một lần hay executor có thể thu hồi luồng giữa chừng. Luồng xử lý kết nối chỉ đọc khung, trả lời `ping` và chờ kết quả.
"""
import contextlib
import ctypes
import os
import queue
import signal
import socket
import sys
import threading
import time
from collections import Counter
from concurrent.futures import Future

from . import protocol
from .execute import _sweep as sweep_work
from .execute import harden_runner, run_tests
from .languages import spec_for
from .protocol import MAX_JOB_BYTES, MAX_RESULT_BYTES, RESULT_BUDGET_BYTES, FrameError, frame_length

DEFAULT_SOCKET = "/run/judge/runner.sock"
SOCKET_DIR_OPEN = 0o750  # chỉ trong lúc khởi động: gỡ socket cũ và bind
SOCKET_DIR_LOCKED = 0o550  # từ lúc nghe: ứng viên (cùng uid) không tạo / xoá / đổi tên được gì trong đó
SOCKET_MODE = 0o660  # nhóm judge (gid 10000): uid của API (10002) kết nối được

MAX_WORKERS = 32
MAX_CONNECTIONS = 16  # kết nối đang mở cùng lúc (mỗi cái giữ một khung job trong bộ nhớ); quá thì đóng ngay
LISTEN_BACKLOG = 32
ACCEPT_POLL_S = 0.25
READ_TIMEOUT_S = 30.0  # tối đa im lặng giữa hai lần nhận dữ liệu
READ_DEADLINE_S = 120.0  # cả khung (tối đa 128 MB)
WRITE_TIMEOUT_S = 120.0
MAX_TESTS = 10_000
MAX_TIME_LIMIT_MS = 600_000
MAX_MEMORY_MB = 4096

SWEEP_ROUNDS = 200
SWEEP_POLL_S = 0.005

_PR_SET_CHILD_SUBREAPER = 36
YAMA_PTRACE_SCOPE = "/proc/sys/kernel/yama/ptrace_scope"


def log(msg: str) -> None:
    print(f"judge-runner: {msg}", file=sys.stderr, flush=True)


# ---- cấu hình ------------------------------------------------------------------------------------------------------------


class ConfigError(Exception):
    pass


def parse_config(env) -> "tuple[str, int]":
    """(đường dẫn socket, số worker) từ môi trường. Sai → ConfigError (server không khởi động)."""
    raw = env.get("JUDGE_WORKERS") or "1"
    try:
        workers = int(raw)
    except ValueError:
        raise ConfigError(f"JUDGE_WORKERS must be an integer, got {raw!r}") from None
    if not 1 <= workers <= MAX_WORKERS:
        raise ConfigError(f"JUDGE_WORKERS must be between 1 and {MAX_WORKERS}, got {workers}")
    if workers > 1 and env.get("JUDGE_ALLOW_PARALLEL") != "1":
        raise ConfigError(
            f"JUDGE_WORKERS={workers} refused: candidate code of parallel jobs shares one uid, so parallel jobs are not isolated from "
            "each other and real grading must be serial. Set JUDGE_ALLOW_PARALLEL=1 only for the verification pipeline (untrusted "
            "dataset code, never user submissions)."
        )
    return env.get("JUDGE_SOCKET") or DEFAULT_SOCKET, workers


def validate_job(job: dict) -> "str | None":
    """Kiểm khung của job (kiểu và cỡ), không kiểm nội dung code. Trả mô tả lỗi hoặc None."""
    mode, language = job.get("mode"), job.get("language")
    if not isinstance(mode, str) or not isinstance(language, str):
        return "bad job: mode and language must be strings"
    try:
        spec_for(mode, language)
    except ValueError as e:
        return f"bad job: {e}"
    if not isinstance(job.get("code"), str):
        return "bad job: code must be a string"
    name = job.get("function_name")
    if name is not None and not isinstance(name, str):
        return "bad job: function_name must be a string or null"
    for key, hi in (("time_limit_ms", MAX_TIME_LIMIT_MS), ("memory_mb", MAX_MEMORY_MB)):
        v = job.get(key)
        if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= hi:
            return f"bad job: {key} must be an integer between 1 and {hi}"
    if "result_budget_bytes" in job:
        v = job["result_budget_bytes"]
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            return "bad job: result_budget_bytes must be a positive integer"
    tests = job.get("tests")
    if not isinstance(tests, list) or len(tests) > MAX_TESTS:
        return f"bad job: tests must be a list of at most {MAX_TESTS}"
    for i, t in enumerate(tests):
        if not isinstance(t, dict) or not isinstance(t.get("id"), str) or not isinstance(t.get("stdin"), str):
            return f"bad job: tests[{i}] must be an object with string id and stdin"
    return None


def job_reply_budget(job: dict) -> int:
    """Ngân sách byte (đã mã hoá JSON) của trả lời job này: `result_budget_bytes` do API đặt (để giữ bộ nhớ của chính nó), không bao giờ quá
    RESULT_BUDGET_BYTES (256 MiB); không có trường thì dùng trần."""
    return min(job.get("result_budget_bytes", RESULT_BUDGET_BYTES), RESULT_BUDGET_BYTES)


def fit_reply_budget(result: dict, budget: int = RESULT_BUDGET_BYTES) -> dict:
    """Giữ khung trả lời trong `budget` byte ĐÃ MÃ HOÁ JSON. Mỗi test bị tính theo độ dài mã hoá của chính nó (một byte điều khiển thành `\\u00XX`,
    6 byte, nên đếm ký tự như `JOB_OUTPUT_BUDGET` của execute.py là chưa đủ), lần lượt từng test: test không còn vừa thì `output` bị bỏ và trạng thái
    thành `output_limit` (như quy ước của Task 2) TRƯỚC khi dựng khung. Sửa tại chỗ và trả lại `result`."""
    results = result.get("results")
    if not isinstance(results, list):
        return result
    left = budget - frame_length({k: v for k, v in result.items() if k != "results"})
    for r in results:
        size = frame_length(r) + 1  # + dấu phẩy
        if size > left and r.get("output"):
            r["status"], r["output"] = "output_limit", ""
            size = frame_length(r) + 1
        if size > left:  # ngân sách đã cạn: bỏ cả đuôi stdout / stderr (không đổi trạng thái của test không có output)
            r["stdout"] = r["stderr"] = ""
            size = frame_length(r) + 1
        left -= size
    return result


def ptrace_scope_warning(path: str = YAMA_PTRACE_SCOPE) -> "str | None":
    """Cảnh báo (không từ chối) khi Yama ptrace_scope là 0 hoặc không có. Điều chặn ứng viên (cùng uid) đọc / ghi `/proc/<pid>/mem` của runner là `PR_SET_DUMPABLE=0`
    (runner, server và jail không dumpable nên /proc/<pid>/* thuộc root), KHÔNG phải seccomp: seccomp chỉ chặn `ptrace` / `process_vm_*`, không chặn ghi vào
    /proc/<pid>/mem của một tiến trình dumpable. Yama là lớp thứ hai cho trường hợp lỡ có tiến trình dumpable cùng uid 10001 (ví dụ `docker exec` không `-u 10002`)."""
    try:
        with open(path) as f:
            scope = f.read().strip()
    except OSError:
        return (
            f"{path} is missing: no Yama LSM, so only PR_SET_DUMPABLE=0 (runner, server, jail) protects /proc/<pid>/mem from same-uid candidates, "
            "not seccomp; never run a dumpable process as uid 10001 (no `docker exec` without -u 10002)"
        )
    if scope == "0":
        return (
            "ptrace_scope is 0 on this host: Yama is no second layer, so only PR_SET_DUMPABLE=0 (runner, server, jail) protects /proc/<pid>/mem from same-uid "
            "candidates, not seccomp; never run a dumpable process as uid 10001 (no `docker exec` without -u 10002); set kernel.yama.ptrace_scope>=1"
        )
    return None


# ---- tiến trình: subreaper, quét hậu duệ ---------------------------------------------------------------------------------


def become_subreaper() -> None:
    """Tiến trình mồ côi của hậu duệ được gán cho server (không phải PID 1), để quét và thu xác được."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_CHILD_SUBREAPER) failed")


def proc_stat(pid: int) -> "tuple[int, str] | None":
    """(ppid, trạng thái) từ /proc/<pid>/stat; None nếu tiến trình không còn. Tên lệnh (trường 2) có thể chứa khoảng trắng và ngoặc."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            data = f.read().decode("ascii", "replace")
    except OSError:
        return None
    rest = data.rpartition(")")[2].split()
    try:
        return int(rest[1]), rest[0]
    except (IndexError, ValueError):
        return None


def proc_state(pid: int) -> "str | None":
    st = proc_stat(pid)
    return st[1] if st else None


def descendants_of(root: int) -> "list[int]":
    """Mọi tiến trình có `root` trong chuỗi ppid (con, cháu, ...). Chỉ nhóm trưởng luồng xuất hiện ở /proc nên luồng của server không lẫn vào."""
    children: dict[int, list[int]] = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            st = proc_stat(int(name))
            if st:
                children.setdefault(st[0], []).append(int(name))
    out, stack = [], [root]
    while stack:
        for c in children.get(stack.pop(), ()):
            out.append(c)
            stack.append(c)
    return out


def reap_children() -> int:
    """Thu xác mọi con (kể cả tiến trình mồ côi đã nhận làm subreaper) đã thoát. Chỉ gọi khi KHÔNG có job nào đang chạy:
    `waitpid(-1)` sẽ cướp trạng thái thoát của jail mà `run_process` đang đợi."""
    n = 0
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return n
        if pid == 0:
            return n
        n += 1


def kill_descendants(root: int) -> int:
    """SIGKILL mọi hậu duệ của `root` còn sống (lặp lại vì tiến trình mồ côi của kẻ bị giết lại thành con của server), và nếu `root` là chính
    tiến trình này thì thu xác luôn. Trả số tiến trình đã bị kill."""
    own = root == os.getpid()
    killed = 0
    for _ in range(SWEEP_ROUNDS):
        pids = descendants_of(root)
        if not pids:
            break
        live = [p for p in pids if proc_state(p) not in (None, "Z", "X")]
        for p in live:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(p, signal.SIGKILL)
                killed += 1
        if own:
            reap_children()
        elif not live:
            break  # chỉ còn zombie của tiến trình khác: không phải việc của ta
        time.sleep(SWEEP_POLL_S)
    return killed


def _peer_closed(conn: socket.socket) -> bool:
    """Client đã đóng kết nối (API hết hạn) trong lúc job xếp hàng? Giao thức một yêu cầu / một trả lời, client không đóng nửa chiều."""
    conn.setblocking(False)
    try:
        return conn.recv(1, socket.MSG_PEEK) == b""
    except BlockingIOError:
        return False
    except OSError:
        return True


# ---- server --------------------------------------------------------------------------------------------------------------


class Server:
    def __init__(self, sock_path: str, workers: int = 1, run=run_tests, max_connections: int = MAX_CONNECTIONS):
        self.sock_path, self.workers, self._run = sock_path, workers, run
        self._listener: "socket.socket | None" = None
        self._stop = threading.Event()
        self._jobs: queue.Queue = queue.Queue()
        self._state = threading.Lock()  # bảo vệ _busy và loại trừ "bắt đầu job" với "dọn lúc rảnh"
        self._busy = 0
        self._slots = threading.BoundedSemaphore(max_connections)

    @property
    def busy(self) -> int:
        return self._busy

    def bind(self) -> None:
        """Mở khoá thư mục socket, gỡ socket cũ, bind (0660, nhóm của tiến trình), rồi khoá thư mục 0550."""
        sock_dir = os.path.dirname(self.sock_path) or "."
        os.chmod(sock_dir, SOCKET_DIR_OPEN)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.sock_path)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            old = os.umask(0o177)  # socket sinh ra 0600: không có khe hở quyền rộng hơn trước khi chmod
            try:
                s.bind(self.sock_path)
            finally:
                os.umask(old)
            os.chmod(self.sock_path, SOCKET_MODE)
            s.listen(LISTEN_BACKLOG)
            os.chmod(sock_dir, SOCKET_DIR_LOCKED)
        except BaseException:
            s.close()
            raise
        self._listener = s

    def shutdown(self) -> None:
        self._stop.set()

    def serve_forever(self) -> None:
        assert self._listener is not None, "bind() first"
        for i in range(self.workers):
            threading.Thread(target=self._worker, name=f"worker-{i}", daemon=True).start()
        self._listener.settimeout(ACCEPT_POLL_S)
        try:
            while not self._stop.is_set():
                try:
                    conn, _ = self._listener.accept()
                except socket.timeout:
                    continue
                except OSError as e:  # EMFILE, ECONNABORTED...: không để chết vì một lần accept hỏng
                    log(f"accept failed: {e}")
                    time.sleep(0.1)
                    continue
                if not self._slots.acquire(blocking=False):
                    conn.close()
                    continue
                try:
                    threading.Thread(target=self._serve_conn, args=(conn,), daemon=True).start()
                except RuntimeError:  # không tạo được luồng (pids_limit)
                    self._slots.release()
                    conn.close()
        finally:
            self._listener.close()
            for _ in range(self.workers):
                self._jobs.put(None)
            with contextlib.suppress(Exception):
                kill_descendants(os.getpid())

    # -- kết nối --

    def _serve_conn(self, conn: socket.socket) -> None:
        try:
            with conn:
                try:
                    msg = protocol.recv_frame(conn, MAX_JOB_BYTES, time.monotonic() + READ_DEADLINE_S, READ_TIMEOUT_S)
                except (FrameError, OSError):
                    return  # khung sai: đóng, không trả lời
                if msg.get("op") == "ping":
                    reply = {"ok": True, "workers": self.workers, "busy": self._busy}
                elif (err := validate_job(msg)) is not None:
                    reply = {"error": err}
                else:
                    fut: Future = Future()
                    self._jobs.put((msg, fut, conn))
                    reply = fut.result()
                    if reply is None:
                        return  # client đã bỏ đi trước khi job bắt đầu: không chạy, không trả lời
                self._reply(conn, reply)
        except Exception as e:
            log(f"connection handler failed: {type(e).__name__}")
        finally:
            self._slots.release()

    @staticmethod
    def _reply(conn: socket.socket, reply: dict) -> None:
        conn.settimeout(WRITE_TIMEOUT_S)
        try:
            try:
                protocol.send_frame(conn, reply, MAX_RESULT_BYTES)
            except ValueError:
                protocol.send_frame(conn, {"error": "result too large"}, MAX_RESULT_BYTES)
        except OSError:
            pass  # client đã đi

    # -- worker --

    def _worker(self) -> None:
        while True:
            item = self._jobs.get()
            if item is None:
                return
            job, fut, conn = item
            if _peer_closed(conn):
                fut.set_result(None)
                continue
            result = {"error": "internal: worker aborted"}
            with self._state:
                self._busy += 1
            t0 = time.monotonic()
            try:
                result = self._execute(job)
            finally:
                with self._state:
                    self._busy -= 1
                    if self._busy == 0:
                        self._cleanup_idle()  # xong trước khi trả lời: client thấy kết quả thì hậu duệ còn sót đã bị dọn
                fut.set_result(result)
            with contextlib.suppress(Exception):
                log(self._summary(job, result, time.monotonic() - t0))

    def _execute(self, job: dict) -> dict:
        try:
            return fit_reply_budget(self._run(job), job_reply_budget(job))
        except BaseException as e:  # kể cả SystemExit / KeyboardInterrupt từ `run`: worker không được chết, future phải được giải phóng
            return {"error": f"{type(e).__name__}: {str(e)[:200]}"}

    @staticmethod
    def _summary(job: dict, result: dict, secs: float) -> str:
        """Một dòng log chỉ có số đếm (không in code / input / output)."""
        if "error" in result:
            what = "error=" + result["error"].split(":", 1)[0]
        else:
            statuses = dict(Counter(r["status"] for r in result["results"]))
            what = f"compile_error={result['compile_error'] is not None} statuses={statuses}"
        return f"job mode={job['mode']} language={job['language']} tests={len(job['tests'])} ms={secs * 1000:.0f} {what}"

    def _cleanup_idle(self) -> None:
        """Gọi khi không job nào chạy và `_state` đang giữ (job mới chưa bắt đầu được): giết hậu duệ còn sót, thu xác, dọn /work."""
        try:
            n = kill_descendants(os.getpid())
            if n:
                log(f"killed {n} leftover process(es)")
        except Exception as e:
            log(f"sweep of leftover processes failed: {type(e).__name__}: {e}")
        try:
            sweep_work()
        except Exception as e:
            log(f"sweep of work dir failed: {type(e).__name__}: {e}")


def main() -> int:
    try:
        sock_path, workers = parse_config(os.environ)
    except ConfigError as e:
        log(str(e))
        return 2
    harden_runner()
    become_subreaper()
    if (warning := ptrace_scope_warning()) is not None:
        log(f"WARNING: {warning}")
    try:
        sweep_work()  # thứ còn lại của lần chạy trước
    except Exception as e:
        log(f"startup sweep of work dir skipped: {type(e).__name__}: {e}")
    srv = Server(sock_path, workers)
    try:
        srv.bind()
    except OSError as e:
        log(f"cannot listen on {sock_path}: {e}")
        return 1
    signal.signal(signal.SIGTERM, lambda *_: srv.shutdown())
    signal.signal(signal.SIGINT, lambda *_: srv.shutdown())
    log(f"listening on {sock_path} workers={workers}")
    srv.serve_forever()
    log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
