"""API judge (judge/api/*): `POST /run`, `POST /run_stdin`, `GET /health`, `GET /version`. Runner giả (không docker, không sandbox):
`LocalRunner` chạy code Python của test ngay trong tiến trình test và dựng `JobResult` đúng như runner thật, nên toàn bộ luồng
validate → job → map trạng thái → compare → điểm → lọc `reveal` được kiểm thử. Khoá dưới đây chỉ là chuỗi giả của test."""
import json
import os
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from judge import JUDGE_VERSION
from judge.api import service
from judge.api import app as app_module
from judge.api.app import DEFAULT_MAX_BODY_BYTES, HARD_MAX_BODY_BYTES, MAX_JSON_VALUES, config_from_env, create_app
from judge.runner.protocol import RunnerRejected, RunnerUnavailable
from test.judge.fakes import ECHO_SIG, GOOD, HDR, KEY, TWO_SUM, LocalRunner, MiB, case, make_client, paths, post, raw, req

# ---------------------------------------------------------------------------------------------------------------- khoá và cấu hình


def test_missing_or_wrong_key_401():
    runner = LocalRunner()
    c = make_client(runner, allow_stdin=True)
    body = req([case(1, expected=[0, 1])])
    for headers in ({}, {"X-Service-Key": "wrong"}, {"X-Service-Key": KEY + "x"}, {"X-Service-Key": ""}, {"X-Service-Key": "khóa".encode("utf-8")}):
        r = post(c, body, headers)
        assert r.status_code == 401, headers
        assert KEY not in r.text and "wrong" not in r.text
    assert post(c, body, {}, "/run_stdin").status_code == 401
    assert runner.jobs == []  # chưa đọc / chạy gì khi khoá sai
    assert post(c, body).status_code == 200


def test_health_and_version_need_no_key():
    c = make_client()
    assert c.get("/health").status_code == 200
    assert c.get("/version").status_code == 200


@pytest.mark.parametrize("bad", ["", "   ", "\n"])
def test_app_refuses_empty_key(bad):
    with pytest.raises(ValueError, match="JUDGE_KEY"):
        create_app(LocalRunner(), bad, False)
    with pytest.raises(ValueError, match="JUDGE_KEY"):
        config_from_env({"JUDGE_KEY": bad})
    with pytest.raises(ValueError, match="JUDGE_KEY"):
        config_from_env({})


def test_config_from_env():
    cfg = config_from_env({"JUDGE_KEY": "k"})
    assert (cfg.key, cfg.allow_stdin, cfg.concurrency, cfg.socket) == ("k", False, 1, "/run/judge/runner.sock")
    assert cfg.max_body_bytes == 16 * MiB  # I2: mặc định 16 MiB (prod); overlay pipeline đặt 8 MiB
    assert config_from_env({"JUDGE_KEY": "k", "JUDGE_MAX_BODY_BYTES": "8388608"}).max_body_bytes == 8 * MiB
    assert config_from_env({"JUDGE_KEY": "k", "JUDGE_MAX_BODY_BYTES": str(64 * MiB)}).max_body_bytes == 64 * MiB
    assert config_from_env({"JUDGE_KEY": "k", "JUDGE_MAX_BODY_BYTES": ""}).max_body_bytes == 16 * MiB
    for bad in ("0", "-5", "abc", "1.5", str(64 * MiB + 1), "1023"):
        with pytest.raises(ValueError, match="JUDGE_MAX_BODY_BYTES"):
            config_from_env({"JUDGE_KEY": "k", "JUDGE_MAX_BODY_BYTES": bad})
    with pytest.raises(ValueError):
        create_app(LocalRunner(), KEY, False, max_body_bytes=64 * MiB + 1)
    cfg = config_from_env({"JUDGE_KEY": "k", "JUDGE_STDIN": "1", "JUDGE_API_CONCURRENCY": "4", "JUDGE_SOCKET": "/x/y.sock"})
    assert (cfg.allow_stdin, cfg.concurrency, cfg.socket) == (True, 4, "/x/y.sock")
    assert config_from_env({"JUDGE_KEY": "k", "JUDGE_STDIN": "0"}).allow_stdin is False
    for bad in ("0", "-1", "abc", "65", "1.5", ""):
        if bad == "":
            assert config_from_env({"JUDGE_KEY": "k", "JUDGE_API_CONCURRENCY": ""}).concurrency == 1
            continue
        with pytest.raises(ValueError, match="JUDGE_API_CONCURRENCY"):
            config_from_env({"JUDGE_KEY": "k", "JUDGE_API_CONCURRENCY": bad})
    with pytest.raises(ValueError, match="JUDGE_STDIN"):
        config_from_env({"JUDGE_KEY": "k", "JUDGE_STDIN": "yes"})
    with pytest.raises(ValueError):
        create_app(LocalRunner(), KEY, False, concurrency=0)


# ---------------------------------------------------------------------------------------------------------------- 422 / 413


def test_validation_422_hides_input():
    secret = "SECRET-CANARY-7f3a9"
    c = make_client()
    bad_bodies = [
        req([case(1, inputs=secret)]),  # inputs không phải list
        req([case(1, inputs=[secret, secret], expected=secret)]),  # sai kiểu input và expected
        req([case(1, inputs=[[1], 2], expected=secret)]),
        req([case(1)], signature={"name": "solution", "params": [{"name": secret, "type": secret}], "returns": secret}),
        req([case(1)], time_limit_ms=secret),
        req([case(1)], language=secret),
        req([{"id": secret, "group": secret, "inputs": [[1], 2]}]),
        req([case(1)], reveal=[secret]),
        req([case(1)], checker={"type": secret, "code": secret}),
        {**req([case(1)]), secret: secret},  # khoá lạ
        {**req([case(1)]), "tests": [{"id": "a", "group": "basic", "inputs": [[1], 2], secret: secret}]},
    ]
    for b in bad_bodies:
        r = post(c, b)
        # 200 chỉ được phép khi khoá lạ bị bỏ qua (hai ca cuối); còn lại 422. Dù thế nào, chuỗi bí mật không bao giờ có trong phản hồi.
        assert secret not in r.text, r.text
        assert r.status_code in (200, 422)
        if r.status_code == 422:
            detail = r.json()["detail"]
            assert detail and all(set(e) == {"loc", "type"} for e in detail), detail
    for raw_body in (f"not json {secret}".encode(), f'{{"a": "{secret}"'.encode(), json.dumps([secret]).encode(), b""):
        r = c.post("/run", content=raw_body, headers=HDR)
        assert r.status_code == 422 and secret not in r.text
        assert all(set(e) == {"loc", "type"} for e in r.json()["detail"])


def _expect_422(c, body, loc, kind=None):
    r = post(c, body)
    assert r.status_code == 422, (r.status_code, r.text[:300])
    got = paths(r)
    want = ("body", *loc)
    assert any(l[: len(want)] == want and (kind is None or k == kind) for l, k in got), (want, kind, got)


