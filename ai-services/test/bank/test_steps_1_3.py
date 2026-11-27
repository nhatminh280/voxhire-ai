"""Bước 1 (chuyển đề), bước 3 (sinh test), đo giới hạn thời gian + `load_context`. Judge là FakeJudge chạy code của bài đồ chơi."""
import dataclasses
import hashlib
import json
import random

import pytest

from bank.schema import Step1Report, Step3Report, TimingReport
from bank.verify import steps
from bank.verify.steps import StepFailed, VerifyConfig, step1_convert, step3_generate

from .fake_judge import HAS_NODE
from .toy import TOY_ID, make_ctx, make_judge, put_solution, put_test

BIG = 10**9


def digest(tests) -> str:
    return hashlib.sha256(json.dumps(tests, sort_keys=True).encode()).hexdigest()


# ---------------------------------------------------------------------------------------------------------------- VerifyConfig

def test_verify_config_defaults_are_the_spec():
    c = VerifyConfig()
    assert (c.stress_small, c.stress_large, c.min_wrong, c.min_correct) == (2000, 50, 10, 5)
    assert (c.kill_threshold, c.max_rounds, c.false_reject_max, c.stored_max_bytes) == (0.95, 3, 0.01, 65536)
    assert (c.fn_batch, c.stdin_batch) == (300, 2000) and 7 * 1024 * 1024 < c.batch_bytes < 8 * 1024 * 1024
    assert (c.gen_time_limit_ms, c.measure_reps) == (20_000, 3)
    assert dataclasses.replace(c, stress_small=5).stress_small == 5


# ---------------------------------------------------------------------------------------------------------------- load_context

def test_load_context_builds_corpus_and_reference(toy_ctx):
    ctx = toy_ctx
    assert ctx.problem.meta.id == TOY_ID and ctx.lock.problem_id == TOY_ID and ctx.config.stress_small == 2000
    assert {g: len(v) for g, v in ctx.orig_tests.items()} == {"public": 2, "private": 3, "generated": 4}
    assert ctx.orig_tests["public"][0] == ("2\n5\n1 -2 3 4 -1\n3\n-3 -1 -2\n", "7\n-1\n")
    assert len(ctx.correct) == 7 and len(ctx.incorrect) == 10
    assert all(s.kind == "stdin" and s.origin == "source" and s.language == "python3" for s in ctx.correct + ctx.incorrect)
    assert [s.id for s in ctx.correct][:2] == ["solutions/correct/000.py", "solutions/correct/001.py"]
    assert ctx.ref_b is ctx.correct[0] and ctx.ref_b.label == "ref_b" and ctx.correct[1].label == "source_correct" and ctx.incorrect[0].label == "source_incorrect"
    assert ctx.source_time_limit_ms == 1000 and ctx.source_memory_mb == 256 and ctx.timing is None and ctx.stdin_memory_mb == 256


def test_load_context_without_ref_b_still_loads(toy_env):
    lock = toy_env.lock()
    lock["ref_b"] = None
    toy_env.write_lock(lock)
    assert make_ctx(toy_env).ref_b is None


@pytest.mark.parametrize(
    "rel",
    ["tests/private/001.out", "tests/public/000.in", "solutions/correct/002.py", "solutions/incorrect/005.py"],
)
def test_load_context_rejects_files_that_do_not_match_the_lock(toy_env, rel):
    path = toy_env.work / rel
    path.write_bytes(path.read_bytes() + b"\n#\n")
    with pytest.raises(StepFailed, match=r"sha256") as e:
        make_ctx(toy_env)
    assert rel in e.value.reason


def test_load_context_rejects_missing_files_and_wrong_problem(toy_env):
    (toy_env.work / "tests" / "private" / "000.in").unlink()
    with pytest.raises(StepFailed, match="missing"):
        make_ctx(toy_env)


def test_load_context_rejects_a_lock_of_another_problem(toy_env):
    lock = toy_env.lock()
    lock["problem_id"] = "p-0001"
    toy_env.write_lock(lock)
    with pytest.raises(StepFailed, match="p-0001"):
        make_ctx(toy_env)


def test_load_context_rejects_paths_leaving_the_work_dir(toy_env):
    lock = toy_env.lock()
    lock["correct"][0]["file"] = "../../problems/toy/problem.json"
    toy_env.write_lock(lock)
    with pytest.raises(StepFailed, match="outside"):
        make_ctx(toy_env)


def test_load_context_needs_a_lock(toy_env):
    toy_env.lock_path.unlink()
    with pytest.raises(StepFailed, match="source.lock.json"):
        make_ctx(toy_env)


