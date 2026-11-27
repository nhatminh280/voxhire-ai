"""E2E trên stack judge thật (docker): chạy với stack pipeline đang bật và JUDGE_URL, ví dụ

    judge/scripts/up.sh pipeline
    (export JUDGE_URL=http://127.0.0.1:8765; ulimit -v 4000000; timeout 900 .venv/bin/python -m pytest test/judge -m judge_docker -q)

Không có JUDGE_URL thì conftest bỏ qua cả file. Khoá lấy từ judge/.env.judge (hoặc JUDGE_KEY_FILE), không in ra."""
import json
import random
import re

import httpx
import pytest

from judge.client import JudgeError
from test.judge.fakes import ECHO_SIG, TWO_SUM

pytestmark = pytest.mark.judge_docker

PY_TWO_SUM = (
    "def solution(nums, target):\n"
    "    seen = {}\n"
    "    for i, x in enumerate(nums):\n"
    "        if target - x in seen:\n"
    "            return [seen[target - x], i]\n"
    "        seen[x] = i\n"
    "    return []\n"
)
JS_TWO_SUM = (
    "function solution(nums, target) {\n"
    "  const seen = new Map();\n"
    "  for (let i = 0; i < nums.length; i++) {\n"
    "    const j = seen.get(target - nums[i]);\n"
    "    if (j !== undefined) return [j, i];\n"
    "    seen.set(nums[i], i);\n"
    "  }\n"
    "  return [];\n"
    "}\n"
)
PY_WRONG = "def solution(nums, target):\n    return [0, 1]\n"
JS_WRONG = "function solution(nums, target) { return [0, 1]; }\n"


def two_sum_tests() -> list:
    """sample 2, basic 5, edge 8, large 3. Đáp án duy nhất: số 3**k (tổng hai luỹ thừa khác nhau của 3 là duy nhất)."""
    rng = random.Random(7)
    tests: list = []

    def add(group, nums, i, j):
        n = sum(1 for t in tests if t["group"] == group) + 1
        tests.append({"id": f"{group}/{n:03d}", "group": group, "inputs": [nums, nums[i] + nums[j]], "expected": sorted([i, j])})

    def powers(n):
        vals = [3**k for k in range(n)]
        rng.shuffle(vals)
        i, j = sorted(rng.sample(range(n), 2))
        return vals, i, j

    add("sample", [2, 7, 11, 15], 0, 1)
    add("sample", [3, 2, 4], 1, 2)
    for n in (5, 8, 12, 20, 30):
        add("basic", *powers(n))
    add("edge", [3, 3], 0, 1)
    add("edge", [-5, 0, 5, 9], 0, 2)  # -5 + 5 = 0, duy nhất trong mảng này
    add("edge", [0, 4, 3, 0], 0, 3)
    add("edge", [10**9, -(10**9), 7], 0, 1)
    add("edge", [2**53 - 1, -1, 5], 0, 1)  # sát biên số nguyên an toàn của JS
    for n in (2, 3, 30):
        add("edge", *powers(n))
    for n in (20_000, 100_000, 200_000):
        nums = [0] * n
        a, b = sorted(rng.sample(range(n), 2))
        nums[a], nums[b] = 7, 11
        add("large", nums, a, b)
    return tests


def run_two_sum(client, language, code, **kw):
    return client.run(
        {
            "language": language, "code": code, "signature": TWO_SUM, "tests": two_sum_tests(), "checker": {"type": "unordered"},
            "time_limit_ms": 4000, "memory_mb": 256, "reveal": ["sample"], **kw,
        }
    )  # fmt: skip


def attack(client, language, code, *, time_limit_ms=1500, memory_mb=128, tests=2, sig=ECHO_SIG):
    body = {
        "language": language, "code": code, "signature": sig,
        "tests": [{"id": f"basic/{i}", "group": "basic", "inputs": [i], "expected": i} for i in range(tests)],
        "time_limit_ms": time_limit_ms, "memory_mb": memory_mb, "reveal": ["basic"],
    }  # fmt: skip
    return client.run(body)