def test_validation_rules():
    c = make_client()
    ok = case(1, expected=[0, 1])
    _expect_422(c, req([]), ("tests",))
    _expect_422(c, req([case(i, expected=[0, 1]) for i in range(301)]), ("tests",))
    assert post(c, req([case(i, expected=[0, 1]) for i in range(300)])).status_code == 200
    _expect_422(c, req([ok, ok]), ("tests", 1, "id"), "duplicate_id")
    _expect_422(c, req([{**ok, "group": "huge"}]), ("tests", 0, "group"))
    _expect_422(c, req([ok], code="x" * (64 * 1024 + 1)), ("code",), "too_long")
    _expect_422(c, req([ok], code="é" * (32 * 1024 + 1)), ("code",), "too_long")  # tính theo byte
    assert post(c, req([ok], code="# " + "x" * (64 * 1024 - 2) + "\n"[:0])).status_code == 200  # đúng 64 KB
    r = post(c, req([ok], code="x = '\ud800'"))  # surrogate lẻ không phải Unicode hợp lệ: pydantic từ chối cả body
    assert r.status_code == 422 and paths(r) == [(("body",), "json_invalid")]
    _expect_422(c, req([ok], time_limit_ms=99), ("time_limit_ms",))
    _expect_422(c, req([ok], time_limit_ms=20001), ("time_limit_ms",))
    _expect_422(c, req([ok], time_limit_ms=1500.5), ("time_limit_ms",))
    _expect_422(c, req([ok], time_limit_ms="1500"), ("time_limit_ms",))
    for good in (100, 20000):
        assert post(c, req([ok], time_limit_ms=good)).status_code == 200
    _expect_422(c, req([ok], memory_mb=31), ("memory_mb",))
    _expect_422(c, req([ok], memory_mb=1025), ("memory_mb",))
    for good in (32, 1024):
        assert post(c, req([ok], memory_mb=good)).status_code == 200
    _expect_422(c, req([ok], language="ruby"), ("language",))
    _expect_422(c, req([ok], language="python3"), ("language",))  # stdin chỉ qua /run_stdin
    _expect_422(c, req([ok], reveal=["secret_group"]), ("reveal", 0))
    _expect_422(c, req([ok], checker={"type": "custom"}), ("checker",))  # custom phải kèm code
    _expect_422(c, req([ok], checker={"type": "custom", "code": "x" * (64 * 1024 + 1)}), ("checker", "code"), "too_long")
    _expect_422(c, req([ok], checker={"type": "fuzzy"}), ("checker",))
    _expect_422(c, req([ok], signature={**TWO_SUM, "returns": "dict[str,int]"}), ("signature",))
    # số input = số tham số, đúng kiểu từng tham số
    _expect_422(c, req([case(1, inputs=[[1, 2]])]), ("tests", 0, "inputs"), "wrong_arity")
    _expect_422(c, req([case(1, inputs=[[1, 2], 3, 4])]), ("tests", 0, "inputs"), "wrong_arity")
    _expect_422(c, req([case(1, inputs=[[1, "2"], 3])]), ("tests", 0, "inputs", 0), "type_mismatch")
    _expect_422(c, req([case(1, inputs=[[1, 2], 3.0])]), ("tests", 0, "inputs", 1), "type_mismatch")  # 3.0 không phải int
    _expect_422(c, req([case(1, inputs=[[1, 2], True])]), ("tests", 0, "inputs", 1), "type_mismatch")  # bool không phải int
    _expect_422(c, req([case(1, inputs=[[1, 2], 3], expected=["a"])]), ("tests", 0, "expected"), "type_mismatch")
    _expect_422(c, req([case(1, inputs=[[1, 2], 3], expected=None)]), ("tests", 0, "expected"), "missing")  # null = vắng; nhóm chấm điểm bắt buộc có
    _expect_422(c, req([case(1, "custom", inputs=[[1, 2], 3], expected=["a"])]), ("tests", 0, "expected"), "type_mismatch")
    _expect_422(c, req([case(1, inputs=[[1, [2]], 3])]), ("tests", 0, "inputs", 0), "type_mismatch")
    # NaN / Infinity (python json chấp nhận) không phải số hợp lệ
    nan_body = json.dumps(req([case(1)])).replace("[2, 7, 11, 15]", "[NaN, Infinity]")
    r = c.post("/run", content=nan_body, headers=HDR)
    assert r.status_code == 422
    fsig = {"name": "solution", "params": [{"name": "x", "type": "float"}], "returns": "float"}
    assert post(c, req([case(1, inputs=[2], expected=2)], signature=fsig)).status_code == 200  # int nhận cho float
    _expect_422(c, req([case(1, inputs=[None])], signature=fsig), ("tests", 0, "inputs", 0), "type_mismatch")


@pytest.mark.parametrize("group", ["sample", "basic", "edge", "large"])
def test_scored_groups_must_have_expected(group):
    # I3: thiếu expected ở nhóm chấm điểm sẽ thành `ran` rồi biến khỏi `groups` và `score` chuẩn hoá lại: nhóm ẩn biến mất trong im lặng → 422
    c = make_client()
    for t in (case(1, group), case(1, group, expected=None)):
        r = post(c, req([case(0, "basic", expected=[0, 1]), t]))
        assert r.status_code == 422, (group, r.text[:200])
        assert paths(r) == [(("body", "tests", 1, "expected"), "missing")]
    assert post(c, req([case(1, group, expected=[0, 1])])).status_code == 200


def test_custom_group_may_lack_expected_and_null_means_absent():
    runner = LocalRunner()
    c = make_client(runner)
    absent = case(1, "custom", inputs=[[1, 2], 3])
    null = case(2, "custom", inputs=[[1, 2], 3], expected=None)  # Python BE: pydantic model_dump() phát "expected": null
    out = post(c, req([absent, null, case(3, "basic", expected=[0, 1])], reveal=["custom"])).json()
    assert [r["status"] for r in out["results"]] == ["ran", "ran", "ok"]
    assert out["results"][1]["got"] == [0, 1] and "expected" not in out["results"][1]
    assert out["groups"] == {"basic": {"passed": 1, "total": 1}} and out["score"] == 100


def test_validation_errors_are_capped():
    c = make_client()
    r = post(c, req([case(i, inputs=["bad", "bad"]) for i in range(300)]))
    assert r.status_code == 422 and len(r.json()["detail"]) <= service.MAX_ERRORS


def test_js_unsafe_int_422():
    c = make_client(LocalRunner(overrides={"t0": {"output": '{"value": [0, 1]}'}}))
    safe = 2**53 - 1
    js = dict(language="javascript", code="function solution(nums, target) { return [0, 1]; }")
    _expect_422(c, req([case(1, inputs=[[2**53, 1], 3])], **js), ("tests", 0, "inputs"), "unsafe_integer")
    _expect_422(c, req([case(1, inputs=[[1, 2], -(2**53)])], **js), ("tests", 0, "inputs"), "unsafe_integer")
    _expect_422(c, req([case(1, inputs=[[1, 2], 3], expected=[0, 2**60])], **js), ("tests", 0, "expected"), "unsafe_integer")
    r = post(c, req([case(1, inputs=[[safe, -safe], 3], expected=[0, 1])], **js))
    assert r.status_code == 200, r.text
    # Python không bị giới hạn này
    py = req([case(1, inputs=[[2**53, 1], 2**53 + 1], expected=[0, 1])])
    assert post(make_client(), py).status_code == 200
    # float cực lớn thì vẫn là float hợp lệ cho JS
    fsig = {"name": "solution", "params": [{"name": "x", "type": "float"}], "returns": "float"}
    assert post(c, req([case(1, inputs=[1e300], expected=1e300)], signature=fsig, **js)).status_code in (200,)


def test_body_over_limit_413():
    runner = LocalRunner()
    c = make_client(runner, max_body_bytes=2048)
    body = req([case(i, expected=[0, 1]) for i in range(30)])
    data = json.dumps(body).encode()
    assert len(data) > 2048
    r = c.post("/run", content=data, headers=HDR)
    assert r.status_code == 413
    assert runner.jobs == []

    def chunks():  # không có Content-Length: đếm theo luồng
        for i in range(0, len(data), 512):
            yield data[i : i + 512]

    r = c.post("/run", content=chunks(), headers=HDR)
    assert r.status_code == 413
    assert c.post("/run", content=data, headers={}).status_code == 401  # khoá kiểm trước khi đọc body
    small = json.dumps(req([case(1, expected=[0, 1])])).encode()
    assert len(small) < 2048
    assert c.post("/run", content=small, headers=HDR).status_code == 200
    assert HARD_MAX_BODY_BYTES == 64 * MiB and DEFAULT_MAX_BODY_BYTES == 16 * MiB  # trần hợp đồng 64 MB; mặc định của API 16 MiB (I2)


