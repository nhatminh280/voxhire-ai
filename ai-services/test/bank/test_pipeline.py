"""`pipeline.verify` (bước 1 → fairness, ghi report.json / manifest / test) và lệnh `verify` của CLI. Judge là FakeJudge."""
import hashlib
import json
import re

import pytest

from bank import cli
from bank.schema import Report, TestEntry
from bank.verify import pipeline
from bank.verify.steps import VerifyConfig

from .fake_judge import HAS_NODE
from .test_steps_2_6 import KADANE, add_wrong, python_only, slow_corpus
from .toy import MULTI_ID, TOY_ID, copy_multi, make_ctx, make_judge, put_test

needs_node = pytest.mark.skipif(not HAS_NODE, reason="node is not installed (JavaScript fake)")


def config(**kw) -> VerifyConfig:
    base = dict(retry_delays_s=(), stress_small=300, stress_large=6, min_wrong=5)
    base.update(kw)
    return VerifyConfig(**base)


def judge_for(env):
    """FakeJudge đã đăng ký nhãn của gói (và mô phỏng `correct/003` chậm: nó O(n³), chạy thật trên n = 2000 mất hàng chục giây)."""
    judge = make_judge()
    ctx = make_ctx(env, judge)
    if env.pid == TOY_ID:
        slow_corpus(ctx)
    return judge


def read_report(env) -> dict:
    return json.loads((env.dir / "report.json").read_text(encoding="utf-8"))