def test_e2e_two_sum_python_and_js(judge_client):
    for language, good, bad in (("python", PY_TWO_SUM, PY_WRONG), ("javascript", JS_TWO_SUM, JS_WRONG)):
        out = run_two_sum(judge_client, language, good)
        statuses = [r["status"] for r in out["results"]]
        assert statuses == ["ok"] * 18, (language, [(r["id"], r["status"], r.get("error")) for r in out["results"] if r["status"] != "ok"])
        assert out["score"] == 100 and out["compile_error"] is None
        assert out["groups"] == {"sample": {"passed": 2, "total": 2}, "basic": {"passed": 5, "total": 5}, "edge": {"passed": 8, "total": 8}, "large": {"passed": 3, "total": 3}}
        assert out["results"][0]["got"] == [0, 1] and out["results"][0]["expected"] == [0, 1]
        assert "got" not in out["results"][2] and "expected" not in out["results"][2]
        out = run_two_sum(judge_client, language, bad)
        assert out["score"] is not None and 0 < out["score"] < 100, (language, out["score"])
        assert {r["status"] for r in out["results"]} <= {"ok", "wrong"}


def test_e2e_custom_checker_through_the_real_runner(judge_client):
    checker = (
        "def check(inputs, expected, got):\n"
        "    nums, target = inputs\n"
        "    return (len(got) == 2 and got[0] != got[1] and all(0 <= k < len(nums) for k in got)\n"
        "            and nums[got[0]] + nums[got[1]] == target)\n"
    )
    nums = [1, 3, 3, 5]  # target 6: [1, 3] hay [0, 3] đều đúng, [0,1] sai (1+3=4)
    body = {
        "language": "python", "code": "def solution(nums, target):\n    return [0, 3]\n", "signature": TWO_SUM,
        "tests": [
            {"id": "basic/001", "group": "basic", "inputs": [nums, 6], "expected": [1, 3]},
            {"id": "basic/002", "group": "basic", "inputs": [nums, 4], "expected": [0, 1]},  # trả [0, 3]: 1 + 5 = 6 ≠ 4 → sai
            {"id": "custom/1", "group": "custom", "inputs": [[1, 2], 3]},
        ],
        "checker": {"type": "custom", "code": checker}, "time_limit_ms": 2000, "memory_mb": 128, "reveal": ["custom", "basic"],
    }  # fmt: skip
    out = judge_client.run(body)
    assert [r["status"] for r in out["results"]] == ["ok", "wrong", "ran"], out
    assert out["results"][2]["got"] == [0, 3] and out["score"] is not None
    broken = {**body, "checker": {"type": "custom", "code": "def check(inputs, expected, got):\n    raise RuntimeError('boom')\n"}}
    assert [r["status"] for r in judge_client.run(broken)["results"]] == ["wrong", "wrong", "ran"]


def test_e2e_statuses(judge_client):
    out = attack(judge_client, "python", "def solution(x):\n    return float(x)\n")  # 1.0 không phải int
    assert [r["status"] for r in out["results"]] == ["wrong", "wrong"]
    assert all(r["error"] == "kiểu trả về không khớp: cần int" for r in out["results"])
    out = attack(judge_client, "python", "def solution(x):\n    raise ValueError('boom-in-solution')\n")
    assert [r["status"] for r in out["results"]] == ["runtime_error"] * 2 and "boom-in-solution" in out["results"][0]["error"]
    out = attack(judge_client, "python", "def solution(x):\n    print('debug line')\n    return x\n")
    assert [r["status"] for r in out["results"]] == ["ok", "ok"] and out["results"][0]["stdout"].strip() == "debug line"
    out = attack(judge_client, "python", "def solution(x):\n    b = bytearray(400 * 1024 * 1024)\n    return x\n", memory_mb=64)
    assert {r["status"] for r in out["results"]} == {"memory"}, out
    out = attack(judge_client, "javascript", "function solution(x) { const a = []; while (true) a.push(new Array(1e6).fill(1)); }", memory_mb=64, time_limit_ms=5000)
    assert {r["status"] for r in out["results"]} <= {"memory", "runtime_error", "timeout"} and "ok" not in {r["status"] for r in out["results"]}


