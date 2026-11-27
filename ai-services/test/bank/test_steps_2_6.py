"""Bước 2/4 (so chéo + stress), 5 (kill rate), 6 (không loại nhầm), fairness và hai cổng (kho lời giải đúng, sức chứa của judge). Judge là FakeJudge chạy code của bài đồ chơi."""
import json
import random

import pytest

from bank.schema import CapacityReport, FairnessReport, FalseRejectReport, KillReport, StressReport
from bank.verify import runs, steps
from bank.verify.steps import StepFailed, VerifyConfig

from .fake_judge import HAS_NODE
from .toy import TOY_ID, make_ctx, put_solution, put_test

BIG = 10**9
needs_node = pytest.mark.skipif(not HAS_NODE, reason="node is not installed (JavaScript fake)")

KADANE = "def solution(a: list[int]) -> int:\n    best = cur = a[0]\n    for x in a[1:]:\n        cur = max(x, cur + x)\n        best = max(best, cur)\n{tail}    return best\n"


def small_config(**kw) -> VerifyConfig:
    base = dict(retry_delays_s=(), stress_small=300, stress_large=6, min_wrong=5)
    base.update(kw)
    return VerifyConfig(**base)


def python_only(env) -> None:
    path = env.dir / "problem.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    meta["languages"] = ["python"]
    path.write_text(json.dumps(meta), encoding="utf-8")


def slow_corpus(ctx) -> None:
    """`correct/003.py` của bài đồ chơi là O(n³): chạy thật trên n = 2000 mất cả chục giây. Mô phỏng nó chậm (không chạy khi quá hạn)."""
    ctx.judge.labels[ctx.correct[3].code] = "slow_correct"
    ctx.judge.time_ms["slow_correct"] = lambda text: 2 * int(text.split("\n", 2)[1])  # n = 2000 → 4 000 ms > 2 000 ms (giới hạn stdin); test nhỏ vài chục ms


def prepare(env, *, config=None, judge=None, js=False, run24=False):
    """ctx + tests sau bước 1, 3 và đo giờ (mặc định chỉ Python: không cần node)."""
    if not js:
        python_only(env)
    ctx = make_ctx(env, judge, config or small_config())
    slow_corpus(ctx)
    steps.step1_convert(ctx)
    tests, _ = steps.step3_generate(ctx)
    steps.measure_time(ctx, tests)
    if run24:
        steps.step24_cross_check(ctx, tests)
    return ctx, tests


def fast_slow(env) -> None:
    """Thay `wrong/slow.py` / `slow.js` (O(n³) thật) bằng bản nhanh: các test đổi thời gian mô phỏng của chúng sẽ phải CHẠY code trên n = 2000."""
    (env.dir / "wrong" / "slow.py").write_text("# kind: slow\n" + KADANE.format(tail=""), encoding="utf-8")
    (env.dir / "wrong" / "slow.js").write_text("// kind: slow\nfunction solution(a) { let b = a[0], c = a[0]; for (let i = 1; i < a.length; i++) { c = Math.max(a[i], c + a[i]); b = Math.max(b, c); } return b; }\n", encoding="utf-8")


def add_wrong(env, name: str, code: str) -> None:
    (env.dir / "wrong" / name).write_text(code, encoding="utf-8")


def add_incorrect(env, name: str, code: str) -> None:
    """Thêm một lời giải sai của NGUỒN: một mục mới trong lock rồi `put_solution` (tính lại sha256)."""
    lock = env.lock()
    lock["incorrect"].append({"file": f"solutions/incorrect/{name}", "index": 100 + len(lock["incorrect"]), "language": "python3", "sha256": "0" * 64})
    env.write_lock(lock)
    put_solution(env, "incorrect", name, code)


def stdin_code(body: str) -> str:
    return f"import sys\n\ndata = sys.stdin.read().split()\nt = int(data[0])\npos = 1\nfor _ in range(t):\n    n = int(data[pos])\n    a = [int(x) for x in data[pos + 1 : pos + 1 + n]]\n    pos += 1 + n\n{body}"


KADANE_STDIN = "    best = cur = a[0]\n    for x in a[1:]:\n        cur = max(x, cur + x)\n        best = max(best, cur)\n"


def add_correct(env, name: str, code: str) -> None:
    """Thêm một lời giải ĐÚNG của nguồn vào kho (mục mới trong lock)."""
    lock = env.lock()
    lock["correct"].append({"file": f"solutions/correct/{name}", "index": 200 + len(lock["correct"]), "language": "python3", "sha256": "0" * 64})
    env.write_lock(lock)
    put_solution(env, "correct", name, code)


def patch_problem(env, **fields) -> None:
    path = env.dir / "problem.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    meta.update(fields)
    path.write_text(json.dumps(meta), encoding="utf-8")


def orig_killer(env, name: str = "010.py") -> str:
    """Lời giải sai của nguồn chỉ sai ở MỘT ca của test gốc (private/001, ca 3): test của mình và stress không sinh ra input đó."""
    add_incorrect(env, name, stdin_code(KADANE_STDIN + "    print(best + (1 if a == [10, -3, 10, -3, 10] else 0))\n"))
    return f"solutions/incorrect/{name}"


def reregister(ctx) -> None:
    ctx.judge.register(ctx.problem.fn_solutions())
    ctx.judge.register(ctx.incorrect)


# ---------------------------------------------------------------------------------------------------------------- bước 2/4: stress

def test_step24_passes_and_counts_everything(toy_env):
    ctx, tests = prepare(toy_env)
    report = steps.step24_cross_check(ctx, tests)
    assert isinstance(report, StressReport)
    assert (report.tests_cross_checked, report.brute_tests, report.brute_tests_skipped) == (30, 25, 0)  # brute: sample 3 + basic 10 + edge 12
    assert (report.stress_small, report.stress_large, report.stress_small_brute_skipped, report.mismatches) == (300, 6, 0, 0)
    assert report.seeds == {"small": f"{TOY_ID}:stress-small", "large": f"{TOY_ID}:stress-large"}
    sd = ctx.stress
    rng = random.Random(f"{TOY_ID}:stress-small")  # seed đúng như spec; MỘT rng cho mọi input
    assert sd.small == [ctx.problem.generator.stress_small(rng) for _ in range(300)]
    rng = random.Random(f"{TOY_ID}:stress-large")
    assert sd.large == [ctx.problem.generator.stress_large(rng) for _ in range(6)]
    assert len(sd.small_ref_a) == 300 and sd.small_truth == sd.small_ref_a and all(sd.small_brute_ran) and len(sd.large_ref_a) == 6
    assert len(ctx.brute_values) == 25
    json.dumps(report.model_dump())


def test_stress_inputs_are_computed_once_per_run(toy_env):
    ctx, tests = prepare(toy_env, run24=True)
    first = ctx.stress
    n = len(ctx.judge.calls)
    assert steps._ensure_stress(ctx) is first and len(ctx.judge.calls) == n  # dùng lại, không chạy lại
    steps.step5_kill(ctx, tests)
    assert ctx.stress is first


def _unique_stress_small(ctx, tests) -> int:
    """Chỉ số của một input stress nhỏ độ dài 8 xuất hiện đúng một lần và không phải test nào."""
    small = steps._ensure_stress(ctx).small
    keys = [steps._key(x) for x in small]
    in_tests = {steps._key(t["inputs"]) for t in tests}
    return next(k for k, x in enumerate(small) if len(x[0]) == 8 and keys.count(keys[k]) == 1 and keys[k] not in in_tests)


def test_stress_mismatch_fails_with_input_id(toy_env):
    ctx, tests = prepare(toy_env)
    k = _unique_stress_small(ctx, tests)
    target = ctx.stress.small[k][0]
    ref_b = toy_env.work / "solutions" / "correct" / "000.py"  # ref_b: sai đúng ở input stress đó (test gốc và test của mình không chạm)
    code = ref_b.read_text(encoding="utf-8").replace("        out.append(str(best))", f"        out.append(str(best + (1 if [int(x) for x in data[pos - n : pos]] == {target!r} else 0)))")
    put_solution(toy_env, "correct", "000.py", code)
    ctx2 = make_ctx(toy_env, config=small_config())
    ctx2.timing = ctx.timing
    with pytest.raises(StepFailed, match=r"ref_b .*differs from ref_a on 1 of 300 stress inputs \(wrong_answer: 1; first: stress-small/%04d\)" % (k + 1)):
        steps.step24_cross_check(ctx2, tests)


def test_stress_mismatch_on_a_test_names_the_test(toy_env):
    ctx, tests = prepare(toy_env)
    ref_b = toy_env.work / "solutions" / "correct" / "000.py"
    ref_b.write_text(ref_b.read_text(encoding="utf-8").replace("        out.append(str(best))", "        out.append(str(best + (1 if n == 50 else 0)))"), encoding="utf-8")
    put_solution(toy_env, "correct", "000.py", ref_b.read_text(encoding="utf-8"))
    ctx2 = make_ctx(toy_env, config=small_config())
    ctx2.timing = ctx.timing
    with pytest.raises(StepFailed, match=r"ref_b .*differs from ref_a on 2 of 30 tests") as e:
        steps.step24_cross_check(ctx2, tests)
    assert "edge/008" in e.value.reason  # [BIG] * 50


def test_stress_large_mismatch_fails_with_input_id(toy_env):
    ctx, tests = prepare(toy_env)
    ref_b = toy_env.work / "solutions" / "correct" / "000.py"
    ref_b.write_text(ref_b.read_text(encoding="utf-8").replace("        out.append(str(best))", "        out.append(str(best + (1 if 1900 <= n < 2000 else 0)))"), encoding="utf-8")
    put_solution(toy_env, "correct", "000.py", ref_b.read_text(encoding="utf-8"))
    ctx2 = make_ctx(toy_env, config=small_config())
    ctx2.timing = ctx.timing
    with pytest.raises(StepFailed, match=r"ref_b .*differs from ref_a on \d+ of 6 stress inputs") as e:
        steps.step24_cross_check(ctx2, tests)
    assert "stress-large/" in e.value.reason and "stress-small" not in e.value.reason


def test_brute_mismatch_on_stress_fails_with_input_id(toy_env):
    ctx, tests = prepare(toy_env)
    k = _unique_stress_small(ctx, tests)
    target = ctx.stress.small[k][0]
    brute = toy_env.dir / "refs" / "brute.py"
    brute.write_text(brute.read_text(encoding="utf-8") + f"\n_real = solution\n\n\ndef solution(a):\n    return _real(a) + (1 if a == {target!r} else 0)\n", encoding="utf-8")
    ctx2 = make_ctx(toy_env, config=small_config())
    ctx2.timing = ctx.timing
    with pytest.raises(StepFailed, match=r"brute .*differs from ref_a on 1 of 300 stress inputs \(wrong_answer: 1; first: stress-small/%04d\)" % (k + 1)):
        steps.step24_cross_check(ctx2, tests)