def _pin_meta(toy_env, sha: "str | None" = None) -> None:
    import hashlib

    lock = toy_env.lock()
    lock["meta_sha256"] = sha or hashlib.sha256((toy_env.work / "meta.json").read_bytes()).hexdigest()
    toy_env.write_lock(lock)


def test_load_context_checks_meta_json_against_the_lock_when_pinned(toy_env):
    # #29: meta.json (giới hạn thời gian / bộ nhớ của nguồn) trước đây không được khoá sha256 như mọi file nguồn khác
    _pin_meta(toy_env)
    assert make_ctx(toy_env).source_time_limit_ms == 1000  # đúng hash: nạp bình thường
    meta_path = toy_env.work / "meta.json"
    meta = json.loads(meta_path.read_text())
    meta["time_limit_ms"] = 9000  # sửa tay giới hạn gốc → giới hạn stdin của dây chuyền đổi theo
    meta_path.write_text(json.dumps(meta))
    with pytest.raises(StepFailed, match=r"meta\.json.*sha256") as e:
        make_ctx(toy_env)
    assert "extract" in e.value.reason


def test_load_context_rejects_a_wrong_meta_hash_and_a_missing_meta_when_pinned(toy_env):
    _pin_meta(toy_env, "0" * 64)
    with pytest.raises(StepFailed, match=r"meta\.json.*sha256"):
        make_ctx(toy_env)
    _pin_meta(toy_env)
    (toy_env.work / "meta.json").unlink()
    with pytest.raises(StepFailed, match=r"meta\.json.*missing"):
        make_ctx(toy_env)


def test_load_context_without_a_meta_hash_in_the_lock_is_unchanged(toy_env):
    assert "meta_sha256" not in toy_env.lock()  # khoá cũ (trước #29) vẫn dùng được
    assert make_ctx(toy_env).source_memory_mb == 256


def test_stdin_memory_is_max_of_problem_and_source_capped(toy_env):
    meta_path = toy_env.work / "meta.json"
    meta = json.loads(meta_path.read_text())
    for source, want in ((512, 512), (4000, 1024), (64, 256)):
        meta["memory_mb"] = source
        meta_path.write_text(json.dumps(meta))
        assert make_ctx(toy_env).stdin_memory_mb == want


# ---------------------------------------------------------------------------------------------------------------- bước 1

def test_step1_passes_on_toy(toy_ctx):
    report = step1_convert(toy_ctx)
    assert isinstance(report, Step1Report)
    assert report.tests == {"public": 2, "private": 3, "generated": 4}
    assert report.cases == {"public": 3, "private": 11, "generated": 11}
    assert report.generated_invalid == 0 and report.generated_unparsable == 0
    assert report.roundtrip_cases == 25 and report.ref_a_cases == 25 and report.ref_b_cases == 25
    assert report.source_correct_total == 7 and report.source_correct_kept == 7 and report.source_correct_bad == 0
    assert report.source_correct_bad_ids == [] and report.source_correct_bad_reasons == {}
    assert len(toy_ctx.correct) == 7 and toy_ctx.ref_b in toy_ctx.correct
    assert {g: len(v) for g, v in toy_ctx.valid_orig.items()} == {"public": 2, "private": 3, "generated": 4}
    assert toy_ctx.stats.judge_calls > 0 and toy_ctx.stats.oversized == 0
    json.dumps(report.model_dump())


def test_step1_fails_when_validator_rejects_public_case(toy_ctx, monkeypatch):
    real = toy_ctx.problem.validator.validate

    def stricter(inputs):
        if len(inputs[0]) > 12:
            raise ValueError("n must be at most 12")
        real(inputs)

    monkeypatch.setattr(toy_ctx.problem.validator, "validate", stricter)
    with pytest.raises(StepFailed) as e:
        step1_convert(toy_ctx)
    assert "private/002" in e.value.reason and "n must be at most 12" in e.value.reason and "validator" in e.value.reason


def test_step1_drops_invalid_generated_and_counts(toy_env):
    put_test(toy_env, "generated", "004", "1\n0\n\n", "0\n")  # n = 0
    put_test(toy_env, "generated", "005", f"2\n2\n1 2\n1\n{2 * BIG}\n", f"3\n{2 * BIG}\n")  # a[i] > 10^9 trong ca thứ hai
    put_test(toy_env, "generated", "006", "this is not a test\n", "1\n")  # adapter không đọc được
    ctx = make_ctx(toy_env)
    report = step1_convert(ctx)
    assert report.tests["generated"] == 7 and report.generated_invalid == 2 and report.generated_unparsable == 1
    assert report.cases["generated"] == 11  # chỉ những test hợp lệ
    assert len(ctx.valid_orig["generated"]) == 4 and len(ctx.valid_orig["public"]) == 2  # chỉ test hợp lệ
    assert len(ctx.orig_tests["generated"]) == 7  # bản gốc nguyên vẹn
    assert report.ref_a_cases == 25


