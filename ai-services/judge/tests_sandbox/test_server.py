"""Test runner server (judge/runner/server.py, protocol.py). Chạy TRONG container runner đã cứng hoá (judge/scripts/test-sandbox.sh).

Server chạy như tiến trình con của pytest (cùng uid 10001; /work và /run/judge là tmpfs thuộc uid đó), mỗi test một socket tạm trong
/run/judge/srv-*. Lưu ý: trong lúc có job chạy, /work bị khoá 0550 và server dọn /work khi rảnh, nên test không tạo file có tên trong /work
(`TemporaryFile` an toàn vì không có tên).
"""
import contextlib
import errno
import json
import os
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor

import pytest

from judge.runner import protocol
from judge.runner import server as runner_server
from judge.runner.protocol import MAX_JOB_BYTES, RunnerRejected, RunnerUnavailable, send_job

RUN_DIR = "/run/judge"
RESULT_BUDGET_CEIL = protocol.RESULT_BUDGET_BYTES
DEFAULT_SOCK = "/run/judge/runner.sock"


def dd(s: str) -> str:
    return textwrap.dedent(s).lstrip("\n")


def fn_stdin(*inputs) -> str:
    return json.dumps({"inputs": list(inputs)})


def make_job(code, stdins=(fn_stdin(),), *, mode="function", language="python", tl=5000, mem=256, name="solution") -> dict:
    return {
        "mode": mode,
        "language": language,
        "code": code,
        "function_name": name if mode == "function" else None,
        "tests": [{"id": f"t{i}", "stdin": s} for i, s in enumerate(stdins)],
        "time_limit_ms": tl,
        "memory_mb": mem,
    }


def value(r: dict):
    assert r["status"] == "ok", (r["status"], r["stderr"][-1500:])
    return json.loads(r["output"])["value"]


def nprocs() -> int:
    return len([d for d in os.listdir("/proc") if d.isdigit()])


