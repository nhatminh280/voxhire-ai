"""`pipeline.verify` (bước 1 → fairness, ghi report.json / manifest / test) và lệnh `verify` của CLI. Judge là FakeJudge."""
import hashlib
import json
import random
import re

import pytest

from bank import cli
from bank.package import load_problem
from bank.schema import Report, TestEntry
from bank.verify import pipeline
from bank.verify.steps import EnvFailure, VerifyConfig

from .fake_judge import HAS_NODE
from .test_steps_2_6 import KADANE, add_wrong, orig_killer, python_only, slow_corpus
from .toy import MULTI_ID, TOY_ID, copy_multi, make_ctx, make_judge, put_test, relock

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


def snapshot(*roots) -> dict:
    """Mọi file dưới các thư mục (đường dẫn tuyệt đối → byte): để chứng minh một lần chạy KHÔNG đụng vào đâu."""
    return {str(p): p.read_bytes() for root in roots if root.exists() for p in sorted(root.rglob("*")) if p.is_file()}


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
    assert list(on_disk["steps"]) == ["load", "exclusions", "step1", "corpus", "step3", "capacity", "timing", "step24", "step5", "capacity_final", "step6", "fairness"]
    assert all(set(v) == {"seconds", "judge_calls"} for v in on_disk["steps"].values()) and sum(v["judge_calls"] for v in on_disk["steps"].values()) == on_disk["judge_calls"]["total"]
    pf = on_disk["package_files"]  # M7: sha256 của mọi file của gói đã được kiểm định
    for rel in ("adapter.py", "source.lock.json", "refs/ref_a.py", "refs/brute.py", "gen/generator.py", "gen/validator.py", "wrong/slow.py", "variant/solution_check.py"):
        assert pf[rel] == sha_file(toy_env.dir / rel), rel
    meta = json.loads((toy_env.dir / "problem.json").read_text(encoding="utf-8"))
    meta.pop("approved")  # người duyệt ghi `approved` sau khi kiểm định: không tính vào hash của problem.json
    assert pf["problem.json"] == hashlib.sha256(json.dumps(meta, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    assert sorted(k for k in pf if k.startswith("wrong/")) == sorted(f"wrong/{p.name}" for p in (toy_env.dir / "wrong").iterdir()) and "report.json" not in pf and not any(k.startswith("tests/") for k in pf)
    assert not list(toy_env.dir.rglob("*.tmp*")) and not list(toy_env.data_dir.rglob("*.tmp*"))  # M3: không sót file tạm
    assert on_disk["tests"] == {"sample": 3, "basic": 10, "edge": 12, "large": 5} and on_disk["targeted"] == 0
    assert on_disk["kill"]["kill_rate"] == 1.0 and on_disk["kill"]["equivalent"] == ["solutions/incorrect/002.py"]
    assert on_disk["false_reject"]["slow_only"] == ["solutions/correct/003.py"] and on_disk["fairness"]["requests"] == 1

    manifest = json.loads((toy_env.dir / "tests" / "manifest.json").read_text(encoding="utf-8"))
    assert on_disk["tests_digest"] == pipeline.manifest_digest(manifest)  # M3: báo cáo ghim manifest (và qua nó hash của từng test)
    entries = [TestEntry.model_validate(e) for e in manifest["tests"]]
    assert manifest["problem_id"] == TOY_ID and len(entries) == 30 and len({e.id for e in entries}) == 30 and all(e.regen is None for e in entries)
    built = toy_env.data_dir / "built" / TOY_ID / "tests"
    for e in entries:
        group, name = e.id.split("/")
        assert e.group == group and re.fullmatch(r"[0-9a-f]{64}", e.sha256) and e.covers
        body_inputs = json.loads((built / group / f"{name}.json").read_text(encoding="utf-8"))["inputs"]
        assert e.inputs_sha256 == hashlib.sha256(json.dumps(body_inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest() != e.sha256  # Task 8: build kiểm input sinh lại bằng hash riêng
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


def test_verify_without_kill_measurement_still_checks_slow(toy_env):
    python_only(toy_env)
    report = pipeline.verify(toy_env.dir, judge_for(toy_env), toy_env.data_dir, config(stored_max_bytes=10_000, measure_kill=False))
    assert report.status == "pass", report.fail_reasons
    on_disk = read_report(toy_env)
    assert "kill" not in on_disk and on_disk["slow_check"]["slow"][0]["died_in_large"] is True
    assert "step5" in on_disk["steps"] and report.targeted == 0
    for key in ("false_reject", "fairness"):
        assert key in on_disk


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


def test_targeted_tests_follow_the_regen_and_stored_rules(toy_env):
    """I6: test có mục tiêu sinh từ luồng stress có `regen` và theo quy tắc lưu theo cỡ như test của generator; test sinh từ ca gốc không sinh lại được nên LUÔN được lưu."""
    python_only(toy_env)
    add_wrong(toy_env, "big_only.py", "# kind: overflow\n" + KADANE.format(tail="    if 1500 < len(a) < 2000:\n        best -= 1\n"))  # chỉ stress lớn chạm
    add_wrong(toy_env, "rare.py", "# kind: misread\n" + KADANE.format(tail="    if len(a) == 6 and a[0] == a[5]:\n        best += 1\n"))  # chỉ stress nhỏ chạm
    orig_killer(toy_env)  # chỉ một ca gốc chạm
    report = pipeline.verify(toy_env.dir, judge_for(toy_env), toy_env.data_dir, config(stress_small=600, stored_max_bytes=10))
    assert report.status == "pass", report.fail_reasons
    assert report.kill.rounds == 1 and report.kill.kill_rate == 1.0 and report.kill.equivalent == ["solutions/incorrect/002.py"] and report.kill.denominator == 17
    manifest = json.loads((toy_env.dir / "tests" / "manifest.json").read_text(encoding="utf-8"))
    targeted = [TestEntry.model_validate(e) for e in manifest["tests"] if e["origin"] == "targeted"]
    assert len(targeted) == report.targeted and {e.covers.split(":")[1] for e in targeted} == {"wrong/big_only.py", "wrong/rare.py", "orig"}
    gen = load_problem(toy_env.dir).generator
    rng = random.Random(f"{TOY_ID}:stress-small")
    streams = {"stress-small": [gen.stress_small(rng) for _ in range(600)]}
    rng = random.Random(f"{TOY_ID}:stress-large")
    streams["stress-large"] = [gen.stress_large(rng) for _ in range(6)]
    for e in targeted:
        body = json.loads((toy_env.data_dir / "built" / TOY_ID / "tests" / e.id.split("/")[0] / f"{e.id.split('/')[1]}.json").read_text(encoding="utf-8"))
        stored = toy_env.dir / "tests" / e.id.split("/")[0] / f"{e.id.split('/')[1]}.json"
        if e.covers.startswith("targeted:orig:"):
            assert e.regen is None and e.stored and stored.is_file() and e.group == "edge"  # không sinh lại được → luôn lưu (dù > stored_max_bytes)
        else:
            assert e.regen is not None and body["inputs"] == streams[e.regen.stream][e.regen.index]  # sinh lại đúng từ luồng seed
            assert e.group == ("large" if e.regen.stream == "stress-large" else "edge") and e.bytes > 10 and not e.stored and not stored.exists()  # lưu theo cỡ như test của generator
    assert report.false_reject.slow_only == ["solutions/correct/003.py"] and report.false_reject.false_reject == []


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
    assert "tests_digest" not in on_disk  # không có manifest thì không có gì để ghim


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


def add_unsafe_integer_test(env, group_line: str = '{"inputs": [[BIG] * 50], "covers": "max values (sum overflows int32)"},') -> None:
    """Thêm vào nhóm edge của bài đồ chơi một test có số nguyên 2**60 (JavaScript không biểu diễn đúng; judge từ chối 422 `unsafe_integer`) và nới validator cho phép nó."""
    gen, val = env.dir / "gen" / "generator.py", env.dir / "gen" / "validator.py"
    text = gen.read_text(encoding="utf-8")
    assert group_line in text
    gen.write_text(text.replace(group_line, group_line + '\n            {"inputs": [[2**60, -5, 3]], "covers": "beyond 2^53 (unsafe for JavaScript)"},'), encoding="utf-8")
    val.write_text(val.read_text(encoding="utf-8").replace("MAX_V = 10**9", "MAX_V = 2**62"), encoding="utf-8")


@needs_node
def test_js_unsafe_integer_in_a_non_large_test_drops_javascript_not_the_problem(toy_env):
    # M3: số nguyên ngoài ±(2**53 − 1) ở test KHÔNG phải large khiến mọi lần chạy JS bị 422; trước đây slow.js ở bước 5 ném StepFailed làm hỏng cả bài
    add_unsafe_integer_test(toy_env)
    judge = judge_for(toy_env)
    report = pipeline.verify(toy_env.dir, judge, toy_env.data_dir, config(stored_max_bytes=10_000))
    assert report.status == "pass", report.fail_reasons
    assert report.languages == ["python"]
    reason = report.languages_dropped["javascript"]
    assert "2^53" in reason and "edge/009" in reason, reason  # nói rõ test nào và vì sao
    assert not [c for c in judge.calls if c.language == "javascript" and c.path == "/run"], "không một lần chạy JS nào được gửi sau khi đã biết có số không an toàn"


def test_atomic_write_creates_files_with_the_users_umask_not_mkstemp_0600(tmp_path):
    # I2 (chạy thật): `build` ghi bank-<v>.json qua mkstemp nên file ra 0600; gói kho phải đọc được bởi tài khoản khác (BE) như mọi file tạo bình thường
    import os
    import stat

    old = os.umask(0o022)
    try:
        pipeline._atomic_write(tmp_path / "x" / "a.json", "{}\n")
        os.umask(0o077)
        pipeline._atomic_write(tmp_path / "b.json", "{}\n")
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / "x" / "a.json").stat().st_mode) == 0o644
    assert stat.S_IMODE((tmp_path / "b.json").stat().st_mode) == 0o600  # umask chặt thì file chặt
    assert not list(tmp_path.rglob(".*.tmp*"))


def test_capacity_gate_fails_right_after_step3(toy_env):
    python_only(toy_env)
    judge = judge_for(toy_env)
    report = pipeline.verify(toy_env.dir, judge, toy_env.data_dir, config(exam_max_body_bytes=100_000))
    assert report.status == "fail" and report.fail_reasons[0].startswith("capacity: test large quá lớn cho judge")
    on_disk = read_report(toy_env)
    assert on_disk["capacity"]["body_bytes"] > 100_000 and "timing" not in on_disk and "stress" not in on_disk  # chưa tốn lượt gọi cho stress / kill


def test_capacity_gate_fails_on_exam_worst_case_right_after_step3(toy_env):
    # I3: 30 test x (1000 + 100) ms = 33 s ở giới hạn nhỏ nhất; trần hạ xuống 10 s: hỏng ngay sau bước 3, chưa tốn lượt gọi judge nào cho stress / kill
    python_only(toy_env)
    report = pipeline.verify(toy_env.dir, judge_for(toy_env), toy_env.data_dir, config(exam_max_worst_case_ms=10_000))
    assert report.status == "fail" and report.fail_reasons[0].startswith("capacity: chấm xấu nhất vượt 90 s (Inspector chờ 2')")
    on_disk = read_report(toy_env)
    assert on_disk["capacity"]["exam_worst_case_ms"] == {"python": 33_000} and on_disk["capacity"]["max_exam_worst_case_ms"] == 10_000
    assert "timing" not in on_disk and "stress" not in on_disk


def test_final_capacity_block_records_the_measured_exam_worst_case(toy_env):
    python_only(toy_env)
    report = pipeline.verify(toy_env.dir, judge_for(toy_env), toy_env.data_dir, config(stored_max_bytes=10_000))
    assert report.status == "pass", report.fail_reasons
    block = read_report(toy_env)["capacity"]
    n, limit = sum(report.tests.values()), report.timing.time_limit_ms["python"]
    assert block["exam_worst_case_ms"] == {"python": n * (limit + 100)} and block["max_exam_worst_case_ms"] == 90_000 and n * (limit + 100) <= 90_000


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
    assert report.fail_reasons[0].startswith("step6: 5 of 7 correct solutions are falsely rejected (71.4% > 1%")
    fr = read_report(env)["false_reject"]
    bad = [f"solutions/correct/00{i}.py" for i in range(2, 7)]
    assert [f["id"] for f in fr["false_reject"]] == bad and fr["passed"] == ["solutions/correct/000.py", "solutions/correct/001.py"]  # 5 lời giải đúng (trả chỉ số cuối) bị loại nhầm
    assert fr["truly_wrong"] == bad and {f["evidence"]["rule"] for f in fr["false_reject"]} == {"brute"}  # chỉ là NHÃN: không loại khỏi tỉ lệ
    assert (fr["evaluated"], fr["false_reject_rate"], fr["slow_only"], fr["exclusions"]) == (7, pytest.approx(5 / 7), [], []) and "fairness" not in read_report(env)
    assert read_report(env)["kill"]["kill_rate"] == 1.0  # đến được bước 6: các bước trước đạt

    # đổi `custom` (checker.py: a[got] == max(a)) → mọi lời giải đúng đều đạt
    meta = json.loads((env.dir / "problem.json").read_text(encoding="utf-8"))
    meta["checker"] = {"type": "custom"}
    (env.dir / "problem.json").write_text(json.dumps(meta), encoding="utf-8")
    report = pipeline.verify(env.dir, judge_for(env), env.data_dir, config())
    assert report.status == "pass", report.fail_reasons
    assert report.false_reject.evaluated == 7 and len(report.false_reject.passed) == 7 and report.false_reject.false_reject == [] and report.false_reject.truly_wrong == []
    assert report.kill.equivalent == ["solutions/incorrect/003.py"] and report.kill.kill_rate == 1.0 and report.problem_id == MULTI_ID
    assert [(i.id, i.score) for i in report.fairness.items] == [("refs/ref_a.py", 100)]  # gói này không có variant/solution_check.py


def test_exact_checker_with_many_first_index_solutions_still_fails(tmp_path):
    """C2 (thí nghiệm của reviewer): kho lớn có thêm 5 lời giải đúng trả chỉ số ĐẦU (khớp ref_a) + 5 lời giải đúng trả chỉ số cuối: chấm `exact` phải vẫn hỏng."""
    env = copy_multi(tmp_path)
    base = (env.work / "solutions" / "correct" / "000.py").read_text(encoding="utf-8")
    lock = env.lock()
    for k in range(7, 12):
        (env.work / "solutions" / "correct" / f"0{k:02d}.py").write_text(f"# variant {k}\n" + base, encoding="utf-8")
        lock["correct"].append({"file": f"solutions/correct/0{k:02d}.py", "index": 100 + k, "language": "python3", "sha256": "0" * 64})
    env.write_lock(lock)
    relock(env)
    report = pipeline.verify(env.dir, judge_for(env), env.data_dir, config())
    assert report.status == "fail" and report.fail_reasons[0].startswith("step6: 5 of 12 correct solutions are falsely rejected (41.7% > 1%")
    assert len(report.false_reject.passed) == 7 and len(report.false_reject.false_reject) == 5 and report.false_reject.false_reject_rate == pytest.approx(5 / 12)


def _env_scenarios():
    return ["version_unreachable", "broken_package", "sha_drift", "missing_work_dir", "judge_down_mid_run"]


@pytest.mark.parametrize("scenario", _env_scenarios())
def test_environment_failures_touch_nothing(toy_env, scenario):
    """I5: môi trường hỏng (judge không tới được, gói / dữ liệu nguồn không nạp được) KHÔNG phải kết luận về bài: không ghi report.json, không xoá test đã commit."""
    from judge.client import JudgeUnavailable

    python_only(toy_env)
    judge = judge_for(toy_env)
    if scenario == "version_unreachable":
        judge.version = lambda: (_ for _ in ()).throw(JudgeUnavailable(None, "ConnectError"))
        match = r"GET /version failed"
    elif scenario == "broken_package":
        (toy_env.dir / "adapter.py").unlink()
        match = r"package: adapter\.py: file not found"
    elif scenario == "sha_drift":
        (toy_env.work / "tests" / "private" / "000.out").write_text("999\n", encoding="utf-8")
        match = r"sha256"
    elif scenario == "missing_work_dir":
        import shutil

        shutil.rmtree(toy_env.work)
        match = r"work directory"
    else:
        judge.fail_always(JudgeUnavailable(503, "runner down"))
        match = r"unavailable"
    (toy_env.dir / "tests" / "basic").mkdir(parents=True)
    (toy_env.dir / "tests" / "basic" / "001.json").write_text('{"committed": true}', encoding="utf-8")
    (toy_env.dir / "tests" / "manifest.json").write_text("{}", encoding="utf-8")
    (toy_env.dir / "report.json").write_text('{"status": "pass", "fail_reasons": []}', encoding="utf-8")
    before = snapshot(toy_env.dir, toy_env.data_dir)
    with pytest.raises(EnvFailure, match=match):
        pipeline.verify(toy_env.dir, judge, toy_env.data_dir, config())
    assert snapshot(toy_env.dir, toy_env.data_dir) == before and not (toy_env.data_dir / "built").exists()


def test_a_problem_level_failure_still_writes_a_fail_report(toy_env):
    python_only(toy_env)
    (toy_env.dir / "wrong" / "slow.py").unlink()  # lỗi của bài (không có lời giải đúng-nhưng-chậm), không phải của môi trường
    report = pipeline.verify(toy_env.dir, judge_for(toy_env), toy_env.data_dir, config())
    assert report.status == "fail" and report.fail_reasons[0].startswith("step5: ") and read_report(toy_env)["status"] == "fail"


def test_unknown_step6_exclusion_fails_fast_before_the_expensive_steps(toy_env):
    """m5a: `step6_exclusions` trỏ vào lời giải không có trong lock → kết luận mức bài NGAY sau khi nạp (không tốn lượt gọi judge), có ghi báo cáo fail."""
    python_only(toy_env)
    meta = json.loads((toy_env.dir / "problem.json").read_text(encoding="utf-8"))
    meta["step6_exclusions"] = [{"solution": "correct/099", "reason": "typo"}]
    (toy_env.dir / "problem.json").write_text(json.dumps(meta), encoding="utf-8")
    judge = judge_for(toy_env)
    n = len(judge.calls)
    report = pipeline.verify(toy_env.dir, judge, toy_env.data_dir, config())
    assert report.status == "fail" and report.fail_reasons[0].startswith("exclusions: step6_exclusions: unknown solution correct/099")
    assert len(judge.calls) == n and list(read_report(toy_env)["steps"]) == ["load", "exclusions"] and "step1" not in read_report(toy_env)


@needs_node
def test_a_failing_ref_a_js_in_the_exam_path_drops_javascript_from_the_report(toy_env):
    (toy_env.dir / "refs" / "ref_a.js").write_text("function solution(a) { if (a.length === 1 && a[0] === 5) return 6;\n let b = a[0], c = a[0]; for (let i = 1; i < a.length; i++) { c = Math.max(a[i], c + a[i]); b = Math.max(b, c); } return b; }\n", encoding="utf-8")
    report = pipeline.verify(toy_env.dir, judge_for(toy_env), toy_env.data_dir, config())
    assert report.status == "pass", report.fail_reasons
    assert report.languages == ["python"] and "refs/ref_a.js" in report.languages_dropped["javascript"] and read_report(toy_env)["languages"] == ["python"]


def test_files_are_written_atomically(tmp_path, monkeypatch):
    """M3: ghi qua file tạm + đổi tên; hỏng giữa chừng thì file cũ còn nguyên và không sót file tạm."""
    target = tmp_path / "report.json"
    target.write_text("old", encoding="utf-8")
    pipeline._atomic_write(target, "new")
    assert target.read_text(encoding="utf-8") == "new" and [p.name for p in tmp_path.iterdir()] == ["report.json"]

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(pipeline.os, "replace", boom)
    with pytest.raises(OSError):
        pipeline._atomic_write(target, "newer")
    assert target.read_text(encoding="utf-8") == "new" and [p.name for p in tmp_path.iterdir()] == ["report.json"]


def test_inputs_digest_covers_only_the_inputs():
    assert pipeline.inputs_digest([[1, 2]]) == pipeline.inputs_digest([[1, 2]]) and pipeline.inputs_digest([[1, 2]]) != pipeline.inputs_digest([[2, 1]])
    assert pipeline.inputs_digest([{"b": 1, "a": 2}]) == pipeline.inputs_digest([{"a": 2, "b": 1}])
    assert pipeline.inputs_digest([[1]]) == hashlib.sha256(b"[[1]]").hexdigest() and pipeline.inputs_digest([[1]]) != pipeline.digest_of([[1]], 3)[0]


def test_package_digest_ignores_the_approval_but_nothing_else(toy_env):
    """Người duyệt ghi `approved` vào problem.json SAU khi kiểm định: không được làm báo cáo cũ đi. Mọi sửa khác của problem.json (kể cả `step6_exclusions`) thì có."""
    path = toy_env.dir / "problem.json"
    before = pipeline.package_files(toy_env.dir)
    meta = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**meta, "approved": {"by": "reviewer", "at": "2026-11-17"}}, indent=4, sort_keys=True), encoding="utf-8")  # cả định dạng khác đi
    assert pipeline.package_files(toy_env.dir) == before
    for change in ({"statement": {**meta["statement"], "vi": meta["statement"]["vi"] + " "}}, {"step6_exclusions": [{"solution": "correct/001", "reason": "reviewed"}]}, {"version": 2}):
        path.write_text(json.dumps({**meta, **change}), encoding="utf-8")
        assert pipeline.package_files(toy_env.dir)["problem.json"] != before["problem.json"], change
        assert {k: v for k, v in pipeline.package_files(toy_env.dir).items() if k != "problem.json"} == {k: v for k, v in before.items() if k != "problem.json"}
    path.write_text("not json", encoding="utf-8")
    assert pipeline.package_files(toy_env.dir)["problem.json"] == hashlib.sha256(b"not json").hexdigest()  # không đọc được thì băm nguyên byte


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
    monkeypatch.setattr(pipeline, "verify", lambda d, j, data, cfg: real(d, j, data, config(measure_kill=cfg.measure_kill)))  # CLI dùng ngưỡng đúng spec; test thu nhỏ cho nhanh

    def run(*extra, problem="p-9001", sub=()):
        return cli.main(["--problems-root", str(toy_env.problems_root), "--data-dir", str(toy_env.data_dir), "--judge-key-file", str(key), "--judge-url", "http://judge.invalid:1", *extra, "verify", *sub, problem])

    return toy_env, run