def test_brute_out_of_memory_on_a_stored_test_is_skipped_like_a_timeout(toy_env):
    ctx, tests = prepare(toy_env)
    heavy = [[0] * 8, [3, 3, 3, -1, 3, 3, -9, 3]]  # hai test edge
    real = ctx.judge.run

    def run(req):
        out = real(req)
        if ctx.judge.labels.get(req["code"]) == "brute":
            for t, r in zip(req["tests"], out["results"]):
                if t["inputs"][0] in heavy:
                    r["status"] = "memory"
        return out

    ctx.judge.run = run
    ctx.stress = None
    report = steps.step24_cross_check(ctx, tests)
    skipped = [t["id"] for t in tests if t["inputs"][0] in heavy]
    assert len(skipped) == 2 and report.brute_tests_skipped == 2 and report.brute_tests == 25 - 2
    assert set(skipped) <= ctx.brute_skipped and not (set(skipped) & ctx.brute_values.keys())


def test_brute_timeout_skips_the_stored_test_and_counts(toy_env):
    ctx, tests = prepare(toy_env)
    skipped_inputs = [[0] * 8, [3, 3, 3, -1, 3, 3, -9, 3]]  # hai test edge
    ctx.judge.time_ms["brute"] = lambda inputs: 20_000 if inputs[0] in skipped_inputs else 5  # quá 10 000 ms
    ctx.stress = None
    report = steps.step24_cross_check(ctx, tests)
    skipped = [t["id"] for t in tests if t["inputs"][0] in skipped_inputs]
    assert len(skipped) == 2 and report.brute_tests_skipped == 2 and report.brute_tests == 25 - 2 and report.stress_small_brute_skipped == 0
    assert set(skipped) <= ctx.brute_skipped and not (set(skipped) & ctx.brute_values.keys()) and ctx.stress.small_brute_ran.count(False) == 0
    assert 10_000 in {c.time_limit_ms for c in ctx.judge.calls}


def test_brute_timeout_on_a_stress_small_input_fails_the_step(toy_env):
    """I3: stress nhỏ phải đủ nhỏ cho brute: brute bị bỏ ở một input stress nhỏ thì chân lý chỉ còn ref_a, không còn là bằng chứng độc lập."""
    ctx, tests = prepare(toy_env)
    ctx.judge.time_ms["brute"] = lambda inputs: 20_000 if len(inputs[0]) == 8 else 5
    ctx.stress = None
    with pytest.raises(StepFailed, match=r"stress_small phải đủ nhỏ cho brute.*timed out on \d+ of 300 stress inputs \(first: stress-small/\d{4}\)"):
        steps.step24_cross_check(ctx, tests)


def test_brute_runtime_error_is_not_a_skip(toy_env):
    ctx, tests = prepare(toy_env)
    brute = toy_env.dir / "refs" / "brute.py"
    brute.write_text("def solution(a):\n    raise RuntimeError('x')\n", encoding="utf-8")
    ctx2 = make_ctx(toy_env, config=small_config())
    ctx2.timing = ctx.timing
    with pytest.raises(StepFailed, match=r"brute .*runtime_error on 25 of 25 tests"):
        steps.step24_cross_check(ctx2, tests)


def test_stress_input_failing_the_validator_fails_with_its_id(toy_env, monkeypatch):
    ctx, tests = prepare(toy_env)
    real = ctx.problem.generator.stress_small

    def bad(rng):
        inputs = real(rng)
        return [inputs[0] + [2 * BIG]] if rng.random() < 0.05 else inputs

    monkeypatch.setattr(ctx.problem.generator, "stress_small", bad)
    ctx.stress_inputs = None  # đo giờ đã sinh và cache input stress bằng generator thật: sinh lại bằng bản hỏng
    with pytest.raises(StepFailed, match=r"stress-small/\d{4}: stress input .*validator"):
        steps.step24_cross_check(ctx, tests)


def test_oversized_stress_input_fails_instead_of_blaming_ref_a(toy_env):
    ctx, tests = prepare(toy_env)
    ctx.config.batch_bytes = 10_000  # input stress lớn (~22 KB) không gửi được; bỏ nhóm large để chỉ còn input stress hỏng
    with pytest.raises(StepFailed, match=r"refs/ref_a\.py: oversized test stress-large/0001"):
        steps.step24_cross_check(ctx, [t for t in tests if t["group"] != "large"])


# ---------------------------------------------------------------------------------------------------------------- cổng kho lời giải đúng

def _step1(ctx):
    return steps.step1_convert(ctx)


def test_gate_corpus_passes_on_clean_corpus(toy_ctx):
    steps.gate_corpus(toy_ctx, _step1(toy_ctx))


@pytest.mark.parametrize(
    "total, reasons, fails",
    [
        (10, {"wrong_answer": 1}, False),  # đúng 10 % không vượt
        (10, {"wrong_answer": 1, "bad_output": 1}, True),  # 20 %
        (7, {"wrong_answer": 1}, True),  # 14,3 %
        (7, {"bad_output": 1}, True),
        (7, {"timeout": 3, "runtime_error": 2, "memory": 1}, False),  # chậm / lỗi chạy KHÔNG tính
        (0, {}, False),
    ],
)
def test_gate_corpus_threshold(toy_ctx, total, reasons, fails):
    report = _step1(toy_ctx).model_copy(update={"source_correct_total": total, "source_correct_bad_reasons": reasons})
    if fails:
        with pytest.raises(StepFailed, match="kho lời giải đúng nghi sai nhãn hoặc adapter/checker sai"):
            steps.gate_corpus(toy_ctx, report)
    else:
        steps.gate_corpus(toy_ctx, report)


def test_gate_corpus_fails_when_no_public_private_case_was_checked(toy_ctx):
    report = _step1(toy_ctx).model_copy(update={"cases": {"public": 0, "private": 0, "generated": 11}})
    with pytest.raises(StepFailed, match=r"kho lời giải đúng nghi sai nhãn.*no public/private test case"):
        steps.gate_corpus(toy_ctx, report)


# ---------------------------------------------------------------------------------------------------------------- cổng sức chứa

def test_capacity_check_counts_the_exam_request(toy_env):
    ctx, tests = prepare(toy_env)
    report = steps.capacity_check(ctx, tests)
    assert isinstance(report, CapacityReport)
    assert report.tests == 30 and report.expected_values == sum(steps.count_json_values(json.dumps(t["expected"])) for t in tests) == 0  # expected là số vô hướng
    req = steps._exam_frame(ctx, "x" * runs.MAX_FN_CODE_BYTES, "python", 1000)
    req["tests"] = [steps._exam_test(t) for t in tests]
    body = json.dumps(req)  # M9: như BE Python gửi (ensure_ascii=True, dấu phân cách mặc định), không phải UTF-8 gọn của JudgeClient
    assert report.body_bytes == len(body.encode()) > 150_000 and report.body_values == steps.count_json_values(body)
    assert report.body_bytes > len(json.dumps(req, ensure_ascii=False, separators=(",", ":")).encode())  # dấu cách thừa là byte thật của thân BE
    assert (report.max_tests, report.max_expected_values, report.max_body_bytes, report.max_body_values) == (300, 3_000_000, 12 * 1024 * 1024, 3_000_000)
    assert req["reveal"] == [] and all(set(t) == {"id", "group", "inputs", "expected"} for t in req["tests"])


@pytest.mark.parametrize(
    "field, value, text",
    [("exam_max_tests", 29, "30 tests"), ("exam_max_body_bytes", 100_000, "body is"), ("exam_max_values", 5_000, "body holds")],
)
def test_capacity_check_fails_with_the_documented_message(toy_env, field, value, text):
    ctx, tests = prepare(toy_env)
    setattr(ctx.config, field, value)
    with pytest.raises(StepFailed, match="test large quá lớn cho judge") as e:
        steps.capacity_check(ctx, tests)
    assert text in e.value.reason and isinstance(e.value.partial, CapacityReport)


def test_capacity_check_measures_non_ascii_as_escaped_like_the_be(toy_env):
    # M9: ensure_ascii=True biến mỗi chữ không ASCII thành `\\uXXXX` (6 byte; cặp thay thế 12 byte) nên một đáp án chữ Việt / emoji phình lên so với UTF-8 gọn
    ctx, tests = prepare(toy_env)
    base = steps.capacity_check(ctx, tests).body_bytes
    tests[0]["expected"] = "ế" * 1000
    tests[1]["expected"] = "😀" * 100
    report = steps.capacity_check(ctx, tests)
    compact = len(json.dumps(steps._exam_frame(ctx, "x" * runs.MAX_FN_CODE_BYTES, "python", 1000) | {"tests": [steps._exam_test(t) for t in tests]}, ensure_ascii=False, separators=(",", ":")).encode())
    assert report.body_bytes - base >= 1000 * 6 + 100 * 12 - 200 and report.body_bytes > compact + 5000
    ctx.config.exam_max_body_bytes = report.body_bytes - 1  # trần 12 MiB áp lên số đo kiểu BE, không phải số đo UTF-8 gọn
    assert compact < ctx.config.exam_max_body_bytes
    with pytest.raises(StepFailed, match=f"body is {report.body_bytes} bytes"):
        steps.capacity_check(ctx, tests)


def test_capacity_check_counts_expected_values_of_list_answers(toy_env):
    ctx, tests = prepare(toy_env)
    for t in tests:
        t["expected"] = [0] * 1000  # 1 000 giá trị + 1 dấu [ → 1 000 (dấu phẩy 999 + `[`)
    ctx.config.exam_max_values = 29_999
    with pytest.raises(StepFailed, match=r"expected outputs hold 30000 JSON values"):
        steps.capacity_check(ctx, tests)
    ctx.config.exam_max_values = 30_000
    ctx.config.exam_max_body_bytes = 10**9
    with pytest.raises(StepFailed, match="body holds"):  # thân request thi còn chứa cả inputs
        steps.capacity_check(ctx, tests)
    ctx.config.exam_max_values = 10**9
    assert steps.capacity_check(ctx, tests).expected_values == 30_000


# I3: thời gian chấm xấu nhất của MỘT lần thi (hợp đồng §8.1: Inspector chỉ chờ 2' sau closed_at)

def test_capacity_exam_worst_case_is_the_sum_of_time_limit_plus_100_over_all_tests(toy_env):
    ctx, tests = prepare(toy_env)
    limit = ctx.timing.time_limit_ms["python"]
    report = steps.capacity_check(ctx, tests)
    assert report.exam_worst_case_ms == {"python": len(tests) * (limit + 100)} and report.max_exam_worst_case_ms == 90_000
    # biên: đúng bằng trần thì qua, hơn 1 ms thì hỏng, nêu ngôn ngữ và con số
    ctx.config.exam_max_worst_case_ms = report.exam_worst_case_ms["python"]
    assert steps.capacity_check(ctx, tests).exam_worst_case_ms["python"] == len(tests) * (limit + 100)
    ctx.config.exam_max_worst_case_ms -= 1
    with pytest.raises(StepFailed, match=r"chấm xấu nhất vượt 90 s \(Inspector chờ 2'\)") as e:
        steps.capacity_check(ctx, tests)
    assert f"python {len(tests) * (limit + 100)} ms" in e.value.reason and isinstance(e.value.partial, CapacityReport)
    assert e.value.partial.exam_worst_case_ms == {"python": len(tests) * (limit + 100)}