def test_step1_fails_on_adapter_roundtrip_mismatch(toy_ctx, monkeypatch):
    real = toy_ctx.problem.adapter.to_stdin
    monkeypatch.setattr(toy_ctx.problem.adapter, "to_stdin", lambda inputs: real([inputs[0][:-1] or [0]]))
    with pytest.raises(StepFailed, match="round-trip"):
        step1_convert(toy_ctx)


def test_step1_fails_when_the_adapter_cannot_read_a_public_test(toy_env):
    put_test(toy_env, "public", "002", "1\n3\n1 2\n", "3\n")  # thiếu một số
    with pytest.raises(StepFailed, match=r"parse_original.*public/002"):
        step1_convert(make_ctx(toy_env))


def test_step1_fails_when_output_lines_do_not_match_cases(toy_env):
    put_test(toy_env, "private", "003", "2\n1\n5\n1\n6\n", "5\n")
    with pytest.raises(StepFailed, match=r"split_original_output.*private/003"):
        step1_convert(make_ctx(toy_env))


def test_step1_flags_bad_source_correct(toy_env):
    put_solution(toy_env, "correct", "003.py", "import sys\nd = sys.stdin.read().split()\nprint('\\n'.join(['0'] * int(d[0])))\n")  # đúng số dòng, sai giá trị
    put_solution(toy_env, "correct", "004.py", "import sys\nsys.exit(2)\n")  # lỗi chạy
    put_solution(toy_env, "correct", "005.py", "print(0)\n")  # một dòng cho nhiều ca: adapter không tách được output
    ctx = make_ctx(toy_env)
    report = step1_convert(ctx)
    assert report.source_correct_total == 7 and report.source_correct_bad == 3 and report.source_correct_kept == 4
    assert report.source_correct_bad_ids == ["solutions/correct/003.py", "solutions/correct/004.py", "solutions/correct/005.py"]
    assert report.source_correct_bad_reasons == {"bad_output": 1, "runtime_error": 1, "wrong_answer": 1}
    assert [s.id for s in ctx.correct] == [f"solutions/correct/00{i}.py" for i in (0, 1, 2, 6)]  # khỏi kho
    assert ctx.ref_b in ctx.correct


def test_step1_flags_source_correct_that_time_out(toy_env):
    judge = make_judge()
    ctx = make_ctx(toy_env, judge)
    judge.time_ms["source_correct"] = 9_999  # mọi lời giải nguồn trừ ref_b (nhãn riêng) quá hạn
    report = step1_convert(ctx)
    assert report.source_correct_bad == 6 and report.source_correct_bad_reasons == {"timeout": 6}
    assert [s.id for s in ctx.correct] == ["solutions/correct/000.py"] and ctx.ref_b is ctx.correct[0]


def test_step1_fails_when_ref_b_fails_the_original_tests(toy_env):
    put_solution(toy_env, "correct", "000.py", "print(0)\n")
    with pytest.raises(StepFailed, match=r"ref_b.*000\.py.*fails the original tests"):
        step1_convert(make_ctx(toy_env))


def test_step1_fails_when_nothing_can_be_converted(toy_env):
    for group in ("public", "private", "generated"):
        for f in (toy_env.work / "tests" / group).glob("*"):
            f.unlink()
    put_test(toy_env, "generated", "000", "1\n0\n\n", "0\n")  # chỉ còn một test generated sai ràng buộc
    with pytest.raises(StepFailed, match="no original test case"):
        step1_convert(make_ctx(toy_env))


def test_step1_fails_without_ref_b(toy_env):
    lock = toy_env.lock()
    lock["ref_b"] = None
    toy_env.write_lock(lock)
    with pytest.raises(StepFailed, match="ref_b"):
        step1_convert(make_ctx(toy_env))


def test_step1_fails_when_ref_a_disagrees_with_the_original_output(toy_env):
    (toy_env.dir / "refs" / "ref_a.py").write_text("def solution(a):\n    return max(a)\n", encoding="utf-8")
    with pytest.raises(StepFailed, match=r"ref_a.*original") as e:
        step1_convert(make_ctx(toy_env))
    assert "cases" in e.value.reason


def test_step1_fails_when_ref_b_through_the_adapter_disagrees(toy_ctx, monkeypatch):
    # nguyên văn stdout của ref_b có "\n" cuối còn output gốc đã tách dòng thì không: from_stdout "lệch" chỉ ở đường ref_b
    real = toy_ctx.problem.adapter.from_stdout
    monkeypatch.setattr(toy_ctx.problem.adapter, "from_stdout", lambda text: real(text) + (1 if text.endswith("\n") else 0))
    with pytest.raises(StepFailed, match=r"ref_b.*adapter") as e:
        step1_convert(toy_ctx)
    assert "25" in e.value.reason


