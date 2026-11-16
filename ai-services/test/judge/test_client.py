"""judge/client.py: JudgeClient nói chuyện với app thật qua HTTP (uvicorn trong một luồng, runner giả) và `load_key`."""
import contextlib
import threading
import time

import pytest
import uvicorn

from judge import JUDGE_VERSION
from judge.api.app import create_app
from judge.api import service
from judge.client import JOB_OVERHEAD_S, JudgeClient, JudgeError, JudgeUnavailable, load_key, request_timeout_s
from judge.runner.protocol import RunnerUnavailable
from test.judge.fakes import KEY, LocalRunner, case, req


@contextlib.contextmanager
def live(runner, allow_stdin=True):
    server = uvicorn.Server(uvicorn.Config(create_app(runner, KEY, allow_stdin), host="127.0.0.1", port=0, log_level="error", lifespan="off"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        t.join(10)


def test_client_run_version_and_run_stdin():
    runner = LocalRunner(stdin_result=lambda job: {"compile_error": None, "results": [{"id": t["id"], "status": "ok", "time_ms": 1, "output": "7\n", "stdout": "", "stderr": ""} for t in job["tests"]]})
    with live(runner) as url:
        c = JudgeClient(url, KEY, timeout_s=30)
        out = c.run(req([case(1, expected=[0, 1]), case(2, "custom", inputs=[[1, 2], 3])], reveal=["custom"]))
        assert out["judge_version"] == JUDGE_VERSION and out["score"] == 100
        assert out["results"][1]["status"] == "ran" and out["results"][1]["got"] == [0, 1]
        v = c.version()
        assert v["judge_version"] == JUDGE_VERSION and "toolchains" in v and "build_id" in v
        s = c.run_stdin({"language": "python3", "code": "print(7)", "tests": [{"id": "a", "stdin": ""}], "time_limit_ms": 1000, "memory_mb": 64})
        assert s["results"] == [{"id": "a", "status": "ok", "time_ms": 1, "stdout": "7\n", "stderr": ""}]


def test_client_sends_non_ascii_and_big_payloads():
    with live(LocalRunner()) as url:
        c = JudgeClient(url, KEY, timeout_s=30)
        sig = {"name": "solution", "params": [{"name": "s", "type": "string"}], "returns": "string"}
        body = req([case(1, inputs=["xin chào 😀 ✓"], expected="xin chào 😀 ✓")], code="def solution(s):\n    return s\n", signature=sig, reveal=["basic"])
        out = c.run(body)["results"][0]
        assert out["status"] == "ok" and out["got"] == "xin chào 😀 ✓"
        with pytest.raises(JudgeError) as e:  # surrogate lẻ: 422, không phải 500
            c.run(req([case(1, inputs=["\ud800"], expected="x")], signature=sig))
        assert e.value.status == 422
        big = req([case(1, inputs=[list(range(300_000)), 5], expected=[2, 3])])
        assert c.run(big)["results"][0]["status"] == "ok"


def test_client_errors_are_typed_and_never_carry_the_key():
    with live(LocalRunner()) as url:
        bad = JudgeClient(url, "not-the-key", timeout_s=30)
        with pytest.raises(JudgeError) as e:
            bad.run(req([case(1, expected=[0, 1])]))
        assert e.value.status == 401 and not isinstance(e.value, JudgeUnavailable)
        assert "not-the-key" not in str(e.value) and KEY not in str(e.value) and "not-the-key" not in repr(bad)
        good = JudgeClient(url, KEY, timeout_s=30)
        with pytest.raises(JudgeError) as e:
            good.run(req([case(1, inputs=["SECRET-CANARY", 1])]))
        assert e.value.status == 422 and "SECRET-CANARY" not in str(e.value)
        assert e.value.detail and all(set(d) == {"loc", "type"} for d in e.value.detail)
        assert KEY not in repr(good) and KEY not in str(vars(good).get("base_url", ""))


def test_client_raises_unavailable_for_503_and_for_no_server():
    def down(job):
        raise RunnerUnavailable("x")

    with live(down) as url:
        with pytest.raises(JudgeUnavailable) as e:
            JudgeClient(url, KEY, timeout_s=30).run(req([case(1, expected=[0, 1])]))
        assert e.value.status == 503
    with pytest.raises(JudgeUnavailable):  # không có ai nghe
        JudgeClient(url, KEY, timeout_s=5).run(req([case(1, expected=[0, 1])]))
    assert issubclass(JudgeUnavailable, JudgeError)


def test_client_timeout_is_unavailable():
    with live(LocalRunner(delay=1.5)) as url:
        with pytest.raises(JudgeUnavailable):
            JudgeClient(url, KEY, timeout_s=0.3).run(req([case(1, expected=[0, 1])]))


def test_load_key_formats(tmp_path):
    p = tmp_path / ".env.judge"
    p.write_text(f"JUDGE_KEY={KEY}\n")
    assert load_key(p) == KEY and load_key(str(p)) == KEY
    p.write_text(f"# comment\n\nOTHER=1\nJUDGE_KEY=\"{KEY}\"\n")
    assert load_key(p) == KEY
    p.write_text(f"export JUDGE_KEY='{KEY}'  \r\n")
    assert load_key(p) == KEY
    p.write_text(f"JUDGE_KEY = {KEY}\n")
    assert load_key(p) == KEY


@pytest.mark.parametrize("content", ["", "OTHER=1\n", "JUDGE_KEY=\n", "JUDGE_KEY=   \n", "#JUDGE_KEY=abc\n"])
def test_load_key_rejects_missing_or_empty_without_echoing_the_file(tmp_path, content):
    p = tmp_path / ".env.judge"
    p.write_text(content + "SECRET_OTHER=do-not-print\n")
    with pytest.raises(ValueError) as e:
        load_key(p)
    assert "do-not-print" not in str(e.value) and str(p) in str(e.value)
    with pytest.raises(FileNotFoundError):
        load_key(tmp_path / "nope")


def test_client_timeout_follows_the_servers_job_deadline():
    # M8: mặc định 1800 s thấp hơn hạn tối đa của server (300 test x 21 s + hai job...): hạn phải tính theo từng yêu cầu bằng cùng công thức
    tests = [{"id": f"basic/{i}", "group": "basic", "inputs": [[1], 1], "expected": [0, 0]} for i in range(300)]
    big = req(tests, time_limit_ms=20_000)
    big_custom = req(tests, time_limit_ms=20_000, checker={"type": "custom", "code": "def check(i, e, g):\n    return True\n"})
    server_worst = 2 * service.job_timeout_s({"time_limit_ms": 20_000, "tests": [None] * 150})  # hai job, mỗi job một nửa test
    probe = service.job_timeout_s({"time_limit_ms": 20_000, "tests": [None]})
    rest = service.job_timeout_s({"time_limit_ms": 20_000, "tests": [None] * 299})
    check = service.job_timeout_s({"time_limit_ms": service.check_time_limit_ms(300), "tests": [None]})
    assert request_timeout_s("/run", big) >= probe + rest and request_timeout_s("/run", big) > 1800 - 1
    assert request_timeout_s("/run", big_custom) >= probe + rest + check
    # #18: lô check hỏng vì timeout / memory thì server chạy lại TỪNG CA trong một hạn tổng ≈ một hạn lô (service._run_check): client phải chờ cả hai pha, không bỏ sớm
    rerun = service.check_time_limit_ms(300) / 1000
    assert request_timeout_s("/run", big_custom) >= probe + rest + check + rerun
    worst_check = 2 * service.CHECK_MAX_TIME_LIMIT_MS / 1000 + JOB_OVERHEAD_S  # trần lô (60 s) + trần pha chạy lại từng ca (60 s) + 50 s thêm của job
    assert request_timeout_s("/run", big_custom) - request_timeout_s("/run", big) >= worst_check
    assert request_timeout_s("/run", big_custom) > request_timeout_s("/run", big)
    assert request_timeout_s("/run", req([case(1)], time_limit_ms=1000)) < 300  # yêu cầu nhỏ không phải đợi cả nửa giờ
    stdin = {"language": "python3", "code": "", "tests": [{"id": str(i), "stdin": ""} for i in range(2000)], "time_limit_ms": 2000, "memory_mb": 64}
    assert request_timeout_s("/run_stdin", stdin) >= service.job_timeout_s({"time_limit_ms": 2000, "tests": [None] * 2000})
    assert server_worst > 0
    assert request_timeout_s("/run", {"nonsense": 1}) == 1800.0  # request hỏng: server trả 422 ngay
    # client dùng nó khi không đặt timeout_s, và `timeout_s` số thì ghi đè
    seen = []
    c = JudgeClient("http://127.0.0.1:1", KEY)
    c._http.request = lambda method, path, **kw: seen.append(kw["timeout"]) or (_ for _ in ()).throw(__import__("httpx").ConnectError("x"))
    for body in (req([case(1)], time_limit_ms=1000), big):
        with pytest.raises(JudgeUnavailable):
            c.run(body)
    assert seen[0].read == request_timeout_s("/run", req([case(1)], time_limit_ms=1000)) and seen[1].read == request_timeout_s("/run", big)
    c2 = JudgeClient("http://127.0.0.1:1", KEY, timeout_s=12.5)
    c2._http.request = c._http.request
    with pytest.raises(JudgeUnavailable):
        c2.run(big)
    assert seen[2].read == 12.5
