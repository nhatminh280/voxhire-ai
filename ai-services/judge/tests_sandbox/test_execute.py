"""Test cô lập của judge. Chạy TRONG container runner đã cứng hoá (judge/scripts/test-sandbox.sh), gọi `run_tests` trực tiếp.

Pytest ở đây đóng vai "runner": ứng viên chạy cùng uid, nên các test kiểm cả việc ứng viên không với tới được tiến trình cha.
Không dùng fixture tmp_path (rootfs chỉ đọc): thư mục tạm nằm ở /work (tmpfs).
"""
import errno
import json
import os
import signal
import subprocess
import tempfile
import textwrap
import time

import pytest

from judge.runner.execute import JAIL_PATH, run_process, run_tests
from judge.runner.limits import Limits

MEM = 256


def dd(s: str) -> str:
    return textwrap.dedent(s).lstrip("\n")


def fn_stdin(*inputs) -> str:
    return json.dumps({"inputs": list(inputs)})


def run_job(mode, language, code, stdins, *, tl=10000, mem=MEM, name="solution", expect_compile_error=False) -> list[dict]:
    job = {
        "mode": mode,
        "language": language,
        "code": code,
        "function_name": name if mode == "function" else None,
        "tests": [{"id": f"t{i}", "stdin": s} for i, s in enumerate(stdins)],
        "time_limit_ms": tl,
        "memory_mb": mem,
    }
    res = run_tests(job)
    if expect_compile_error:
        assert res["compile_error"], res
        assert res["results"] == []
        return res
    assert res["compile_error"] is None, res["compile_error"]
    assert [r["id"] for r in res["results"]] == [f"t{i}" for i in range(len(stdins))]
    return res["results"]


def run_fn(language, code, *inputs, **kw) -> dict:
    return run_job("function", language, code, [fn_stdin(*inputs)], **kw)[0]


def run_stdin(language, code, stdin="", **kw) -> dict:
    return run_job("stdin", language, code, [stdin], **kw)[0]


def value(r: dict):
    assert r["status"] == "ok", (r["status"], r["stderr"][-1500:])
    return json.loads(r["output"])["value"]


def nprocs() -> int:
    return len([d for d in os.listdir("/proc") if d.isdigit()])


# ---------------------------------------------------------------- chạy được


def test_python_function_ok():
    code = "def solution(a, b):\n    return a + b\n"
    rs = run_job("function", "python", code, [fn_stdin(2, 3), fn_stdin(10, -4)])
    assert [r["status"] for r in rs] == ["ok", "ok"]
    assert json.loads(rs[0]["output"]) == {"value": 5}
    assert json.loads(rs[1]["output"]) == {"value": 6}
    r = rs[0]
    assert set(r) == {"id", "status", "time_ms", "max_rss_kb", "exit_code", "signal", "output", "stdout", "stderr"}
    assert r["exit_code"] == 0 and r["signal"] is None and r["time_ms"] >= 0 and r["max_rss_kb"] > 0


def test_python_function_name_and_main_guard():
    code = dd(
        """
        def helper(x):
            return x * 2
        def twice(x):
            print("noise")
            return helper(x)
        if __name__ == "__main__":
            raise SystemExit("main guard must not run")
        """
    )
    r = run_fn("python", code, 21, name="twice")
    assert value(r) == 42
    assert r["stdout"].strip() == "noise"


def test_python_deep_recursion_allowed():
    code = "def solution(n):\n    return 0 if n == 0 else 1 + solution(n - 1)\n"
    assert value(run_fn("python", code, 50000)) == 50000


def test_python_threads_allowed():
    code = dd(
        """
        import threading
        def solution():
            out = []
            threading.stack_size(1 << 20)  # mặc định = RLIMIT_STACK (256 MB) mỗi thread, vượt RLIMIT_AS của Python
            ts = [threading.Thread(target=out.append, args=(i,)) for i in range(4)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            return sorted(out)
        """
    )
    assert value(run_fn("python", code)) == [0, 1, 2, 3]


def test_js_function_ok():
    code = "function solution(a, b) { return [a + b, 'x']; }\n"
    rs = run_job("function", "javascript", code, [fn_stdin(2, 3)])
    assert value(rs[0]) == [5, "x"]


def test_js_async_function_ok_and_stdout_kept():
    code = "async function solution(a) { console.log('hi'); return a * 2; }"
    r = run_fn("javascript", code, 4)
    assert value(r) == 8
    assert r["stdout"].strip() == "hi"


def test_js_deep_recursion_allowed():
    # I4: mặc định V8 (~984 KB stack) chỉ ~10 800 tầng; runner đặt --stack-size dưới RLIMIT_STACK của jail
    code = "function solution(n) { return n === 0 ? 0 : 1 + solution(n - 1); }\n"
    assert value(run_fn("javascript", code, 200_000)) == 200_000
    dfs = dd(
        """
        function dfs(node, depth) {
          const kids = [node + 1];  // một mảng cục bộ mỗi tầng, như DFS thật
          let s = 1;
          for (const k of kids) { if (depth > 0) s += dfs(k, depth - 1); }
          return s;
        }
        function solution(n) { return dfs(0, n); }
        """
    )
    assert value(run_fn("javascript", dfs, 200_000)) == 200_001


def test_js_unbounded_recursion_is_a_clean_runtime_error():
    # --stack-size nằm dưới RLIMIT_STACK nên đệ quy vô hạn là RangeError (runtime_error), không phải SIGSEGV của kernel
    r = run_fn("javascript", "function solution() { return solution() + 1; }\n", tl=20000)
    assert r["status"] == "runtime_error" and r["signal"] is None and "RangeError" in r["stderr"], r
    assert r["max_rss_kb"] < MEM * 1024, r  # và không vì thế mà bị tính nhầm là hết bộ nhớ


def test_cpp17_stdin_ok():
    code = dd(
        """
        #include <bits/stdc++.h>
        using namespace std;
        int main() {
            long long a, b;
            cin >> a >> b;
            auto [s, d] = pair<long long, long long>{a + b, a - b};
            cout << s << " " << d << "\\n";
        }
        """
    )
    r = run_stdin("cpp17", code, "2 3\n")
    assert r["status"] == "ok", r
    assert r["output"] == "5 -1\n"


def test_cpp17_compile_error_reported():
    res = run_job("stdin", "cpp17", "int main( {", [""], expect_compile_error=True)
    assert "error" in res["compile_error"]


@pytest.mark.parametrize(
    "code",
    [
        "import java.util.*;\npublic class Main { public static void main(String[] a) {"
        " Scanner s = new Scanner(System.in); System.out.println(s.nextInt() + s.nextInt()); } }\n",
        "import java.util.*;\npublic class Foo { public static void main(String[] a) {"
        " Scanner s = new Scanner(System.in); System.out.println(s.nextInt() + s.nextInt()); } }\n",
        "import java.util.*;\nclass Helper { static int add(int x, int y) { return x + y; } }\n"
        "class Solver { public static void main(String[] a) {"
        " Scanner s = new Scanner(System.in); System.out.println(Helper.add(s.nextInt(), s.nextInt())); } }\n",
    ],
    ids=["public-Main", "public-Foo", "no-public-class"],
)
def test_java17_stdin_ok(code):
    r = run_stdin("java17", code, "2 3\n", tl=20000)
    assert r["status"] == "ok", r
    assert r["output"] == "5\n"


def test_java17_compile_error_reported():
    res = run_job("stdin", "java17", "public class Main { void x( }", [""], expect_compile_error=True)
    assert "Main.java" in res["compile_error"]


def test_python3_stdin_ok():
    r = run_stdin("python3", "a, b = map(int, input().split())\nprint(a + b)\n", "2 3\n")
    assert r["status"] == "ok", r
    assert r["output"] == "5\n"


def test_python3_nonzero_exit_is_runtime_error():
    r = run_stdin("python3", "import sys\nsys.exit(4)\n")
    assert r["status"] == "runtime_error" and r["exit_code"] == 4  # exit 4 chỉ là load_error ở chế độ function


def test_custom_checker_job():
    checker = "def check(inputs, expected, got):\n    return got == expected * 2\n"
    cases = [{"inputs": [1], "expected": 3, "got": 6}, {"inputs": [1], "expected": 3, "got": 7}]
    rs = run_job("check", "python", checker, [json.dumps(cases)], tl=5000)
    assert rs[0]["status"] == "ok", rs[0]
    assert rs[0]["output"] == "[true, false]"