def test_step1_judge_failure_becomes_step_failed_not_a_solution_failure(toy_ctx):
    from judge.client import JudgeError

    toy_ctx.judge.fail_always(JudgeError(500, "checker exploded"))
    with pytest.raises(StepFailed, match="judge") as e:
        step1_convert(toy_ctx)
    assert "500" in e.value.reason
    assert len(toy_ctx.correct) == 7  # không loại ai


def test_step1_adapter_error_becomes_step_failed(toy_ctx, monkeypatch):
    real = toy_ctx.problem.adapter.to_stdin
    calls = {"n": 0}

    def flaky(inputs):
        calls["n"] += 1
        if calls["n"] > 25:  # qua vòng round-trip rồi mới hỏng (lúc chạy ref_b)
            raise RuntimeError("boom")
        return real(inputs)

    monkeypatch.setattr(toy_ctx.problem.adapter, "to_stdin", flaky)
    with pytest.raises(StepFailed, match="to_stdin"):
        step1_convert(toy_ctx)


# ---------------------------------------------------------------------------------------------------------------- bước 3

def test_step3_generates_all_groups_from_ref_a(toy_ctx):
    tests, report = step3_generate(toy_ctx)
    assert isinstance(report, Step3Report)
    by_group = {g: [t for t in tests if t["group"] == g] for g in ("sample", "basic", "edge", "large")}
    assert {g: len(v) for g, v in by_group.items()} == {"sample": 3, "basic": 10, "edge": 12, "large": 5}
    assert report.counts == {"sample": 3, "basic": 10, "edge": 12, "large": 5}
    assert [t["id"] for t in by_group["basic"]][:2] == ["basic/001", "basic/002"] and len({t["id"] for t in tests}) == len(tests)
    assert all(set(t) == {"id", "group", "inputs", "expected", "covers", "origin"} for t in tests)
    assert {t["origin"] for t in by_group["sample"]} == {"example"} and {t["origin"] for t in tests if t["group"] != "sample"} == {"generator"}
    assert [t["expected"] for t in by_group["sample"]] == [7, -1, 5]  # đầu ra của ví dụ trong đề
    brute = toy_ctx.problem.fn_solutions()[2]
    assert brute.label == "brute"
    ns: dict = {}
    exec(brute.code, ns)
    for t in by_group["basic"] + by_group["edge"]:
        assert t["expected"] == ns["solution"](*t["inputs"])
    assert all(t["covers"] for t in by_group["edge"]) and all(t["covers"] for t in by_group["sample"])
    assert by_group["large"][1]["expected"] == 2000 * BIG and by_group["large"][1]["inputs"] == [[BIG] * 2000]
    assert report.total_bytes > 40_000 and report.largest_test_bytes >= 2000 * 11 and report.ref_a_max_ms == 5
    json.dumps(tests)


def test_step3_group_minimums(toy_ctx, monkeypatch):
    real = toy_ctx.problem.generator.generate
    for group, minimum in (("basic", 5), ("edge", 8), ("large", 3)):
        def short(g, rng, _real=real, _group=group, _min=minimum):
            items = _real(g, rng)
            return items[: _min - 1] if g == _group else items

        monkeypatch.setattr(toy_ctx.problem.generator, "generate", short)
        with pytest.raises(StepFailed, match=rf"{group}.*{minimum}"):
            step3_generate(toy_ctx)
        # đúng số tối thiểu thì qua
        monkeypatch.setattr(toy_ctx.problem.generator, "generate", lambda g, rng, _real=real, _group=group, _min=minimum: _real(g, rng)[:_min] if g == _group else _real(g, rng))
        _, report = step3_generate(toy_ctx)
        assert report.counts[group] == minimum


def test_step3_sample_needs_two_examples(toy_ctx):
    toy_ctx.problem.meta.examples = toy_ctx.problem.meta.examples[:1]
    with pytest.raises(StepFailed, match="sample"):
        step3_generate(toy_ctx)


def test_step3_edge_requires_covers(toy_ctx, monkeypatch):
    real = toy_ctx.problem.generator.generate

    def blank(g, rng):
        items = real(g, rng)
        if g == "edge":
            items[3] = {"inputs": items[3]["inputs"], "covers": ""}
        return items

    monkeypatch.setattr(toy_ctx.problem.generator, "generate", blank)
    with pytest.raises(StepFailed, match=r"edge.*covers"):
        step3_generate(toy_ctx)

    def missing(g, rng):
        items = real(g, rng)
        if g == "edge":
            items[0] = {"inputs": items[0]["inputs"]}
        return items

    monkeypatch.setattr(toy_ctx.problem.generator, "generate", missing)
    with pytest.raises(StepFailed, match=r"edge.*covers"):
        step3_generate(toy_ctx)