def test_capacity_exam_worst_case_covers_every_open_language_and_names_the_one_over(toy_env):
    ctx, tests = prepare(toy_env, js=True)
    assert set(ctx.timing.time_limit_ms) == {"python", "javascript"}
    ctx.timing.time_limit_ms["javascript"] = 3500  # python giữ nguyên (nhỏ)
    with pytest.raises(StepFailed, match=r"chấm xấu nhất vượt 90 s") as e:
        steps.capacity_check(ctx, tests)
    assert f"javascript {len(tests) * 3600} ms" in e.value.reason and "python " not in e.value.reason
    assert e.value.partial.exam_worst_case_ms == {"python": len(tests) * (ctx.timing.time_limit_ms["python"] + 100), "javascript": len(tests) * 3600}
    ctx.languages = ["python"]  # JS đã bị bỏ: ngôn ngữ không còn mở thì không tính
    assert set(steps.capacity_check(ctx, tests).exam_worst_case_ms) == {"python"}


def test_capacity_exam_worst_case_before_timing_uses_the_1000_ms_floor(toy_env):
    # lần kiểm đầu (ngay sau bước 3) chưa có giới hạn đo: dùng cận dưới 1000 ms (giới hạn thật >= 1000), nên hỏng sớm trước khi tốn lượt gọi judge
    python_only(toy_env)
    ctx = make_ctx(toy_env, None, small_config())
    steps.step1_convert(ctx)
    tests, _ = steps.step3_generate(ctx)
    assert ctx.timing is None
    assert steps.capacity_check(ctx, tests).exam_worst_case_ms == {"python": len(tests) * 1100}
    ctx.config.exam_max_worst_case_ms = len(tests) * 1100 - 1
    with pytest.raises(StepFailed, match=r"chấm xấu nhất vượt 90 s .*minimum time limit"):
        steps.capacity_check(ctx, tests)


def test_capacity_size_and_worst_case_problems_are_both_reported(toy_env):
    ctx, tests = prepare(toy_env)
    ctx.config.exam_max_body_bytes = 100_000
    ctx.config.exam_max_worst_case_ms = 1000
    with pytest.raises(StepFailed) as e:
        steps.capacity_check(ctx, tests)
    assert e.value.reason.startswith("test large quá lớn cho judge: ") and "chấm xấu nhất vượt 90 s" in e.value.reason


# ---------------------------------------------------------------------------------------------------------------- bước 5: kill rate

def test_kill_rate_math_excludes_equivalent(toy_env):
    ctx, tests = prepare(toy_env, run24=True)
    tests, report = steps.step5_kill(ctx, tests)
    assert isinstance(report, KillReport)
    # W = 10 lời giải sai của nguồn + 5 `wrong/*.py` (slow không tính) = 15; incorrect/002 lặp `range(1)` nên qua đường adapter (t = 1) nó ĐÚNG ở mọi input
    assert report.w_total == 15 and report.w_runnable == 15 and report.compile_failed == [] and report.not_run == []
    assert report.equivalent == ["solutions/incorrect/002.py"]
    assert report.denominator == 14 and report.killed == 14 and report.survivors == []
    assert report.kill_rate == report.kill_rate_round0 == 1.0 and report.rounds == 0 and report.targeted_tests == []
    assert report.by_origin["source"].model_dump() == dict(w=10, runnable=10, compile_failed=0, not_run=0, equivalent=1, killed=9, survivors=0)
    assert report.by_origin["claude"].model_dump() == dict(w=5, runnable=5, compile_failed=0, not_run=0, equivalent=0, killed=5, survivors=0)
    assert [r.model_dump() for r in report.round_history] == [dict(round=0, new_tests=0, killed=14, denominator=14, rate=1.0)]
    assert report.n_wrong == 14 + 1 and report.min_wrong == 5
    by_id = {s.id: s for s in report.solutions}
    assert by_id["solutions/incorrect/002.py"].outcome == "equivalent" and by_id["solutions/incorrect/002.py"].stress_differences == 0
    assert by_id["solutions/incorrect/002.py"].stress_compared == 306 and by_id["solutions/incorrect/002.py"].round is None
    assert by_id["wrong/overflow.py"].outcome == "killed" and by_id["wrong/overflow.py"].test == "edge/008" and by_id["wrong/overflow.py"].status == "wrong_answer"
    assert by_id["solutions/incorrect/006.py"].status == "runtime_error"  # IndexError ở n = 1
    assert "wrong/slow.py" not in by_id and report.languages == ["python"] and ctx.languages == ["python"]
    assert report.slow[0].id == "wrong/slow.py" and report.slow[0].died_in_large and report.slow[0].large_timeouts == 5
    assert len(tests) == 30


def test_kill_rate_denominator_with_extra_equivalent_and_survivor(toy_env):
    """Số học cụ thể: thêm một lời giải đúng nhưng viết khác (tương đương) và một lời giải sống sót không tương đương."""
    add_wrong(toy_env, "same_as_ref.py", "# kind: edge\n" + KADANE.format(tail=""))
    add_wrong(toy_env, "rare.py", "# kind: misread\n" + KADANE.format(tail="    if len(a) == 6 and a[0] == a[5]:\n        best += 1\n"))
    ctx, tests = prepare(toy_env, config=small_config(stress_small=600, kill_threshold=1.0, max_rounds=0))
    tests, report = _step5_allow_fail(ctx, tests)
    assert report.w_total == 17 and report.equivalent == ["solutions/incorrect/002.py", "wrong/same_as_ref.py"]
    assert report.denominator == 15 and report.killed == 14 and report.survivors == ["wrong/rare.py"]
    assert report.kill_rate == report.kill_rate_round0 == pytest.approx(14 / 15) and report.rounds == 0


def _step5_allow_fail(ctx, tests):
    try:
        return steps.step5_kill(ctx, tests)
    except StepFailed as e:
        return tests, e.partial


def test_survivor_gets_targeted_test_and_dies_next_round(toy_env):
    add_wrong(toy_env, "rare.py", "# kind: misread\n" + KADANE.format(tail="    if len(a) == 6 and a[0] == a[5]:\n        best += 1\n"))
    ctx, tests = prepare(toy_env, config=small_config(stress_small=600))
    before = len(tests)
    assert not any(len(t["inputs"][0]) == 6 and t["inputs"][0][0] == t["inputs"][0][5] for t in tests)  # bộ test ban đầu không chạm lỗi
    out, report = steps.step5_kill(ctx, tests)
    assert out is tests and len(tests) > before  # thêm tại chỗ
    assert report.kill_rate_round0 == pytest.approx(14 / 15) and report.kill_rate == 1.0 and report.rounds == 1 and report.survivors == []
    assert [(h.round, h.new_tests, h.killed) for h in report.round_history] == [(0, 0, 14), (1, len(tests) - before, 15)]
    new = tests[before:]
    assert 1 <= len(new) <= 3 and report.targeted_tests == [t["id"] for t in new]
    for t in new:
        assert t["group"] == "edge" and t["origin"] == "targeted" and t["covers"] == "targeted:wrong/rare.py" and t["id"].startswith("edge/")
        a = t["inputs"][0]
        assert len(a) == 6 and a[0] == a[5] and t["expected"] == ctx.stress.small_ref_a[ctx.stress.small.index(t["inputs"])]  # expected từ ref_a
        assert steps._case_problem(ctx, *_sig(ctx), t["inputs"], t["expected"]) is None  # đã qua validator và đúng chữ ký
    assert [t["id"] for t in new][0] == "edge/013"  # nối tiếp 12 test edge
    solution = {s.id: s for s in report.solutions}["wrong/rare.py"]
    assert solution.outcome == "killed" and solution.round == 1 and solution.test == new[0]["id"] and solution.targeted == [t["id"] for t in new]
    assert all(ctx.brute_values[t["id"]] == t["expected"] for t in new)  # brute đã chạy đúng input đó: bằng chứng cho bước 6


def _sig(ctx):
    from judge.types import parse_type

    return [parse_type(p.type) for p in ctx.problem.meta.signature.params], parse_type(ctx.problem.meta.signature.returns)


def test_targeted_tests_are_the_smallest_distinguishing_inputs(toy_env):
    add_wrong(toy_env, "rare.py", "# kind: misread\n" + KADANE.format(tail="    if len(a) == 6 and a[0] == a[5]:\n        best += 1\n"))
    ctx, tests = prepare(toy_env, config=small_config(stress_small=2000))
    before = len(tests)
    _, report = steps.step5_kill(ctx, tests)
    new = tests[before:]
    assert len(new) == 3 and report.rounds == 1  # tối đa 3 input phân biệt mỗi vòng
    hits = sorted({steps._key(x) for x in ctx.stress.small if len(x[0]) == 6 and x[0][0] == x[0][5]}, key=lambda k: (len(k), k))
    assert len(hits) > 6  # nhiều input phân biệt hơn số được chọn
    assert [steps._key(t["inputs"]) for t in new] == hits[:3] or sorted(len(steps._key(t["inputs"])) for t in new) == [len(k) for k in hits[:3]]  # ưu tiên input nhỏ


def test_large_only_bug_not_marked_equivalent(toy_env):
    add_wrong(toy_env, "big_only.py", "# kind: overflow\n" + KADANE.format(tail="    if 1500 < len(a) < 2000:\n        best -= 1\n"))
    # bộ test ban đầu (large n = 2000 đúng) không chạm lỗi; chỉ stress_large (n ∈ [1900, 2000]) chạm
    ctx, tests = prepare(toy_env, config=small_config(kill_threshold=1.0))
    tests, report = steps.step5_kill(ctx, tests)
    sol = {s.id: s for s in report.solutions}["wrong/big_only.py"]
    assert "wrong/big_only.py" not in report.equivalent and sol.stress_differences > 0 and sol.outcome == "killed" and sol.round == 1
    assert report.kill_rate_round0 == pytest.approx(14 / 15) and report.kill_rate == 1.0
    targeted = [t for t in tests if t["origin"] == "targeted"]
    assert targeted and all(len(t["inputs"][0]) >= 1900 for t in targeted)  # chỉ input lớn mới phân biệt được
    assert [t["id"] for t in targeted] == [f"large/{n:03d}" for n in range(6, 6 + len(targeted))] and {t["group"] for t in targeted} == {"large"}  # I1: input lớn → nhóm large
    assert not hasattr(ctx, "large_targeted")
    for t in targeted:  # I6: sinh lại được từ luồng stress
        assert t["regen"] == {"stream": "stress-large", "index": ctx.stress.large.index(t["inputs"])} and t["covers"] == "targeted:wrong/big_only.py"
    assert not any(t["id"] in ctx.brute_values for t in targeted)  # brute không chạy trên input lớn
    # không có stress_large thì lời giải này bị coi nhầm là tương đương: chính stress lớn mới bắt được
    ctx2, tests2 = prepare(_copy_env(toy_env), config=small_config(stress_large=0, kill_threshold=1.0))
    _, report2 = steps.step5_kill(ctx2, tests2)
    assert "wrong/big_only.py" in report2.equivalent and report2.denominator == 14


def _copy_env(env):
    import shutil

    from .toy import ToyEnv

    root, data = env.problems_root.parent / "p2", env.data_dir.parent / "d2"
    shutil.copytree(env.problems_root, root)
    shutil.copytree(env.data_dir, data)
    return ToyEnv(root, data)