def settle(pred, timeout=3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def frame(body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + body


# ---------------------------------------------------------------- thư mục socket tạm (/run/judge mở khoá có chủ đích)


@contextlib.contextmanager
def run_dir_writable():
    os.chmod(RUN_DIR, 0o770)
    try:
        yield
    finally:
        os.chmod(RUN_DIR, 0o550)


def make_sock_dir() -> str:
    with run_dir_writable():
        return tempfile.mkdtemp(prefix="srv-", dir=RUN_DIR)


def remove_sock_dir(path: str) -> None:
    with run_dir_writable():
        if os.path.isdir(path):
            os.chmod(path, 0o700)
            shutil.rmtree(path, ignore_errors=True)


def cleanup_sock(sock: str) -> None:
    """Xoá socket mà server (đã dừng) để lại trong thư mục đã khoá 0550; trả /run/judge về trạng thái của test (0550)."""
    with run_dir_writable():
        with contextlib.suppress(OSError):
            os.chmod(os.path.dirname(sock), 0o770)
        with contextlib.suppress(OSError):
            os.unlink(sock)


# ---------------------------------------------------------------- khởi / dừng server


class Srv:
    def __init__(self, proc, sock, log):
        self.proc, self.sock, self.log = proc, sock, log

    def ping(self, timeout=5) -> dict:
        return send_job(self.sock, {"op": "ping"}, timeout)

    def job(self, job, timeout=60) -> dict:
        return send_job(self.sock, job, timeout)

    def log_text(self) -> str:
        self.log.seek(0)
        return self.log.read().decode("utf-8", "replace")


def server_env(sock, workers=None, allow_parallel=False, extra=None) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("JUDGE_WORKERS", "JUDGE_ALLOW_PARALLEL", "JUDGE_SOCKET")}
    env["JUDGE_SOCKET"] = sock
    if workers is not None:
        env["JUDGE_WORKERS"] = str(workers)
    if allow_parallel:
        env["JUDGE_ALLOW_PARALLEL"] = "1"
    env.update(extra or {})
    return env


def spawn_server(env) -> tuple:
    log = tempfile.TemporaryFile()  # không tên: không bị dọn /work cuốn đi; tạo trước khi có job vì /work khoá khi job chạy
    proc = subprocess.Popen(
        [sys.executable, "-m", "judge.runner.server"], env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, cwd="/app"
    )
    return proc, log


def wait_ready(srv: Srv, timeout=15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if srv.proc.poll() is not None:
            raise AssertionError(f"server exited {srv.proc.returncode} before ready:\n{srv.log_text()[-3000:]}")
        try:
            if send_job(srv.sock, {"op": "ping"}, 1.0).get("ok"):
                return
        except RunnerUnavailable:
            time.sleep(0.05)
    raise AssertionError(f"server not ready in {timeout}s:\n{srv.log_text()[-3000:]}")


def stop_server(proc) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@contextlib.contextmanager
def running_server(*, workers=None, allow_parallel=False, sock=None, extra_env=None):
    own_dir = None
    if sock is None:
        own_dir = make_sock_dir()
        sock = os.path.join(own_dir, "runner.sock")
    proc, log = spawn_server(server_env(sock, workers, allow_parallel, extra_env))
    srv = Srv(proc, sock, log)
    try:
        wait_ready(srv)
        yield srv
    finally:
        stop_server(proc)
        if own_dir:
            remove_sock_dir(own_dir)
        else:
            cleanup_sock(sock)
        log.close()


@pytest.fixture
def server():
    with running_server() as srv:
        yield srv


# ---------------------------------------------------------------- protocol


def test_frame_roundtrip_over_socketpair():
    a, b = socket.socketpair()
    try:
        obj = {"mode": "function", "code": "x = 'Tiếng Việt ✓'", "n": [1, 2.5, None, True]}
        protocol.send_frame(a, obj)
        assert protocol.recv_frame(b, MAX_JOB_BYTES) == obj
        body = json.dumps(obj).encode()
        a.sendall(struct.pack(">I", len(body)) + body[:5])  # khung nhận rời rạc từng mẩu
        threading.Timer(0.1, lambda: a.sendall(body[5:])).start()
        assert protocol.recv_frame(b, MAX_JOB_BYTES, time.monotonic() + 5) == obj
    finally:
        a.close()
        b.close()


@pytest.mark.parametrize(
    "wire",
    [
        struct.pack(">I", 0),
        struct.pack(">I", MAX_JOB_BYTES + 1),
        frame(b"not json"),
        frame(b"\xff\xfe\x00"),
        frame(b"[1, 2]"),
        struct.pack(">I", 100) + b"short",
    ],
    ids=["zero", "oversize", "not-json", "not-utf8", "not-object", "truncated"],
)
def test_recv_frame_rejects_bad_frames(wire):
    a, b = socket.socketpair()
    try:
        a.sendall(wire)
        a.shutdown(socket.SHUT_WR)
        with pytest.raises(protocol.FrameError):
            protocol.recv_frame(b, MAX_JOB_BYTES)
    finally:
        a.close()
        b.close()


def test_recv_frame_idle_and_total_deadlines():
    a, b = socket.socketpair()
    try:
        t0 = time.monotonic()
        with pytest.raises(socket.timeout):  # im lặng quá idle_s dù hạn cả khung còn xa
            protocol.recv_frame(b, MAX_JOB_BYTES, time.monotonic() + 30, 0.2)
        assert time.monotonic() - t0 < 2.0
        a.sendall(struct.pack(">I", 100) + b"x")  # nhỏ giọt: mỗi mẩu đều đúng hạn idle nhưng cả khung quá hạn tổng
        stop = threading.Event()

        def drip():
            while not stop.wait(0.1):
                try:
                    a.sendall(b"x")
                except OSError:
                    return

        threading.Thread(target=drip, daemon=True).start()
        t0 = time.monotonic()
        with pytest.raises(socket.timeout):
            protocol.recv_frame(b, MAX_JOB_BYTES, time.monotonic() + 0.5, 5.0)
        assert time.monotonic() - t0 < 3.0
        stop.set()
    finally:
        a.close()
        b.close()


def test_send_job_raises_runner_unavailable():
    d = make_sock_dir()
    held = []
    try:
        t0 = time.monotonic()
        with pytest.raises(RunnerUnavailable) as exc:  # không có socket
            send_job(d + "/missing.sock", {"op": "ping"}, 5)
        assert not isinstance(exc.value, RunnerRejected)
        assert time.monotonic() - t0 < 1.0

        stale = d + "/stale.sock"  # có file socket nhưng không ai nghe
        s = socket.socket(socket.AF_UNIX)
        s.bind(stale)
        s.close()
        with pytest.raises(RunnerUnavailable):
            send_job(stale, {"op": "ping"}, 5)

        locked = d + "/locked.sock"  # không có quyền kết nối
        s = socket.socket(socket.AF_UNIX)
        s.bind(locked)
        s.listen(1)
        held.append(s)
        os.chmod(locked, 0)
        with pytest.raises(RunnerUnavailable):
            send_job(locked, {"op": "ping"}, 5)

        silent = d + "/silent.sock"  # nhận kết nối, không bao giờ trả lời
        s = socket.socket(socket.AF_UNIX)
        s.bind(silent)
        s.listen(4)
        held.append(s)
        t0 = time.monotonic()
        with pytest.raises(RunnerUnavailable):
            send_job(silent, {"op": "ping"}, 0.5)
        assert 0.4 <= time.monotonic() - t0 < 3.0

        closer = d + "/closer.sock"  # nhận rồi đóng mà không trả lời
        s = socket.socket(socket.AF_UNIX)
        s.bind(closer)
        s.listen(4)
        held.append(s)

        def accept_and_close():
            c, _ = s.accept()
            c.close()

        threading.Thread(target=accept_and_close, daemon=True).start()
        with pytest.raises(RunnerUnavailable):
            send_job(closer, {"op": "ping"}, 5)
    finally:
        for s in held:
            s.close()
        remove_sock_dir(d)


def test_send_job_rejects_oversize_job_before_connecting(monkeypatch):
    monkeypatch.setattr(protocol, "MAX_JOB_BYTES", 1000)
    with pytest.raises(ValueError):
        send_job("/nonexistent.sock", {"op": "x", "pad": "a" * 2000}, 5)


# ---------------------------------------------------------------- server


def test_ping(server):
    assert server.ping() == {"ok": True, "workers": 1, "busy": 0}


def test_job_roundtrip_python(server):
    code = dd(
        """
        def solution(a, b):
            return a + b if isinstance(a, int) else "xin chào ✓ " + a
        """
    )
    res = server.job(make_job(code, [fn_stdin(2, 3), fn_stdin(10, -4), fn_stdin("Việt", "")]))
    assert res["compile_error"] is None
    assert [r["id"] for r in res["results"]] == ["t0", "t1", "t2"]
    assert [value(r) for r in res["results"]] == [5, 6, "xin chào ✓ Việt"]
    r = res["results"][0]
    assert set(r) == {"id", "status", "time_ms", "max_rss_kb", "exit_code", "signal", "output", "stdout", "stderr"}


def test_job_roundtrip_stdin_modes(server):
    res = server.job(make_job("print(sum(map(int, input().split())))", ["3 4\n", "10 -4\n"], mode="stdin", language="python3"))
    assert [r["output"].strip() for r in res["results"]] == ["7", "6"]
    bad = server.job(make_job("int main( {", [""], mode="stdin", language="cpp17"))
    assert bad["compile_error"] and bad["results"] == []


def test_large_job_frame_roundtrip(server):
    big = "x" * 8_000_000
    res = server.job(make_job("def solution(s):\n    return len(s)\n", [fn_stdin(big)]))
    assert value(res["results"][0]) == 8_000_000


def raw_connect(path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect(path)
    return s


def assert_closed_without_reply(s):
    try:
        data = s.recv(4096)
    except ConnectionResetError:
        return
    assert data == b"", f"server answered a bad frame: {data[:100]!r}"


def test_bad_frame_closes_connection(server):
    cases = {
        "zero length": (struct.pack(">I", 0), False),
        "just over 128 MB, no body": (struct.pack(">I", MAX_JOB_BYTES + 1), False),
        "4 GiB length": (b"\xff\xff\xff\xff", False),
        "not json": (frame(b"not json"), False),
        "not utf-8": (frame(b"\xff\xfe\x00"), False),
        "json array": (frame(b"[1, 2, 3]"), False),
        "json string": (frame(b'"hello"'), False),
        "truncated body": (struct.pack(">I", 100) + b"short", True),
        "truncated header": (b"\x00\x00", True),
    }
    for name, (wire, half_close) in cases.items():
        s = raw_connect(server.sock)
        try:
            s.sendall(wire)
            if half_close:
                s.shutdown(socket.SHUT_WR)
            assert_closed_without_reply(s)
        finally:
            s.close()
        assert server.proc.poll() is None, name
        assert server.ping()["ok"], name
    raw_connect(server.sock).close()  # kết nối rồi đóng ngay: không sao
    assert server.ping()["ok"]


def test_invalid_job_gets_error_reply_and_worker_survives(server):
    bad_jobs = [
        {"op": "nope"},
        make_job("x", language="ruby"),
        make_job("x", mode="stdin", language="python"),
        {**make_job("x"), "tests": "not a list"},
        {**make_job("x"), "tests": [{"id": 1, "stdin": ""}]},
        {**make_job("x"), "time_limit_ms": -5},
        {**make_job("x"), "memory_mb": "lots"},
        {**make_job("x"), "code": 123},
        make_job("def solution():\n    return 1\n", name="not valid!"),  # qua kiểm khung, run_tests ném ValueError trong worker
    ]
    for job in bad_jobs:
        s = raw_connect(server.sock)
        try:
            s.sendall(frame(json.dumps(job).encode()))
            reply = protocol.recv_frame(s, protocol.MAX_RESULT_BYTES)
        finally:
            s.close()
        assert set(reply) == {"error"} and isinstance(reply["error"], str) and reply["error"], (job.get("op"), reply)
    with pytest.raises(RunnerRejected, match="runner"):  # M2: "job không hợp lệ" tách được khỏi "runner sập"
        server.job(make_job("x", language="ruby"))
    assert issubclass(RunnerRejected, RunnerUnavailable)
    # WORKERS=1: nếu worker đã chết vì ngoại lệ ở trên thì job sau này sẽ treo
    res = server.job(make_job("def solution():\n    return 7\n"), timeout=20)
    assert value(res["results"][0]) == 7


ATTACK_CODE = dd(
    """
    import os, time
    def attempt(f):
        try:
            f()
            return 0
        except OSError as e:
            return e.errno
    def solution(kind, server_pid):
        if kind == "kill":
            jail = os.getppid()
            return {
                "kill_jail": attempt(lambda: os.kill(jail, 9)),
                "kill_server": attempt(lambda: os.kill(server_pid, 9)),
                "killpg_server": attempt(lambda: os.killpg(os.getpgid(server_pid), 9)),
                "kill_all": attempt(lambda: os.kill(-1, 9)),
                "server_environ": attempt(lambda: open("/proc/%d/environ" % server_pid, "rb").read()),
                "server_mem": attempt(lambda: open("/proc/%d/mem" % server_pid, "rb")),
            }
        if kind == "fork":
            while True:
                os.fork()
        while True:
            time.sleep(1000)
    """
)


def test_server_survives_child_attacks(server):
    assert server.ping()["ok"]
    before = nprocs()
    job = make_job(
        ATTACK_CODE,
        [fn_stdin("kill", server.proc.pid), fn_stdin("fork", server.proc.pid), fn_stdin("sleep", server.proc.pid)],
        tl=1500,
    )
    res = server.job(job)
    kill, fork, sleep = res["results"]
    assert (kill["status"], fork["status"], sleep["status"]) == ("ok", "runtime_error", "timeout"), res
    v = value(kill)
    for k in ("kill_jail", "kill_server", "killpg_server", "kill_all"):
        assert v[k] == errno.EPERM, (k, v)
    for k in ("server_environ", "server_mem"):
        assert v[k] == errno.EACCES, (k, v)  # server không dumpable: /proc/<server>/* thuộc root
    assert "PermissionError" in fork["stderr"]
    assert server.proc.poll() is None
    assert server.ping() == {"ok": True, "workers": 1, "busy": 0}
    assert value(server.job(make_job("def solution():\n    return 1\n"))["results"][0]) == 1
    assert settle(lambda: nprocs() == before), (before, nprocs())  # không để lại tiến trình hay zombie


def test_jobs_do_not_see_each_other(server):
    # Ứng viên cùng uid với runner nên "không thấy nhau" đạt được nhờ chạy nối tiếp (JUDGE_WORKERS=1), không nhờ quyền.
    code_a = dd(
        """
        import os, time
        def solution():
            start = time.time()
            with open("a-secret.txt", "w") as f:
                f.write("secret-A")
            time.sleep(1.0)
            return {"pid": os.getpid(), "cwd": os.getcwd(), "file": os.path.join(os.getcwd(), "a-secret.txt"),
                    "start": start, "end": time.time()}
        """
    )
    code_b = dd(
        """
        import os, sys, time
        def attempt(f):
            try:
                f()
                return 0
            except OSError as e:
                return e.errno
        def solution(extra):
            start = time.time()
            jobdir = sys.argv[1]  # của chính B (jail của B cũng có nó trong cmdline)
            found = []
            for root, dirs, files in os.walk("/work"):
                found += [os.path.join(root, f) for f in files if f.startswith("a-secret")]
            mine = os.getpid()
            others = []
            kills = {}
            for d in os.listdir("/proc"):
                if not d.isdigit() or int(d) == mine:
                    continue
                try:
                    cmd = open("/proc/%s/cmdline" % d, "rb").read().replace(b"\\0", b" ").decode("utf-8", "replace")
                except OSError:
                    continue
                if "py_function.py" in cmd and jobdir not in cmd:
                    others.append(cmd)
                kills[d] = attempt(lambda: os.kill(int(d), 9))
            return {"start": start, "pid": mine, "work": sorted(os.listdir("/work")), "cwd": os.getcwd(),
                    "found_a_file": found, "other_candidates": others, "kill_results": sorted(set(kills.values()))}
        """
    )
    with ThreadPoolExecutor(2) as ex:
        fa = ex.submit(send_job, server.sock, make_job(code_a), 60)
        time.sleep(0.4)  # A đã chạy (khởi động ~20 ms) và đang ngủ
        assert server.ping() == {"ok": True, "workers": 1, "busy": 1}  # ping không phải xếp hàng sau job
        fb = ex.submit(send_job, server.sock, make_job(code_b, [fn_stdin(0)]), 60)
        a = value(fa.result(60)["results"][0])
        b = value(fb.result(60)["results"][0])
    assert b["start"] >= a["end"], (a, b)  # B chỉ bắt đầu sau khi A xong
    assert b["found_a_file"] == [] and b["other_candidates"] == [], b
    assert len(b["work"]) == 2 and os.path.basename(b["cwd"]) in b["work"], b  # chỉ có thư mục job và thư mục test của chính B
    assert set(b["kill_results"]) <= {errno.EPERM, errno.ESRCH}, b  # không giết được tiến trình nào
    # job sau cùng nhìn lại dấu vết của A: cwd, file và pid đều đã biến mất
    probe = dd(
        """
        import os
        def solution(pid, cwd, path):
            def exists(p):
                return os.path.exists(p)
            return {"pid": exists("/proc/%d" % pid), "cwd": exists(cwd), "file": exists(path)}
        """
    )
    p = value(server.job(make_job(probe, [fn_stdin(a["pid"], a["cwd"], a["file"])]))["results"][0])
    assert p == {"pid": False, "cwd": False, "file": False}


def test_abandoned_job_is_skipped_not_run(server):
    slow = make_job("import time\ndef solution():\n    time.sleep(1.0)\n    return 1\n")
    with ThreadPoolExecutor(1) as ex:
        fa = ex.submit(send_job, server.sock, slow, 60)
        time.sleep(0.3)
        s = raw_connect(server.sock)  # B: ngủ 3 s, bị bỏ rơi ngay (API đã hết hạn)
        s.sendall(frame(json.dumps(make_job("import time\ndef solution():\n    time.sleep(3)\n    return 1\n")).encode()))
        s.close()
        time.sleep(0.1)
        t0 = time.monotonic()
        res = send_job(server.sock, make_job("def solution():\n    return 2\n"), 30)  # C
        waited = time.monotonic() - t0
        fa.result(60)
    assert value(res["results"][0]) == 2
    assert waited < 2.0, waited  # nếu B vẫn chạy, C phải đợi thêm ~3 s


def test_client_timeout_raises_but_server_keeps_working(server):
    slow = make_job("import time\ndef solution():\n    time.sleep(1.5)\n    return 1\n")
    t0 = time.monotonic()
    with pytest.raises(RunnerUnavailable):
        send_job(server.sock, slow, 0.5)
    assert time.monotonic() - t0 < 1.4
    assert server.ping()["ok"]
    assert value(server.job(make_job("def solution():\n    return 3\n"), 30)["results"][0]) == 3


def test_parallel_requires_opt_in():
    d = make_sock_dir()
    try:
        env = server_env(d + "/runner.sock", workers=2)
        proc, log = spawn_server(env)
        try:
            assert proc.wait(15) not in (0, None)
            log.seek(0)
            msg = log.read().decode("utf-8", "replace")
            assert "JUDGE_ALLOW_PARALLEL" in msg and "JUDGE_WORKERS" in msg, msg
            assert not os.path.exists(d + "/runner.sock")  # từ chối trước khi bind
        finally:
            stop_server(proc)
            log.close()
    finally:
        remove_sock_dir(d)


@pytest.mark.parametrize("bad", ["0", "-1", "abc", "2.5", "99"])
def test_invalid_worker_count_refused(bad):
    d = make_sock_dir()
    try:
        proc, log = spawn_server(server_env(d + "/runner.sock", extra={"JUDGE_WORKERS": bad}))
        try:
            assert proc.wait(15) not in (0, None)
            log.seek(0)
            assert "JUDGE_WORKERS" in log.read().decode("utf-8", "replace")
        finally:
            stop_server(proc)
            log.close()
    finally:
        remove_sock_dir(d)


def test_parallel_opt_in_runs_jobs_concurrently_and_sweeps_only_when_idle():
    with running_server(workers=2, allow_parallel=True) as srv:
        assert srv.ping() == {"ok": True, "workers": 2, "busy": 0}
        long_job = make_job("import time\ndef solution():\n    time.sleep(1.5)\n    return 'long'\n")
        short_job = make_job("import time\ndef solution():\n    time.sleep(0.8)\n    return 'short'\n")
        t0 = time.monotonic()
        with ThreadPoolExecutor(2) as ex:
            fl = ex.submit(send_job, srv.sock, long_job, 60)
            fs = ex.submit(send_job, srv.sock, short_job, 60)
            time.sleep(0.1)
            assert srv.ping()["busy"] == 2
            short = fs.result(60)
            long = fl.result(60)
        elapsed = time.monotonic() - t0
        assert value(short["results"][0]) == "short"
        assert value(long["results"][0]) == "long"  # job ngắn xong (rảnh một phần) không làm gì job dài đang chạy
        assert elapsed < 2.1, elapsed  # song song ~1.6 s; nối tiếp sẽ là ~2.4 s
        assert settle(lambda: srv.ping()["busy"] == 0)


def test_sigterm_exits_cleanly():
    with running_server() as srv:
        srv.proc.terminate()
        assert srv.proc.wait(10) == 0, srv.log_text()


def test_stale_socket_file_is_replaced():
    d = make_sock_dir()
    try:
        sock = d + "/runner.sock"
        s = socket.socket(socket.AF_UNIX)
        s.bind(sock)
        s.close()  # file socket còn lại, không ai nghe (server trước bị kill -9)
        assert stat.S_ISSOCK(os.stat(sock).st_mode)
        with running_server(sock=sock) as srv:
            assert srv.ping()["ok"]
    finally:
        remove_sock_dir(d)


def test_socket_and_dir_permissions_and_candidate_cannot_touch_them():
    probe = dd(
        """
        import os
        def attempt(f):
            try:
                f()
                return 0
            except OSError as e:
                return e.errno
        SOCK = "/run/judge/runner.sock"
        def solution():
            return {
                "unlink_sock": attempt(lambda: os.unlink(SOCK)),
                "rename_sock": attempt(lambda: os.rename(SOCK, SOCK + ".moved")),
                "create_file": attempt(lambda: open("/run/judge/evil", "w")),
                "mkdir": attempt(lambda: os.mkdir("/run/judge/evil.d")),
                "symlink": attempt(lambda: os.symlink("/work", "/run/judge/evil.lnk")),
                "link_sock": attempt(lambda: os.link(SOCK, "/run/judge/hard.sock")),
                "rename_dir": attempt(lambda: os.rename("/run/judge", "/run/judge2")),
                "chmod_dir": attempt(lambda: os.chmod("/run/judge", 0o777)),
                "chmod_sock": attempt(lambda: os.chmod(SOCK, 0o666)),
                "dir_mode": oct(os.stat("/run/judge").st_mode & 0o777),
            }
        """
    )
    with running_server(sock=DEFAULT_SOCK) as srv:  # đường mặc định như production
        dst, sst = os.stat(RUN_DIR), os.stat(DEFAULT_SOCK)
        assert stat.S_IMODE(dst.st_mode) == 0o550, oct(dst.st_mode)  # server khoá thư mục sau khi bind
        assert stat.S_ISSOCK(sst.st_mode) and stat.S_IMODE(sst.st_mode) == 0o660, oct(sst.st_mode)
        assert sst.st_uid == os.geteuid() and sst.st_gid == os.getegid()  # nhóm judge: uid API (10002) kết nối được
        v = value(srv.job(make_job(probe))["results"][0])
        for k in ("unlink_sock", "rename_sock", "create_file", "mkdir", "symlink", "link_sock", "rename_dir", "chmod_dir", "chmod_sock"):
            assert v[k] in (errno.EACCES, errno.EPERM, errno.EBUSY, errno.EROFS), (k, v)
        assert v["dir_mode"] == "0o550"
        assert sorted(os.listdir(RUN_DIR)) == ["runner.sock"]
        assert srv.ping()["ok"]  # socket còn nguyên và còn phục vụ
        assert value(srv.job(make_job("def solution():\n    return 9\n"))["results"][0]) == 9
        assert stat.S_IMODE(os.stat(RUN_DIR).st_mode) == 0o550


def test_server_restart_with_locked_socket_dir():
    # restart: unless-stopped: server chết không kịp dọn (kill -9) → lần khởi động sau gặp thư mục 0550 và socket cũ; phải mở khoá,
    # thay socket, khoá lại
    with running_server(sock=DEFAULT_SOCK) as first:
        first.proc.kill()
        first.proc.wait()
        assert stat.S_IMODE(os.stat(RUN_DIR).st_mode) == 0o550 and stat.S_ISSOCK(os.stat(DEFAULT_SOCK).st_mode)
        proc, log = spawn_server(server_env(DEFAULT_SOCK))
        second = Srv(proc, DEFAULT_SOCK, log)
        try:
            wait_ready(second)
            assert second.ping()["ok"]
            assert stat.S_IMODE(os.stat(RUN_DIR).st_mode) == 0o550
            assert stat.S_IMODE(os.stat(DEFAULT_SOCK).st_mode) == 0o660
        finally:
            stop_server(proc)
            log.close()


def test_subreaper_flag_and_not_dumpable():
    code = dd(
        """
        import ctypes
        from judge.runner import server
        libc = ctypes.CDLL(None, use_errno=True)
        flag = ctypes.c_int(-1)
        before = libc.prctl(37, ctypes.byref(flag), 0, 0, 0), flag.value
        server.become_subreaper()
        flag = ctypes.c_int(-1)
        after = libc.prctl(37, ctypes.byref(flag), 0, 0, 0), flag.value
        server.harden_runner()
        print(before, after, libc.prctl(3, 0, 0, 0, 0))  # PR_GET_DUMPABLE
        """
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd="/app", timeout=30)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split("\n")[0] == "(0, 0) (0, 1) 0", out.stdout


def test_leftover_processes_swept():
    # Server (ở đây: ngay trong tiến trình pytest, chạy `run` giả) phải giết mọi hậu duệ còn sót sau job và thu xác zombie.
    runner_server.become_subreaper()
    d = make_sock_dir()
    pids, keep = {}, []

    def fake_run(job: dict) -> dict:
        z = subprocess.Popen(["true"])  # con đã thoát nhưng chưa ai wait: zombie
        c = subprocess.Popen(["sleep", "300"], start_new_session=True)  # con còn sống
        keep.extend([z, c])
        out = subprocess.run(["sh", "-c", "sleep 300 >/dev/null 2>&1 & echo $!"], capture_output=True, text=True)  # sh thoát, sleep mồ côi
        pids.update(zombie=z.pid, child=c.pid, orphan=int(out.stdout.strip()))
        assert settle(lambda: runner_server.proc_state(z.pid) == "Z")
        return {"compile_error": None, "results": []}

    srv = runner_server.Server(d + "/runner.sock", workers=1, run=fake_run)
    srv.bind()
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        assert send_job(d + "/runner.sock", make_job("pass"), 30) == {"compile_error": None, "results": []}
        assert set(pids) == {"zombie", "orphan", "child"}
        # trả lời chỉ gửi sau khi dọn xong: không còn dấu vết nào (kể cả zombie)
        for name, pid in pids.items():
            assert not os.path.exists(f"/proc/{pid}"), (name, pid)
        assert send_job(d + "/runner.sock", {"op": "ping"}, 5) == {"ok": True, "workers": 1, "busy": 0}
    finally:
        srv.shutdown()
        t.join(10)
        remove_sock_dir(d)
        for pid in pids.values():
            with contextlib.suppress(OSError):
                os.kill(pid, 9)
    assert not t.is_alive()


def test_descendants_of_and_sweep_helpers():
    code = "import os, subprocess, time\nsubprocess.Popen(['sleep', '300'])\ntime.sleep(300)\n"
    root = subprocess.Popen([sys.executable, "-c", code])
    try:
        assert settle(lambda: len(runner_server.descendants_of(root.pid)) == 1)
        (child,) = runner_server.descendants_of(root.pid)
        assert child != root.pid and runner_server.descendants_of(os.getpid()).count(root.pid) == 1
        assert runner_server.kill_descendants(root.pid) >= 1
        assert settle(lambda: all(runner_server.proc_state(p) in (None, "Z") for p in (child,)))
    finally:
        root.kill()
        root.wait()


# ---------------------------------------------------------------- fix round 1: byte budget của trả lời (C1), bộ đệm nhận (M3), BaseException (M5)

CONTROL_SAMPLE = "".join(chr(i) for i in range(0x20)) + '"\\/\x7f é ✓ 😀 plain'


@pytest.mark.parametrize("slice_chars", [1, 7, 1 << 20])
def test_streamed_encoding_is_identical_to_json_dumps(monkeypatch, slice_chars):
    monkeypatch.setattr(protocol, "SLICE_CHARS", slice_chars)
    objs = [
        {},
        {"ok": True, "workers": 4, "busy": 0},
        {"compile_error": None, "results": [{"id": "t0", "status": "ok", "time_ms": 3, "output": CONTROL_SAMPLE * 3, "x": [1, 2.5, None, False, {"k": "v"}]}]},
        {"error": "Tiếng Việt ✓ \u0001"},
        {"results": []},
    ]
    for obj in objs:
        want = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        assert b"".join(protocol.iter_encoded(obj)) == want
        assert protocol.frame_length(obj) == len(want)
    a, b = socket.socketpair()  # và khung stream qua socket đọc lại đúng
    try:
        obj = objs[2]
        t = threading.Thread(target=protocol.send_frame, args=(a, obj, MAX_JOB_BYTES))
        t.start()
        assert protocol.recv_frame(b, MAX_JOB_BYTES, time.monotonic() + 10) == obj
        t.join()
    finally:
        a.close()
        b.close()


def test_fit_reply_budget_charges_encoded_bytes():
    n = 1 << 16  # 64 KiB ký tự điều khiển -> 384 KiB sau khi mã hoá JSON (6 byte mỗi ký tự)
    def test(i, output):
        return {"id": f"t{i}", "status": "ok", "time_ms": 1, "max_rss_kb": 1, "exit_code": 0, "signal": None, "output": output, "stdout": "", "stderr": ""}
    result = {"compile_error": None, "results": [test(0, "\x01" * n), test(1, "\x01" * n), test(2, "\x01" * n), test(3, "ok"), test(4, "")]}
    result["results"][4]["status"] = "runtime_error"
    budget = 1 << 20  # 1 MiB: chứa được hai test 384 KiB, không chứa ba
    out = runner_server.fit_reply_budget(result, budget)
    assert [r["status"] for r in out["results"]] == ["ok", "ok", "output_limit", "ok", "runtime_error"], out["results"]
    assert [len(r["output"]) for r in out["results"]] == [n, n, 0, 2, 0]
    assert protocol.frame_length(out) <= budget
    assert protocol.frame_length({"a": "\x01" * n}) > 6 * n  # tính theo byte đã mã hoá, không theo số ký tự
    # đã hết ngân sách: test không còn output không bị đổi trạng thái; chỉ đuôi stdout/stderr bị bỏ
    tight = {"compile_error": None, "results": [test(0, "\x01" * n), {**test(1, ""), "status": "runtime_error", "stderr": "e" * 4000}]}
    out = runner_server.fit_reply_budget(tight, 6 * n + 200)
    assert [r["status"] for r in out["results"]] == ["ok", "runtime_error"] and out["results"][1]["stderr"] == ""


def read_frame_stats(sock_path: str, job: dict, count: tuple) -> tuple:
    """Gửi job, đọc khung trả lời theo luồng (không giữ trong bộ nhớ), trả (độ dài khung, số lần xuất hiện của từng mẫu)."""
    s = raw_connect(sock_path)
    s.settimeout(120)
    try:
        s.sendall(frame(json.dumps(job).encode()))
        hdr = b""
        while len(hdr) < 4:
            hdr += s.recv(4 - len(hdr))
        total = int.from_bytes(hdr, "big")
        counts, got, tail = [0] * len(count), 0, b""
        keep = max(len(c) for c in count) - 1
        while got < total:
            chunk = s.recv(min(1 << 20, total - got))
            assert chunk, f"connection closed after {got} of {total} bytes"
            got += len(chunk)
            data = tail + chunk
            for i, pat in enumerate(count):
                counts[i] += data.count(pat)
            tail = data[-keep:]
        return total, counts
    finally:
        s.close()


def vm_hwm_mb(pid: int) -> float:
    for line in open(f"/proc/{pid}/status"):
        if line.startswith("VmHWM:"):
            return int(line.split()[1]) / 1024
    raise AssertionError("no VmHWM")


def test_reply_budget_bounds_frame_and_server_memory(server):
    # C1: ứng viên ghi 16 MiB ký tự điều khiển vào fd 3 rồi _exit(0): mỗi byte thành \u00XX (6 byte) trong JSON. Khung phải bị chặn ở
    # RESULT_BUDGET_BYTES tính theo byte đã mã hoá, test vượt ngân sách thành output_limit, server không phình bộ nhớ.
    n = 16 << 20
    code = f"import os\ndef solution():\n    os.write(3, b'\\x01' * {n})\n    os._exit(0)\n"
    tests = 8
    job = make_job(code, [fn_stdin() for _ in range(tests)], tl=10000)
    total, (ok, limited) = read_frame_stats(server.sock, job, (b'"status":"ok"', b'"status":"output_limit"'))
    assert total <= protocol.RESULT_BUDGET_BYTES + (1 << 20), total
    assert (ok, limited) == (2, tests - 2), (ok, limited)  # mỗi test ~96 MiB mã hoá: hai test vào ngân sách 256 MiB, còn lại bị bỏ output
    assert server.proc.poll() is None
    assert vm_hwm_mb(server.proc.pid) < 700, vm_hwm_mb(server.proc.pid)  # trước khi sửa: mã hoá ba bản (chunks, nối, bytes) của khung > 1 GiB
    assert server.ping()["ok"]
    assert value(server.job(make_job("def solution():\n    return 5\n"))["results"][0]) == 5


def test_recv_frame_does_not_preallocate_from_header():
    # M3: header khai 100 MiB mà chỉ gửi 1 KiB: bộ đệm phải lớn dần theo dữ liệu thật
    a, b = socket.socketpair()
    try:
        a.sendall(struct.pack(">I", 100 << 20) + b"x" * 1024)
        tracemalloc.start()
        try:
            with pytest.raises(socket.timeout):
                protocol.recv_frame(b, MAX_JOB_BYTES, None, 0.2)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < 8 << 20, peak
    finally:
        a.close()
        b.close()


def test_worker_survives_baseexception_from_run():
    # M5: SystemExit / KeyboardInterrupt trong `run` không được làm worker chết (WORKERS=1: job sau sẽ treo, kết nối hiện tại treo mãi)
    d = make_sock_dir()

    def fake_run(job: dict) -> dict:
        if job["code"] == "boom":
            raise SystemExit(3)
        if job["code"] == "interrupt":
            raise KeyboardInterrupt
        return {"compile_error": None, "results": []}

    srv = runner_server.Server(d + "/runner.sock", workers=1, run=fake_run)
    srv.bind()
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        for code in ("boom", "interrupt"):
            with pytest.raises(RunnerRejected, match="SystemExit|KeyboardInterrupt"):
                send_job(d + "/runner.sock", make_job(code), 10)
        assert send_job(d + "/runner.sock", make_job("fine"), 10) == {"compile_error": None, "results": []}
        assert send_job(d + "/runner.sock", {"op": "ping"}, 5) == {"ok": True, "workers": 1, "busy": 0}
    finally:
        srv.shutdown()
        t.join(10)
        remove_sock_dir(d)


# ---------------------------------------------------------------- fix round 1: không có tiến trình dumpable nào khác ngoài ứng viên (I1)

SCAN_CODE = dd(
    """
    import os
    def state(pid):
        try:
            return open("/proc/%d/stat" % pid, "rb").read().decode("ascii", "replace").rpartition(")")[2].split()[0]
        except OSError:
            return None
    def solution(server_pid):
        me, jail = os.getpid(), os.getppid()
        dumpable = []
        for d in os.listdir("/proc"):
            if d.isdigit() and state(int(d)) not in (None, "Z", "X"):
                try:
                    if os.stat("/proc/%s/environ" % d).st_uid != 0:  # dumpable: file trong /proc/<pid> thuộc uid của nó; không dumpable: root
                        dumpable.append(int(d))
                except OSError:
                    pass
        return {"me": me, "dumpable": sorted(dumpable), "server_owner": os.stat("/proc/%d/environ" % server_pid).st_uid,
                "jail_owner": os.stat("/proc/%d/environ" % jail).st_uid}
    """
)


def test_no_dumpable_runner_process_besides_the_candidate(server):
    # I1: ứng viên cùng uid chỉ được thấy (và đọc /proc/<pid>/{mem,environ,maps}) của chính nó. Server và jail đều không dumpable; pid 1 ở đây là
    # pytest (khung test, không có trong container runner thật nơi pid 1 là server). Một tiến trình phụ như `docker exec` dưới uid runner sẽ hiện ở
    # đây là dumpable (xem README: chỉ `docker exec -u 10002`, và compose không có healthcheck cho runner).
    v = value(server.job(make_job(SCAN_CODE, [fn_stdin(server.proc.pid)]))["results"][0])
    assert v["server_owner"] == 0 and v["jail_owner"] == 0, v
    assert set(v["dumpable"]) - {1, v["me"]} == set(), v
    # đối chứng: một tiến trình phụ cùng uid (như `docker exec` dưới uid runner) hiện ra trong lần quét, tức là lần quét trên đủ nhạy
    helper = subprocess.Popen(["sleep", "30"])
    try:
        v2 = value(server.job(make_job(SCAN_CODE, [fn_stdin(server.proc.pid)]))["results"][0])
        assert helper.pid in v2["dumpable"], v2
    finally:
        helper.kill()
        helper.wait()


# ---------------------------------------------------------------- fix round 1: cảnh báo Yama ptrace_scope (I1)


def test_ptrace_scope_warning():
    d = make_sock_dir()
    try:
        path = d + "/ptrace_scope"
        assert "ptrace_scope" in runner_server.ptrace_scope_warning(path)  # thiếu file (không có Yama)
        for text, warns in (("0\n", True), ("1\n", False), ("2\n", False), ("3\n", False)):
            with open(path, "w") as f:
                f.write(text)
            w = runner_server.ptrace_scope_warning(path)
            assert (w is not None) == warns, (text, w)
    finally:
        remove_sock_dir(d)


def test_server_logs_ptrace_scope_warning_only_when_unsafe():
    try:
        unsafe = open("/proc/sys/kernel/yama/ptrace_scope").read().strip() == "0"
    except OSError:
        unsafe = True
    with running_server() as srv:
        assert ("ptrace_scope" in srv.log_text()) == unsafe, srv.log_text()


# ---------------------------------------------------------------- Task 4: `result_budget_bytes` (API đặt ngân sách byte của trả lời mỗi job)


def reply_job(n_tests, kb, budget=None):
    code = f"def solution():\n    return 'x' * ({kb} * 1024)\n"
    job = make_job(code, [fn_stdin() for _ in range(n_tests)], tl=10000)
    if budget is not None:
        job["result_budget_bytes"] = budget
    return job


def test_result_budget_field_is_validated_and_clamped():
    ok = reply_job(1, 1)
    assert runner_server.validate_job(ok) is None
    for good in (1, 1 << 20, RESULT_BUDGET_CEIL, RESULT_BUDGET_CEIL * 100):
        assert runner_server.validate_job({**ok, "result_budget_bytes": good}) is None
    for bad in (0, -1, 1.5, "32", True, None, [1]):
        assert runner_server.validate_job({**ok, "result_budget_bytes": bad}) is not None, bad
    assert runner_server.job_reply_budget(ok) == RESULT_BUDGET_CEIL  # không có trường → trần mặc định
    assert runner_server.job_reply_budget({**ok, "result_budget_bytes": 1 << 20}) == 1 << 20
    assert runner_server.job_reply_budget({**ok, "result_budget_bytes": RESULT_BUDGET_CEIL * 100}) == RESULT_BUDGET_CEIL  # không vượt 256 MiB


def test_result_budget_field_is_honoured_by_the_server(server):
    # mỗi test trả 400 KiB: ngân sách 1 MiB chứa hai test, test thứ ba (và sau) bị output_limit; không đặt trường thì cả ba đều ok
    res = server.job(reply_job(4, 400, budget=1 << 20), timeout=60)
    assert [r["status"] for r in res["results"]] == ["ok", "ok", "output_limit", "output_limit"], [r["status"] for r in res["results"]]
    assert [len(r["output"]) > 0 for r in res["results"]] == [True, True, False, False]
    res = server.job(reply_job(4, 400), timeout=60)
    assert [r["status"] for r in res["results"]] == ["ok"] * 4
    res = server.job(reply_job(2, 400, budget=RESULT_BUDGET_CEIL * 100), timeout=60)  # trần 256 MiB vẫn là trần
    assert [r["status"] for r in res["results"]] == ["ok", "ok"]
    assert server.ping()["ok"]