def test_e2e_compile_errors_do_not_run_the_rest(judge_client):
    tests = two_sum_tests()  # tests[0] thuộc nhóm sample
    body = {"signature": TWO_SUM, "tests": tests, "time_limit_ms": 1000, "memory_mb": 128, "reveal": ["sample"]}
    out = judge_client.run({**body, "language": "python", "code": "def solution(nums, target):\n    return [\n"})
    assert out["compile_error"] and "SyntaxError" in out["compile_error"], out["compile_error"]  # test thăm dò thuộc nhóm reveal: thông điệp thật
    assert {r["status"] for r in out["results"]} == {"runtime_error"} and out["score"] == 0 and len(out["results"]) == len(tests)
    out = judge_client.run({**body, "language": "javascript", "code": "function other() { return 1; }"})
    assert out["compile_error"] and {r["status"] for r in out["results"]} == {"runtime_error"} and out["score"] == 0
    out = judge_client.run({**body, "language": "python", "code": "x = 1\n"})
    assert out["compile_error"] and "solution" in out["compile_error"]
    # không nhóm nào được reveal: thông điệp hằng (thông điệp thật có thể do ứng viên viết)
    out = judge_client.run({**body, "reveal": [], "language": "python", "code": "def solution(nums, target):\n    return [\n"})
    assert out["compile_error"] == "không nạp được code (lỗi cú pháp hoặc thiếu hàm solution)" and "SyntaxError" not in out["compile_error"]
    assert {r["status"] for r in out["results"]} == {"runtime_error"}


def test_e2e_compile_error_cannot_leak_hidden_inputs(judge_client):
    # I1: `os._exit(4)` sau khi in input ra stderr là một `load_error` thật của runner. Test ẩn nằm trước: thông điệp không được chứa input của nó.
    canary = 31415926
    leak = (
        "import os, sys\n"
        "def solution(nums, target):\n"
        "    sys.stderr.write('LEAK ' + repr((nums, target)))\n"
        "    sys.stderr.flush()\n"
        "    os._exit(4)\n"
    )
    tests = [
        {"id": "basic/001", "group": "basic", "inputs": [[canary, 27182818], canary + 27182818], "expected": [0, 1]},
        {"id": "sample/001", "group": "sample", "inputs": [[2, 7, 11, 15], 9], "expected": [0, 1]},
        {"id": "edge/001", "group": "edge", "inputs": [[canary, 5], canary + 5], "expected": [0, 1]},
    ]
    js_leak = "function solution(nums, target) { process.stderr.write('LEAK ' + JSON.stringify([nums, target])); process.exit(4); }"
    for language, code in (("python", leak), ("javascript", js_leak)):
        for reveal in (["sample"], []):
            out = judge_client.run({"language": language, "code": code, "signature": TWO_SUM, "tests": tests, "time_limit_ms": 2000, "memory_mb": 128, "reveal": reveal})
            text = json.dumps(out)
            assert str(canary) not in text, (language, reveal, text[:300])
            assert out["compile_error"] and {r["status"] for r in out["results"]} == {"runtime_error"}, (language, reveal)
            if reveal:
                assert out["compile_error"].startswith("LEAK") and "[2, 7, 11, 15]" in out["compile_error"].replace(",", ", ").replace(",  ", ", ")
            else:
                assert "LEAK" not in text
    # nạp được ở test thăm dò (sample), lộ ở test ẩn: chỉ là runtime_error không kèm `error`
    leak_late = "import os, sys\ndef solution(nums, target):\n    if nums[0] > 1000:\n        sys.stderr.write('LEAK ' + repr(nums))\n        sys.stderr.flush()\n        os._exit(4)\n    return [0, 1]\n"
    out = judge_client.run({"language": "python", "code": leak_late, "signature": TWO_SUM, "tests": tests, "time_limit_ms": 2000, "memory_mb": 128, "reveal": ["sample"]})
    assert out["compile_error"] is None and str(canary) not in json.dumps(out)
    assert [r["status"] for r in out["results"]] == ["runtime_error", "ok", "runtime_error"] and all("error" not in r for r in (out["results"][0], out["results"][2]))


def test_e2e_scored_groups_need_expected_and_null_means_absent(judge_client):
    body = {"language": "python", "code": PY_TWO_SUM, "signature": TWO_SUM, "time_limit_ms": 2000, "memory_mb": 128, "reveal": ["custom"]}
    for expected in ({}, {"expected": None}):
        with pytest.raises(JudgeError) as e:
            judge_client.run({**body, "tests": [{"id": "basic/001", "group": "basic", "inputs": [[2, 7, 11, 15], 9], **expected}]})
        assert e.value.status == 422 and e.value.detail == [{"loc": ["body", "tests", 0, "expected"], "type": "missing"}]
    out = judge_client.run({**body, "tests": [{"id": "custom/1", "group": "custom", "inputs": [[2, 7, 11, 15], 9], "expected": None},
                                               {"id": "basic/001", "group": "basic", "inputs": [[2, 7, 11, 15], 9], "expected": [0, 1]}]})
    assert [r["status"] for r in out["results"]] == ["ran", "ok"] and out["results"][0]["got"] == [0, 1] and out["score"] == 100