def _flaky_env(toy_env, rounds_cfg: int):
    """Lời giải sai ở lần đầu thấy mỗi input stress (timeout) nhưng đúng khi gặp lại: test có mục tiêu không bao giờ diệt được nó."""
    add_wrong(toy_env, "flaky.py", "# kind: misread\n" + KADANE.format(tail=""))
    ctx, tests = prepare(toy_env, config=small_config(max_rounds=rounds_cfg))
    code = (toy_env.dir / "wrong" / "flaky.py").read_text(encoding="utf-8")
    reregister(ctx)
    ctx.judge.labels[code] = "flaky"
    keys = {tuple(t["inputs"][0]) for t in tests}
    seen: set = set()

    def flaky(inputs):
        key = tuple(inputs[0])
        if key in keys or key in seen:
            return 5
        seen.add(key)
        return 9999

    ctx.judge.time_ms["flaky"] = flaky
    return ctx, tests


def test_kill_stops_after_3_rounds(toy_env):
    """Mặc định đúng spec: tối đa 3 vòng sinh test có mục tiêu; lời giải sống sót mà test có mục tiêu không bao giờ diệt được → bỏ bài sau vòng 3."""
    assert VerifyConfig().max_rounds == 3
    ctx, tests = _flaky_env(toy_env, VerifyConfig().max_rounds)
    before = len(tests)
    with pytest.raises(StepFailed, match=r"kill rate 93\.3% \(14/15\) is below 95% after 3 targeted rounds") as e:
        steps.step5_kill(ctx, tests)
    assert e.value.partial.rounds == 3 and len(tests) - before == 9 and e.value.partial.survivors == ["wrong/flaky.py"]


@pytest.mark.parametrize("max_rounds, rounds", [(1, 1), (2, 2), (5, 5)])
def test_kill_stops_after_max_rounds(toy_env, max_rounds, rounds):
    ctx, tests = _flaky_env(toy_env, max_rounds)
    before = len(tests)
    with pytest.raises(StepFailed, match=rf"kill rate 93\.3% \(14/15\) is below 95% after {rounds} targeted rounds") as e:
        steps.step5_kill(ctx, tests)
    report = e.value.partial
    assert report.rounds == rounds and report.kill_rate == pytest.approx(14 / 15) == report.kill_rate_round0 and report.survivors == ["wrong/flaky.py"]
    assert len(tests) - before == 3 * rounds and len(report.targeted_tests) == 3 * rounds and len(report.round_history) == rounds + 1
    assert [h.new_tests for h in report.round_history] == [0] + [3] * rounds


def test_kill_stops_early_when_the_threshold_is_met(toy_env):
    add_wrong(toy_env, "rare.py", "# kind: misread\n" + KADANE.format(tail="    if len(a) == 6 and a[0] == a[5]:\n        best += 1\n"))
    ctx, tests = prepare(toy_env, config=small_config(stress_small=600, kill_threshold=14 / 15, max_rounds=3))
    _, report = steps.step5_kill(ctx, tests)  # 14/15 đã đạt ngưỡng ở vòng 0: không sinh test có mục tiêu
    assert report.rounds == 0 and report.targeted_tests == [] and report.survivors == ["wrong/rare.py"] and report.kill_rate == pytest.approx(14 / 15)


def test_kill_fails_below_the_threshold_with_rounds_disabled(toy_env):
    add_wrong(toy_env, "rare.py", "# kind: misread\n" + KADANE.format(tail="    if len(a) == 6 and a[0] == a[5]:\n        best += 1\n"))
    ctx, tests = prepare(toy_env, config=small_config(stress_small=600, max_rounds=0))
    with pytest.raises(StepFailed, match=r"kill rate 93\.3% .* after 0 targeted rounds"):
        steps.step5_kill(ctx, tests)


def test_slow_python_must_die_in_large(toy_env):
    ctx, tests = prepare(toy_env)
    _, report = steps.step5_kill(ctx, tests)  # slow.py thật (O(n³)) + giờ mô phỏng 2n ms: timeout ở cả 5 test large
    assert report.slow[0].died_in_large and report.slow[0].large_timeouts == 5
    fast_slow(toy_env)  # từ đây slow.py chạy THẬT trên n = 2000: dùng bản nhanh
    ctx, tests = prepare(_copy_env(toy_env))
    ctx.judge.time_ms["slow"] = 5  # không bao giờ quá hạn: test large chưa đủ lớn
    with pytest.raises(StepFailed, match=r"test large chưa đủ lớn: wrong/slow\.py does not time out on any large test") as e:
        steps.step5_kill(ctx, tests)
    assert e.value.partial.slow[0].large_timeouts == 0 and not e.value.partial.slow[0].died_in_large and e.value.partial.kill_rate == 1.0
    # chỉ timeout ở nhóm KHÁC large cũng không đủ
    ctx.judge.time_ms["slow"] = lambda inputs: 5000 if len(inputs[0]) < 100 else 5
    with pytest.raises(StepFailed, match="test large chưa đủ lớn") as e:
        steps.step5_kill(ctx, tests)
    assert e.value.partial.slow[0].timeout_tests > 0 and e.value.partial.slow[0].large_timeouts == 0


def test_slow_only_checks_large_without_measuring_kill(toy_env):
    add_wrong(toy_env, "rare.py", "# kind: misread\n" + KADANE.format(tail="    if len(a) == 6 and a[0] == a[5]:\n        best += 1\n"))  # sống sót: bản rút gọn không quan tâm
    ctx, tests = prepare(toy_env)
    n_tests = len(tests)
    report = steps.step5_slow_only(ctx, tests)
    assert [(r.id, r.died_in_large, r.large_timeouts) for r in report.slow] == [("wrong/slow.py", True, 5)]
    assert len(tests) == n_tests and report.languages == ctx.languages
    fast_slow(toy_env)
    ctx, tests = prepare(_copy_env(toy_env))
    ctx.judge.time_ms["slow"] = 5  # không bao giờ quá hạn: test large chưa đủ lớn — bản rút gọn vẫn phải đánh trượt
    with pytest.raises(StepFailed, match=r"test large chưa đủ lớn: wrong/slow\.py does not time out on any large test") as e:
        steps.step5_slow_only(ctx, tests)
    assert not e.value.partial.slow[0].died_in_large


def test_slow_python_must_not_be_wrong_anywhere(toy_env):
    (toy_env.dir / "wrong" / "slow.py").write_text("# kind: slow\ndef solution(a):\n    return max(a)\n", encoding="utf-8")
    ctx, tests = prepare(toy_env)
    with pytest.raises(StepFailed, match=r"wrong/slow\.py must be correct but slow, yet it gives wrong_answer on \d+ tests \(first: sample/001\)"):
        steps.step5_kill(ctx, tests)


def test_survivors_without_complete_evidence_are_listed_as_unverified(toy_env):
    """I2: không so được input stress nào (stress_small = stress_large = 0) thì không có gì để gọi là tương đương."""
    ctx, tests = prepare(toy_env, config=small_config(stress_small=0, stress_large=0, kill_threshold=0.5))
    _, report = steps.step5_kill(ctx, tests)
    assert report.equivalent == [] and report.unverified == ["solutions/incorrect/002.py"] and report.denominator == 15 and report.kill_rate == pytest.approx(14 / 15)


def test_a_slow_python_solution_is_required(toy_env):
    (toy_env.dir / "wrong" / "slow.py").unlink()
    ctx, tests = prepare(toy_env)
    with pytest.raises(StepFailed, match="no correct-but-slow python solution"):
        steps.step5_kill(ctx, tests)


def test_slow_counts_toward_the_wrong_minimum(toy_env):
    ctx, tests = prepare(toy_env, config=small_config(min_wrong=16))  # 14 + slow = 15
    with pytest.raises(StepFailed, match=r"only 15 usable wrong solutions \(need at least 16"):
        steps.step5_kill(ctx, tests)
    ctx.config.min_wrong = 15
    assert steps.step5_kill(ctx, tests)[1].n_wrong == 15


def _unsafe_test(tid: str = "edge/099", inputs: "list | None" = None, expected: object = 5) -> dict:
    return {"id": tid, "group": "edge", "inputs": inputs if inputs is not None else [[2**60, 1]], "expected": expected, "covers": "x", "origin": "targeted"}


def test_js_unsafe_reason_names_the_test_or_stress_input():
    safe = {"id": "basic/001", "group": "basic", "inputs": [[2**53 - 1, -(2**53 - 1)]], "expected": 2**53 - 1, "covers": "", "origin": "generator"}
    assert steps.js_unsafe_reason([safe], [[1, 2]], [[2**53 - 1]]) is None  # đúng biên an toàn
    assert steps.js_unsafe_reason([safe, _unsafe_test()]).startswith("test edge/099 has an integer beyond ±(2^53 − 1) in its inputs")
    assert "in its expected output" in steps.js_unsafe_reason([_unsafe_test(inputs=[[1]], expected=[[2**53]])])  # lồng sâu cũng bị bắt
    assert steps.js_unsafe_reason([safe], [[1], [-(2**53)]], []).startswith("stress-small/0002 ")
    assert steps.js_unsafe_reason([safe], [], [[1], [1], [2**70]]).startswith("stress-large/0003 ")
    assert steps.js_unsafe_reason([_unsafe_test(inputs=[[1.5, True]], expected=1e300)]) is None  # float / bool không phải số nguyên của JS


@needs_node
def test_step5_unsafe_integer_in_a_targeted_or_late_test_drops_javascript_without_running_it(toy_env):
    ctx, tests = prepare(toy_env, js=True, run24=True)
    assert ctx.open_languages == ["python", "javascript"]
    tests.append(_unsafe_test(inputs=[[2**60, -5, 3]], expected=2**60))  # như một test có mục tiêu sinh từ ca gốc: đến sau đo giờ
    ctx.judge.calls.clear()
    _, report = steps.step5_kill(ctx, tests)  # không StepFailed vì 422 của slow.js
    assert report.languages == ["python"] and "edge/099" in report.languages_dropped["javascript"] and ctx.open_languages == ["python"]
    assert [r.language for r in report.slow] == ["python"] and not [c for c in ctx.judge.calls if c.language == "javascript"]


@needs_node
def test_fairness_unsafe_integer_drops_javascript_without_sending_it(toy_env):
    ctx, tests = prepare(toy_env, js=True, run24=True)
    steps.step5_kill(ctx, tests)
    assert ctx.open_languages == ["python", "javascript"]
    tests.append(_unsafe_test(inputs=[[2**60, -5, 3]], expected=2**60))
    ctx.judge.calls.clear()
    report = steps.fn_fairness(ctx, tests)
    assert [(i.id, i.language) for i in report.items] == [("refs/ref_a.py", "python"), ("variant/solution_check.py", "python")]
    assert ctx.open_languages == ["python"] and ctx.languages_dropped["javascript"].startswith("exam path: test edge/099 has an integer beyond")
    assert not [c for c in ctx.judge.calls if c.language == "javascript"]