# ---------------------------------------------------------------------------------------------------------------- hình dạng hợp đồng


def test_contract_example_shape():
    runner = LocalRunner()
    c = make_client(runner)
    body = {
        "language": "python", "code": GOOD, "signature": TWO_SUM,
        "tests": [
            {"id": "basic/001", "group": "basic", "inputs": [[2, 7, 11, 15], 9], "expected": [0, 1]},
            {"id": "custom/1", "group": "custom", "inputs": [[1, 2], 3]},
        ],
        "checker": {"type": "unordered"}, "time_limit_ms": 1500, "memory_mb": 256, "reveal": ["sample", "custom"],
    }  # fmt: skip
    r = post(c, body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert set(out) == {"judge_version", "results", "groups", "score", "compile_error"}
    assert out["judge_version"] == JUDGE_VERSION == "1.0.0"
    assert out["compile_error"] is None
    first, second = out["results"]
    assert (first["id"], first["group"], first["status"]) == ("basic/001", "basic", "ok") and isinstance(first["time_ms"], int)
    assert "got" not in first and "expected" not in first  # basic không nằm trong reveal
    assert (second["id"], second["group"], second["status"], second["got"]) == ("custom/1", "custom", "ran", [0, 1])
    assert "expected" not in second  # test này không có expected
    assert out["groups"] == {"basic": {"passed": 1, "total": 1}}  # `ran` không tính
    assert out["score"] == 100
    # request không có checker / reveal dùng mặc định
    minimal = {k: v for k, v in body.items() if k not in ("checker", "reveal")}
    assert post(c, minimal).status_code == 200
    # chạy thử (chỉ sample / custom): không có nhóm ẩn → score null
    trial = req([case(1, "sample", expected=[0, 1]), case(2, "custom", inputs=[[1, 2], 3])], reveal=["sample", "custom"])
    out = post(c, trial).json()
    assert out["score"] is None and out["groups"] == {"sample": {"passed": 1, "total": 1}}


def test_job_sent_to_runner():
    runner = LocalRunner()
    c = make_client(runner)
    fsig = {"name": "area", "params": [{"name": "r", "type": "float"}, {"name": "xs", "type": "list[float]"}], "returns": "float"}
    code = "def area(r, xs):\n    return r * 2\n"
    body = req([case(1, "basic", inputs=[2, [1, 2.5]], expected=4.0), case(2, "edge", inputs=[0.5, []], expected=1.0)], code=code, signature=fsig)
    body["time_limit_ms"], body["memory_mb"] = 700, 128
    assert post(c, body).status_code == 200
    probe_and_rest = runner.function_jobs  # thăm dò test đầu + phần còn lại
    assert sum(len(j["tests"]) for j in probe_and_rest) == 2
    j0 = probe_and_rest[0]
    assert j0["mode"] == "function" and j0["language"] == "python" and j0["code"] == code and j0["function_name"] == "area"
    assert j0["time_limit_ms"] == 700 and j0["memory_mb"] == 128
    assert j0["result_budget_bytes"] == 32 * MiB
    j1 = probe_and_rest[1]  # ngân sách là của cả request: lượt còn lại chỉ được phần chưa dùng
    assert 32 * MiB - 4096 < j1["result_budget_bytes"] < 32 * MiB and j1["tests"][0]["id"] == "t1"
    assert j0["tests"][0]["id"] == "t0"
    sent = json.loads(j0["tests"][0]["stdin"])
    assert sent == {"inputs": [2.0, [1.0, 2.5]]} and isinstance(sent["inputs"][0], float)  # int → float ở vị trí float
    assert set(j0) == {"mode", "language", "code", "function_name", "tests", "time_limit_ms", "memory_mb", "result_budget_bytes"}


def test_hidden_groups_have_no_got_expected():
    over = {"t1": {"status": "runtime_error", "stderr": "Traceback...\nValueError: boom", "stdout": "dbg"}}
    c = make_client(LocalRunner(overrides=over))
    tests = [
        case(1, "sample", expected=[0, 1]),
        case(2, "basic", expected=[0, 1]),
        case(3, "basic", expected=[5, 6]),  # sai
        case(4, "edge", expected=[5, 6]),
        case(5, "custom", inputs=[[1, 2], 3]),
    ]
    out = post(c, req(tests, reveal=["sample", "custom"])).json()
    by_id = {r["id"]: r for r in out["results"]}
    assert by_id["sample/001"] == {"id": "sample/001", "group": "sample", "status": "ok", "time_ms": by_id["sample/001"]["time_ms"], "got": [0, 1], "expected": [0, 1]}
    assert by_id["custom/005"]["got"] == [0, 1] and "expected" not in by_id["custom/005"]
    for tid, status in (("basic/002", "runtime_error"), ("basic/003", "wrong"), ("edge/004", "wrong")):
        item = by_id[tid]
        assert item["status"] == status
        assert set(item) == {"id", "group", "status", "time_ms"}, item  # không got / expected / error / stdout
    # reveal đủ → hiện cả `wrong` kèm got + expected
    out = post(c, req(tests, reveal=["basic", "edge"])).json()
    by_id = {r["id"]: r for r in out["results"]}
    assert by_id["basic/003"]["got"] == [0, 1] and by_id["basic/003"]["expected"] == [5, 6]
    assert "got" not in by_id["sample/001"] and "expected" not in by_id["sample/001"]
    assert by_id["basic/002"]["error"].endswith("ValueError: boom") and by_id["basic/002"]["stdout"] == "dbg"


def test_status_mapping():
    over = {
        "t0": {"status": "timeout", "time_ms": 1500},
        "t1": {"status": "memory", "time_ms": 40},
        "t2": {"status": "runtime_error", "stderr": "IndexError: list index out of range"},
        "t3": {"status": "output_limit"},
        "t4": {"status": "load_error", "stderr": "NameError: late"},  # không phải test đầu → không phải compile error
    }
    c = make_client(LocalRunner(overrides=over))
    tests = [case(i, "sample", expected=[0, 1]) for i in range(1, 7)]
    out = post(c, req(tests, reveal=["sample"])).json()
    got = [r["status"] for r in out["results"]]
    assert got == ["timeout", "memory", "runtime_error", "runtime_error", "runtime_error", "ok"], got
    assert out["compile_error"] is None
    assert out["results"][0]["time_ms"] == 1500
    assert out["results"][2]["error"] == "IndexError: list index out of range"
    assert out["results"][3]["error"]  # output_limit giải thích bằng một câu, dù stderr rỗng
    for r in out["results"]:
        assert r["status"] in {"ok", "wrong", "timeout", "runtime_error", "memory", "ran"}


def test_wrong_return_type_is_wrong():
    cases = [
        ("3.0 cho list[int]", raw(output='{"value": 3.0}')),
        ("float trong list[int]", raw(output='{"value": [0, 1.5]}')),
        ("bool trong list[int]", raw(output='{"value": [true, 1]}')),
        ("chuỗi", raw(output='{"value": "01"}')),
        ("list lồng", raw(output='{"value": [[0, 1]]}')),
        ("null", raw(output='{"value": null}')),
        ("NaN", raw(output='{"value": [NaN]}')),
        ("Infinity", raw(output='{"value": [Infinity]}')),
        ("thiếu value", raw(output='{"result": [0, 1]}')),
        ("không phải object", raw(output="[0, 1]")),
        ("không phải JSON", raw(output="[0, 1")),
        ("rác", raw(output="hello \x00 world")),
        ("rỗng", raw(output="")),
        ("số nguyên khổng lồ", raw(output='{"value": [' + "9" * 5000 + "]}")),
    ]
    over = {f"t{i}": r for i, (_, r) in enumerate(cases)}
    c = make_client(LocalRunner(overrides=over))
    tests = [case(i, "sample", expected=[0, 1]) for i in range(len(cases))]
    out = post(c, req(tests, reveal=["sample"])).json()
    for (label, _), item in zip(cases, out["results"]):
        assert item["status"] == "wrong", (label, item)
        assert item["error"] == "kiểu trả về không khớp: cần list[int]", (label, item)
        assert "got" not in item
    assert out["groups"] == {"sample": {"passed": 0, "total": len(cases)}}
    # nhóm ẩn: vẫn wrong nhưng không kèm lời giải thích
    over = {"t0": raw(output='{"value": 3.0}')}
    hidden = post(make_client(LocalRunner(overrides=over)), req([case(1, "basic", expected=[0, 1])])).json()
    assert hidden["results"][0]["status"] == "wrong" and set(hidden["results"][0]) == {"id", "group", "status", "time_ms"}
    # kiểu đúng: `ran` / ok cũng phải đúng kiểu; list rỗng và int cho float hợp lệ
    fsig = {"name": "solution", "params": [{"name": "x", "type": "int"}], "returns": "float"}
    out = post(make_client(), req([case(1, "sample", inputs=[2], expected=2.0)], code="def solution(x):\n    return x\n", signature=fsig, reveal=["sample"])).json()
    assert out["results"][0]["status"] == "ok" and out["results"][0]["got"] == 2.0 and isinstance(out["results"][0]["got"], float)
    int_sig = {**ECHO_SIG}
    out = post(make_client(), req([case(1, "sample", inputs=[2], expected=2)], code="def solution(x):\n    return float(x)\n", signature=int_sig, reveal=["sample"])).json()
    assert out["results"][0]["status"] == "wrong"  # 2.0 không phải int
    out = post(make_client(), req([case(1, "sample", inputs=[2], expected=2)], code="def solution(x):\n    return True\n", signature=int_sig)).json()
    assert out["results"][0]["status"] == "wrong"  # bool không phải int


def test_candidate_cannot_fake_a_pass():
    # ứng viên ghi {"value": <đáp án>} vào fd 3 rồi thoát với lỗi: runner báo runtime_error, không bao giờ ok
    over = {"t0": raw("runtime_error", output='{"value": [0, 1]}')}
    out = post(make_client(LocalRunner(overrides=over)), req([case(1, expected=[0, 1])])).json()
    assert out["results"][0]["status"] == "runtime_error" and out["score"] == 0


def test_load_error_becomes_compile_error():
    runner = LocalRunner()
    c = make_client(runner)
    tests = [case(i, g, expected=[0, 1]) for i, g in enumerate(["sample", "basic", "basic", "edge", "large"])]
    out = post(c, req(tests, code="def solution(:\n    pass\n", reveal=["sample"])).json()
    assert isinstance(out["compile_error"], str) and out["compile_error"] and len(out["compile_error"].encode()) <= 2048
    assert [r["status"] for r in out["results"]] == ["runtime_error"] * 5
    assert [r["id"] for r in out["results"]] == [t["id"] for t in tests]
    assert out["score"] == 0
    assert out["groups"]["basic"] == {"passed": 0, "total": 2}
    assert len(runner.function_jobs) == 1 and len(runner.function_jobs[0]["tests"]) == 1  # test đầu là "thăm dò": các test còn lại không chạy
    assert out["results"][0]["expected"] == [0, 1] and "expected" not in out["results"][1]  # reveal vẫn áp dụng
    # thiếu hàm: thông điệp thật chỉ khi test thăm dò thuộc nhóm trong reveal; không thì thông điệp hằng (I1)
    out = post(make_client(), req(tests, code="x = 1\n", reveal=["sample"])).json()
    assert "solution" in out["compile_error"] and "KeyError" in out["compile_error"] and {r["status"] for r in out["results"]} == {"runtime_error"}
    out = post(make_client(), req(tests, code="x = 1\n")).json()
    assert out["compile_error"] == service.COMPILE_ERROR_HIDDEN and "solution" in out["compile_error"]
    # thông điệp dài bị cắt ở 2 KB
    long_msg = LocalRunner(overrides={"t0": {"stderr": "E" * 9000}})
    out = post(make_client(long_msg), req(tests, code="def solution(:\n", reveal=["sample"])).json()
    assert 0 < len(out["compile_error"].encode()) <= 2048 and out["compile_error"].startswith("EEE")
    # chạy thử chỉ có sample → score null dù lỗi biên dịch
    out = post(c, req([case(1, "sample", expected=[0, 1])], code="def solution(:\n")).json()
    assert out["score"] is None and out["compile_error"]
    # code nạp được → không có compile_error và các test còn lại được chạy
    runner2 = LocalRunner()
    out = post(make_client(runner2), req(tests)).json()
    assert out["compile_error"] is None and len(runner2.function_jobs) == 2  # thăm dò 1 test + 4 test còn lại
    assert [len(j["tests"]) for j in runner2.function_jobs] == [1, 4]
    assert [t["id"] for j in runner2.function_jobs for t in j["tests"]] == ["t0", "t1", "t2", "t3", "t4"]


def test_compile_error_reported_by_runner_job():
    def runner(job):
        return {"compile_error": "boom " * 1000, "results": []}

    tests = [case(1, "basic", expected=[0, 1]), case(2, "edge", expected=[0, 1])]
    out = post(make_client(runner), req(tests, reveal=["basic"])).json()
    assert out["compile_error"] and len(out["compile_error"].encode()) <= 2048 and out["compile_error"].startswith("boom")
    out = post(make_client(runner), req(tests)).json()
    assert out["compile_error"] == service.COMPILE_ERROR_HIDDEN
    assert [r["status"] for r in out["results"]] == ["runtime_error", "runtime_error"] and out["score"] == 0


def test_custom_checker_uses_check_job():
    code = "def check(inputs, expected, got):\n    return sorted(got) == sorted(expected) and len(got) == 2\n"
    runner = LocalRunner(overrides={"t3": {"status": "runtime_error", "stderr": "boom"}})
    c = make_client(runner)
    tests = [
        case(0, "basic", expected=[1, 0]),  # custom chấp nhận thứ tự khác
        case(1, "basic", expected=[2, 3]),  # sai
        case(2, "custom", inputs=[[1, 2], 3]),  # không expected → ran, không qua checker
        case(3, "edge", expected=[0, 1]),  # runtime_error → không qua checker
    ]
    out = post(c, req(tests, checker={"type": "custom", "code": code}, reveal=["custom"])).json()
    assert [r["status"] for r in out["results"]] == ["ok", "wrong", "ran", "runtime_error"]
    checks = [j for j in runner.jobs if j.get("mode") == "check"]
    assert len(checks) == 1  # một job cho cả lô
    job = checks[0]
    assert job["language"] == "python" and job["code"] == code and job["function_name"] is None
    assert len(job["tests"]) == 1 and job["result_budget_bytes"] <= 32 * MiB
    assert job["time_limit_ms"] == 10_000 + 50 * 2  # thời gian của checker theo số ca
    cases = json.loads(job["tests"][0]["stdin"])
    assert cases == [
        {"inputs": [[2, 7, 11, 15], 9], "expected": [1, 0], "got": [0, 1]},
        {"inputs": [[2, 7, 11, 15], 9], "expected": [2, 3], "got": [0, 1]},
    ]
    assert out["groups"] == {"basic": {"passed": 1, "total": 2}, "edge": {"passed": 0, "total": 1}}
    # M4: job check hỏng (quá hạn, hết bộ nhớ, lỗi nạp, trả sai hình) là lỗi của judge/gói kho, không phải lỗi của ứng viên → 500 để BE báo judge_error
    for bad in (
        lambda j: {"compile_error": None, "results": [{"id": "x", **raw("timeout")}]},
        lambda j: {"compile_error": None, "results": [{"id": "x", **raw("memory")}]},
        lambda j: {"compile_error": None, "results": [{"id": "x", **raw("ok", output="[true]")}]},
        lambda j: {"compile_error": None, "results": [{"id": "x", **raw("ok", output='[1, true]')}]},
        lambda j: {"compile_error": None, "results": [{"id": "x", **raw("ok", output='"yes"')}]},
        lambda j: {"compile_error": None, "results": [{"id": "x", **raw("load_error", stderr="x")}]},
        lambda j: {"compile_error": "boom", "results": []},
        lambda j: {"compile_error": None, "results": []},
    ):
        r = post(make_client(LocalRunner(check_result=bad)), req(tests[:2], checker={"type": "custom", "code": code}))
        assert r.status_code == 500 and r.json() == {"detail": "judge internal error"}, r.text
    # checker ném ngoại lệ ở từng ca vẫn chỉ là `wrong` cho ca đó
    raising = "def check(inputs, expected, got):\n    if expected == [2, 3]:\n        raise RuntimeError('boom')\n    return True\n"
    out = post(make_client(), req(tests[:2], checker={"type": "custom", "code": raising})).json()
    assert [r["status"] for r in out["results"]] == ["ok", "wrong"]
    # không có test nào cần checker → không gửi job check
    runner = LocalRunner()
    post(make_client(runner), req([case(1, "custom", inputs=[[1, 2], 3])], checker={"type": "custom", "code": code}))
    assert not [j for j in runner.jobs if j.get("mode") == "check"]
    # checker thường không bao giờ dùng job check
    runner = LocalRunner()
    post(make_client(runner), req(tests[:2], checker={"type": "unordered"}))
    assert not [j for j in runner.jobs if j.get("mode") == "check"]


@pytest.mark.parametrize(
    "checker, got_value, expected, status",
    [
        ({"type": "exact"}, [1, 0], [0, 1], "wrong"),
        ({"type": "unordered"}, [1, 0], [0, 1], "ok"),
        ({"type": "unordered"}, [1, 1], [0, 1], "wrong"),
        ({"type": "float", "rel_tol": 1e-3}, 1.0004, 1.0, "ok"),
        ({"type": "float", "rel_tol": 1e-3}, 1.01, 1.0, "wrong"),
    ],
)
def test_checker_types(checker, got_value, expected, status):
    float_case = isinstance(got_value, float)
    sig = {"name": "solution", "params": [{"name": "x", "type": "int"}], "returns": "float" if float_case else "list[int]"}
    code = f"def solution(x):\n    return {got_value!r}\n"
    out = post(make_client(), req([case(1, inputs=[1], expected=expected)], code=code, signature=sig, checker=checker)).json()
    assert out["results"][0]["status"] == status


def test_score_follows_the_formula_not_the_contract_slip():
    # ví dụ 7.1: sample 2/2, basic 5/5, edge 7/8, large 2/3 → 40 + 35*7/8 + 25*2/3 = 87.29 → 87 (hợp đồng ghi 88: sai số học)
    def make(group, n, wrong):
        return [case(len(out) + i, group, inputs=[i], expected=0 if i < wrong else 1) for i in range(n)]

    out: list = []
    for g, n, wrong in (("sample", 2, 0), ("basic", 5, 0), ("edge", 8, 1), ("large", 3, 1)):
        out += make(g, n, wrong)
    code = "def solution(x):\n    return 1\n"
    res = post(make_client(), req(out, code=code, signature=ECHO_SIG)).json()
    assert res["groups"] == {
        "sample": {"passed": 2, "total": 2}, "basic": {"passed": 5, "total": 5},
        "edge": {"passed": 7, "total": 8}, "large": {"passed": 2, "total": 3},
    }  # fmt: skip
    assert res["score"] == 87


# ---------------------------------------------------------------------------------------------------------------- error / stdout


def test_error_and_stdout_are_capped_and_only_when_present():
    over = {
        "t0": {"status": "runtime_error", "stderr": "x" * 6000 + "TAIL", "stdout": "o" * 3000 + "OUT"},
        "t1": {"status": "runtime_error", "stderr": "", "stdout": ""},
        "t2": {"stdout": "printed\n"},  # test ok vẫn có thể có stdout (debug print)
    }
    c = make_client(LocalRunner(overrides=over))
    tests = [case(i, "sample", expected=[0, 1]) for i in range(3)]
    out = post(c, req(tests, reveal=["sample"])).json()
    r0, r1, r2 = out["results"]
    assert r0["error"].endswith("TAIL") and len(r0["error"].encode()) <= 2048
    assert r0["stdout"].endswith("OUT") and len(r0["stdout"].encode()) <= 2048
    assert "error" not in r1 and "stdout" not in r1  # không có thì không thêm khoá
    assert r2["stdout"] == "printed\n" and "error" not in r2
    # bị cắt giữa ký tự nhiều byte vẫn là UTF-8 hợp lệ
    over = {"t0": {"status": "runtime_error", "stderr": "é" * 5000}}
    out = post(make_client(LocalRunner(overrides=over)), req([case(1, "sample", expected=[0, 1])], reveal=["sample"])).json()
    assert len(out["results"][0]["error"].encode()) <= 2048 and "�" not in out["results"][0]["error"]


# ---------------------------------------------------------------------------------------------------------------- lỗi runner


def test_runner_down_returns_503_fast():
    path = os.path.join(tempfile.mkdtemp(), "no-such-runner.sock")
    c = make_client(service.socket_runner(path))
    t0 = time.monotonic()
    r = post(c, req([case(1, expected=[0, 1])]))
    assert r.status_code == 503 and time.monotonic() - t0 < 5
    assert path not in r.text and set(r.json()) == {"detail"}
    t0 = time.monotonic()
    h = c.get("/health")
    assert h.status_code == 503 and h.json() == {"ok": False, "runner": False} and time.monotonic() - t0 < 5
    c2 = make_client(service.socket_runner(path), allow_stdin=True)
    stdin_body = {"language": "python3", "code": "print(1)", "tests": [{"id": "a", "stdin": ""}], "time_limit_ms": 1000, "memory_mb": 64}
    assert post(c2, stdin_body, path="/run_stdin").status_code == 503


def test_runner_not_accepting_returns_503_fast():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "stuck.sock")
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(path)
    srv.listen(0)  # không bao giờ accept: hàng đợi kết nối đầy sau vài lần
    held = []
    try:
        for _ in range(3):
            s = socket.socket(socket.AF_UNIX)
            s.settimeout(1)
            try:
                s.connect(path)
                held.append(s)
            except OSError:
                s.close()
        c = make_client(service.socket_runner(path))
        t0 = time.monotonic()
        r = post(c, req([case(1, expected=[0, 1])]))
        assert r.status_code == 503 and time.monotonic() - t0 < 5
    finally:
        for s in held:
            s.close()
        srv.close()