def test_step3_rejects_malformed_generator_items(toy_ctx, monkeypatch):
    real = toy_ctx.problem.generator.generate
    monkeypatch.setattr(toy_ctx.problem.generator, "generate", lambda g, rng: [[1, 2]] * 20 if g == "basic" else real(g, rng))
    with pytest.raises(StepFailed, match="basic"):
        step3_generate(toy_ctx)


def test_step3_deterministic(toy_env):
    first, _ = step3_generate(make_ctx(toy_env))
    second, _ = step3_generate(make_ctx(toy_env))
    assert digest(first) == digest(second) and first == second
    # seed là f"{id}:{version}:{group}"
    ctx = make_ctx(toy_env)
    tests, _ = step3_generate(ctx)
    want = ctx.problem.generator.generate("edge", random.Random(f"{TOY_ID}:1:edge"))
    assert [t["inputs"] for t in tests if t["group"] == "edge"] == [w["inputs"] for w in want]
    ctx.problem.meta.version = 2
    other, _ = step3_generate(ctx)
    assert digest(other) != digest(first)
    assert [t for t in other if t["group"] == "sample"] == [t for t in first if t["group"] == "sample"]  # ví dụ không phụ thuộc seed


def test_step3_validator_checks_every_generated_input(toy_ctx, monkeypatch):
    real = toy_ctx.problem.generator.generate

    def bad_large(g, rng):
        items = real(g, rng)
        if g == "large":
            items[2] = {"inputs": [[2 * BIG] + items[2]["inputs"][0][1:]], "covers": "oops"}
        return items

    monkeypatch.setattr(toy_ctx.problem.generator, "generate", bad_large)
    with pytest.raises(StepFailed, match=r"large/003.*validator.*10\^9"):
        step3_generate(toy_ctx)


def test_step3_rejects_inputs_that_do_not_match_the_signature(toy_ctx, monkeypatch):
    monkeypatch.setattr(toy_ctx.problem.validator, "validate", lambda inputs: None)  # validator lỏng
    real = toy_ctx.problem.generator.generate
    monkeypatch.setattr(toy_ctx.problem.generator, "generate", lambda g, rng: [{"inputs": [["x"]], "covers": "c"}] * 20 if g == "basic" else real(g, rng))
    with pytest.raises(StepFailed, match=r"basic/001.*signature"):
        step3_generate(toy_ctx)


def test_step3_ref_a_failures_fail_the_step(toy_ctx):
    toy_ctx.judge.time_ms["ref_a"] = 25_000  # quá hạn 20 000 ms
    with pytest.raises(StepFailed, match=r"ref_a.*timeout") as e:
        step3_generate(toy_ctx)
    assert "basic/001" in e.value.reason or "sample/001" in e.value.reason
    assert [c.time_limit_ms for c in toy_ctx.judge.calls] == [20_000] * len(toy_ctx.judge.calls)


def test_step3_ref_a_wrong_type_fails_the_step(toy_env):
    (toy_env.dir / "refs" / "ref_a.py").write_text("def solution(a):\n    return float(max(a))\n", encoding="utf-8")
    with pytest.raises(StepFailed, match=r"ref_a.*bad_output"):
        step3_generate(make_ctx(toy_env))


def test_step3_ref_a_must_agree_with_the_examples(toy_env):
    (toy_env.dir / "refs" / "ref_a.py").write_text("def solution(a):\n    return max(a)\n", encoding="utf-8")  # sai ở ví dụ 1 (7 ≠ 4)
    with pytest.raises(StepFailed, match=r"sample/001"):
        step3_generate(make_ctx(toy_env))


def _custom_toy(toy_env, checker_code: str):
    path = toy_env.dir / "problem.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    meta["checker"] = {"type": "custom"}
    path.write_text(json.dumps(meta), encoding="utf-8")
    (toy_env.dir / "checker.py").write_text(checker_code, encoding="utf-8")
    return make_ctx(toy_env)


def test_step3_ref_a_must_pass_its_own_custom_checker(toy_env):
    ctx = _custom_toy(toy_env, "def check(inputs, expected, got):\n    return got == expected and got < 10**12\n")
    with pytest.raises(StepFailed, match=r"checker.*large/002"):
        step3_generate(ctx)
    ctx = _custom_toy(toy_env, "def check(inputs, expected, got):\n    return got == expected\n")
    tests, report = step3_generate(ctx)
    assert len(tests) == 30 and report.counts["large"] == 5
    (toy_env.dir / "checker.py").write_text("def check(inputs, expected, got):\n    raise RuntimeError\n", encoding="utf-8")
    with pytest.raises(StepFailed, match="checker"):
        step3_generate(make_ctx(toy_env))