@needs_node
def test_measure_time_unsafe_integer_in_a_stress_input_drops_javascript(toy_env):
    ctx = make_ctx(toy_env, None, small_config())
    slow_corpus(ctx)
    steps.step1_convert(ctx)
    tests, _ = steps.step3_generate(ctx)
    small, large = steps._gen_stress_inputs(ctx)
    small[3] = [[2**55]]  # input stress nhỏ có số JS không biểu diễn được (test đã sinh thì an toàn)
    steps.measure_time(ctx, tests)
    assert ctx.open_languages == ["python"] and ctx.languages_dropped["javascript"].startswith("stress-small/0004 ") and set(ctx.timing.time_limit_ms) == {"python"}


@needs_node
def test_slow_js_survivor_disables_js(toy_env):
    ctx, tests = prepare(toy_env, js=True)
    _, report = steps.step5_kill(ctx, tests)  # slow.js bị timeout ở large: JS giữ
    assert report.languages == ["python", "javascript"] and report.languages_dropped == {} and ctx.open_languages == ["python", "javascript"]
    assert [(r.id, r.language, r.died_in_large) for r in report.slow] == [("wrong/slow.py", "python", True), ("wrong/slow.js", "javascript", True)]
    fast_slow(toy_env)  # từ đây slow.js chạy THẬT trên n = 2000: dùng bản nhanh
    reregister(ctx)
    ctx.judge.time_ms["slow:javascript"] = 5  # slow.js sống sót ở large
    tests_before = json.loads(json.dumps(tests))
    _, report = steps.step5_kill(ctx, tests)  # không fail: chỉ bỏ JS, ghi lý do
    assert report.languages == ["python"] and set(report.languages_dropped) == {"javascript"} and "wrong/slow.js" in report.languages_dropped["javascript"]
    assert ctx.languages == ["python"] and ctx.open_languages == ["python"] and tests == tests_before
    assert json.loads((toy_env.dir / "problem.json").read_text())["languages"] == ["python", "javascript"]  # problem.json KHÔNG bị sửa


@needs_node
def test_slow_js_wrong_answer_drops_javascript_instead_of_failing(toy_env):
    """M4: một slow.js trả sai không làm hỏng bài (bài vẫn mở cho Python): chỉ bỏ javascript, ghi lý do."""
    (toy_env.dir / "wrong" / "slow.js").write_text("// kind: slow\nfunction solution(a) { return 1; }\n", encoding="utf-8")
    ctx, tests = prepare(toy_env, js=True)
    _, report = steps.step5_kill(ctx, tests)
    assert report.languages == ["python"] and "wrong/slow.js must be correct but slow" in report.languages_dropped["javascript"] and ctx.open_languages == ["python"]


@needs_node
def test_javascript_without_a_slow_js_is_dropped(toy_env):
    """I4: không có slow.js thì không có gì chứng minh test large đủ lớn cho JavaScript → bỏ javascript (không giữ mở)."""
    (toy_env.dir / "wrong" / "slow.js").unlink()
    ctx, tests = prepare(toy_env, js=True)
    _, report = steps.step5_kill(ctx, tests)
    assert report.languages == ["python"] and report.languages_dropped["javascript"].startswith("no wrong/slow.js") and [r.language for r in report.slow] == ["python"]


def test_non_slow_js_wrong_solutions_are_listed_as_excluded(toy_env):
    """M1: `wrong/*.js` không `slow` không vào W (spec 12b ý 3: kill rate chỉ tính Python và stdin của nguồn): liệt kê trong báo cáo."""
    (toy_env.dir / "wrong" / "off.js").write_text("// kind: off_by_one\nfunction solution(a) { return a[0]; }\n", encoding="utf-8")
    (toy_env.dir / "wrong" / "dup.js").write_text("// kind: duplicates\nfunction solution(a) { return a[1]; }\n", encoding="utf-8")
    ctx, tests = prepare(toy_env)  # chỉ Python: không chạy JS
    _, report = steps.step5_kill(ctx, tests)
    assert report.excluded_javascript == ["wrong/dup.js", "wrong/off.js"] and report.w_total == 15 and not {s.id for s in report.solutions} & set(report.excluded_javascript)


def test_baseline_uses_same_denominator(toy_env):
    """C1: lời giải mà một ca gốc đã chuyển diệt được KHÔNG bao giờ là "tương đương": ở lại mẫu số, ca đó thành test có mục tiêu `targeted:orig:<id>`, vòng sau nó chết."""
    sid = orig_killer(toy_env)
    ctx, tests = prepare(toy_env)
    before = len(tests)
    _, report = steps.step5_kill(ctx, tests)
    assert report.equivalent == ["solutions/incorrect/002.py"] and report.equivalent_killed_by_original == []
    assert report.denominator == 15 and report.baseline_original.denominator == report.baseline_generated.denominator == 15
    assert report.kill_rate_round0 == pytest.approx(14 / 15) and report.rounds == 1 and report.kill_rate == 1.0 and report.survivors == []
    by_id = {s.id: s for s in report.solutions}
    assert by_id[sid].outcome == "killed" and by_id[sid].round == 1 and by_id[sid].baseline_original is True and by_id[sid].targeted == ["edge/013"]
    new = tests[before:]
    assert [(t["id"], t["group"], t["origin"], t["covers"], t["inputs"], t["expected"]) for t in new] == [("edge/013", "edge", "targeted", f"targeted:orig:{sid}", [[10, -3, 10, -3, 10]], 24)]
    assert "regen" not in new[0] and report.targeted_tests == ["edge/013"]
    assert report.baseline_original.killed == 12 and report.baseline_original.rate == pytest.approx(12 / 15) and report.baseline_original.by_origin == {"source": 8, "claude": 4}
    assert report.baseline_generated.killed == 12 and (report.baseline_original.cases, report.baseline_generated.cases) == (14, 25)
    assert report.kill_rate > report.baseline_original.rate  # test của mình mạnh hơn test gốc: 15/15 so với 12/15


def test_original_case_killer_becomes_a_targeted_test_even_when_the_threshold_is_met(toy_env):
    """m1: ca gốc diệt được một lời giải sống sót LUÔN thành test có mục tiêu, kể cả khi vòng 0 đã đạt ngưỡng (một vòng thêm chỉ cho các ca đó)."""
    sid = orig_killer(toy_env)
    ctx, tests = prepare(toy_env, config=small_config(kill_threshold=0.9))
    _, report = steps.step5_kill(ctx, tests)  # 14/15 = 93,3 % đã đạt 90 %, nhưng ca gốc [10, -3, 10, -3, 10] diệt được 010
    assert report.kill_rate_round0 == pytest.approx(14 / 15) and report.rounds == 1 and report.kill_rate == 1.0 and report.survivors == []
    assert [(h.round, h.new_tests, h.killed) for h in report.round_history] == [(0, 0, 14), (1, 1, 15)]
    assert report.equivalent == ["solutions/incorrect/002.py"] and report.denominator == 15 and report.original_killers_unresolved == []
    by_id = {s.id: s for s in report.solutions}
    assert by_id[sid].outcome == "killed" and by_id[sid].round == 1 and by_id[sid].targeted == ["edge/013"] and report.targeted_tests == ["edge/013"]
    assert tests[-1]["covers"] == f"targeted:orig:{sid}" and tests[-1]["inputs"] == [[10, -3, 10, -3, 10]]


def test_original_case_killers_are_bounded_by_max_rounds_and_reported(toy_env):
    sid = orig_killer(toy_env)
    ctx, tests = prepare(toy_env, config=small_config(kill_threshold=0.9, max_rounds=0))
    _, report = steps.step5_kill(ctx, tests)  # hết vòng: không thêm test, nhưng báo lời giải còn bị ca gốc diệt
    assert report.rounds == 0 and report.survivors == [sid] and report.original_killers_unresolved == [sid] and report.targeted_tests == []


def test_above_the_threshold_only_original_cases_are_added(toy_env):
    """Đã đạt ngưỡng thì vòng thêm CHỈ có ca gốc diệt được lời giải: input stress lệch của cùng lời giải không sinh thêm test."""
    add_incorrect(toy_env, "010.py", stdin_code(KADANE_STDIN + "    print(best + (1 if a == [10, -3, 10, -3, 10] or (len(a) == 6 and a[0] == a[5]) else 0))\n"))
    ctx, tests = prepare(toy_env, config=small_config(stress_small=600, kill_threshold=0.9))
    before = len(tests)
    _, report = steps.step5_kill(ctx, tests)
    sol = {s.id: s for s in report.solutions}["solutions/incorrect/010.py"]
    assert sol.stress_differences > 3 and sol.original_differences == 1 and report.kill_rate_round0 == pytest.approx(14 / 15)  # có cả input stress lệch lẫn ca gốc
    assert [(t["inputs"], t["covers"]) for t in tests[before:]] == [([[10, -3, 10, -3, 10]], "targeted:orig:solutions/incorrect/010.py")] and sol.outcome == "killed"


def test_at_most_three_smallest_original_cases_become_targeted_tests(toy_env):
    cases = [[2, 2], [-1, 3, -1], [-4, -2, -9, -1], [10, -3, 10, -3, 10], [-4, -4, -1, -9, -3, -6]]  # 5 ca gốc, cỡ tăng dần
    add_incorrect(toy_env, "010.py", stdin_code(KADANE_STDIN + f"    print(best + (1 if a in {cases!r} else 0))\n"))
    ctx, tests = prepare(toy_env, config=small_config(kill_threshold=0.5))
    assert not any(t["inputs"][0] in cases for t in tests)  # bộ test ban đầu không chạm
    before = len(tests)
    _, report = steps.step5_kill(ctx, tests)
    assert [t["inputs"][0] for t in tests[before:]] == cases[:3] and [t["id"] for t in tests[before:]] == ["edge/013", "edge/014", "edge/015"]  # ≤ 3, nhỏ trước
    assert {t["covers"] for t in tests[before:]} == {"targeted:orig:solutions/incorrect/010.py"} and report.survivors == []


def _array_of_json_size(size: int) -> list[int]:
    """Mảng n = 2000 phần tử mà `_key([a])` dài ĐÚNG `size` ký tự (1 chữ số = 1 ký tự, 3 chữ số = 3 ký tự)."""
    extra = size - (4 + 2000 + 1999)  # 4 ký tự ngoặc + chữ số + dấu phẩy
    assert 0 <= extra <= 4000
    three, two = extra // 2, extra % 2
    return [100] * three + [10] * two + [1] * (2000 - three - two)


@pytest.mark.parametrize("delta, group", [(0, "large"), (-1, "edge")])
def test_original_case_goes_to_large_iff_it_is_as_big_as_the_smallest_large_test(toy_env, delta, group):
    """m3: ca gốc → `large` khi cỡ JSON của input >= cỡ của test large nhỏ nhất, ngược lại `edge` (cả hai bên của biên)."""
    probe, probe_tests = prepare(toy_env)
    floor = min(len(steps._key(t["inputs"])) for t in probe_tests if t["group"] == "large")
    a = _array_of_json_size(floor + delta)
    assert len(steps._key([a])) == floor + delta and len(steps._key([a])) > max(len(steps._key(x)) for x in steps._ensure_stress(probe).small)  # lớn hơn mọi input stress nhỏ
    best = cur = a[0]
    for x in a[1:]:
        cur = max(x, cur + x)
        best = max(best, cur)
    put_test(toy_env, "private", "003", f"1\n2000\n{' '.join(map(str, a))}\n", f"{best}\n")
    sid = "solutions/incorrect/010.py"
    add_incorrect(toy_env, "010.py", stdin_code(KADANE_STDIN + f"    print(best + (1 if a == {a!r} else 0))\n"))
    ctx, tests = prepare(_copy_env(toy_env))
    before = len(tests)
    _, report = steps.step5_kill(ctx, tests)
    new = tests[before:]
    assert [(t["group"], t["covers"], t["expected"]) for t in new] == [(group, f"targeted:orig:{sid}", best)] and new[0]["id"] == ("large/006" if group == "large" else "edge/013")
    assert "regen" not in new[0] and report.survivors == [] and {s.id: s for s in report.solutions}[sid].round == 1