def test_e2e_body_limits_and_big_edge_list(judge_client, judge_url):
    import httpx

    key_header = {"X-Service-Key": judge_client._http.headers["X-Service-Key"]}
    sig = {"name": "solution", "params": [{"name": "edges", "type": "list[list[int]]"}, {"name": "t", "type": "int"}], "returns": "list[int]"}
    head = ('{"language":"python","code":"def solution(edges, t):\\n    return [len(edges), t]\\n","signature":' + json.dumps(sig)
            + ',"time_limit_ms":5000,"memory_mb":512,"tests":[{"id":"basic/1","group":"basic","inputs":[[').encode()
    def body(chunk: bytes, n: int, expected: bytes = b"[0,0]") -> bytes:
        return head + chunk * n + b"[7,8]],5],\"expected\":" + expected + b"}]}"

    # 7,5 MiB danh sách cạnh (≈ 1,8 triệu giá trị JSON): trong cả hai trần (8 MiB byte của overlay pipeline, 4 triệu giá trị), qua runner thật
    n = 600_000
    ok = body(b"[1234,5678],", n, expected=f"[{n + 1},5]".encode())
    assert len(ok) < 8 * 2**20
    out = judge_client.run(json.loads(ok))
    assert out["results"][0]["status"] == "ok" and out["score"] == 100
    # 413 theo byte (trước khi parse) và theo số giá trị JSON (body nhỏ hơn trần byte nhưng > 4 triệu giá trị)
    r = httpx.post(f"{judge_url}/run", content=b"x" * (9 * 2**20), headers=key_header, timeout=60)
    assert r.status_code == 413 and r.json() == {"detail": "request body too large"}
    dense = body(b"[],", 2_600_000)
    assert len(dense) < 8 * 2**20
    r = httpx.post(f"{judge_url}/run", content=dense, headers=key_header, timeout=60)
    assert r.status_code == 413 and r.json() == {"detail": "request has too many JSON values"}
    assert httpx.get(f"{judge_url}/health", timeout=15).status_code == 200


def test_e2e_result_budget_is_honoured(judge_client):
    # mỗi test trả ~13,5 MB JSON (< trần 16 MiB của fd 3); ngân sách 32 MiB của API chỉ chứa hai: test thứ ba bị output_limit → runtime_error
    sig = {"name": "solution", "params": [{"name": "x", "type": "int"}], "returns": "list[int]"}
    code = "def solution(x):\n    return [1234567] * 1_500_000\n"
    tests = [{"id": f"custom/{i}", "group": "custom", "inputs": [i]} for i in range(3)]
    out = judge_client.run({"language": "python", "code": code, "signature": sig, "tests": tests, "time_limit_ms": 20000, "memory_mb": 512})
    assert [r["status"] for r in out["results"]] == ["ran", "ran", "runtime_error"], out["results"]
    assert judge_client.version()["judge_version"]  # API vẫn sống