def sha_file(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("js", [False, pytest.param(True, marks=needs_node)])
def test_verify_writes_report_and_manifest(toy_env, js):
    if not js:
        python_only(toy_env)
    judge = judge_for(toy_env)
    report = pipeline.verify(toy_env.dir, judge, toy_env.data_dir, config(stored_max_bytes=10_000))
    assert report.status == "pass" and report.fail_reasons == [], report.fail_reasons
    assert report.languages == (["python", "javascript"] if js else ["python"])
    on_disk = read_report(toy_env)
    assert Report.model_validate(on_disk).status == "pass" and on_disk["status"] == "pass" and on_disk["fail_reasons"] == []
    for key in ("step1", "step3", "timing", "capacity", "stress", "kill", "false_reject", "fairness"):
        assert key in on_disk, key
    assert on_disk["problem_id"] == TOY_ID and on_disk["version"] == 1
    assert on_disk["judge"] == {"version": "1.0.0", "build_id": "fake-judge"}
    assert on_disk["dataset"]["revision"] == "802411c3010cb00d1b05bad57ca77365a3c699d6" and on_disk["dataset"]["license"] == "cc-by-4.0" and on_disk["dataset"]["split"] == "valid"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", on_disk["verified_at"])
    assert on_disk["judge_calls"] == {"run": len(judge.calls_to("/run")), "run_stdin": len(judge.calls_to("/run_stdin")), "total": len(judge.calls)}
    assert on_disk["judge_calls"]["run"] > 0 and on_disk["judge_calls"]["run_stdin"] > 0 and on_disk["wall_seconds"] >= 0
    assert list(on_disk["steps"]) == ["load", "step1", "corpus", "step3", "capacity", "timing", "step24", "step5", "capacity_final", "step6", "fairness"]
    assert all(set(v) == {"seconds", "judge_calls"} for v in on_disk["steps"].values()) and sum(v["judge_calls"] for v in on_disk["steps"].values()) == on_disk["judge_calls"]["total"]
    assert on_disk["tests"] == {"sample": 3, "basic": 10, "edge": 12, "large": 5} and on_disk["targeted"] == 0
    assert on_disk["kill"]["kill_rate"] == 1.0 and on_disk["kill"]["equivalent"] == ["solutions/incorrect/002.py"]
    assert on_disk["false_reject"]["slow_only"] == ["solutions/correct/003.py"] and on_disk["fairness"]["requests"] == 1

    manifest = json.loads((toy_env.dir / "tests" / "manifest.json").read_text(encoding="utf-8"))
    entries = [TestEntry.model_validate(e) for e in manifest["tests"]]
    assert manifest["problem_id"] == TOY_ID and len(entries) == 30 and len({e.id for e in entries}) == 30
    built = toy_env.data_dir / "built" / TOY_ID / "tests"
    for e in entries:
        group, name = e.id.split("/")
        assert e.group == group and re.fullmatch(r"[0-9a-f]{64}", e.sha256) and e.covers
        file = built / group / f"{name}.json"  # MỌI test nằm ở built/
        assert sha_file(file) == e.sha256 and file.stat().st_size == e.bytes  # sha256 của file == sha256 trong manifest (JSON chuẩn tắc)
        body = json.loads(file.read_text(encoding="utf-8"))
        assert set(body) == {"inputs", "expected"} and file.read_text(encoding="utf-8") == json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        stored = toy_env.dir / "tests" / group / f"{name}.json"
        assert e.stored == (e.origin != "generator" or e.bytes <= 10_000) and stored.is_file() == e.stored
        if stored.is_file():
            assert stored.read_bytes() == file.read_bytes()
    big = [e for e in entries if e.bytes > 10_000]  # test lớn do generator sinh KHÔNG nằm trong repo
    assert {e.id for e in big} == {f"large/00{i}" for i in (1, 2, 3, 4)} and not any(e.stored for e in big)
    assert not any((toy_env.dir / "tests" / "large" / f"00{i}.json").exists() for i in (1, 2, 3, 4)) and (toy_env.dir / "tests" / "large" / "005.json").is_file()
    assert {e.origin for e in entries if e.group == "sample"} == {"example"} and all(e.stored for e in entries if e.origin == "example")
    assert len(list((toy_env.data_dir / "built" / TOY_ID / "tests").rglob("*.json"))) == 30


def test_verify_the_same_run_twice_gives_the_same_tests(toy_env):
    python_only(toy_env)
    judge = judge_for(toy_env)
    pipeline.verify(toy_env.dir, judge, toy_env.data_dir, config())
    first = (toy_env.dir / "tests" / "manifest.json").read_text(encoding="utf-8")
    pipeline.verify(toy_env.dir, judge, toy_env.data_dir, config())
    assert (toy_env.dir / "tests" / "manifest.json").read_text(encoding="utf-8") == first


def test_verify_removes_stale_stored_tests_of_a_previous_run(toy_env):
    python_only(toy_env)
    (toy_env.dir / "tests" / "basic").mkdir(parents=True)
    (toy_env.dir / "tests" / "large").mkdir(parents=True)
    (toy_env.dir / "tests" / "basic" / "099.json").write_text("{}", encoding="utf-8")
    (toy_env.dir / "tests" / "large" / "001.json").write_text("{}", encoding="utf-8")
    (toy_env.dir / "tests" / "edge").mkdir()
    (toy_env.dir / "tests" / "edge" / "notes.txt").write_text("keep", encoding="utf-8")  # không phải test
    stale_built = toy_env.data_dir / "built" / TOY_ID / "tests" / "basic"
    stale_built.mkdir(parents=True)
    (stale_built / "099.json").write_text("{}", encoding="utf-8")
    report = pipeline.verify(toy_env.dir, judge_for(toy_env), toy_env.data_dir, config(stored_max_bytes=10_000))
    assert report.status == "pass"
    assert not (toy_env.dir / "tests" / "basic" / "099.json").exists() and not (stale_built / "099.json").exists()
    assert not (toy_env.dir / "tests" / "large" / "001.json").exists()  # ghi lại: lần này large/001 (22 KB) không được lưu
    assert (toy_env.dir / "tests" / "edge" / "notes.txt").read_text(encoding="utf-8") == "keep"


def test_targeted_tests_are_always_stored_even_when_large(toy_env):
    python_only(toy_env)
    add_wrong(toy_env, "big_only.py", "# kind: overflow\n" + KADANE.format(tail="    if 1500 < len(a) < 2000:\n        best -= 1\n"))
    report = pipeline.verify(toy_env.dir, judge_for(toy_env), toy_env.data_dir, config(stored_max_bytes=10_000))
    assert report.status == "pass" and report.targeted >= 1 and report.kill.rounds == 1
    manifest = json.loads((toy_env.dir / "tests" / "manifest.json").read_text(encoding="utf-8"))
    targeted = [TestEntry.model_validate(e) for e in manifest["tests"] if e["origin"] == "targeted"]
    assert targeted and all(e.bytes > 10_000 and e.stored and e.covers == "targeted:wrong/big_only.py" for e in targeted)  # test lớn nhưng không do generator sinh → luôn commit
    assert all((toy_env.dir / "tests" / "edge" / f"{e.id.split('/')[1]}.json").is_file() for e in targeted)
    assert report.false_reject.slow_only == ["solutions/correct/003.py"] and report.false_reject.false_reject == []  # timeout ở test có mục tiêu cỡ large vẫn là "chậm"
    assert len(manifest["tests"]) == 30 + len(targeted) and report.tests["edge"] == 12 + len(targeted)


def test_failure_in_step3_writes_what_is_known_and_clears_stale_tests(toy_env):
    python_only(toy_env)
    (toy_env.dir / "tests" / "basic").mkdir(parents=True)
    (toy_env.dir / "tests" / "basic" / "001.json").write_text("{}", encoding="utf-8")
    (toy_env.dir / "tests" / "manifest.json").write_text("{}", encoding="utf-8")
    gen = toy_env.dir / "gen" / "generator.py"
    gen.write_text(gen.read_text(encoding="utf-8").replace("for _ in range(10)]", "for _ in range(3)]"), encoding="utf-8")  # basic chỉ còn 3 test
    report = pipeline.verify(toy_env.dir, judge_for(toy_env), toy_env.data_dir, config())
    assert report.status == "fail" and len(report.fail_reasons) == 1 and report.fail_reasons[0].startswith("step3: group basic has 3 tests, needs at least 5")
    on_disk = read_report(toy_env)
    assert on_disk["status"] == "fail" and on_disk["step1"]["ref_a_cases"] == 25 and "step3" not in on_disk and "kill" not in on_disk
    assert on_disk["languages"] == ["python"] and on_disk["judge"]["version"] == "1.0.0" and "tests" not in on_disk
    assert not (toy_env.dir / "tests" / "manifest.json").exists() and not (toy_env.dir / "tests" / "basic" / "001.json").exists()  # không để test cũ mâu thuẫn với báo cáo


def test_failure_in_step5_keeps_the_kill_block_and_the_tests(toy_env):
    python_only(toy_env)
    add_wrong(toy_env, "rare.py", "# kind: misread\n" + KADANE.format(tail="    if len(a) == 6 and a[0] == a[5]:\n        best += 1\n"))
    report = pipeline.verify(toy_env.dir, judge_for(toy_env), toy_env.data_dir, config(stress_small=600, max_rounds=0))
    assert report.status == "fail" and report.fail_reasons[0].startswith("step5: kill rate 93.3% (14/15) is below 95% after 0 targeted rounds")
    on_disk = read_report(toy_env)
    assert on_disk["kill"]["survivors"] == ["wrong/rare.py"] and on_disk["stress"]["stress_small"] == 600 and "false_reject" not in on_disk and "fairness" not in on_disk
    manifest = json.loads((toy_env.dir / "tests" / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["tests"]) == 30 and (toy_env.data_dir / "built" / TOY_ID / "tests" / "large" / "001.json").is_file()
    assert on_disk["steps"]["step5"]["judge_calls"] > 0 and "step6" not in on_disk["steps"]


def test_capacity_gate_fails_right_after_step3(toy_env):
    python_only(toy_env)
    judge = judge_for(toy_env)
    report = pipeline.verify(toy_env.dir, judge, toy_env.data_dir, config(exam_max_body_bytes=100_000))
    assert report.status == "fail" and report.fail_reasons[0].startswith("capacity: test large quá lớn cho judge")
    on_disk = read_report(toy_env)
    assert on_disk["capacity"]["body_bytes"] > 100_000 and "timing" not in on_disk and "stress" not in on_disk  # chưa tốn lượt gọi cho stress / kill


def test_corpus_gate_fails_when_source_correct_solutions_disagree_with_the_original_output(tmp_path):
    env = copy_multi(tmp_path)
    # test gốc có hai chỉ số lớn nhất bằng nhau mà output gốc chỉ ghi chỉ số đầu: 5 lời giải đúng (trả chỉ số cuối) trượt "wrong_answer" → nghi sai nhãn
    put_test(env, "private", "003", "1\n4\n5 9 9 1\n", "1\n")
    report = pipeline.verify(env.dir, judge_for(env), env.data_dir, config(min_wrong=5))
    assert report.status == "fail" and report.fail_reasons[0].startswith("corpus: kho lời giải đúng nghi sai nhãn hoặc adapter/checker sai: 5 of 7")
    assert read_report(env)["step1"]["source_correct_bad_reasons"] == {"wrong_answer": 5} and "step3" not in read_report(env)


def test_strict_checker_on_multi_answer_problem_fails_step6(tmp_path):
    env = copy_multi(tmp_path)
    report = pipeline.verify(env.dir, judge_for(env), env.data_dir, config())  # checker `exact` trong problem.json
    assert report.status == "fail" and len(report.fail_reasons) == 1
    assert report.fail_reasons[0].startswith("step6: only 2 usable correct solutions after dropping 0 slow_only and 5 truly_wrong from 7 (need at least 5)")
    fr = read_report(env)["false_reject"]
    assert [t["id"] for t in fr["truly_wrong"]] == [f"solutions/correct/00{i}.py" for i in range(2, 7)] and {t["rule"] for t in fr["truly_wrong"]} == {"brute"}
    assert fr["passed"] == ["solutions/correct/000.py", "solutions/correct/001.py"] and fr["false_reject"] == [] and "fairness" not in read_report(env)
    assert read_report(env)["kill"]["kill_rate"] == 1.0  # đến được bước 6: các bước trước đạt

    # đổi `custom` (checker.py: a[got] == max(a)) → mọi lời giải đúng đều đạt
    meta = json.loads((env.dir / "problem.json").read_text(encoding="utf-8"))
    meta["checker"] = {"type": "custom"}
    (env.dir / "problem.json").write_text(json.dumps(meta), encoding="utf-8")
    report = pipeline.verify(env.dir, judge_for(env), env.data_dir, config())
    assert report.status == "pass", report.fail_reasons
    assert report.false_reject.evaluated == 7 and len(report.false_reject.passed) == 7 and report.false_reject.truly_wrong == []
    assert report.kill.equivalent == ["solutions/incorrect/003.py"] and report.kill.kill_rate == 1.0 and report.problem_id == MULTI_ID
    assert [(i.id, i.score) for i in report.fairness.items] == [("refs/ref_a.py", 100)]  # gói này không có variant/solution_check.py


def test_judge_unreachable_for_version_is_a_failed_report_not_a_crash(toy_env):
    from judge.client import JudgeUnavailable

    python_only(toy_env)
    judge = judge_for(toy_env)
    judge.version = lambda: (_ for _ in ()).throw(JudgeUnavailable(None, "ConnectError"))
    report = pipeline.verify(toy_env.dir, judge, toy_env.data_dir, config())
    assert report.status == "fail" and report.fail_reasons == ["judge: GET /version failed (HTTP no answer)"] and report.judge is None


def test_a_broken_package_is_a_failed_report(toy_env):
    (toy_env.dir / "adapter.py").unlink()
    report = pipeline.verify(toy_env.dir, make_judge(), toy_env.data_dir, config())
    assert report.status == "fail" and report.fail_reasons == ["load: package: adapter.py: file not found"] and report.problem_id is None
    assert read_report(toy_env)["status"] == "fail"


def test_canonical_digest_is_independent_of_key_order():
    a = pipeline.digest_of([[1, 2]], {"b": 1, "a": 2})
    assert a == pipeline.digest_of([[1, 2]], {"a": 2, "b": 1}) and a[1] == len(pipeline.canonical_json([[1, 2]], {"a": 2, "b": 1}).encode())
    assert pipeline.canonical_json([["é"]], 1) == '{"expected":1,"inputs":[["é"]]}'
    assert pipeline.digest_of([[1]], 1)[0] != pipeline.digest_of([[1]], 2)[0]


# ---------------------------------------------------------------------------------------------------------------- CLI

class _FakeClient:
    """Thay `JudgeClient`: một FakeJudge đã đăng ký nhãn, dùng được như context manager."""

    judge = None
    seen: dict = {}

    def __init__(self, url, key):
        type(self).seen = {"url": url, "key": key}

    def __enter__(self):
        return type(self).judge

    def __exit__(self, *exc):
        return None


@pytest.fixture
def cli_env(toy_env, tmp_path, monkeypatch):
    import judge.client

    python_only(toy_env)
    key = tmp_path / "env.judge"
    key.write_text("JUDGE_KEY=super-secret-key\n", encoding="utf-8")
    _FakeClient.judge = judge_for(toy_env)
    monkeypatch.setattr(judge.client, "JudgeClient", _FakeClient)
    real = pipeline.verify
    monkeypatch.setattr(pipeline, "verify", lambda d, j, data: real(d, j, data, config()))  # CLI dùng ngưỡng đúng spec; test thu nhỏ cho nhanh

    def run(*extra, problem="p-9001"):
        return cli.main(["--problems-root", str(toy_env.problems_root), "--data-dir", str(toy_env.data_dir), "--judge-key-file", str(key), "--judge-url", "http://judge.invalid:1", *extra, "verify", problem])

    return toy_env, run


def test_cli_verify_exits_0_on_pass_and_prints_only_counts(cli_env, capsys):
    env, run = cli_env
    assert run() == 0
    out = capsys.readouterr()
    assert "p-9001: pass" in out.out.splitlines()[-1] and out.err == ""
    assert _FakeClient.seen == {"url": "http://judge.invalid:1", "key": "super-secret-key"}
    assert "kill rate 100.0%" in out.out and "tests sample=3 basic=10 edge=12 large=5 (targeted 0)" in out.out and "judge calls run=" in out.out
    assert "super-secret-key" not in out.out + out.err and "def solution" not in out.out and "[[" not in out.out  # không có code, input, khoá
    assert read_report(env)["status"] == "pass"


def test_cli_verify_exits_1_on_fail_and_names_the_reason(cli_env, capsys):
    env, run = cli_env
    (env.dir / "wrong" / "slow.py").unlink()
    assert run() == 1
    last = capsys.readouterr().out.splitlines()[-1]
    assert last.startswith("p-9001: fail - step5: ") and "no correct-but-slow python solution" in last


def test_cli_verify_accepts_the_directory_name_and_rejects_unknown_problems(cli_env, capsys):
    env, run = cli_env
    assert run(problem="toy") == 0
    capsys.readouterr()
    assert run(problem="p-0042") == 1
    err = capsys.readouterr().err
    assert err.startswith("error: no problem 'p-0042'")


def test_cli_verify_never_prints_the_key_when_the_key_file_is_unreadable(cli_env, capsys, tmp_path):
    env, run = cli_env
    code = cli.main(["--problems-root", str(env.problems_root), "--data-dir", str(env.data_dir), "--judge-key-file", str(tmp_path / "missing"), "verify", "p-9001"])
    assert code == 1 and "cannot read the judge key file" in capsys.readouterr().err