def test_cli_verify_no_kill_skips_the_kill_measurement(cli_env, capsys):
    env, run = cli_env
    assert run(sub=("--no-kill",)) == 0
    out = capsys.readouterr().out
    assert "kill rate not measured (--no-kill); slow wrong/slow.py died_in_large=True" in out and "baseline original" not in out
    on_disk = read_report(env)
    assert on_disk["status"] == "pass" and "kill" not in on_disk and "slow_check" in on_disk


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
    before = snapshot(env.dir)
    code = cli.main(["--problems-root", str(env.problems_root), "--data-dir", str(env.data_dir), "--judge-key-file", str(tmp_path / "missing"), "verify", "p-9001"])
    err = capsys.readouterr().err
    assert code == 2 and err == f"error: cannot read the judge key file {tmp_path / 'missing'}\n" and snapshot(env.dir) == before  # môi trường: exit 2, không đụng gói


def test_cli_verify_exits_2_on_an_environment_failure_with_a_one_line_reason(cli_env, capsys):
    from judge.client import JudgeUnavailable

    env, run = cli_env
    _FakeClient.judge.fail_always(JudgeUnavailable(503, "runner down"))
    before = snapshot(env.dir, env.data_dir)
    assert run() == 2
    out = capsys.readouterr()
    assert out.out == "" and out.err.count("\n") == 1 and out.err.startswith("error: ") and "unavailable" in out.err
    assert snapshot(env.dir, env.data_dir) == before


@pytest.mark.parametrize("name", ["../toy", "toy/../toy", "a/b", "..", "toy\\x", ""])
def test_cli_verify_rejects_path_like_problem_names(cli_env, capsys, name):
    env, run = cli_env
    assert run(problem=name) == 1
    assert capsys.readouterr().err.startswith("error: invalid problem name")