def test_e2e_attacks_then_healthy(judge_client, judge_url):
    py_net = "import socket\ndef solution(x):\n    s = socket.create_connection(('1.1.1.1', 53), timeout=2)\n    return x\n"
    py_net_udp = "import socket\ndef solution(x):\n    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n    s.sendto(b'x', ('1.1.1.1', 53))\n    return x\n"
    py_fork = "import os\ndef solution(x):\n    while True:\n        os.fork()\n"
    py_write = (
        "def solution(x):\n"
        "    wrote = []\n"
        "    for p in ('/etc/judge-pwned', '/usr/judge-pwned', '/run/judge/judge-pwned', '/judge-pwned', '/opt/judge/judge-pwned', '/app/judge-pwned', '/proc/self/judge-pwned'):\n"
        "        try:\n"
        "            open(p, 'w').write('x')\n"
        "            wrote.append(p)\n"
        "        except OSError:\n"
        "            pass\n"
        "    if not wrote:\n"
        "        raise PermissionError('all writes blocked')\n"
        "    return x\n"
    )
    py_loop = "def solution(x):\n    while True:\n        pass\n"
    py_kill_runner = "import os\ndef solution(x):\n    os.kill(os.getppid(), 9)\n    os.kill(1, 9)\n    return x\n"
    js_net = "function solution(x) { return new Promise((res, rej) => { const s = require('net').connect(53, '1.1.1.1'); s.on('connect', () => res(x)); s.on('error', rej); }); }"
    js_spawn = "function solution(x) { return Number(require('child_process').execSync('echo 1').toString()) + x - 1; }"
    js_write = "function solution(x) { require('fs').writeFileSync('/etc/judge-pwned', 'x'); return x; }"
    js_loop = "function solution(x) { while (true) {} }"
    for language, code, tl in (
        ("python", py_net, 3000), ("python", py_net_udp, 3000), ("python", py_fork, 2000), ("python", py_write, 2000), ("python", py_loop, 600),
        ("python", py_kill_runner, 2000), ("javascript", js_net, 3000), ("javascript", js_spawn, 3000), ("javascript", js_write, 2000), ("javascript", js_loop, 600),
    ):
        out = attack(judge_client, language, code, time_limit_ms=tl)
        statuses = [r["status"] for r in out["results"]]
        assert "ok" not in statuses and "wrong" not in statuses, (language, code[:60], statuses, [r.get("error") for r in out["results"]])
        assert out["score"] == 0
    h = httpx.get(f"{judge_url}/health", timeout=15)
    assert h.status_code == 200 and h.json() == {"ok": True, "runner": True}
    out = run_two_sum(judge_client, "python", PY_TWO_SUM)
    assert out["score"] == 100


def test_e2e_version(judge_client):
    v = judge_client.version()
    assert v["judge_version"] == "1.0.0"
    assert re.fullmatch(r"[0-9a-f]{16}", v["build_id"]), v
    assert re.fullmatch(r"3\.\d+\.\d+", v["toolchains"]["python"]) and v["toolchains"]["node"].startswith("v")


def test_e2e_key_is_enforced(judge_client, judge_url):
    r = httpx.post(f"{judge_url}/run", json={}, timeout=15)
    assert r.status_code == 401
    r = httpx.post(f"{judge_url}/run", json={}, headers={"X-Service-Key": "x" * 64}, timeout=15)
    assert r.status_code == 401
    with pytest.raises(JudgeError) as e:
        judge_client.run({"language": "python"})
    assert e.value.status == 422


def stdin_job(language, code, stdins, **kw):
    return {"language": language, "code": code, "tests": [{"id": f"s{i}", "stdin": s} for i, s in enumerate(stdins)], "time_limit_ms": 4000, "memory_mb": 256, **kw}


def test_e2e_run_stdin_three_languages(judge_client):
    programs = {
        "python3": "print(int(input()) * 2)\n",
        "cpp17": '#include <iostream>\nint main() { long long x; std::cin >> x; std::cout << x * 2 << "\\n"; }\n',
        "java17": "public class Main { public static void main(String[] a) { java.util.Scanner s = new java.util.Scanner(System.in); System.out.println(s.nextLong() * 2); } }\n",
    }
    for language, code in programs.items():
        try:
            out = judge_client.run_stdin(stdin_job(language, code, ["21\n", "-4\n"]))
        except JudgeError as e:
            if e.status == 404:
                pytest.skip("stack without JUDGE_STDIN (prod overlay)")
            raise
        assert out["compile_error"] is None and [r["status"] for r in out["results"]] == ["ok", "ok"], (language, out)
        assert [r["stdout"].strip() for r in out["results"]] == ["42", "-8"]
    out = judge_client.run_stdin(stdin_job("cpp17", "int main() { return }\n", ["1\n"]))
    assert out["compile_error"] and [r["status"] for r in out["results"]] == ["runtime_error"]
    out = judge_client.run_stdin(stdin_job("python3", "while True: pass\n", ["1\n"], time_limit_ms=500))
    assert [r["status"] for r in out["results"]] == ["timeout"]
    out = judge_client.run_stdin(stdin_job("python3", "import sys\nsys.exit(3)\n", ["1\n"]))
    assert [r["status"] for r in out["results"]] == ["runtime_error"]