def test_custom_checker_broken_code_is_a_load_error_not_all_false():
    # lỗi của gói kho (checker không nạp được) phải lộ ra (API trả 500), không được lặng lẽ chấm sai mọi ca; ngoại lệ ở từng ca vẫn chỉ là False cho ca đó
    cases = [{"inputs": [1], "expected": 3, "got": 6}]
    for broken in ("def check(:\n", "x = 1\n", "check = 5\n", "raise ValueError('at import')\n", "import sys\nsys.exit(0)\n"):
        rs = run_job("check", "python", broken, [json.dumps(cases)], tl=5000)
        assert rs[0]["status"] == "load_error" and rs[0]["exit_code"] == 4 and rs[0]["output"] == "", (broken, rs[0])
        assert "failed to load" in rs[0]["stderr"]
    rs = run_job("check", "python", "def check(inputs, expected, got):\n    raise RuntimeError('per case')\n", [json.dumps(cases)], tl=5000)
    assert rs[0]["status"] == "ok" and json.loads(rs[0]["output"]) == [False]


def test_harness_return_conversions():
    assert value(run_fn("python", "def solution():\n    return (1, (2, 3), [4, (5,)])\n")) == [1, [2, 3], [4, [5]]]
    assert value(run_fn("python", "def solution():\n    return True\n")) is True
    for bad in ("{1, 2}", 'float("nan")', 'float("inf")', "object()", "b'x'"):
        r = run_fn("python", f"def solution():\n    return {bad}\n")
        assert r["status"] == "runtime_error", (bad, r)
        assert "JSON" in r["stderr"], (bad, r)
    for bad in ("NaN", "Infinity", "undefined", "new Set([1])", "10n", "{a: undefined}"):
        r = run_fn("javascript", f"function solution() {{ return {bad}; }}")
        assert r["status"] == "runtime_error", (bad, r)
    assert value(run_fn("javascript", "function solution() { return [1, [2.5, 'a', true, null]]; }")) == [1, [2.5, "a", True, None]]