def test_baseline_generated_adds_the_generated_tests(toy_env):
    # incorrect/010: sai ở đúng một ca generated hợp lệ (generated/001, ca 4) VÀ ở [BIG] * 50 (test của mình bắt được): không tương đương
    add_incorrect(toy_env, "010.py", stdin_code(KADANE_STDIN + "    print(best + (1 if a == [0, 2, 2, -2] or sum(a) == 50 * 10**9 else 0))\n"))
    ctx, tests = prepare(toy_env)
    _, report = steps.step5_kill(ctx, tests)
    by_id = {s.id: s for s in report.solutions}
    assert report.denominator == 15 and by_id["solutions/incorrect/010.py"].outcome == "killed"
    assert (by_id["solutions/incorrect/010.py"].baseline_original, by_id["solutions/incorrect/010.py"].baseline_generated) == (False, True)
    assert report.baseline_original.killed == 11 and report.baseline_generated.killed == 12  # chỉ baseline `+generated` thấy nó
    assert report.baseline_generated.rate == pytest.approx(12 / 15) and report.baseline_generated.by_origin == {"source": 8, "claude": 4}
    assert report.baseline_generated.cases > report.baseline_original.cases


def test_compile_failed_solutions_are_counted_and_excluded(toy_env):
    add_incorrect(toy_env, "010.py", "def broken(:\n")
    add_wrong(toy_env, "broken.py", "# kind: edge\ndef solution(a)\n    return 1\n")
    ctx, tests = prepare(toy_env)
    _, report = steps.step5_kill(ctx, tests)
    assert report.w_total == 17 and report.w_runnable == 15 and sorted(report.compile_failed) == ["solutions/incorrect/010.py", "wrong/broken.py"]
    assert report.denominator == 14 and report.killed == 14 and report.by_origin["source"].compile_failed == 1 and report.by_origin["claude"].compile_failed == 1
    by_id = {s.id: s for s in report.solutions}
    assert by_id["wrong/broken.py"].outcome == "compile_failed" and by_id["wrong/broken.py"].baseline_original is None


def test_oversized_tests_are_not_run_and_counted_per_solution(toy_env):
    ctx, tests = prepare(toy_env, run24=True)
    ctx.config.batch_bytes = 10_000  # large/001-004 (22 KB) không gửi được: "chưa chạy" cho từng lời giải, KHÔNG làm hỏng bước
    _, report = _step5_allow_fail(ctx, tests)
    by_id = {s.id: s for s in report.solutions}
    assert report.killed == 14  # vẫn bị diệt ở test khác
    assert all(s.not_run_tests == 4 for s in report.solutions)
    sol = by_id["solutions/incorrect/002.py"]  # I2: bằng chứng chưa đủ (6 input stress lớn 22 KB và 4 test không gửi được) thì KHÔNG "tương đương"
    assert sol.outcome == "survived" and sol.stress_not_run == 6 and sol.stress_compared == 300 and sol.not_run_tests == 4
    assert report.equivalent == [] and report.unverified == ["solutions/incorrect/002.py"] and report.survivors == ["solutions/incorrect/002.py"]
    assert report.denominator == 15 and report.kill_rate == pytest.approx(14 / 15)
    assert report.slow[0].not_run_tests == 4 and report.slow[0].large_timeouts == 1  # chỉ large/005 (6 KB) gửi được và timeout
    assert ctx.stats.oversized > 0


def test_a_solution_that_can_never_be_sent_is_not_run_and_excluded(toy_env):
    add_incorrect(toy_env, "010.py", "x = 1\n" * 50_000 + "print(0)\n")  # mã > 256 KiB: không gửi được
    ctx, tests = prepare(toy_env)
    _, report = steps.step5_kill(ctx, tests)
    assert report.not_run == ["solutions/incorrect/010.py"] and report.w_total == 16 and report.w_runnable == 15 and report.denominator == 14
    assert {s.id: s for s in report.solutions}["solutions/incorrect/010.py"].outcome == "not_run" and report.by_origin["source"].not_run == 1


def test_judge_failure_in_step5_is_step_failed_not_a_kill(toy_env):
    from judge.client import JudgeError

    ctx, tests = prepare(toy_env, run24=True)
    ctx.judge.fail_always(JudgeError(500, "checker exploded"))
    with pytest.raises(StepFailed, match="judge answered HTTP 500"):
        steps.step5_kill(ctx, tests)


def test_an_unavailable_judge_after_retries_is_an_environment_failure(toy_env):
    """I5: judge không tới được (503 sau khi thử lại) KHÔNG phải kết luận về bài: `EnvFailure` (vẫn là StepFailed cho ai chỉ bắt StepFailed)."""
    from judge.client import JudgeError, JudgeUnavailable

    ctx, tests = prepare(toy_env, run24=True)
    ctx.judge.fail_always(JudgeUnavailable(503, "runner down"))
    with pytest.raises(steps.EnvFailure, match="unavailable") as e:
        steps.step5_kill(ctx, tests)
    assert isinstance(e.value, StepFailed)
    ctx.judge.fail_always(JudgeError(500, "checker exploded"))  # lỗi khác của judge: kết luận ở mức bài, không phải môi trường
    with pytest.raises(StepFailed, match="HTTP 500") as e:
        steps.step5_kill(ctx, tests)
    assert not isinstance(e.value, steps.EnvFailure)


def test_step5_needs_the_time_limits(toy_env):
    python_only(toy_env)
    ctx = make_ctx(toy_env, config=small_config())
    tests, _ = steps.step3_generate(ctx)
    with pytest.raises(StepFailed, match="measure_time must run"):
        steps.step5_kill(ctx, tests)


def test_step5_uses_the_stdin_limit_for_source_solutions_and_the_measured_limit_for_functions(toy_env):
    ctx, tests = prepare(toy_env, run24=True)
    n = len(ctx.judge.calls)
    steps.step5_kill(ctx, tests)
    new = ctx.judge.calls[n:]
    assert {c.time_limit_ms for c in new if c.path == "/run_stdin"} == {ctx.timing.stdin_time_limit_ms}
    assert {c.time_limit_ms for c in new if c.path == "/run"} == {ctx.timing.time_limit_ms["python"]}


# ---------------------------------------------------------------------------------------------------------------- bước 6

def _break_corpus(env) -> None:
    """Sửa kho lời giải đúng của nguồn: 003 chậm (O(n³): mô phỏng ở `slow_corpus`), 004 sai ở `[7] * 9`, 005 sai ở đúng một test large, 006 sai ở `[0] * 8`. Test gốc không chạm các lỗi này."""
    base = env.work / "solutions" / "correct"
    put_solution(env, "correct", "004.py", (base / "004.py").read_text(encoding="utf-8").replace("    print(max(dp))", "    print(max(dp) + (1 if n == 9 and sum(a) == 63 else 0))"))
    put_solution(env, "correct", "005.py", (base / "005.py").read_text(encoding="utf-8").replace("    print(max(ends_here))", "    print(max(ends_here) - (1 if n == 2000 and a[0] == 10**9 and a[1] == 10**9 else 0))"))
    put_solution(env, "correct", "006.py", (base / "006.py").read_text(encoding="utf-8").replace("    print(best)", "    print(best + (1 if n == 8 and sum(a) == 0 and a[0] == 0 else 0))"))


def test_false_reject_classification(toy_env):
    """C2: mọi verdict khác pass / slow_only là loại nhầm và nằm trong tử số; `truly_wrong` chỉ là NHÃN (kèm bằng chứng) trên loại nhầm."""
    _break_corpus(toy_env)
    config = small_config(min_correct=3, false_reject_max=0.6)
    ctx, tests = prepare(toy_env, config=config, run24=False)
    ctx.judge.time_ms["brute"] = lambda inputs: 20_000 if len(inputs[0]) == 8 and not any(inputs[0]) else 5  # brute bỏ qua đúng test `[0] * 8`
    steps.step24_cross_check(ctx, tests)
    zero8 = next(t["id"] for t in tests if t["inputs"] == [[0] * 8])
    nine7 = next(t["id"] for t in tests if t["inputs"] == [[7] * 9])
    peak = next(t["id"] for t in tests if t["inputs"] == [[BIG] * 2000])
    assert zero8 in ctx.brute_skipped and nine7 in ctx.brute_values
    report = steps.step6_false_reject(ctx, tests)
    assert isinstance(report, FalseRejectReport)
    cs = lambda *n: [f"solutions/correct/00{i}.py" for i in n]  # noqa: E731
    assert report.passed == cs(0, 1, 2) and report.slow_only == cs(3)
    assert [f.id for f in report.false_reject] == cs(4, 5, 6)  # CẢ BA đều là loại nhầm
    assert [(f.label, f.evidence.test, f.evidence.rule) if f.evidence else (f.label, None, None) for f in report.false_reject] == [
        ("truly_wrong", nine7, "brute"), ("truly_wrong", peak, "corpus-majority"), (None, None, None),
    ]  # fmt: skip
    assert report.false_reject[1].evidence.detail.startswith("5 of 7 correct solutions agree with ref_a on this test") and report.truly_wrong == cs(4, 5)
    assert [(f.id, f.tests, f.failing) for f in report.false_reject][2] == (cs(6)[0], [zero8], 1)
    assert (report.corpus, report.source, report.extra_correct, report.evaluated, report.not_run, report.exclusions) == (7, 7, 0, 6, [], [])
    assert report.false_reject_rate == 0.5 and report.min_correct == 3 and report.false_reject_max == 0.6 and report.not_run_tests == 0
    assert (report.baseline_rejected, report.baseline_total, report.baseline_rate, report.baseline_reasons) == (0, 7, 0.0, {})  # I7: test gốc không loại ai


def test_truly_wrong_label_states_its_weakness_in_the_text_itself(toy_env):
    """m4: ai đọc report.json thấy ngay nhãn `truly_wrong` KHÔNG phải bằng chứng lời giải sai và cách loại trừ hợp lệ duy nhất."""
    _break_corpus(toy_env)
    ctx, tests = prepare(toy_env, config=small_config(min_correct=3, false_reject_max=0.6), run24=True)
    report = steps.step6_false_reject(ctx, tests)
    details = {f.evidence.rule: f.evidence.detail for f in report.false_reject if f.evidence}
    assert set(details) == {"brute", "corpus-majority"}
    for rule, text in details.items():
        assert "nhãn tham khảo" in text and "KHÔNG phải bằng chứng lời giải sai" in text and "chỉ loại trừ bằng step6_exclusions có lý do" in text, rule
    assert "brute ≡ ref_a theo cách dựng" in details["brute"] and "5 of 7 correct solutions agree" in details["corpus-majority"]