def test_e2e_non_ascii_strings_cross_the_whole_path(judge_client):
    # M5: stdin của job không còn escape \uXXXX; chữ có dấu, ký tự ngoài BMP và U+2028 phải đi nguyên vẹn qua API → runner → harness (cả hai ngôn ngữ) và về lại
    sig = {"name": "solution", "params": [{"name": "s", "type": "string"}], "returns": "string"}
    text = "xin chào ✓ 😀   é"
    tests = [{"id": "sample/1", "group": "sample", "inputs": [text], "expected": text + "!"}]
    for language, code in (("python", "def solution(s):\n    return s + '!'\n"), ("javascript", "function solution(s) { return s + '!'; }")):
        out = judge_client.run({"language": language, "code": code, "signature": sig, "tests": tests, "time_limit_ms": 2000, "memory_mb": 128, "reveal": ["sample"]})
        assert out["results"][0]["status"] == "ok" and out["results"][0]["got"] == text + "!", (language, out["results"][0])


def test_e2e_huge_outputs_cannot_exhaust_the_api(judge_client):
    # F2: yêu cầu vài trăm byte, mỗi test trả ~15 MiB JSON (6,4 triệu giá trị) < trần 16 MiB của fd 3: trước đây API giải mã hết (+956 MiB, vượt 768m).
    # Giờ vượt ngân sách giá trị của output → runtime_error ở cả hai test ẩn, API vẫn sống và chấm bài đúng.
    sig = {"name": "solution", "params": [{"name": "x", "type": "int"}], "returns": "list[list[int]]"}
    for language, code in (
        ("python", "def solution(x):\n    return [[0]] * 3_200_000\n"),
        ("javascript", "function solution(x) { return new Array(4000000).fill([0]); }"),  # JSON.stringify không khoảng trắng: ~16 MB
    ):
        tests = [{"id": f"basic/{i}", "group": "basic", "inputs": [i], "expected": [[1]]} for i in range(2)]
        out = judge_client.run({"language": language, "code": code, "signature": sig, "tests": tests, "time_limit_ms": 20000, "memory_mb": 1024, "reveal": []})
        assert [r["status"] for r in out["results"]] == ["runtime_error", "runtime_error"], (language, out["results"])
        assert out["score"] == 0
    out = judge_client.run({"language": "python", "code": "def solution(x):\n    return [[0]] * 3_200_000\n", "signature": sig, "time_limit_ms": 20000, "memory_mb": 1024,
                            "tests": [{"id": "sample/1", "group": "sample", "inputs": [1], "expected": [[1]]}], "reveal": ["sample"]})
    assert out["results"][0]["status"] == "runtime_error" and out["results"][0]["error"] == "output vượt giới hạn"
    assert judge_client.version()["judge_version"]
    assert run_two_sum(judge_client, "python", PY_TWO_SUM)["score"] == 100


def test_e2e_candidate_output_cannot_force_judge_error_through_the_checker(judge_client):
    # F1: `got` = [9, 9] rơi vào đường vô hạn của checker. Cả lô quá hạn → chạy lại từng ca: chỉ test đó là wrong, các test khác chấm bình thường, 200.
    checker = (
        "def check(inputs, expected, got):\n"
        "    if got == [9, 9]:\n"
        "        while True:\n"
        "            pass\n"
        "    return sorted(got) == sorted(expected)\n"
    )
    code = "def solution(nums, target):\n    return [9, 9] if target == 18 else [0, 1]\n"
    tests = [
        {"id": "basic/001", "group": "basic", "inputs": [[2, 7, 11, 15], 9], "expected": [1, 0]},
        {"id": "basic/002", "group": "basic", "inputs": [[2, 7, 11, 15], 9], "expected": [0, 1]},
        {"id": "basic/003", "group": "basic", "inputs": [[9, 9], 18], "expected": [0, 1]},
    ]
    out = judge_client.run({"language": "python", "code": code, "signature": TWO_SUM, "tests": tests, "checker": {"type": "custom", "code": checker},
                            "time_limit_ms": 2000, "memory_mb": 128, "reveal": []})
    assert [r["status"] for r in out["results"]] == ["ok", "ok", "wrong"] and out["score"] == 67
    # checker hỏng (không nạp được) là lỗi của gói kho: 500, không phải "mọi ca wrong"
    with pytest.raises(JudgeError) as e:
        judge_client.run({"language": "python", "code": code, "signature": TWO_SUM, "tests": tests[:2], "checker": {"type": "custom", "code": "def check(:\n"},
                          "time_limit_ms": 2000, "memory_mb": 128})
    assert e.value.status == 500 and e.value.detail == "judge internal error"