def test_runner_closes_without_answer_is_503():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "mute.sock")
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(path)
    srv.listen(4)

    def serve():
        for _ in range(2):
            conn, _ = srv.accept()
            conn.recv(1 << 20)
            conn.close()

    threading.Thread(target=serve, daemon=True).start()
    try:
        c = make_client(service.socket_runner(path))
        assert post(c, req([case(1, expected=[0, 1])])).status_code == 503
        assert c.get("/health").status_code == 503
    finally:
        srv.close()


def test_runner_errors_map_to_503_and_500_without_leaking():
    def unavailable(job):
        raise RunnerUnavailable("runner unreachable: secret-path /run/judge/x")

    def rejected(job):
        raise RunnerRejected("runner rejected the job: bad job: tests[0] SECRET")

    def broken(job):
        raise KeyError("SECRET-in-exception")

    body = req([case(1, expected=[0, 1])])
    for fn, status in ((unavailable, 503), (rejected, 500), (broken, 500)):
        r = post(make_client(fn), body)
        assert r.status_code == status, (fn.__name__, r.status_code)
        assert "SECRET" not in r.text and "/run/judge" not in r.text and set(r.json()) == {"detail"}
    # runner trả số kết quả không khớp số test → lỗi nội bộ, không phải kết quả
    short = lambda job: {"compile_error": None, "results": []}  # noqa: E731
    assert post(make_client(short), body).status_code == 500
    # job chấm gặp RunnerUnavailable ở lượt thứ hai (sau thăm dò) vẫn 503
    calls = []

    def second_fails(job):
        calls.append(job)
        if len(calls) == 1:
            return LocalRunner()(job)
        raise RunnerUnavailable("down")

    assert post(make_client(second_fails), req([case(1, expected=[0, 1]), case(2, expected=[0, 1])])).status_code == 503