def test_every_non_pass_verdict_on_a_small_test_is_a_false_rejection(toy_env):
    """runtime_error / timeout ở test KHÔNG phải large cũng là loại nhầm (chỉ timeout ở large mới được miễn thành slow_only)."""
    base = toy_env.work / "solutions" / "correct"
    put_solution(toy_env, "correct", "004.py", (base / "004.py").read_text(encoding="utf-8").replace("    print(max(dp))", "    if n == 9 and sum(a) == 63:\n        raise SystemExit(2)\n    print(max(dp))"))
    ctx, tests = prepare(toy_env, config=small_config(false_reject_max=1.0, min_correct=1), run24=True)
    ctx.judge.labels[ctx.correct[5].code] = "slow_small"
    ctx.judge.time_ms["slow_small"] = lambda text: 5000 if int(text.split("\n", 2)[1]) == 9 else 5  # timeout ở test edge n = 9
    report = steps.step6_false_reject(ctx, tests)
    cs = lambda *n: [f"solutions/correct/00{i}.py" for i in n]  # noqa: E731
    assert report.passed == cs(0, 1, 2, 6) and report.slow_only == cs(3) and [f.id for f in report.false_reject] == cs(4, 5)
    assert report.evaluated == 6 and report.false_reject_rate == pytest.approx(2 / 6)


def test_step6_exclusions_are_the_only_way_to_exclude_a_correct_solution(toy_env):
    _break_corpus(toy_env)
    patch_problem(toy_env, step6_exclusions=[{"solution": "correct/004", "reason": "prints 1 more on [7]*9: reviewed against the source judge verdict (case 12)"}])
    ctx, tests = prepare(toy_env, config=small_config(min_correct=3, false_reject_max=0.5), run24=True)
    report = steps.step6_false_reject(ctx, tests)
    cs = lambda *n: [f"solutions/correct/00{i}.py" for i in n]  # noqa: E731
    assert [f.id for f in report.false_reject] == cs(5, 6) and report.slow_only == cs(3) and cs(4)[0] not in report.passed
    assert report.evaluated == 7 - 1 - 1 and report.false_reject_rate == pytest.approx(2 / 5)  # |C| − slow_only − |loại trừ|
    assert [(e.solution, e.reason.startswith("prints 1 more"), e.applied) for e in report.exclusions] == [(cs(4)[0], True, True)]


def test_step6_exclusion_of_an_unknown_solution_is_an_error(toy_env):
    patch_problem(toy_env, step6_exclusions=[{"solution": "correct/099", "reason": "x"}])
    ctx, tests = prepare(toy_env, run24=True)
    with pytest.raises(StepFailed, match=r"step6_exclusions: unknown solution correct/099"):
        steps.step6_false_reject(ctx, tests)


def test_false_reject_baseline_is_the_original_test_rejection_rate(toy_env):
    """I7: baseline = số lời giải đúng của nguồn bị test GỐC loại (bước 1, mọi lý do) / tổng kho trước khi lọc."""
    add_correct(toy_env, "007.py", stdin_code("    print(max(a))\n"))  # "đúng" theo nhãn nhưng sai output gốc
    ctx, tests = prepare(toy_env)
    report = steps.step6_false_reject(ctx, tests)
    assert (report.baseline_rejected, report.baseline_total, report.baseline_rate, report.baseline_reasons) == (1, 8, 0.125, {"wrong_answer": 1})
    assert report.corpus == 7 and report.evaluated == 6 and report.false_reject_rate == 0.0


def test_false_reject_fails_on_the_rate_and_on_the_minimum(toy_env):
    _break_corpus(toy_env)
    ctx, tests = prepare(toy_env, config=small_config(min_correct=3, false_reject_max=0.1))
    ctx.judge.time_ms["brute"] = lambda inputs: 20_000 if len(inputs[0]) == 8 and not any(inputs[0]) else 5
    steps.step24_cross_check(ctx, tests)
    with pytest.raises(StepFailed, match=r"3 of 6 correct solutions are falsely rejected \(50\.0% > 10%.*solutions/correct/004\.py on edge/") as e:
        steps.step6_false_reject(ctx, tests)
    assert len(e.value.partial.false_reject) == 3 and e.value.partial.evaluated == 6
    ctx.config.false_reject_max, ctx.config.min_correct = 1.0, 7  # |C| − slow_only − loại trừ = 6 < 7
    with pytest.raises(StepFailed, match=r"only 6 usable correct solutions after dropping 1 slow_only and 0 excluded from 7 \(need at least 7\)"):
        steps.step6_false_reject(ctx, tests)


def test_false_reject_clean_corpus_passes(toy_env):
    ctx, tests = prepare(toy_env, run24=True)
    report = steps.step6_false_reject(ctx, tests)
    assert len(report.passed) == 6 and report.slow_only == ["solutions/correct/003.py"] and report.truly_wrong == [] and report.false_reject == []
    assert report.evaluated == 6 and report.false_reject_rate == 0.0 and report.corpus == 7


def test_timeout_on_a_targeted_large_test_is_slow_only_without_any_special_case(toy_env):
    """I1: test có mục tiêu sinh từ input stress lớn nằm nhóm `large` nên lời giải đúng-nhưng-chậm timeout ở đó vẫn là slow_only theo quy tắc chung."""
    add_wrong(toy_env, "big_only.py", "# kind: overflow\n" + KADANE.format(tail="    if 1500 < len(a) < 2000:\n        best -= 1\n"))
    ctx, tests = prepare(toy_env, run24=True)
    steps.step5_kill(ctx, tests)
    targeted = [t for t in tests if t["origin"] == "targeted"]
    assert targeted and {t["group"] for t in targeted} == {"large"} and not hasattr(ctx, "large_targeted")
    report = steps.step6_false_reject(ctx, tests)
    assert report.slow_only == ["solutions/correct/003.py"] and report.false_reject == []


def test_a_slow_solution_that_is_also_wrong_is_not_slow_only(toy_env):
    ctx, tests = prepare(toy_env, run24=True)
    # 003 chậm nhưng ở test `edge/008` ([BIG] * 50) còn trả sai → trượt ngoài `large`: loại nhầm (có nhãn truly_wrong), không được miễn
    ctx.correct[3].code = ctx.correct[3].code.replace("print(max(", "print((1 if n == 50 else 0) + max(")
    reregister(ctx)
    ctx.judge.labels[ctx.correct[3].code] = "slow_correct"
    with pytest.raises(StepFailed, match="falsely rejected") as e:
        steps.step6_false_reject(ctx, tests)
    report = e.value.partial
    assert "solutions/correct/003.py" not in report.slow_only and [(f.id, f.label, f.evidence.rule) for f in report.false_reject] == [("solutions/correct/003.py", "truly_wrong", "brute")]


def test_step6_needs_5_correct(toy_env):
    ctx, tests = prepare(toy_env, run24=True)
    full = list(ctx.correct)
    ctx.correct = [full[i] for i in (0, 1, 2, 4)]  # 4 lời giải đúng, không có extra_correct
    with pytest.raises(StepFailed, match=r"only 4 usable correct solutions after dropping 0 slow_only and 0 excluded from 4 \(need at least 5\)"):
        steps.step6_false_reject(ctx, tests)
    # thêm `extra_correct/*.py` (LLM viết, đã qua stress với brute) → đủ 5
    (toy_env.dir / "extra_correct").mkdir()
    (toy_env.dir / "extra_correct" / "e1.py").write_text(KADANE.format(tail=""), encoding="utf-8")
    reregister(ctx)
    report = steps.step6_false_reject(ctx, tests)
    assert (report.corpus, report.source, report.extra_correct, report.evaluated, report.extra_stress_inputs) == (5, 4, 1, 5, 300)
    assert report.passed[-1] == "extra_correct/e1.py"
    ctx.correct = full[:5] + [full[6]]  # nguồn đủ 5: extra_correct bị bỏ qua (và không bị chạy stress)
    assert steps.step6_false_reject(ctx, tests).extra_correct == 0


def test_extra_correct_is_ignored_when_the_source_has_enough(toy_env):
    (toy_env.dir / "extra_correct").mkdir()
    (toy_env.dir / "extra_correct" / "e1.py").write_text(KADANE.format(tail=""), encoding="utf-8")
    ctx, tests = prepare(toy_env, run24=True)
    report = steps.step6_false_reject(ctx, tests)
    assert report.extra_correct == 0 and report.corpus == 7 and report.extra_stress_inputs == 0


def test_extra_correct_must_agree_with_brute_on_stress(toy_env):
    (toy_env.dir / "extra_correct").mkdir()
    (toy_env.dir / "extra_correct" / "e1.py").write_text(KADANE.format(tail="    if len(a) == 5 and a[0] == 3:\n        best += 1\n"), encoding="utf-8")
    ctx, tests = prepare(toy_env, run24=True)
    ctx.correct = ctx.correct[:4]
    with pytest.raises(StepFailed, match=r"extra_correct \(extra_correct/e1\.py\) differs from brute on \d+ of 300 stress inputs"):
        steps.step6_false_reject(ctx, tests)


def test_step6_counts_not_run_tests_and_skips_unsendable_solutions(toy_env):
    ctx, tests = prepare(toy_env, run24=True)
    ctx.config.batch_bytes = 10_000
    report = steps.step6_false_reject(ctx, tests)
    assert report.not_run_tests == 7 * 4 and len(report.passed) == 6 and report.slow_only == ["solutions/correct/003.py"]  # large/001-004 (22 KB) không gửi được; large/005 (6 KB) gửi được và 003 timeout ở đó
    ctx.correct[0].code = "x = 1\n" * 50_000  # mã > 256 KiB
    report = steps.step6_false_reject(ctx, tests)
    assert report.not_run == ["solutions/correct/000.py"] and report.corpus == 6


def test_step6_baseline_leaves_out_source_solutions_that_could_not_be_run(toy_env):
    # #31/#32: lời giải nguồn quá cỡ ở bước 1 không có phán quyết nào của test gốc, nên không vào mẫu số của baseline
    ctx, tests = prepare(toy_env, run24=True)
    assert ctx.step1.source_correct_total == 7
    ctx.step1 = ctx.step1.model_copy(update={"source_correct_not_run": 2, "source_correct_not_run_ids": ["solutions/correct/005.py", "solutions/correct/006.py"]})
    report = steps.step6_false_reject(ctx, tests)
    assert (report.baseline_rejected, report.baseline_total, report.baseline_rate) == (0, 5, 0.0)


@pytest.mark.parametrize("not_run, fails", [(0, False), (2, True)])
def test_gate_corpus_excludes_not_run_solutions_from_the_denominator(toy_ctx, not_run, fails):
    # 2 / 20 = 10 % không vượt ngưỡng; bỏ 2 lời giải chưa chạy khỏi mẫu số thì 2 / 18 = 11,1 % vượt
    report = _step1(toy_ctx).model_copy(update={"source_correct_total": 20, "source_correct_not_run": not_run, "source_correct_bad_reasons": {"wrong_answer": 2}})
    if fails:
        with pytest.raises(StepFailed, match=r"2 of 18 source-correct"):
            steps.gate_corpus(toy_ctx, report)
    else:
        steps.gate_corpus(toy_ctx, report)