# ---------------------------------------------------------------------------------------------------------------- đo giờ

@pytest.fixture
def toy_tests(toy_ctx):
    if not HAS_NODE:
        pytest.skip("node is not installed (the toy has a JavaScript reference)")
    return toy_ctx, step3_generate(toy_ctx)[0]


@pytest.mark.parametrize("ref_ms, limit", [(0, 1000), (200, 1000), (333, 1000), (334, 1002), (500, 1500), (501, 1503), (2000, 6000)])
def test_time_limit_formula(toy_tests, ref_ms, limit):
    ctx, tests = toy_tests
    ctx.judge.time_ms["ref_a:python"] = ref_ms
    ctx.judge.time_ms["ref_a:javascript"] = ref_ms
    report = steps.measure_time(ctx, tests)
    assert isinstance(report, TimingReport)
    assert report.ref_time_ms == {"python": ref_ms, "javascript": ref_ms} and report.time_limit_ms == {"python": limit, "javascript": limit}
    assert ctx.timing is report


def test_time_limit_uses_the_median_of_the_reps_then_the_max_over_tests(toy_tests):
    ctx, tests = toy_tests
    ctx.judge.time_ms["ref_a"] = [100, 900, 200]  # mỗi test: trung vị = 200
    report = steps.measure_time(ctx, tests)
    assert report.ref_time_ms["python"] == 200 and report.time_limit_ms["python"] == 1000 and report.reps == 3
    ctx.judge.time_ms["ref_a"] = [9000, 100, 100]  # một lần xui (máy bận) không làm giới hạn lớn lên
    assert steps.measure_time(ctx, tests).ref_time_ms["python"] == 100
    ctx.judge.time_ms["ref_a"] = [500, 100, 900]
    assert steps.measure_time(ctx, tests).time_limit_ms["python"] == 1500
    # max theo test: test nào chậm nhất quyết định (ở đây chỉ test `all min` bắt đầu bằng -10^9)
    ctx.judge.time_ms["ref_a"] = lambda inputs: 600 if inputs[0][0] == -BIG else 100
    report = steps.measure_time(ctx, tests)
    assert report.ref_time_ms["python"] == 600 and report.time_limit_ms["python"] == 1800 and report.large_tests == 5


def test_measure_time_runs_reps_sequentially_on_large_and_stress_large_with_a_generous_limit(toy_tests):
    ctx, tests = toy_tests
    before = len(ctx.judge.calls)
    steps.measure_time(ctx, tests)
    new = ctx.judge.calls[before:]
    # I1: 5 test large + 50 input stress_large (cùng một lô 55), mỗi ngôn ngữ `measure_reps` lần
    assert [(c.path, c.language, c.tests) for c in new] == [("/run", "python", 55)] * 3 + [("/run", "javascript", 55)] * 3
    assert {c.time_limit_ms for c in new} == {20_000}
    ctx.config.measure_reps = 5
    n = len(ctx.judge.calls)
    steps.measure_time(ctx, tests)
    assert [c.language for c in ctx.judge.calls[n:]] == ["python"] * 5 + ["javascript"] * 5


def test_measure_time_covers_the_stress_large_inputs(toy_tests):
    """I1: giới hạn thời gian phải đúng với mọi input stress lớn (siêu tập của nhóm large) vì test có mục tiêu sinh từ chúng đi vào nhóm large."""
    ctx, tests = toy_tests
    ctx.judge.time_ms["ref_a"] = lambda inputs: 800 if 1900 <= len(inputs[0]) < 2000 else 5  # chỉ input stress (n < 2000) chậm; test large n = 2000 nhanh
    report = steps.measure_time(ctx, tests)
    assert report.ref_time_ms == {"python": 800, "javascript": 800} and report.time_limit_ms == {"python": 2400, "javascript": 2400}
    assert report.large_tests == 5 and report.stress_large_inputs == 50


def test_measure_time_skips_javascript_when_the_problem_has_none(toy_env):
    path = toy_env.dir / "problem.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    meta["languages"] = ["python"]
    path.write_text(json.dumps(meta), encoding="utf-8")
    ctx = make_ctx(toy_env)
    tests = step3_generate(ctx)[0]
    report = steps.measure_time(ctx, tests)
    assert set(report.ref_time_ms) == {"python"} and {c.language for c in ctx.judge.calls} == {"python"}