def test_job_timeout_formula():
    job = {"mode": "function", "tests": [{}] * 10, "time_limit_ms": 1500}
    assert service.job_timeout_s(job) == 10 * (1.5 + 1.0) + 20 + 30
    assert service.job_timeout_s({"mode": "stdin", "tests": [{}], "time_limit_ms": 100}) == pytest.approx(51.1)
    assert service.job_timeout_s({"op": "ping"}) <= 5
    seen = []

    def spy(sock_path, job, timeout_s):
        seen.append((sock_path, timeout_s))
        return {"ok": True}

    run = service.socket_runner("/some/where.sock", send=spy)
    run(job)
    run({"op": "ping"})
    assert seen[0] == ("/some/where.sock", 75.0) and seen[1][1] <= 5


# ---------------------------------------------------------------------------------------------------------------- health / version / đồng thời


def test_health_ok_and_down():
    c = make_client()
    assert c.get("/health").json() == {"ok": True, "runner": True}

    def silent(job):
        return {"nope": 1}  # ping không trả ok

    r = make_client(silent).get("/health")
    assert r.status_code == 503 and r.json() == {"ok": False, "runner": False}

    def down(job):
        raise RunnerUnavailable("x")

    assert make_client(down).get("/health").status_code == 503


def test_version_reads_build_info():
    c = make_client(build_info={"build_id": "abc123def4567890", "python": "3.12.7", "node": "v22.11.0", "gcc": None, "java": None})
    out = c.get("/version").json()
    assert out == {
        "judge_version": JUDGE_VERSION, "build_id": "abc123def4567890",
        "toolchains": {"python": "3.12.7", "node": "v22.11.0"},
    }  # fmt: skip
    out = make_client(build_info={}).get("/version").json()  # không có BUILD.json (chạy ngoài ảnh)
    assert out["judge_version"] == JUDGE_VERSION and out["build_id"] == "dev" and out["toolchains"] == {}