def test_step6_a_corrupted_test_makes_every_solution_a_false_rejection_without_a_label(toy_env):
    """Nếu `expected` của test sai (brute không còn đồng ý) thì mọi lời giải đúng trượt ở đó là loại nhầm VÀ không có nhãn truly_wrong."""
    ctx, tests = prepare(toy_env, config=small_config(false_reject_max=1.0, min_correct=1), run24=True)
    bad = next(t for t in tests if t["group"] == "basic")
    bad["expected"] = bad["expected"] + 7  # test hỏng sau khi bước 2/4 đã ghi nhận brute ≡ ref_a
    report = steps.step6_false_reject(ctx, tests)
    # cả 003 (chậm ở large NHƯNG còn trượt basic): timeout ở large không phải bằng chứng sai, nên nó cũng là loại nhầm không nhãn, không phải slow_only
    assert report.passed == [] and report.truly_wrong == [] and len(report.false_reject) == 7 and report.slow_only == []
    assert {f.tests[0] for f in report.false_reject} == {bad["id"]} and {f.label for f in report.false_reject} == {None}


def test_step6_majority_rule_needs_a_majority_of_the_corpus(toy_env):
    """Test large mà ĐA SỐ kho không khớp ref_a (expected hỏng): các lời giải trượt ở đó là loại nhầm không nhãn."""
    ctx, tests = prepare(toy_env, config=small_config(false_reject_max=1.0, min_correct=1), run24=True)
    bad = next(t for t in tests if t["id"] == "large/002")
    bad["expected"] += 1
    report = steps.step6_false_reject(ctx, tests)
    assert report.truly_wrong == [] and report.passed == [] and len(report.false_reject) == 6 and {f.tests[0] for f in report.false_reject} == {"large/002"}
    assert {f.label for f in report.false_reject} == {None} and report.slow_only == ["solutions/correct/003.py"]  # 003 chỉ timeout ở large (kể cả test hỏng): vẫn "chậm"
    assert report.false_reject_rate == 1.0


# ---------------------------------------------------------------------------------------------------------------- fairness

@needs_node
def test_fairness_runs_every_correct_reference_through_the_exam_path(toy_env):
    (toy_env.dir / "extra_correct").mkdir()
    (toy_env.dir / "extra_correct" / "e1.py").write_text(KADANE.format(tail=""), encoding="utf-8")
    ctx, tests = prepare(toy_env, js=True, run24=True)
    steps.step5_kill(ctx, tests)
    ctx.judge.record_requests = True
    n = len(ctx.judge.calls)
    report = steps.fn_fairness(ctx, tests)
    assert isinstance(report, FairnessReport) and report.requests == 1
    assert [(i.id, i.language, i.score, i.failing_groups) for i in report.items] == [
        ("refs/ref_a.py", "python", 100, []), ("refs/ref_a.js", "javascript", 100, []), ("extra_correct/e1.py", "python", 100, []), ("variant/solution_check.py", "python", 100, []),
    ]  # fmt: skip
    new = ctx.judge.calls[n:]
    assert len(new) == 4 and {c.path for c in new} == {"/run"} and {c.tests for c in new} == {30}
    for call in new:
        req = call.request
        assert req["reveal"] == [] and req["memory_mb"] == 256 and all("expected" in t and t["expected"] is not None for t in req["tests"])
        assert req["time_limit_ms"] == ctx.timing.time_limit_ms[req["language"]]
        assert {t["group"] for t in req["tests"]} == {"sample", "basic", "edge", "large"} and req["checker"] == {"type": "exact", "rel_tol": 1e-06, "abs_tol": 1e-06}


def test_fairness_skips_javascript_when_it_was_dropped(toy_env):
    ctx, tests = prepare(toy_env, run24=True)
    steps.step5_kill(ctx, tests)
    assert [(i.id, i.language) for i in steps.fn_fairness(ctx, tests).items] == [("refs/ref_a.py", "python"), ("variant/solution_check.py", "python")]


@needs_node
def test_fairness_drops_javascript_when_ref_a_js_fails_the_exam_path(toy_env):
    """m2: ref_a.js sai ở đường chấm thi (ở đây chỉ nhóm `sample`: đo giờ không chạy nhóm đó nên qua được) → bỏ javascript kèm lý do, KHÔNG làm hỏng bài; Python vẫn phải đạt."""
    (toy_env.dir / "refs" / "ref_a.js").write_text("function solution(a) { if (a.length === 1 && a[0] === 5) return 6;\n let b = a[0], c = a[0]; for (let i = 1; i < a.length; i++) { c = Math.max(a[i], c + a[i]); b = Math.max(b, c); } return b; }\n", encoding="utf-8")
    ctx, tests = prepare(toy_env, js=True, run24=True)
    _, report5 = steps.step5_kill(ctx, tests)
    assert ctx.open_languages == ["python", "javascript"]
    report = steps.fn_fairness(ctx, tests)
    assert [(i.id, i.language, i.score, i.failing_groups) for i in report.items] == [
        ("refs/ref_a.py", "python", 100, []), ("refs/ref_a.js", "javascript", 100, ["sample"]), ("variant/solution_check.py", "python", 100, []),
    ]  # fmt: skip
    assert ctx.open_languages == ["python"] and "refs/ref_a.js" in ctx.languages_dropped["javascript"] and "exam path" in ctx.languages_dropped["javascript"]
    assert "failing groups: sample" in ctx.languages_dropped["javascript"]
    (toy_env.dir / "variant" / "solution_check.py").write_text(KADANE.format(tail="    if len(a) > 1500:\n        best -= 1\n"), encoding="utf-8")
    with pytest.raises(StepFailed, match=r"variant/solution_check\.py scores 75"):  # Python hỏng đường chấm thi vẫn làm hỏng bài
        steps.fn_fairness(ctx, tests)


def test_fairness_fails_with_the_solution_id_and_the_failing_groups(toy_env):
    (toy_env.dir / "variant" / "solution_check.py").write_text(KADANE.format(tail="    if len(a) > 1500:\n        best -= 1\n"), encoding="utf-8")
    ctx, tests = prepare(toy_env, run24=True)
    steps.step5_kill(ctx, tests)
    with pytest.raises(StepFailed, match=r"exam path: variant/solution_check\.py scores 75 \(failing groups: large\)") as e:
        steps.fn_fairness(ctx, tests)
    assert [(i.id, i.score) for i in e.value.partial.items] == [("refs/ref_a.py", 100), ("variant/solution_check.py", 75)]


def test_fairness_fails_when_only_the_sample_group_fails(toy_env):
    (toy_env.dir / "variant" / "solution_check.py").write_text(KADANE.format(tail="    if a == [5]:\n        best += 1\n"), encoding="utf-8")
    ctx, tests = prepare(toy_env, run24=True)
    steps.step5_kill(ctx, tests)
    with pytest.raises(StepFailed, match=r"scores 100 \(failing groups: sample\)"):  # `sample` không có trọng số điểm nhưng ứng viên thấy nó
        steps.fn_fairness(ctx, tests)


def test_fairness_checks_a_custom_checker_through_the_judge(toy_env):
    path = toy_env.dir / "problem.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    meta["checker"] = {"type": "custom"}
    path.write_text(json.dumps(meta), encoding="utf-8")
    (toy_env.dir / "checker.py").write_text("def check(inputs, expected, got):\n    return got == expected\n", encoding="utf-8")
    ctx, tests = prepare(toy_env, run24=True)
    ctx.judge.record_requests = True
    assert [i.score for i in steps.fn_fairness(ctx, tests).items] == [100, 100]
    assert ctx.judge.calls[-1].request["checker"]["type"] == "custom" and "def check" in ctx.judge.calls[-1].request["checker"]["code"]


def test_fairness_splits_a_body_that_exceeds_the_running_judge_and_scores_locally(toy_env):
    ctx, tests = prepare(toy_env, run24=True)
    steps.step5_kill(ctx, tests)
    ctx.config.batch_bytes = 60_000  # thân request thi ~165 KB: chia nhiều request, tính điểm bằng judge.scoring
    report = steps.fn_fairness(ctx, tests)
    assert report.requests > 1 and [i.score for i in report.items] == [100, 100]
    (toy_env.dir / "variant" / "solution_check.py").write_text(KADANE.format(tail="    if len(a) > 1500:\n        best -= 1\n"), encoding="utf-8")
    with pytest.raises(StepFailed, match=r"variant/solution_check\.py scores 75 \(failing groups: large\)"):
        steps.fn_fairness(ctx, tests)
    ctx.config.batch_bytes = 10_000  # large/001 (22 KB) một mình không vừa
    with pytest.raises(StepFailed, match=r"oversized test large/001"):
        steps.fn_fairness(ctx, tests)


def test_fairness_judge_error_becomes_step_failed(toy_env):
    from judge.client import JudgeError

    ctx, tests = prepare(toy_env, run24=True)
    steps.step5_kill(ctx, tests)
    ctx.judge.inject(JudgeError(422, [{"loc": ["body"], "type": "x"}]))
    with pytest.raises(StepFailed, match="refs/ref_a.py: judge answered HTTP 422"):
        steps.fn_fairness(ctx, tests)


def test_send_run_retries_and_maps_errors():
    from judge.client import JudgeError, JudgeUnavailable

    class J:
        def __init__(self, *errs):
            self.errs, self.calls = list(errs), 0

        def run(self, req):
            self.calls += 1
            if self.errs:
                raise self.errs.pop(0)
            return {"ok": True}

    limits = runs.BatchLimits(retry_delays_s=(0.0, 0.0), sleep=lambda s: None)
    stats = runs.RunStats()
    j = J(JudgeUnavailable(503, "x"))
    assert runs.send_run(j, {}, limits, stats) == {"ok": True} and j.calls == 2 and stats.retries == 1
    with pytest.raises(runs.JudgeFailure, match="HTTP 422"):
        runs.send_run(J(JudgeError(422, [])), {}, limits, stats)
    with pytest.raises(runs.JudgeFailure, match="unavailable"):
        runs.send_run(J(*[JudgeUnavailable(503, "x")] * 3), {}, limits, stats)


def test_outcome_note_distinguishes_compile_errors(toy_env):
    from bank.schema import Solution

    ctx, tests = prepare(toy_env)
    stdin = Solution(id="s", kind="stdin", language="python3", code="def broken(:\n", origin="source", label="x")
    fn = Solution(id="f", kind="fn", language="python", code="def broken(:\n", origin="claude", label="y")
    for sol in (stdin, fn):
        outs = runs.run_solution(ctx.judge, ctx.problem, sol, [t["inputs"] for t in tests[:3]], 1000)
        assert [(o.status, o.note) for o in outs] == [("runtime_error", "compile_error")] * 3
    ok = runs.run_solution(ctx.judge, ctx.problem, ctx.correct[1], [tests[0]["inputs"]], 2000)
    assert (ok[0].status, ok[0].note) == ("ok", "")