def test_stdin_time_limit_formula(toy_tests):
    ctx, tests = toy_tests
    report = steps.measure_time(ctx, tests)  # ref 5 ms → 1000 ms; gốc 1000 ms → max(2000, 2000, 1000)
    assert report.source_time_limit_ms == 1000 and report.stdin_time_limit_ms == 2000 and steps.stdin_time_limit_ms(ctx) == 2000
    ctx.judge.time_ms["ref_a:python"] = 1000  # python limit 3000
    assert steps.measure_time(ctx, tests).stdin_time_limit_ms == 3000
    ctx.source_time_limit_ms = 4000  # 2 × 4000
    assert steps.measure_time(ctx, tests).stdin_time_limit_ms == 8000
    ctx.judge.time_ms["ref_a:python"] = 6000  # python limit 18 000
    assert steps.measure_time(ctx, tests).stdin_time_limit_ms == 18_000
    ctx.source_time_limit_ms = 11_000  # 2 × 11 000 > trần của API: giới hạn của lời giải nguồn (chỉ để so baseline) bị kẹp ở 20 000
    assert steps.measure_time(ctx, tests).stdin_time_limit_ms == 20_000


def test_measure_time_fails_when_the_limit_would_exceed_the_api_maximum(toy_tests):
    ctx, tests = toy_tests
    ctx.judge.time_ms["ref_a:python"] = 6667  # 3 × 6667 = 20 001 > 20 000
    with pytest.raises(StepFailed, match=r"vượt 20 000 ms") as e:
        steps.measure_time(ctx, tests)
    assert "python" in e.value.reason and "20001 ms" in e.value.reason
    assert ctx.timing is None  # không đặt một giới hạn bị kẹp
    ctx.judge.time_ms["ref_a:python"] = 6666  # 19 998: còn nằm trong miền
    assert steps.measure_time(ctx, tests).time_limit_ms["python"] == 19_998


def test_stdin_time_limit_before_timing_uses_the_source_limit(toy_ctx):
    assert toy_ctx.timing is None and steps.stdin_time_limit_ms(toy_ctx) == 2000
    toy_ctx.source_time_limit_ms = 0
    assert steps.stdin_time_limit_ms(toy_ctx) == 2000
    toy_ctx.source_time_limit_ms = 3500
    assert steps.stdin_time_limit_ms(toy_ctx) == 7000


def test_measure_time_fails_without_large_tests(toy_tests):
    ctx, tests = toy_tests
    with pytest.raises(StepFailed, match="large"):
        steps.measure_time(ctx, [t for t in tests if t["group"] != "large"])


def test_measure_time_fails_when_a_reference_fails_on_large(toy_tests):
    ctx, tests = toy_tests
    ctx.judge.time_ms["ref_a"] = 30_000
    with pytest.raises(StepFailed, match=r"ref_a.*timeout"):
        steps.measure_time(ctx, tests)


def test_measure_time_drops_javascript_when_the_js_reference_is_wrong(toy_tests):
    """M4: ref_a.js sai không làm hỏng bài (Python vẫn dùng được): bỏ javascript, ghi lý do."""
    ctx, tests = toy_tests
    (ctx.problem.dir / "refs" / "ref_a.js").write_text("function solution(a) { return Math.max(...a.slice(0, 5)); }\n", encoding="utf-8")  # fn_solutions đọc lại file mỗi lần gọi
    report = steps.measure_time(ctx, tests)
    assert set(report.ref_time_ms) == {"python"} and set(report.time_limit_ms) == {"python"} and ctx.languages == ["python"] and ctx.timing is report
    assert "refs/ref_a.js" in ctx.languages_dropped["javascript"] and "wrong answer" in ctx.languages_dropped["javascript"]


def test_measure_time_drops_javascript_when_ref_a_js_is_missing(toy_tests):
    ctx, tests = toy_tests
    (ctx.problem.dir / "refs" / "ref_a.js").unlink()
    report = steps.measure_time(ctx, tests)
    assert set(report.ref_time_ms) == {"python"} and ctx.languages == ["python"] and "refs/ref_a.js" in ctx.languages_dropped["javascript"]


def test_measure_time_judge_failure_becomes_step_failed(toy_tests):
    from judge.client import JudgeUnavailable

    ctx, tests = toy_tests
    ctx.judge.fail_always(JudgeUnavailable(503, "runner down"))
    with pytest.raises(StepFailed, match="unavailable"):
        steps.measure_time(ctx, tests)


# ---------------------------------------------------------------------------------------------------------------- M3: test quá cỡ không được nuốt thành bad_output