def test_concurrency_semaphore_limits_inflight_runner_calls():
    state = {"now": 0, "max": 0}
    lock = threading.Lock()
    inner = LocalRunner()

    def runner(job):
        if job.get("op") == "ping":
            return inner(job)
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.15)
        try:
            return inner(job)
        finally:
            with lock:
                state["now"] -= 1

    body = req([case(1, expected=[0, 1])])
    app = create_app(runner, KEY, False, concurrency=2)
    with TestClient(app) as c, ThreadPoolExecutor(6) as ex:
        resps = list(ex.map(lambda _: post(c, body), range(6)))
    assert [r.status_code for r in resps] == [200] * 6
    assert state["max"] == 2


def test_health_answers_while_all_slots_are_busy():
    gate = threading.Event()
    started = threading.Event()
    inner = LocalRunner()

    def runner(job):
        if job.get("op") == "ping":
            return inner(job)
        started.set()
        gate.wait(10)
        return inner(job)

    app = create_app(runner, KEY, False, concurrency=1)
    body = req([case(1, expected=[0, 1])])
    with TestClient(app) as c, ThreadPoolExecutor(2) as ex:
        slow = ex.submit(post, c, body)
        assert started.wait(5)
        queued = ex.submit(post, c, body)  # chờ khe, chưa chạm runner
        t0 = time.monotonic()
        assert c.get("/health").json() == {"ok": True, "runner": True}
        assert time.monotonic() - t0 < 2
        assert not queued.done()
        gate.set()
        assert slow.result(10).status_code == 200 and queued.result(10).status_code == 200


def test_unknown_paths_and_docs_are_closed():
    c = make_client()
    for p in ("/docs", "/openapi.json", "/redoc", "/nope"):
        assert c.get(p).status_code == 404, p


# ---------------------------------------------------------------------------------------------------------------- /run_stdin


STDIN_BODY = {
    "language": "python3", "code": "print(int(input()) * 2)",
    "tests": [{"id": "a", "stdin": "1\n"}, {"id": "b", "stdin": "2\n"}],
    "time_limit_ms": 1000, "memory_mb": 256,
}  # fmt: skip


def stdin_ok(job):
    results = []
    for t in job["tests"]:
        results.append({"id": t["id"], **raw("ok", output=f"{int(t['stdin']) * 2}\n", stderr="warn")})
    return {"compile_error": None, "results": results}


def test_run_stdin_404_when_disabled():
    c = make_client(LocalRunner(stdin_result=stdin_ok), allow_stdin=False)
    assert post(c, STDIN_BODY, path="/run_stdin").status_code == 404
    assert post(c, STDIN_BODY, headers={}, path="/run_stdin").status_code == 404  # tắt hẳn: kể cả khi không có khoá


def test_run_stdin_roundtrip_and_job_shape():
    runner = LocalRunner(stdin_result=stdin_ok)
    c = make_client(runner, allow_stdin=True)
    r = post(c, STDIN_BODY, path="/run_stdin")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "judge_version": JUDGE_VERSION, "compile_error": None,
        "results": [
            {"id": "a", "status": "ok", "time_ms": 5, "stdout": "2\n", "stderr": "warn"},
            {"id": "b", "status": "ok", "time_ms": 5, "stdout": "4\n", "stderr": "warn"},
        ],
    }  # fmt: skip
    (job,) = runner.jobs
    assert job["mode"] == "stdin" and job["language"] == "python3" and job["function_name"] is None
    assert job["code"] == STDIN_BODY["code"] and job["time_limit_ms"] == 1000 and job["memory_mb"] == 256
    assert job["result_budget_bytes"] == 64 * MiB
    assert [t["stdin"] for t in job["tests"]] == ["1\n", "2\n"]
    assert post(make_client(runner, allow_stdin=True), STDIN_BODY, headers={}, path="/run_stdin").status_code == 401


def test_run_stdin_status_mapping_and_compile_error():
    def mixed(job):
        rs = [raw("timeout"), raw("memory"), raw("runtime_error", stderr="boom"), raw("output_limit"), raw("ok", output="x")]
        return {"compile_error": None, "results": [{"id": t["id"], **r} for t, r in zip(job["tests"], rs)]}

    body = {**STDIN_BODY, "tests": [{"id": str(i), "stdin": ""} for i in range(5)]}
    out = post(make_client(LocalRunner(stdin_result=mixed), allow_stdin=True), body, path="/run_stdin").json()
    assert [r["status"] for r in out["results"]] == ["timeout", "memory", "runtime_error", "runtime_error", "ok"]
    assert out["results"][2]["stderr"] == "boom" and out["results"][4]["stdout"] == "x"

    def cant_compile(job):
        return {"compile_error": "main.cpp:1: error: boom", "results": []}

    out = post(make_client(LocalRunner(stdin_result=cant_compile), allow_stdin=True), {**STDIN_BODY, "language": "cpp17"}, path="/run_stdin").json()
    assert out["compile_error"] == "main.cpp:1: error: boom"
    assert [(r["id"], r["status"]) for r in out["results"]] == [("a", "runtime_error"), ("b", "runtime_error")]