def test_py_function_fast_json_matches_stdlib():
    import importlib.util
    import random

    spec = importlib.util.spec_from_file_location("py_function_harness", "/app/judge/harness/py_function.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rng = random.Random(7)

    def rnd(depth=0):
        k = rng.randrange(9 if depth < 3 else 6)
        if k == 0:
            return rng.choice([0, -1, 1, 2**63, -(2**70), 10**30, rng.randrange(-10**9, 10**9)])
        if k == 1:
            return rng.choice([0.0, -0.0, 0.1, 1e16, 1e-7, 1.5e300, 123456.789, rng.random() * 10**rng.randrange(-8, 20)])
        if k == 2:
            return rng.choice(["", "a", 'q"uote\\', "tab\t\n", "ünï\u2028\U0001f600", "\x00\x1f", "\ud800"])
        if k == 3:
            return rng.choice([True, False, None])
        if k == 4:
            return [rng.randrange(-5, 5) for _ in range(rng.randrange(0, 6))]
        if k == 5:
            return []
        if k == 6:
            return [rnd(depth + 1) for _ in range(rng.randrange(0, 4))]
        if k == 7:
            return tuple(rnd(depth + 1) for _ in range(rng.randrange(0, 4)))
        return {rng.choice(["a", "b", "k é"]): rnd(depth + 1) for _ in range(rng.randrange(0, 3))}

    for _ in range(500):
        v = rnd()
        assert mod.dumps_result(v).decode() == json.dumps({"value": mod.to_json_value(v)}, allow_nan=False, separators=(",", ":")), repr(v)
    for v in (float("nan"), float("inf"), {1, 2}, b"x", object(), [1, {3}], {"a": float("nan")}):
        with pytest.raises((ValueError, TypeError)):
            mod.dumps_result(v)
    assert mod.dumps_result({1: 2}).decode() == '{"value":{"1":2}}'  # khoá không phải str: đi đường json chuẩn (cũng gọn: M5)
    for text in ('{"inputs": [1, 2.5, "x", [true, null], {"a": -3}]}', ' \n\t{"inputs": []}', '{"inputs": [1e400, 12345678901234567890]}'):
        assert mod.loads(text) == json.loads(text)
    for text in ('{"inputs": [NaN]}', "{", "", "[1, 2"):
        with pytest.raises(ValueError):
            mod.loads(text)


def test_function_exception_is_runtime_error():
    r = run_fn("python", "def solution():\n    return 1 // 0\n")
    assert r["status"] == "runtime_error" and r["exit_code"] == 5 and "ZeroDivisionError" in r["stderr"]
    r = run_fn("javascript", "function solution() { throw new Error('boom'); }")
    assert r["status"] == "runtime_error" and "boom" in r["stderr"]
    r = run_fn("python", "import sys\ndef solution():\n    sys.exit(0)\n")
    assert r["status"] == "runtime_error"  # thoát sạch nhưng không có đáp án trên fd 3


def test_load_error_syntax_and_missing_function():
    for lang, cases in {
        "python": ["def solution(:\n", "def other():\n    pass\n", "raise ValueError('at import')\n", "solution = 5\n"],
        "javascript": ["function solution( {", "function other() {}", "throw new Error('at load')", "const solution = 5;"],
    }.items():
        for code in cases:
            r = run_fn(lang, code)
            assert r["status"] == "load_error", (lang, code, r)
            assert r["stderr"].strip(), (lang, code)


# ---------------------------------------------------------------- mạng


def test_network_blocked_python():
    code = "import socket\ndef solution():\n    socket.create_connection(('1.1.1.1', 80), timeout=2)\n    return 1\n"
    r = run_fn("python", code)
    assert r["status"] != "ok" and "Operation not permitted" in r["stderr"], r


def test_network_blocked_js():
    code = dd(
        """
        async function solution() {
          await new Promise((resolve, reject) => {
            const s = require("net").connect(80, "1.1.1.1");
            s.on("connect", resolve);
            s.on("error", reject);
          });
          return 1;
        }
        """
    )
    r = run_fn("javascript", code)
    assert r["status"] != "ok" and "EPERM" in r["stderr"], r


def test_network_blocked_cpp():
    code = dd(
        """
        #include <cstdio>
        #include <sys/socket.h>
        int main() {
            int fd = socket(AF_INET, SOCK_STREAM, 0);
            if (fd < 0) { perror("socket"); return 3; }
            return 0;
        }
        """
    )
    r = run_stdin("cpp17", code)
    assert r["status"] != "ok" and "Operation not permitted" in r["stderr"], r


def test_only_unnamed_unix_socketpair_allowed():
    # JDK cần socketpair(AF_UNIX) để khởi tạo FileDispatcherImpl; mọi socket khác vẫn chặn
    code = dd(
        """
        import socket
        def attempt(f):
            try:
                f()
                return 0
            except OSError as e:
                return e.errno
        def solution():
            a, b = socket.socketpair()  # AF_UNIX
            a.sendall(b"ping")
            got = b.recv(4)
            return [got.decode(), attempt(lambda: socket.socket(socket.AF_UNIX)), attempt(lambda: socket.socketpair(socket.AF_INET)),
                    attempt(lambda: socket.socket(socket.AF_NETLINK, socket.SOCK_RAW))]
        """
    )
    assert value(run_fn("python", code)) == ["ping", 1, 1, 1]


# ---------------------------------------------------------------- fork / tiến trình con


def test_fork_blocked():
    before = nprocs()
    r = run_fn("python", "import os\ndef solution():\n    while True:\n        os.fork()\n", tl=5000)
    assert r["status"] == "runtime_error" and r["time_ms"] < 2000, r
    assert "PermissionError" in r["stderr"], r
    attempts = {
        "os.system": "import os\ndef solution():\n    r = os.system('ls')\n    if r != 0:\n        raise RuntimeError('system failed %d' % r)\n    return r\n",
        "subprocess": "import subprocess\ndef solution():\n    return subprocess.run(['ls']).returncode\n",
        "popen-shell": "import subprocess\ndef solution():\n    return subprocess.Popen('ls', shell=True).wait()\n",
        "os.spawn": "import os\ndef solution():\n    return os.spawnv(os.P_WAIT, '/bin/ls', ['ls'])\n",
        "os.execv": "import os\ndef solution():\n    os.execv('/bin/ls', ['ls'])\n    return 0\n",
    }
    for name, code in attempts.items():
        r = run_fn("python", code)
        if name == "os.execv":  # execve không bị chặn: ls chạy trong chính tiến trình (không phải tiến trình mới), vẫn cùng seccomp
            assert r["status"] in ("runtime_error", "ok"), r
            continue
        assert r["status"] == "runtime_error", (name, r)
    r = run_fn("javascript", "function solution() { return require('child_process').execSync('ls').toString(); }")
    assert r["status"] == "runtime_error", r
    assert nprocs() == before


def test_fork_blocked_cpp_and_java():
    code = dd(
        """
        #include <cstdio>
        #include <unistd.h>
        int main() {
            pid_t p = fork();
            if (p < 0) { perror("fork"); return 3; }
            return 0;
        }
        """
    )
    r = run_stdin("cpp17", code)
    assert r["status"] == "runtime_error" and "Operation not permitted" in r["stderr"], r
    java = dd(
        """
        public class Main {
            public static void main(String[] a) throws Exception {
                try { Runtime.getRuntime().exec(new String[]{"/bin/ls"}).waitFor(); System.out.println("spawned"); }
                catch (java.io.IOException e) { System.err.println("blocked: " + e.getMessage()); System.exit(3); }
            }
        }
        """
    )
    r = run_stdin("java17", java, tl=20000)
    assert r["status"] == "runtime_error" and "blocked" in r["stderr"] and r["output"] == "", r


def test_seccomp_denies_direct_syscalls():
    # gọi syscall thô qua ctypes (bỏ qua wrapper glibc): mỗi cái phải trả -1/EPERM (clone3 → ENOSYS)
    code = dd(
        """
        import ctypes, os
        libc = ctypes.CDLL(None, use_errno=True)
        libc.syscall.restype = ctypes.c_long
        def sc(nr, *args):
            a = [ctypes.c_long(x) for x in args]
            r = libc.syscall(ctypes.c_long(nr), *a)
            return -1 * ctypes.get_errno() if r == -1 else r
        def solution():
            ppid = os.getppid()
            return {
                "socket": sc(41, 2, 1, 0),
                "socketpair_inet": sc(53, 2, 1, 0, 0),
                "socketpair_unix": sc(53, 1, 1, 0, 0),
                "ptrace": sc(101, 16, ppid, 0, 0),
                "process_vm_readv": sc(310, ppid, 0, 0, 0, 0, 0),
                "setsid": sc(112),
                "setpgid": sc(109, 0, 0),
                "mount": sc(165, 0, 0, 0, 0, 0),
                "unshare": sc(272, 0x10000000),
                "bpf": sc(321, 0, 0, 0),
                "userfaultfd": sc(323, 0),
                "keyctl": sc(250, 0, 0, 0, 0, 0),
                "io_uring_setup": sc(425, 4, 0),
                "pidfd_open": sc(434, ppid, 0),
                "pidfd_send_signal": sc(424, 0, 9, 0, 0),
                "tkill_self": sc(200, os.getpid(), 0),
                "tgkill_parent": sc(234, ppid, ppid, 0),
                "tgkill_self": sc(234, os.getpid(), os.getpid(), 0),
                "kill_parent": sc(62, ppid, 0),
                "kill_parent_high_bits": sc(62, ppid | (1 << 32), 0),
                "kill_minus1": sc(62, -1, 0),
                "kill_self": sc(62, os.getpid(), 0),
                "kill_zero": sc(62, 0, 0),
                "kill_own_group": sc(62, -os.getpid(), 0),
                "rt_sigqueueinfo_parent": sc(129, ppid, 0, 0),
                "prlimit_parent": sc(302, ppid, 0, 0, 0),
                "fork": sc(57),
                "vfork": sc(58),
                "clone_no_thread": sc(56, 17, 0, 0, 0, 0),
                "clone3": sc(435, 0, 0),
                # round 1: chữ ký tín hiệu qua fd, lập lịch, IPC, chmod, mount API mới
                "fcntl_setown": sc(72, 0, 8, ppid),
                "fcntl_setsig": sc(72, 0, 10, 9),
                "fcntl_setown_ex": sc(72, 0, 15, 0),
                "fcntl_setfl_async": sc(72, 0, 4, 0x2000),
                "fcntl_setfl_nonblock": sc(72, 0, 4, 0x800),
                "ioctl_fiosetown": sc(16, 0, 0x8901, 0),
                "ioctl_siocspgrp": sc(16, 0, 0x8902, 0),
                "ioctl_fioasync": sc(16, 0, 0x5452, 0),
                "setpriority_user": sc(141, 2, 0, 19),
                "setpriority_other": sc(141, 0, ppid, 19),
                "setpriority_self": sc(141, 0, 0, 0),
                "sched_setaffinity_other": sc(203, ppid, 0, 0),
                "sched_setscheduler_other": sc(144, ppid, 5, 0),
                "sched_setparam_other": sc(142, ppid, 0),
                "sched_setattr_other": sc(314, ppid, 0, 0),
                "ioprio_set": sc(251, 1, 0, 3 << 13),
                "shmget": sc(29, 0, 4096, 0o1600),
                "msgget": sc(68, 0, 0o1600),
                "semget": sc(64, 0, 1, 0o1600),
                "mq_open": sc(240, 0, 0, 0),
                "prctl_pdeathsig": sc(157, 1, 0),
                "prctl_get_dumpable": sc(157, 3),
                "chmod": sc(90, 0, 0o777),
                "fchmod": sc(91, 0, 0o777),
                "fchmodat": sc(268, -100, 0, 0o777),
                "fchmodat2": sc(452, -100, 0, 0o777, 0),
                "chown": sc(92, 0, 0, 0),
                "fchown": sc(93, 0, 0, 0),
                "lchown": sc(94, 0, 0, 0),
                "fchownat": sc(260, -100, 0, 0, 0, 0),
                "setxattr": sc(188, 0, 0, 0, 0, 0),
                "lsetxattr": sc(189, 0, 0, 0, 0, 0),
                "fsetxattr": sc(190, 0, 0, 0, 0, 0),
                "removexattr": sc(197, 0, 0),
                "lremovexattr": sc(198, 0, 0),
                "fremovexattr": sc(199, 0, 0),
                "setxattrat": sc(463, -100, 0, 0, 0, 0, 0),
                "removexattrat": sc(466, -100, 0, 0, 0),
                "open_tree": sc(428, -100, 0, 0),
                "move_mount": sc(429, -100, 0, -100, 0, 0),
                "fsopen": sc(430, 0, 0),
                "fsconfig": sc(431, 0, 0, 0, 0, 0),
                "fsmount": sc(432, 0, 0, 0),
                "fspick": sc(433, -100, 0, 0),
                "mount_setattr": sc(442, -100, 0, 0, 0, 0),
                "open_by_handle_at": sc(304, 0, 0, 0),
            }
        """
    )
    v = value(run_fn("python", code))
    eperm = -errno.EPERM
    for k in (
        "socket", "socketpair_inet", "ptrace", "process_vm_readv", "setsid", "setpgid", "mount", "unshare", "bpf", "userfaultfd",
        "keyctl", "io_uring_setup", "pidfd_open", "pidfd_send_signal", "tkill_self", "tgkill_parent", "kill_parent",
        "kill_parent_high_bits", "kill_minus1", "rt_sigqueueinfo_parent", "prlimit_parent", "fork", "vfork", "clone_no_thread",
    ):
        assert v[k] == eperm, (k, v[k])
    assert v["clone3"] == -errno.ENOSYS
    assert v["socketpair_unix"] != eperm  # AF_UNIX được qua filter (JDK cần); lỗi còn lại là con trỏ sv NULL
    for k in (
        "fcntl_setown", "fcntl_setsig", "fcntl_setown_ex", "fcntl_setfl_async", "ioctl_fiosetown", "ioctl_siocspgrp", "ioctl_fioasync",
        "setpriority_user", "setpriority_other", "sched_setaffinity_other", "sched_setscheduler_other", "sched_setparam_other",
        "sched_setattr_other", "ioprio_set", "shmget", "msgget", "semget", "mq_open",
        "prctl_pdeathsig", "chmod", "fchmod", "fchmodat", "fchmodat2", "chown", "fchown", "lchown", "fchownat", "setxattr", "lsetxattr",
        "fsetxattr", "removexattr", "lremovexattr", "fremovexattr", "setxattrat", "removexattrat", "open_tree", "move_mount", "fsopen",
        "fsconfig", "fsmount", "fspick", "mount_setattr", "open_by_handle_at",
    ):
        assert v[k] == eperm, (k, v[k])
    for k in ("fcntl_setfl_nonblock", "setpriority_self", "prctl_get_dumpable"):  # phần hợp lệ của cùng syscall vẫn qua filter
        assert v[k] != eperm, (k, v[k])
    for k in ("tgkill_self", "kill_self", "kill_zero", "kill_own_group"):
        assert v[k] == 0, (k, v[k])  # chỉ tín hiệu 0 tới chính mình / nhóm của mình


def test_foreign_abi_syscalls_are_killed():
    # cùng syscall socket nhưng đi bằng ABI x32 (bit 0x40000000): kiến trúc lạ → KILL_PROCESS (SIGSYS), không được lách filter
    code = dd(
        """
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        libc.syscall.restype = ctypes.c_long
        def solution():
            return libc.syscall(ctypes.c_long(0x40000000 | 41), ctypes.c_long(2), ctypes.c_long(1), ctypes.c_long(0))
        """
    )
    r = run_fn("python", code)
    assert r["status"] == "runtime_error" and r["signal"] == signal.SIGSYS, r


def test_kill_parent_denied():
    code = dd(
        """
        import os
        def attempt(f):
            try:
                f()
                return 0
            except OSError as e:
                return e.errno
        def solution(runner):
            jail = os.getppid()  # `jail` (J) là cha trực tiếp của ứng viên; runner là cha của J
            out = {"setsid": attempt(os.setsid), "setpgid": attempt(lambda: os.setpgid(0, 0)),
                   "kill_all": attempt(lambda: os.kill(-1, 9)), "kill_init": attempt(lambda: os.kill(1, 0)),
                   "killpg_jail": attempt(lambda: os.killpg(os.getpgid(jail), 9)),
                   "kill_self": attempt(lambda: os.kill(os.getpid(), 0)), "kill_group": attempt(lambda: os.kill(0, 0)),
                   "killpg_self": attempt(lambda: os.killpg(os.getpgrp(), 0))}
            for name, pid in (("jail", jail), ("runner", runner)):
                out["kill_" + name] = attempt(lambda p=pid: os.kill(p, 9))
                out["pidfd_" + name] = attempt(lambda p=pid: os.pidfd_open(p))
                out["mem_" + name] = attempt(lambda p=pid: open("/proc/%d/mem" % p, "rb"))
                out["fd_" + name] = attempt(lambda p=pid: os.listdir("/proc/%d/fd" % p))
                out["environ_" + name] = attempt(lambda p=pid: open("/proc/%d/environ" % p, "rb").read())
            return out
        """
    )
    r = run_fn("python", code, os.getpid())
    v = value(r)
    for k in ("setsid", "setpgid", "kill_all", "kill_init", "killpg_jail", "kill_jail", "kill_runner", "pidfd_jail", "pidfd_runner"):
        assert v[k] == errno.EPERM, (k, v)
    for k in ("mem_jail", "fd_jail", "environ_jail", "mem_runner", "fd_runner", "environ_runner"):
        assert v[k] == errno.EACCES, (k, v)  # /proc/<pid> của tiến trình không dumpable thuộc root
    assert v["kill_self"] == v["kill_group"] == v["killpg_self"] == 0, v
    assert os.getpid() > 0  # pytest (runner) vẫn sống


def test_js_cannot_kill_parent():
    code = dd(
        """
        function solution(runner) {
          const t = (p) => { try { process.kill(p, "SIGKILL"); return "killed"; } catch (e) { return e.code; } };
          return [t(process.ppid), t(runner)];
        }
        """
    )
    assert value(run_fn("javascript", code, os.getpid())) == ["EPERM", "EPERM"]


# ---------------------------------------------------------------- ghi file


def test_write_outside_workdir_blocked():
    code = dd(
        """
        def solution():
            out = []
            for p in ["/etc/x", "/opt/judge/x", "/x", "/app/judge/x", "/dev/shm/x", "/work/leak", "/run/judge/x"]:
                try:
                    open(p, "w").close()
                    out.append(0)
                except OSError as e:
                    out.append(e.errno)
            return out
        """
    )
    errs = value(run_fn("python", code))
    assert len(errs) == 7 and all(e != 0 for e in errs), errs


def test_workdir_is_fresh_per_test():
    code = dd(
        """
        import os
        def solution(i):
            before = sorted(os.listdir("."))
            with open("marker.txt", "w") as f:
                f.write("x" * 1000)
            return [os.getcwd(), oct(os.stat(".").st_mode & 0o777), before]
        """
    )
    rs = run_job("function", "python", code, [fn_stdin(0), fn_stdin(1), fn_stdin(2)])
    vals = [value(r) for r in rs]
    assert len({v[0] for v in vals}) == 3, vals  # mỗi test một thư mục
    assert all(v[0].startswith("/work/") and v[1] == "0o700" and v[2] == [] for v in vals), vals
    assert all(not os.path.exists(v[0]) for v in vals)  # đã xoá sau test


def test_big_file_write_blocked_by_fsize():
    py = 'def solution():\n    with open("big.bin", "wb") as f:\n        f.write(b"x" * (100 * 1024 * 1024))\n    return 1\n'
    r = run_fn("python", py)
    assert r["status"] != "ok" and "File too large" in r["stderr"], r
    js = 'const fs = require("fs");\nfunction solution() { fs.writeFileSync("big.bin", Buffer.alloc(100 * 1024 * 1024)); return 1; }\n'
    r = run_fn("javascript", js)
    assert r["status"] != "ok", r
    cpp = dd(
        """
        #include <cstdio>
        #include <vector>
        int main() {
            std::vector<char> v(1 << 20, 'x');
            FILE* f = fopen("big.bin", "wb");
            for (int i = 0; i < 100; i++) if (fwrite(v.data(), 1, v.size(), f) != v.size()) { perror("write"); return 3; }
            fflush(f);
            return 0;
        }
        """
    )
    r = run_stdin("cpp17", cpp)
    assert r["status"] != "ok", r


def test_many_open_files_limited():
    code = dd(
        """
        def solution():
            fs = []
            try:
                for _ in range(200):
                    fs.append(open("/dev/null"))
            except OSError as e:
                return [len(fs), e.errno]
            return [len(fs), 0]
        """
    )
    n, err = value(run_fn("python", code))
    assert err == errno.EMFILE and 40 <= n <= 64, (n, err)


# ---------------------------------------------------------------- chạy vô hạn / hết giờ


def test_infinite_loop_timeout():
    r = run_fn("python", "def solution():\n    while True:\n        pass\n", tl=1000)
    assert r["status"] == "timeout" and r["time_ms"] < 2500, r
    assert r["signal"] == signal.SIGKILL
    r = run_fn("python", "import time\ndef solution():\n    time.sleep(100)\n", tl=1000)
    assert r["status"] == "timeout" and r["time_ms"] < 2500, r
    r = run_fn("javascript", "function solution() { while (true) {} }", tl=1000)
    assert r["status"] == "timeout" and r["time_ms"] < 2500, r
    r = run_stdin("cpp17", "int main() { while (true) {} }", tl=1000)
    assert r["status"] == "timeout" and r["time_ms"] < 2500, r


def test_closing_all_pipes_does_not_hide_a_hang():
    code = "import os, time\ndef solution():\n    os.close(0)\n    os.close(1)\n    os.close(2)\n    os.close(3)\n    time.sleep(100)\n"
    before = nprocs()
    r = run_fn("python", code, tl=1000)
    assert r["status"] == "timeout" and r["time_ms"] < 2500, r
    assert nprocs() == before


def test_jail_cpu_limit_sends_sigxcpu():
    p = subprocess.run(
        [JAIL_PATH, "--cpu-s", "1", "--as-mb", "0", "--fsize-mb", "16", "--nofile", "64", "--stack-mb", "256", "--policy", "exec",
         "--", "python3", "-I", "-S", "-B", "-c", "while True: pass"],
        capture_output=True, timeout=15,
    )
    assert p.returncode == -signal.SIGXCPU, p


def test_stdin_larger_than_pipe_not_consumed_does_not_hang():
    big = "1 " * (10 * 1024 * 1024)  # 20 MB, chương trình không đọc
    t0 = time.monotonic()
    r = run_stdin("python3", "print('done')\n", big, tl=5000)
    assert r["status"] == "ok" and r["output"] == "done\n", r
    assert time.monotonic() - t0 < 4


# ---------------------------------------------------------------- bộ nhớ


def test_memory_limit_python():
    r = run_fn("python", "def solution():\n    return len(bytearray(2 * 128 * 1024 * 1024))\n", mem=128)
    assert r["status"] == "memory", r


def test_memory_limit_python_many_small_allocations():
    r = run_stdin("python3", "a = []\nwhile True:\n    a.append(bytearray(1 << 20))\n", mem=128, tl=10000)
    assert r["status"] == "memory", r


def test_memory_limit_js():
    code = "function solution() { const a = []; for (let i = 0; i < 40; i++) a.push(new Array(1000000).fill(i + 0.5)); return a.length; }"
    r = run_fn("javascript", code, mem=128, tl=20000)
    assert r["status"] == "memory", r


JS_GROW = "function solution() { const a = []; for (;;) { const b = []; for (let i = 0; i < 20000; i++) b.push({ i, s: i * 1.5 }); a.push(b); } }\n"
JS_LIVE = dd(
    """
    function solution(mb) {  // giữ ~mb MB trên heap V8 (đối tượng thật, không phải typed array) rồi trả về
      const a = [];
      while (process.memoryUsage().heapUsed < mb * 1048576) { const b = []; for (let i = 0; i < 20000; i++) b.push({ i, s: i * 1.5 }); a.push(b); }
      return a.length > 0;
    }
    """
)


@pytest.mark.parametrize("mem", [128, 256])
def test_js_heap_ceiling_is_memory_mb_minus_64_so_heap_oom_matches_the_rss_rule(mem):
    # M10: --max-old-space-size = memory_mb − 64. Trần bằng memory_mb thì V8 chỉ abort khi RSS đã ~memory_mb + 70 (đo 330 MB cho memory_mb 256), tức là luật rss > memory_mb
    # và "hết heap thật" lệch nhau; với −64, chương trình ăn heap vô hạn bị V8 abort (SIGABRT, "heap out of memory") đúng lúc RSS chạm memory_mb.
    r = run_fn("javascript", JS_GROW, mem=mem, tl=20000)
    assert r["status"] == "memory" and r["signal"] == 6 and "heap out of memory" in r["stderr"], r
    assert r["max_rss_kb"] <= (mem + 24) * 1024, r["max_rss_kb"]


def test_js_program_well_under_the_heap_ceiling_is_ok():
    assert value(run_fn("javascript", JS_LIVE, 150, mem=256, tl=20000)) is True  # RSS ~206 MB < 256
    assert value(run_fn("javascript", JS_LIVE, 40, mem=128, tl=20000)) is True


def test_memory_limit_js_native_memory_counts_via_rss():
    # Buffer nằm ngoài heap V8 (--max-old-space-size không chặn): chỉ luật rss > memory_mb bắt được
    r = run_fn("javascript", "function solution() { return Buffer.alloc(400 * 1024 * 1024, 1).length; }", mem=128, tl=20000)
    assert r["status"] == "memory" and r["max_rss_kb"] > 128 * 1024, r


def test_memory_limit_cpp():
    code = dd(
        """
        #include <vector>
        #include <cstring>
        int main() {
            std::vector<char*> v;
            for (int i = 0; i < 256; i++) { char* p = new char[1 << 20]; std::memset(p, 1, 1 << 20); v.push_back(p); }
            return 0;
        }
        """
    )
    r = run_stdin("cpp17", code, mem=128)
    assert r["status"] == "memory", r


def test_memory_limit_java():
    code = dd(
        """
        public class Main {
            public static void main(String[] a) {
                long[] x = new long[2 * 128 * 1024 * 1024 / 8];
                System.out.println(x.length);
            }
        }
        """
    )
    r = run_stdin("java17", code, mem=128, tl=20000)
    assert r["status"] == "memory", r


def test_max_rss_is_not_polluted_by_runner_memory():
    # ru_maxrss của tiến trình exec từ runner mang theo RSS của runner; nếu không tách thì test này báo `memory` oan
    held = bytearray(200 * 1024 * 1024)
    for i in range(0, len(held), 4096):
        held[i] = 1
    r = run_fn("python", "def solution():\n    return 1\n", mem=128)
    assert r["status"] == "ok", r
    assert 0 < r["max_rss_kb"] < 64 * 1024, r["max_rss_kb"]
    del held


# ---------------------------------------------------------------- môi trường, kết quả giả, tràn đầu ra


def test_child_env_is_clean():
    allowed = {"PATH", "LANG", "PYTHONHASHSEED", "HOME"}
    r = run_fn("python", "import os\ndef solution():\n    return dict(os.environ)\n")
    env = value(r)
    assert set(env) == allowed, env
    assert env["HOME"] == "/nonexistent" and env["LANG"] == "C.UTF-8" and env["PYTHONHASHSEED"] == "0"
    r = run_fn("javascript", "function solution() { return {...process.env}; }")
    assert set(value(r)) == allowed
    r = run_stdin("cpp17", '#include <cstdio>\nextern char** environ;\nint main() { for (char** e = environ; *e; e++) puts(*e); }')
    assert {l.split("=")[0] for l in r["output"].split("\n") if l} == allowed, r["output"]


def test_fake_result_fd3_is_only_an_answer():
    r = run_fn("python", 'import os\ndef solution():\n    os.write(3, b\'{"value": 42}\')\n    os._exit(0)\n')
    assert r["status"] == "ok" and r["output"] == '{"value": 42}', r  # chỉ là đáp án của ứng viên; so đáp án ở API
    r = run_fn("javascript", 'const fs = require("fs");\nfunction solution() { fs.writeSync(3, \'{"value": 42}\'); process.exit(0); }')
    assert r["status"] == "ok" and r["output"] == '{"value": 42}', r
    # ghi giả rồi vẫn để harness ghi đáp án thật: kết quả thành hai tài liệu JSON nối nhau, không parse được → API chấm sai
    r = run_fn("python", 'import os\ndef solution():\n    os.write(3, b\'{"value": 42}\')\n    return 7\n')
    with pytest.raises(ValueError):
        json.loads(r["output"])
    # chết sau khi ghi giả: không thành `ok` ngoài ý muốn nếu thoát lỗi
    r = run_fn("python", 'import os\ndef solution():\n    os.write(3, b\'{"value": 42}\')\n    os._exit(1)\n')
    assert r["status"] == "runtime_error", r
    # exit 0 mà không có gì trên fd 3
    r = run_fn("python", "import os\ndef solution():\n    os._exit(0)\n")
    assert r["status"] == "runtime_error" and r["output"] == "", r


def test_stdout_flood_capped():
    flood = "import sys\ndef solution():\n    for _ in range(200):\n        sys.stdout.write('x' * 1000000)\n    return 1\n"
    t0 = time.monotonic()
    r = run_fn("python", flood, tl=20000)
    assert r["status"] == "output_limit" and len(r["stdout"]) <= 2048, r["status"]
    assert time.monotonic() - t0 < 15
    r = run_stdin("python3", "import sys\nfor _ in range(200):\n    sys.stdout.write('x' * 1000000)\n", tl=20000)
    assert r["status"] == "output_limit" and len(r["output"]) <= 64 * 1024 * 1024, r["status"]
    r = run_stdin("cpp17", '#include <cstdio>\nint main() { for (;;) puts("xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"); }', tl=20000)
    assert r["status"] == "output_limit", r["status"]
    # runner không chết: chạy tiếp được
    assert value(run_fn("python", "def solution():\n    return 1\n")) == 1


def test_stdout_tail_kept_for_function_mode_and_stderr_tail():
    code = dd(
        """
        import sys
        def solution():
            print("a" * 5000)
            print("END-OF-STDOUT")
            sys.stderr.write("e" * 20000 + "END-OF-STDERR")
            return 1
        """
    )
    r = run_fn("python", code)
    assert r["status"] == "ok"
    assert len(r["stdout"]) <= 2048 and r["stdout"].rstrip().endswith("END-OF-STDOUT")
    assert len(r["stderr"]) <= 8192 and r["stderr"].endswith("END-OF-STDERR")


def test_stderr_flood_and_fd3_flood_capped():
    r = run_stdin("python3", "import sys\nwhile True:\n    sys.stderr.write('e' * 1000000)\n", tl=20000)
    assert r["status"] == "output_limit" and len(r["stderr"]) <= 8192, r["status"]
    r = run_fn("python", "import os\ndef solution():\n    b = b'z' * 1000000\n    while True:\n        os.write(3, b)\n", tl=20000)
    assert r["status"] == "output_limit" and len(r["output"]) <= 16 * 1024 * 1024, r["status"]


# ---------------------------------------------------------------- jail trực tiếp


PROBE = dd(
    """
    import json, os, re
    st = {}
    for l in open("/proc/self/status"):
        k, _, v = l.partition(":")
        st[k] = v.strip()
    lim = {}
    for l in open("/proc/self/limits").read().splitlines()[1:]:
        m = re.match(r"(Max [a-z ]+?)\\s{2,}(\\S+)\\s+(\\S+)", l)
        lim[m.group(1)] = [m.group(2), m.group(3)]
    fds = sorted(int(x) for x in os.listdir("/proc/self/fd"))
    print(json.dumps({"nnp": st["NoNewPrivs"], "seccomp": st["Seccomp"], "oom": open("/proc/self/oom_score_adj").read().strip(),
                      "lim": lim, "fds": fds, "pgid_is_pid": os.getpgrp() == os.getpid()}))
    try:
        os.write(3, b"1")  # chế độ function cần có gì đó trên fd 3
    except OSError:
        pass
    """
)


def probe(limits: Limits, result_fd: bool) -> dict:
    with tempfile.TemporaryDirectory(dir="/work") as d:
        r = run_process(["python3", "-I", "-S", "-B", "-c", PROBE], b"", limits, __import__("pathlib").Path(d), result_fd)
    assert r["status"] == "ok", r
    return json.loads(r["output"] if not result_fd else r["stdout"])


def test_jail_applies_limits_and_policy():
    lim = Limits(time_ms=5000, memory_mb=256, as_mb=384, fsize_mb=16, nofile=64, stack_mb=256, policy="exec")
    p = probe(lim, result_fd=False)
    assert p["nnp"] == "1" and p["seccomp"] == "2" and p["oom"] == "1000" and p["pgid_is_pid"], p
    L = p["lim"]
    assert L["Max cpu time"][0] == "6"
    assert L["Max address space"] == [str(384 * 2**20)] * 2
    assert L["Max file size"] == [str(16 * 2**20)] * 2
    assert L["Max open files"] == ["64", "64"]
    assert L["Max stack size"] == [str(256 * 2**20)] * 2
    assert L["Max core file size"] == ["0", "0"]
    assert set(p["fds"]) <= {0, 1, 2, 3}, p["fds"]  # 3 = fd của chính lệnh listdir
    # chế độ function: fd 3 là pipe kết quả, harness không có thêm fd nào khác
    p = probe(Limits(5000, 256, None, 16, 64, 256, "exec"), result_fd=True)
    assert p["lim"]["Max address space"] == ["unlimited", "unlimited"]
    assert set(p["fds"]) <= {0, 1, 2, 3, 4}, p["fds"]


def test_jail_setup_errors_exit_126():
    ok = ["--cpu-s", "5", "--as-mb", "0", "--fsize-mb", "16", "--nofile", "64", "--stack-mb", "256", "--policy", "exec"]
    for argv, why in [
        ([JAIL_PATH, *ok, "--", "/nonexistent/prog"], "exec"),
        ([JAIL_PATH, *ok[:-1], "bogus", "--", "true"], "policy"),
        ([JAIL_PATH, "--cpu-s", "x", *ok[2:], "--", "true"], "number"),
        ([JAIL_PATH, *ok], "no-argv"),
        ([JAIL_PATH, *ok, "--result-fd", "99", "--", "true"], "bad-fd"),
    ]:
        p = subprocess.run(argv, capture_output=True, timeout=10)
        assert p.returncode == 126, (why, p)
        assert len(p.stderr.strip().splitlines()) == 1 and p.stderr.startswith(b"jail:"), (why, p.stderr)


def test_compile_policy_allows_processes_but_not_sockets_and_group_is_killed():
    code = dd(
        """
        import os, socket, sys, time
        pid = os.fork()
        if pid == 0:
            time.sleep(100)
            os._exit(0)
        try:
            socket.socket()
            print("socket ok")
        except OSError as e:
            print("socket blocked", e.errno)
        open("tool-output", "w").close()
        os.chmod("tool-output", 0o755)  # g++ / ld chmod file đầu ra: policy compile vẫn cho
        print("chmod ok")
        sys.stdout.flush()
        time.sleep(100)
        """
    )
    before = nprocs()
    lim = Limits(time_ms=1500, memory_mb=256, as_mb=None, fsize_mb=16, nofile=64, stack_mb=256, policy="compile")
    with tempfile.TemporaryDirectory(dir="/work") as d:
        r = run_process(["python3", "-I", "-S", "-B", "-c", code], b"", lim, __import__("pathlib").Path(d), False)
    assert r["status"] == "timeout" and "socket blocked 1" in r["output"] and "chmod ok" in r["output"], r
    time.sleep(0.2)
    assert nprocs() == before  # cả nhóm tiến trình (kể cả con đã fork) bị kill


def test_run_process_without_pidfd(monkeypatch):
    monkeypatch.delattr(os, "pidfd_open")  # kernel / seccomp của Docker không có pidfd_open: dùng đường thăm dò
    before = nprocs()
    assert value(run_fn("python", "def solution():\n    return 7\n")) == 7
    r = run_fn("python", "def solution():\n    while True:\n        pass\n", tl=1000)
    assert r["status"] == "timeout" and r["time_ms"] < 2500, r
    assert nprocs() == before


def test_timeouts_leave_no_zombies():
    before = nprocs()  # pytest là PID 1 trong container: tiến trình mồ côi trôi lên đây và nằm lại làm zombie
    for _ in range(3):
        r = run_fn("python", "import time\ndef solution():\n    time.sleep(100)\n", tl=1000)
        assert r["status"] == "timeout", r
    r = run_stdin("cpp17", "int main() { for (;;) {} }", tl=1000)
    assert r["status"] == "timeout", r
    assert nprocs() == before


def test_jail_candidate_dies_with_supervisor():
    before = nprocs()
    p = subprocess.Popen(
        [JAIL_PATH, "--cpu-s", "30", "--as-mb", "0", "--fsize-mb", "16", "--nofile", "64", "--stack-mb", "256", "--policy", "exec",
         "--", "python3", "-I", "-S", "-B", "-c", "import time; time.sleep(100)"],
        start_new_session=True,
    )
    deadline = time.monotonic() + 5
    while nprocs() < before + 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert nprocs() == before + 2  # J và C
    os.kill(p.pid, signal.SIGKILL)  # runner "chết": J bị kill, C phải chết theo (PDEATHSIG)
    p.wait()
    deadline = time.monotonic() + 5
    while nprocs() > before and time.monotonic() < deadline:
        time.sleep(0.02)
    # C mồ côi và đã chết: chỉ còn xác zombie dưới PID 1 (pytest), không còn tiến trình sống
    alive = [d for d in os.listdir("/proc") if d.isdigit() and open(f"/proc/{d}/stat").read().rsplit(")", 1)[1].split()[0] != "Z"]
    assert str(p.pid) not in alive and len(alive) <= before


def test_js_starter_code_parses():
    from judge.types import Param, Signature, starter_code

    sig = Signature(name="two_sum", params=[Param(name="nums", type="list[int]"), Param(name="target", type="int")], returns="list[int]")
    with tempfile.TemporaryDirectory(dir="/work") as d:
        path = os.path.join(d, "starter.js")
        with open(path, "w") as f:
            f.write(starter_code(sig, "javascript"))
        p = subprocess.run(["node", "--check", path], capture_output=True, timeout=20)
        assert p.returncode == 0, p.stderr
    compile(starter_code(sig, "python"), "starter.py", "exec")


# ---------------------------------------------------------------- vòng sửa 1 (review bảo mật của 1a2471c)

ATTEMPT = dd(
    """
    import ctypes, os, sys
    def attempt(f):
        try:
            f()
            return 0
        except OSError as e:
            return e.errno
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    def raw(nr, *args):
        r = libc.syscall(ctypes.c_long(nr), *[ctypes.c_long(a) for a in args])
        return -1 * ctypes.get_errno() if r == -1 else r
    """
)


@pytest.fixture
def victim():
    """Một tiến trình khác cùng uid với ứng viên (và runner): nạn nhân của các cuộc tấn công cùng uid."""
    p = subprocess.Popen(["sleep", "100"])
    try:
        yield p
    finally:
        p.kill()
        p.wait()


def test_sigio_cannot_be_aimed_at_other_processes(victim):
    # C1: F_SETOWN + O_ASYNC (hay FIOSETOWN + FIOASYNC) khiến kernel gửi SIGIO (F_SETSIG: tín hiệu tuỳ chọn, kể cả SIGKILL) tới tiến trình
    # cùng uid mà không qua bộ lọc kill: phải chặn từ gốc.
    code = ATTEMPT + dd(
        """
        import fcntl, socket, struct
        def solution(pid):
            r, w = os.pipe()
            a, b = socket.socketpair()
            out = {
                "f_setown": attempt(lambda: fcntl.fcntl(r, fcntl.F_SETOWN, pid)),
                "f_setsig": attempt(lambda: fcntl.fcntl(r, 10, 9)),
                "f_setown_ex": attempt(lambda: fcntl.fcntl(r, 15, struct.pack("ii", 1, pid))),
                "o_async": attempt(lambda: fcntl.fcntl(r, fcntl.F_SETFL, fcntl.fcntl(r, fcntl.F_GETFL) | os.O_ASYNC)),
                "fiosetown": attempt(lambda: fcntl.ioctl(a, 0x8901, struct.pack("i", pid))),
                "siocspgrp": attempt(lambda: fcntl.ioctl(a, 0x8902, struct.pack("i", pid))),
                "fioasync": attempt(lambda: fcntl.ioctl(a, 0x5452, struct.pack("i", 1))),
                "nonblock_still_ok": attempt(lambda: fcntl.fcntl(r, fcntl.F_SETFL, os.O_NONBLOCK)),
                "fionbio_still_ok": attempt(lambda: fcntl.ioctl(a, 0x5421, struct.pack("i", 1))),
            }
            os.write(w, b"x")  # nếu có chủ sở hữu + O_ASYNC thì SIGIO bay ra ở đây
            b.send(b"x")
            return out
        """
    )
    v = value(run_fn("python", code, victim.pid))
    for k in ("f_setown", "f_setsig", "f_setown_ex", "o_async", "fiosetown", "siocspgrp", "fioasync"):
        assert v[k] == errno.EPERM, (k, v)
    assert v["nonblock_still_ok"] == 0 and v["fionbio_still_ok"] == 0, v
    time.sleep(0.3)
    assert victim.poll() is None, f"nạn nhân chết: returncode {victim.returncode}"


def test_scheduler_and_priority_calls_denied_on_other_processes(victim):
    # I2: setpriority / sched_* lên tiến trình cùng uid là vĩnh viễn (không có CAP_SYS_NICE để hoàn tác) và lây sang các ứng viên sau
    nice0 = os.getpriority(os.PRIO_PROCESS, victim.pid)
    policy0 = os.sched_getscheduler(victim.pid)
    affinity0 = os.sched_getaffinity(victim.pid)
    code = ATTEMPT + dd(
        """
        import struct
        def solution(pid):
            attr = ctypes.create_string_buffer(struct.pack("<II", 56, 5) + bytes(48))  # sched_attr: SCHED_IDLE
            return {
                "setpriority_victim": attempt(lambda: os.setpriority(os.PRIO_PROCESS, pid, 19)),
                "setpriority_user": attempt(lambda: os.setpriority(os.PRIO_USER, 0, 19)),
                "setpriority_pgrp": attempt(lambda: os.setpriority(os.PRIO_PGRP, 0, 19)),
                "affinity_victim": attempt(lambda: os.sched_setaffinity(pid, {0})),
                "scheduler_victim": attempt(lambda: os.sched_setscheduler(pid, os.SCHED_IDLE, os.sched_param(0))),
                "param_victim": attempt(lambda: os.sched_setparam(pid, os.sched_param(0))),
                "setattr_victim": raw(314, pid, ctypes.addressof(attr), 0),
                "ioprio_victim": raw(251, 1, pid, 3 << 13),
                "setpriority_self": attempt(lambda: os.setpriority(os.PRIO_PROCESS, 0, 5)),
                "affinity_self": attempt(lambda: os.sched_setaffinity(0, os.sched_getaffinity(0))),
            }
        """
    )
    v = value(run_fn("python", code, victim.pid))
    for k in v:
        if k.endswith("_self"):
            assert v[k] == 0, (k, v)
        else:
            assert v[k] in (errno.EPERM, -errno.EPERM), (k, v)
    assert os.getpriority(os.PRIO_PROCESS, victim.pid) == nice0
    assert os.sched_getscheduler(victim.pid) == policy0
    assert os.sched_getaffinity(victim.pid) == affinity0
    assert os.getpriority(os.PRIO_PROCESS, 0) == 0  # ngay cả runner không bị hạ nice qua PRIO_USER
    assert victim.poll() is None


def test_ipc_and_shared_state_do_not_persist():
    # I3: SysV IPC / POSIX mqueue / /dev/shm / anh em của /work sống lâu hơn job là kênh giữa các bài nộp và DoS bộ nhớ
    assert not any(" /dev/shm " in line for line in open("/proc/self/mounts")), "chạy container thiếu --ipc none"
    code = ATTEMPT + dd(
        """
        def solution():
            out = {"shmget": raw(29, 0, 1 << 20, 0o1600), "msgget": raw(68, 0, 0o1600), "semget": raw(64, 0, 1, 0o1600),
                   "mq_open": raw(240, 0, 0o102, 0o600)}
            for p in ("/dev/shm/leak", "/work/leak", "/tmp/leak", "/var/tmp/leak", "/run/judge/leak"):
                out[p] = attempt(lambda: open(p, "w").write("persist"))
            return out
        """
    )
    before = sorted(os.listdir("/work"))
    v = value(run_fn("python", code))
    for k in ("shmget", "msgget", "semget", "mq_open"):
        assert v[k] == -errno.EPERM, (k, v)
    assert all(v[p] != 0 for p in v if p.startswith("/")), v
    assert sorted(os.listdir("/work")) == before
    assert not os.path.exists("/dev/shm/leak")
    for table in ("shm", "msg", "sem"):
        assert len(open(f"/proc/sysvipc/{table}").read().strip().splitlines()) <= 1, table


def test_stale_entries_in_work_are_swept_before_a_job():
    for d in ("/work/stale-a/sub/deep", "/work/stale-b/inner"):
        os.makedirs(d)
    with open("/work/stale-a/sub/deep/f", "w") as f:
        f.write("x")
    with open("/work/stale-b/inner/f", "w") as f:
        f.write("x")
    os.chmod("/work/stale-b/inner", 0)  # thư mục ứng viên khoá kín: runner (cùng uid) vẫn phải xoá được
    open("/work/stale-file", "w").close()
    code = "import os\ndef solution():\n    return sorted(os.listdir('/work'))\n"
    names = value(run_fn("python", code))
    assert not [n for n in names if n.startswith("stale")], names
    assert not [n for n in os.listdir("/work") if n.startswith("stale")]


def test_candidate_cannot_chmod_or_reshape_work():
    # R1: ứng viên cùng uid với runner: không đổi quyền / chủ / xattr, không tạo / đổi tên / xoá gì ngoài thư mục của nó
    code = ATTEMPT + dd(
        """
        def solution():
            wd = sys.argv[1]
            cwd = os.getcwd()
            fd = os.open("ok.txt", os.O_CREAT | os.O_WRONLY, 0o600)
            out = {
                "work_mode": oct(os.stat("/work").st_mode & 0o777),
                "job_mode": oct(os.stat(wd).st_mode & 0o777),
                "code_mode": oct(os.stat(wd + "/solution.py").st_mode & 0o777),
                "cwd_mode": oct(os.stat(cwd).st_mode & 0o777),
                "cwd_parent": os.path.dirname(cwd),
                "write_cwd": attempt(lambda: open("more.txt", "w").close()),
                "mkdir_in_cwd": attempt(lambda: os.mkdir("sub", 0o700)),
                "mkdir_sibling": attempt(lambda: os.mkdir("/work/sibling")),
                "create_sibling": attempt(lambda: open("/work/sibling.txt", "w")),
                "unlink_code": attempt(lambda: os.unlink(wd + "/solution.py")),
                "rename_code": attempt(lambda: os.rename(wd + "/solution.py", wd + "/moved.py")),
                "rewrite_code": attempt(lambda: open(wd + "/solution.py", "w")),
                "new_file_in_job": attempt(lambda: open(wd + "/new.py", "w")),
                "rename_cwd": attempt(lambda: os.rename(cwd, "/work/renamed")),
                "rmdir_cwd": attempt(lambda: os.rmdir(cwd)),
                "chmod_cwd": attempt(lambda: os.chmod(cwd, 0o777)),
                "chmod_file": attempt(lambda: os.chmod("ok.txt", 0o777)),
                "chmod_code": attempt(lambda: os.chmod(wd + "/solution.py", 0o600)),
                "chmod_work": attempt(lambda: os.chmod("/work", 0o777)),
                "fchmod": attempt(lambda: os.fchmod(fd, 0o777)),
                "chown": attempt(lambda: os.chown("ok.txt", os.getuid(), os.getgid())),
                "lchown": attempt(lambda: os.lchown("ok.txt", os.getuid(), os.getgid())),
                "fchown": attempt(lambda: os.chown(fd, os.getuid(), os.getgid())),
                "setxattr": attempt(lambda: os.setxattr("ok.txt", "user.x", b"1")),
                "removexattr": attempt(lambda: os.removexattr("ok.txt", "user.x")),
            }
            return out
        """
    )
    v = value(run_fn("python", code))
    assert v["work_mode"] == "0o550" and v["job_mode"] == "0o500" and v["code_mode"] == "0o400" and v["cwd_mode"] == "0o700", v
    assert v["cwd_parent"] == "/work"
    assert v["write_cwd"] == 0 and v["mkdir_in_cwd"] == 0, v  # thư mục của chính nó thì ghi được
    for k in ("mkdir_sibling", "create_sibling", "unlink_code", "rename_code", "rewrite_code", "new_file_in_job", "rename_cwd", "rmdir_cwd"):
        assert v[k] == errno.EACCES, (k, v)
    for k in ("chmod_cwd", "chmod_file", "chmod_code", "chmod_work", "fchmod", "chown", "lchown", "fchown", "setxattr", "removexattr"):
        assert v[k] == errno.EPERM, (k, v)
    assert stat_mode("/work") == 0o750  # runner mở lại /work giữa các test


def stat_mode(path: str) -> int:
    return os.stat(path).st_mode & 0o777


def test_work_is_locked_for_the_whole_compile_and_run_of_a_stdin_job():
    code = dd(
        """
        #include <cstdio>
        #include <sys/stat.h>
        #include <fcntl.h>
        #include <cerrno>
        int main() {
            struct stat st;
            stat("/work", &st);
            int fd = open("/work/sibling", O_CREAT | O_WRONLY, 0600);
            printf("%o %d\\n", st.st_mode & 0777, fd < 0 ? errno : 0);
        }
        """
    )
    r = run_stdin("cpp17", code)
    assert r["status"] == "ok" and r["output"] == "550 13\n", r  # 13 = EACCES


def test_python_hash_seed_fixed():
    # R2: `python3 -I` bỏ qua PYTHONHASHSEED; chạy bằng -s -S -P -B thì băm chuỗi cố định giữa các lần chạy và giữa hai chế độ
    fn = run_fn("python", "def solution():\n    return hash('abc')\n")
    fn2 = run_fn("python", "def solution():\n    return hash('abc')\n")
    st = run_stdin("python3", "print(hash('abc'))\n")
    st2 = run_stdin("python3", "print(hash('abc'))\n")
    assert value(fn) == value(fn2) == int(st["output"]) == int(st2["output"]), (fn["output"], st["output"])


def test_python_flags_do_not_expose_judge_package_or_cwd():
    # đổi -I sang -s -P: vẫn không có site-packages và thư mục script / cwd không nằm trên sys.path
    code = "import sys\ndef solution():\n    return [sys.flags.no_site, sys.flags.safe_path, sys.flags.no_user_site, sys.path, sys.flags.dont_write_bytecode]\n"
    flags_site, safe_path, user_site, path, nobyte = value(run_fn("python", code))
    assert (flags_site, safe_path, user_site, nobyte) == (1, 1, 1, 1)
    assert not any("site-packages" in p or p in ("", ".") or p.startswith("/work") or p.startswith("/app") for p in path), path


def test_output_kept_only_for_ok(monkeypatch):
    # I4: output của test không `ok` bị bỏ (stderr vẫn giữ); mọi trạng thái khác không nuôi bộ nhớ của runner
    r = run_stdin("python3", "import sys\nprint('partial')\nsys.stderr.write('boom')\nsys.exit(3)\n")
    assert r["status"] == "runtime_error" and r["output"] == "" and "boom" in r["stderr"], r
    r = run_stdin("python3", "import time, sys\nprint('partial')\nsys.stdout.flush()\ntime.sleep(100)\n", tl=1000)
    assert r["status"] == "timeout" and r["output"] == "", r
    r = run_fn("python", 'import os\ndef solution():\n    os.write(3, b\'{"value": 42}\')\n    os._exit(1)\n')
    assert r["status"] == "runtime_error" and r["output"] == "", r
    r = run_fn("python", "def solution():\n    return 5\n")
    assert r["status"] == "ok" and r["output"] == '{"value":5}'  # gọn (M5): khớp ước lượng của bộ chia lô
    r = run_fn("python", "def solution():\n    return [1, [2, 3], 'x']\n")
    assert r["output"] == '{"value":[1,[2,3],"x"]}', r
    r = run_fn("javascript", "function solution() { return [1, [2, 3], 'x']; }")
    assert r["output"] == '{"value":[1,[2,3],"x"]}', r  # JSON.stringify cũng gọn


def test_job_output_budget(monkeypatch):
    from judge.runner import execute

    assert execute.JOB_OUTPUT_BUDGET == 256 * 1024 * 1024
    monkeypatch.setattr(execute, "JOB_OUTPUT_BUDGET", 3_000_000)
    code = "import sys\nsys.stdout.write('x' * 1_000_000)\n"
    rs = run_job("stdin", "python3", code, [""] * 5, tl=10000)
    assert [r["status"] for r in rs] == ["ok", "ok", "ok", "output_limit", "output_limit"], [r["status"] for r in rs]
    assert [len(r["output"]) for r in rs] == [1_000_000] * 3 + [0, 0]
    # test không in gì vẫn được dù ngân sách đã cạn
    rs = run_job("stdin", "python3", "import sys\nn = int(input())\nsys.stdout.write('x' * n)\n", ["3000000\n", "0\n", "5\n"])
    assert [r["status"] for r in rs] == ["ok", "ok", "output_limit"], [r["status"] for r in rs]


def test_memory_marker_in_stderr_ignored_on_clean_exit():
    # M6: chương trình tự bắt MemoryError rồi thoát 0 với đáp án đúng thì không phải `memory`
    r = run_stdin("python3", "import sys\nprint('fine')\nsys.stderr.write('handled MemoryError\\n')\n")
    assert r["status"] == "ok" and r["output"] == "fine\n", r


def test_run_process_cleans_up_when_the_runner_loop_raises():
    # M7: ngoại lệ sau khi Popen (ở đây memoryview(str) ném TypeError) không được để lại jail / ứng viên / fd
    from pathlib import Path

    before, fds_before = nprocs(), len(os.listdir("/proc/self/fd"))
    lim = Limits(time_ms=5000, memory_mb=256, as_mb=None, fsize_mb=16, nofile=64, stack_mb=256, policy="exec")
    with tempfile.TemporaryDirectory(dir="/work") as d:
        with pytest.raises(TypeError):
            run_process(["python3", "-c", "import time; time.sleep(100)"], "không phải bytes", lim, Path(d), True)
    deadline = time.monotonic() + 3
    while nprocs() > before and time.monotonic() < deadline:
        time.sleep(0.02)
    assert nprocs() == before
    assert len(os.listdir("/proc/self/fd")) == fds_before


def test_java_runs_with_chmod_and_perfdata_denied():
    # exec policy chặn chmod / xattr; JVM vẫn chạy (UsePerfData tắt nên không tạo /tmp/hsperfdata)
    code = "public class Main { public static void main(String[] a) { System.out.println(java.nio.file.Files.exists(java.nio.file.Path.of(\"/tmp/hsperfdata_runner\"))); } }\n"
    r = run_stdin("java17", code, tl=20000)
    assert r["status"] == "ok" and r["output"] == "false\n", r


def test_run_tests_refuses_a_work_root_not_owned_by_the_runner(monkeypatch):
    # nếu compose quên `uid=` cho tmpfs /work thì runner không khoá được /work: từ chối chạy thay vì chạy yếu đi một cách im lặng
    from judge.runner import execute

    monkeypatch.setattr(execute, "WORK_ROOT", "/opt/judge")  # thuộc root
    with pytest.raises(RuntimeError, match="uid"):
        run_job("function", "python", "def solution():\n    return 1\n", [fn_stdin()])