def test_step3_fails_on_an_oversized_test_instead_of_blaming_ref_a(toy_env):
    config = VerifyConfig(retry_delays_s=(), batch_bytes=10_000)  # test large (22 KB) không vừa một request
    ctx = make_ctx(toy_env, config=config)
    with pytest.raises(StepFailed, match=r"oversized test large/001") as e:
        step3_generate(ctx)
    assert ctx.stats.oversized == 4 and "bad_output" not in e.value.reason  # large/001-004 (22 KB); large/005 (6 KB) vừa


def test_measure_time_fails_on_an_oversized_test(toy_tests):
    ctx, tests = toy_tests
    ctx.config.batch_bytes = 10_000
    with pytest.raises(StepFailed, match=r"oversized test large/001"):
        steps.measure_time(ctx, tests)


def test_step1_fails_on_an_oversized_converted_case_and_reports_the_counter(toy_env):
    big = " ".join(str(i % 50) for i in range(400))
    put_test(toy_env, "generated", "004", f"1\n400\n{big}\n", "49\n")
    ctx = make_ctx(toy_env, config=VerifyConfig(retry_delays_s=(), batch_bytes=1500))
    with pytest.raises(StepFailed, match=r"oversized test generated/004 case 1"):
        step1_convert(ctx)
    assert ctx.stats.oversized >= 1


def test_step1_source_code_over_the_api_cap_is_not_run_not_bad_output(toy_env):
    # #31: mã > 256 KiB (trần của API cho /run_stdin) không gửi được: "chưa chạy" (đếm riêng), KHÔNG phải bad_output (nghi sai nhãn / adapter) và không bị loại khỏi kho
    ctx = make_ctx(toy_env)
    assert step1_convert(ctx).oversized_tests == 0
    huge = "x = 1\n" * 50_000 + "print(0)\n"  # mã > 256 KiB: không gửi được, không sập
    put_solution(toy_env, "correct", "003.py", huge)
    ctx = make_ctx(toy_env)
    report = step1_convert(ctx)
    assert report.source_correct_bad == 0 and report.source_correct_bad_ids == [] and report.source_correct_bad_reasons == {}
    assert report.source_correct_not_run == 1 and report.source_correct_not_run_ids == ["solutions/correct/003.py"]
    assert report.source_correct_total == 7 and report.oversized_tests >= 1
    assert "solutions/correct/003.py" in [s.id for s in ctx.correct]  # không bị loại: bước 6 sẽ ghi nó là chưa chạy


def test_step1_oversized_original_test_is_skipped_for_every_solution_not_counted_bad(toy_env):
    # #32: một test gốc (nguyên file) quá cỡ một request: mọi lời giải bỏ test đó, không ai bị coi là bad_output vì nó; các test còn lại vẫn kiểm
    arrays = [[(i * 7 + k) % 40 - 20 for k in range(60)] for i in range(7)]

    def kadane(a):
        best = cur = a[0]
        for x in a[1:]:
            cur = max(x, cur + x)
            best = max(best, cur)
        return best

    body = "\n".join(f"{len(a)}\n" + " ".join(map(str, a)) for a in arrays)
    put_test(toy_env, "private", "009", f"7\n{body}\n", "\n".join(str(kadane(a)) for a in arrays) + "\n")  # 7 ca ~190 B: cả file ~1.3 KB, từng ca (to_stdin) ~190 B
    ctx = make_ctx(toy_env, config=VerifyConfig(retry_delays_s=(), batch_bytes=1600))
    report = step1_convert(ctx)
    assert report.source_correct_not_run == 0 and report.source_correct_bad_reasons.get("bad_output", 0) == 0
    assert ctx.stats.oversized >= 1  # file private/009 không gửi được cho ít nhất một lời giải


# ---------------------------------------------------------------------------------------------------------------- M6: vòng đi-về chặt theo kiểu

def test_step1_roundtrip_is_type_strict(toy_ctx, monkeypatch):
    ad = toy_ctx.problem.adapter
    real = ad.parse_original
    originals = {t for g in toy_ctx.orig_tests.values() for t, _ in g}

    def floaty(text):
        cases = real(text)
        return cases if text in originals else [[[float(x) for x in c[0]]] for c in cases]  # to_stdin → 1.0 thay vì 1: bằng nhau về giá trị

    monkeypatch.setattr(ad, "parse_original", floaty)
    with pytest.raises(StepFailed, match="round-trip"):
        step1_convert(toy_ctx)

    def boolish(text):
        cases = real(text)
        return cases if text in originals else [[[True if x == 1 else x for x in c[0]]] for c in cases]

    monkeypatch.setattr(ad, "parse_original", boolish)
    with pytest.raises(StepFailed, match="round-trip"):
        step1_convert(toy_ctx)