def test_run_stdin_validation():
    c = make_client(LocalRunner(stdin_result=stdin_ok), allow_stdin=True)

    def bad(**kw):
        r = post(c, {**STDIN_BODY, **kw}, path="/run_stdin")
        assert r.status_code == 422, (kw, r.status_code)
        assert all(set(e) == {"loc", "type"} for e in r.json()["detail"])

    bad(language="python")
    bad(language="java8")
    bad(tests=[])
    bad(tests=[{"id": str(i), "stdin": ""} for i in range(2001)])
    bad(tests=[{"id": "a", "stdin": ""}, {"id": "a", "stdin": ""}])
    bad(tests=[{"id": "a", "stdin": 5}])
    bad(tests=[{"id": "a", "stdin": "\ud800"}])
    bad(time_limit_ms=99)
    bad(time_limit_ms=20001)
    bad(memory_mb=31)
    bad(memory_mb=1025)
    bad(code="x" * (service.MAX_STDIN_CODE_BYTES + 1))
    assert post(c, {**STDIN_BODY, "tests": [{"id": str(i), "stdin": "1\n"} for i in range(2000)]}, path="/run_stdin").status_code == 200


# ---------------------------------------------------------------------------------------------------------------- I1: compile_error không lộ input ẩn

CANARY = 31415926
HIDDEN_INPUTS = [[CANARY, 27182818], 26]


def leaky_runner(job):
    """Ứng viên in `repr(inputs)` ra stderr rồi `os._exit(4)`: runner báo `load_error` kèm stderr đó cho MỌI test mà nó chạy."""
    return {"compile_error": None, "results": [{"id": t["id"], **raw("load_error", stderr="LEAK " + t["stdin"])} for t in job["tests"]]}


def canary_tests():
    return [
        case(0, "basic", inputs=HIDDEN_INPUTS, expected=[0, 1]),  # test ĐẦU là test ẩn
        case(1, "sample", inputs=[[1, 2], 3], expected=[0, 1]),
        case(2, "edge", inputs=HIDDEN_INPUTS, expected=[0, 1]),
    ]


def test_compile_error_never_leaks_hidden_inputs():
    runner = LocalRunner()
    runner.__class__  # noqa: B018  (giữ tên cho thông báo lỗi)
    jobs: list = []

    def spy(job):
        jobs.append(job)
        return leaky_runner(job)

    c = make_client(spy)
    r = post(c, req(canary_tests(), reveal=["sample"]))
    assert r.status_code == 200
    assert str(CANARY) not in r.text, r.text  # tìm trong cả thân phản hồi, không chỉ `compile_error`
    out = r.json()
    assert out["compile_error"].startswith("LEAK") and "[[1, 2], 3]" in out["compile_error"]  # chỉ input của test sample (ứng viên đã thấy)
    assert [r["status"] for r in out["results"]] == ["runtime_error"] * 3
    assert len(jobs) == 1 and [t["id"] for t in jobs[0]["tests"]] == ["t1"]  # thăm dò = test đầu tiên thuộc nhóm trong reveal
    assert str(CANARY) not in json.dumps(jobs[0])  # test ẩn không được chạy tiếp
    # không nhóm nào được reveal: thông điệp hằng, và không có "LEAK" nào trong phản hồi
    jobs.clear()
    r = post(c, req(canary_tests()))
    out = r.json()
    assert out["compile_error"] == service.COMPILE_ERROR_HIDDEN and "LEAK" not in r.text and str(CANARY) not in r.text
    assert len(jobs) == 1 and [t["id"] for t in jobs[0]["tests"]] == ["t0"]  # không có test revealed: thăm dò là test 0
    assert out["score"] == 0


def test_hidden_test_stderr_never_reaches_the_response_after_a_good_probe():
    def selective(job):
        # test sample nạp được; mọi test khác (ẩn) lộ input qua stderr + exit 4
        results = []
        for t in job["tests"]:
            leak = str(CANARY) in t["stdin"]
            results.append({"id": t["id"], **(raw("load_error", stderr="LEAK " + t["stdin"]) if leak else raw("ok", [0, 1]))})
        return {"compile_error": None, "results": results}

    r = post(make_client(selective), req(canary_tests(), reveal=["sample"]))
    out = r.json()
    assert out["compile_error"] is None and str(CANARY) not in r.text and "LEAK" not in r.text
    assert [x["status"] for x in out["results"]] == ["runtime_error", "ok", "runtime_error"]
    assert all("error" not in x for x in out["results"] if x["group"] != "sample")  # nhóm ẩn không có `error`
    # nhóm revealed vẫn thấy stderr của chính nó
    r2 = post(make_client(selective), req(canary_tests(), reveal=["sample", "basic"]))
    assert str(CANARY) in r2.text  # basic được reveal: chính nó được xem lại input của mình (đã reveal)


def test_probe_is_the_first_revealed_test_and_results_keep_their_order():
    runner = LocalRunner()
    tests = [case(0, "basic", expected=[0, 1]), case(1, "edge", expected=[0, 1]), case(2, "sample", expected=[0, 1]), case(3, "custom", inputs=[[1, 2], 3])]
    out = post(make_client(runner), req(tests, reveal=["sample", "custom"])).json()
    assert [t["id"] for t in runner.function_jobs[0]["tests"]] == ["t2"]
    assert [t["id"] for t in runner.function_jobs[1]["tests"]] == ["t0", "t1", "t3"]
    assert [r["id"] for r in out["results"]] == [t["id"] for t in tests]
    assert [r["status"] for r in out["results"]] == ["ok", "ok", "ok", "ran"]


# ---------------------------------------------------------------------------------------------------------------- I2: parse + giới hạn số giá trị


def test_json_values_guard_rejects_with_413_before_parsing(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("body was parsed before the value guard")

    runner = LocalRunner()
    c = make_client(runner, max_json_values=40)
    ok_body = json.dumps(req([case(1, expected=[0, 1])]))
    n = ok_body.count(",") + ok_body.count("[") + ok_body.count("{")
    assert n < 40
    assert post(c, req([case(1, expected=[0, 1])])).status_code == 200
    monkeypatch.setattr(app_module, "parse_json_body", boom)
    flat = req([case(1, inputs=[list(range(60)), 5], expected=[0, 1])])
    r = post(c, flat)
    assert r.status_code == 413 and r.json() == {"detail": "request has too many JSON values"}
    assert len(runner.jobs) == 1  # chỉ lần 200 ở trên
    # đúng bằng giới hạn thì qua (đếm `,` + `[` + `{`)
    monkeypatch.undo()
    exact = req([case(1, inputs=[list(range(20)), 5], expected=[0, 1])])
    body = json.dumps(exact)
    units = body.count(",") + body.count("[") + body.count("{")
    assert post(make_client(max_json_values=units), exact).status_code == 200
    assert post(make_client(max_json_values=units - 1), exact).status_code == 413
    assert MAX_JSON_VALUES == 4_000_000
    # /run_stdin chỉ giới hạn theo byte (dấu phẩy trong `code` / `stdin` là văn bản bình thường)
    c2 = make_client(LocalRunner(stdin_result=stdin_ok), allow_stdin=True, max_json_values=10)
    commas = {**STDIN_BODY, "code": "# " + "," * 100 + "\nprint(1)"}
    assert post(c2, commas, path="/run_stdin").status_code == 200


def test_body_is_parsed_strictly():
    c = make_client()
    good = json.dumps(req([case(1, expected=[0, 1])]))
    assert c.post("/run", content=good, headers=HDR).status_code == 200
    for label, bad in (
        ("NaN", good.replace("[2, 7, 11, 15]", "[NaN, 1]")),
        ("Infinity", good.replace("[2, 7, 11, 15]", "[Infinity, 1]")),
        ("-Infinity", good.replace("[2, 7, 11, 15]", "[-Infinity, 1]")),
        ("lone high surrogate", good.replace("def solution", "\\ud800 def solution")),
        ("lone low surrogate", good.replace("def solution", "\\udc00 def solution")),
        ("trailing garbage", good + " x"),
        ("5000-digit int", good.replace("[2, 7, 11, 15]", "[" + "9" * 5000 + "]")),
        ("not an object", "[1, 2]"),
        ("empty", ""),
    ):
        r = c.post("/run", content=bad.encode(), headers=HDR)
        assert r.status_code == 422, (label, r.status_code)
        assert all(set(e) == {"loc", "type"} for e in r.json()["detail"]), label
    # surrogate lẻ bằng byte thô (CESU-8 ED A0 80) và UTF-8 hỏng: không lọt qua `surrogatepass` của json.loads(bytes)
    for raw_bad in (good.encode().replace(b"def solution", b"\xed\xa0\x80 def solution"), b'{"a": "\xff\xfe"}'):
        assert c.post("/run", content=raw_bad, headers=HDR).status_code == 422
    # cặp surrogate hợp lệ (emoji) và `\\ud800` là văn bản (dấu gạch chéo đã escape) thì qua
    pair = good.replace("def solution", "# \\ud83d\\ude00 \\\\ud800\\ndef solution")
    assert c.post("/run", content=pair.encode(), headers=HDR).status_code == 200


def peak_delta_mib(script: str) -> "tuple[str, float]":
    """Chạy `script` trong tiến trình con; nó in dòng cuối `<kết quả> <MiB tăng của đỉnh RSS>`."""
    import subprocess
    import sys

    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=300, cwd=os.getcwd())
    assert out.returncode == 0, out.stderr[-1500:]
    what, mib = out.stdout.split()[-2:]
    return what, float(mib)


EDGE_LIST_SCRIPT = r"""
import json, os, sys
sys.path.insert(0, ".")
from fastapi.testclient import TestClient
from judge.api.app import create_app

n_edges = 1_300_000  # [1234,5678], x 1,3 triệu ≈ 15,6 MiB, ≈ 3,9 triệu giá trị JSON: sát trần 16 MiB của prod
body = (b'{"language": "python", "code": "def solution(edges, t):\\n    return [0, 1]\\n", "signature": {"name": "solution", "params": '
        b'[{"name": "edges", "type": "list[list[int]]"}, {"name": "t", "type": "int"}], "returns": "list[int]"}, "time_limit_ms": 1500, '
        b'"memory_mb": 256, "tests": [{"id": "basic/1", "group": "basic", "inputs": [[' + b"[1234,5678]," * n_edges + b"[7,8]], 5], "
        b'"expected": [0, 1]}]}')
assert len(body) < 16 * 2**20, len(body)

def runner(job):
    return {"compile_error": None, "results": [{"id": t["id"], "status": "ok", "time_ms": 1, "max_rss_kb": 1, "exit_code": 0, "signal": None,
            "output": '{"value": [0, 1]}', "stdout": "", "stderr": ""} for t in job["tests"]]}

def rss_mib():
    for line in open("/proc/self/status"):
        if line.startswith("VmRSS"):
            return int(line.split()[1]) / 1024

def hwm_mib():
    for line in open("/proc/self/status"):
        if line.startswith("VmHWM"):
            return int(line.split()[1]) / 1024

app = create_app(runner, "k" * 16, False, max_body_bytes=16 * 2**20)
client = TestClient(app)
client.get("/health")
open("/proc/self/clear_refs", "w").write("5")  # đặt lại đỉnh RSS: chỉ đo từ lúc gửi body
base = rss_mib()
r = client.post("/run", content=body, headers={"X-Service-Key": "k" * 16, "Content-Type": "application/json"})
print(r.status_code, round(hwm_mib() - base))
"""


def test_edge_list_body_at_the_cap_stays_within_the_memory_budget():
    # I2: `model_validate_json` giữ ~75 lần cỡ body cho list[list[int]] (6 MiB → +448 MiB toàn đường /run; ở trần 16 MiB prod 768m bị giết).
    # Đường mới (json.loads + model_validate + thả bản đã parse trước khi chờ runner) phải giữ đỉnh dưới 400 MiB cho body 15,6 MiB
    # (đo ~215 MiB gồm cả bản sao của TestClient); đường cũ vượt xa mức này.
    status, mib = peak_delta_mib(EDGE_LIST_SCRIPT)
    assert status == "200", status
    assert mib < 400, f"peak RSS grew {mib} MiB"


# ---------------------------------------------------------------------------------------------------------------- M5, M7, M8


def test_stdin_json_keeps_non_ascii_unescaped_and_oversize_frame_is_413():
    runner = LocalRunner()
    sig = {"name": "solution", "params": [{"name": "s", "type": "string"}], "returns": "string"}
    code = "def solution(s):\n    return s\n"
    c = make_client(runner)
    assert post(c, req([case(1, inputs=["xin chào ✓ 😀"], expected="xin chào ✓ 😀")], code=code, signature=sig)).status_code == 200
    stdin = runner.function_jobs[0]["tests"][0]["stdin"]
    assert "xin chào ✓ 😀" in stdin and "\\u" not in stdin  # không phình 6-12 lần vì \uXXXX
    assert json.loads(stdin) == {"inputs": ["xin chào ✓ 😀"]}

    def too_big(sock_path, job, timeout_s):
        raise ValueError("job of 999999999 bytes exceeds the 134217728 byte limit")

    c = make_client(service.socket_runner("/x.sock", send=too_big))
    r = post(c, req([case(1, expected=[0, 1])]))
    assert r.status_code == 413 and r.json() == {"detail": "request too large for the runner"}
    stdin_body = {**STDIN_BODY}
    assert post(make_client(service.socket_runner("/x.sock", send=too_big), allow_stdin=True), stdin_body, path="/run_stdin").status_code == 413


def test_groups_count_only_tests_that_had_expected():
    # M7: test `custom` không có expected mà trả sai kiểu bị `wrong`, nhưng không được tạo mục `custom` trong `groups`
    over = {"t0": raw(output='{"value": 3.0}')}
    out = post(make_client(LocalRunner(overrides=over)), req([case(1, "custom", inputs=[[1, 2], 3]), case(2, "basic", expected=[0, 1])])).json()
    assert out["results"][0]["status"] == "wrong"
    assert out["groups"] == {"basic": {"passed": 1, "total": 1}} and out["score"] == 100
    # custom có expected thì vẫn được đếm trong `groups` (nhưng không tính điểm)
    out = post(make_client(), req([case(1, "custom", inputs=[[2, 7, 11, 15], 9], expected=[0, 1]), case(2, "basic", expected=[0, 1])])).json()
    assert out["groups"] == {"custom": {"passed": 1, "total": 1}, "basic": {"passed": 1, "total": 1}} and out["score"] == 100


def test_check_time_limit_scales_with_cases():
    assert service.check_time_limit_ms(1) == 10_050
    assert service.check_time_limit_ms(300) == 25_000
    assert service.check_time_limit_ms(10**6) == 60_000
