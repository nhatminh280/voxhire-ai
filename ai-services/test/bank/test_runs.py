"""`bank.verify.runs`: chạy một lời giải qua judge (fn qua /run không `expected`, stdin qua /run_stdin), chia lô, `same`. Dùng FakeJudge."""
import pytest

from bank.package import load_problem
from bank.schema import Solution
from bank.verify import runs
from bank.verify.runs import BatchLimits, JudgeFailure, Outcome, RunStats, run_solution, run_stdin_text, same
from judge.checker import CheckerSpec
from judge.client import JudgeError, JudgeUnavailable

from .fake_judge import HAS_NODE, FakeJudge
from .toy import TOY_DATA, TOY_DIR

CORRECT_000 = (TOY_DATA / "work" / "p-9001" / "solutions" / "correct" / "000.py").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def problem():
    return load_problem(TOY_DIR)


def fn_sol(code: str, *, language="python", label="x") -> Solution:
    return Solution(id=label, kind="fn", language=language, code=code, origin="claude", label=label)


def stdin_sol(code: str = CORRECT_000, label="s") -> Solution:
    return Solution(id=label, kind="stdin", language="python3", code=code, origin="source", label=label)


def ref_a(problem, language="python") -> Solution:
    return next(s for s in problem.fn_solutions() if s.label == "ref_a" and s.language == language)


CASES = [[[1, -2, 3, 4, -1]], [[-3, -1, -2]], [[5]], [[2, 2, -1]], [[-9]]]
ANSWERS = [7, -1, 5, 4, -9]


class Scripted:
    """Judge nói theo kịch bản: trả đúng các câu trả lời đã cho (không chạy gì)."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests: list = []

    def _next(self, req):
        self.requests.append(req)
        return self.replies.pop(0)

    run = run_stdin = _next


def reply_run(*results, compile_error=None):
    return {"judge_version": "1.0.0", "results": [{"id": f"{i}", "group": "custom", **r} for i, r in enumerate(results)], "groups": {}, "score": None, "compile_error": compile_error}


# ---------------------------------------------------------------------------------------------------------------- chế độ fn

def test_run_solution_fn_values_and_request_shape(problem):
    fake = FakeJudge(record_requests=True)
    outs = run_solution(fake, problem, ref_a(problem), CASES, 1500)
    assert [o.status for o in outs] == ["ok"] * 5 and [o.value for o in outs] == ANSWERS
    assert all(isinstance(o, Outcome) and o.time_ms == 5 for o in outs)
    (call,) = fake.calls
    req = call.request
    assert call.path == "/run" and req["language"] == "python" and req["time_limit_ms"] == 1500 and req["memory_mb"] == 256
    assert req["signature"]["name"] == "solution" and req["reveal"] == ["custom"]
    assert [t["group"] for t in req["tests"]] == ["custom"] * 5
    assert all("expected" not in t for t in req["tests"]) and "checker" not in req


def test_run_solution_empty_does_not_call_the_judge(problem):
    fake = FakeJudge()
    assert run_solution(fake, problem, ref_a(problem), [], 1000) == [] and fake.calls == []


def test_run_solution_clamps_time_limit_and_memory_to_the_api_range(problem):
    fake = FakeJudge()
    run_solution(fake, problem, ref_a(problem), CASES[:1], 50)
    run_solution(fake, problem, ref_a(problem), CASES[:1], 90_000, memory_mb=5000)
    assert [(c.time_limit_ms, c.memory_mb) for c in fake.calls] == [(100, 256), (20_000, 1024)]


@pytest.mark.skipif(not HAS_NODE, reason="node is not installed")
def test_run_solution_javascript(problem):
    outs = run_solution(FakeJudge(), problem, ref_a(problem, "javascript"), CASES, 1000)
    assert [o.value for o in outs] == ANSWERS


def test_run_solution_bad_output(problem):
    # fn: kiểu trả về sai (chuỗi, float cho int, None) → bad_output (judge: `wrong`), các test còn lại vẫn ok
    code = (
        "def solution(a):\n"
        "    if a == [5]: return '5'\n"
        "    if a == [-9]: return 1.5\n"
        "    if a == [2, 2, -1]: return None\n"
        "    return max(a)\n"
    )
    outs = run_solution(FakeJudge(), problem, fn_sol(code), CASES, 1000)
    assert [o.status for o in outs] == ["ok", "ok", "bad_output", "bad_output", "bad_output"]
    assert outs[2].value is None and outs[0].value == 4 and {o.note for o in outs} == {""}  # không phải test quá cỡ
    # stdin: stdout không đọc được thành giá trị (adapter.from_stdout lỗi) → bad_output
    garbage = stdin_sol("print('not a number')\n")
    extra = stdin_sol("print(1, 2)\n")
    for sol in (garbage, extra):
        outs = run_solution(FakeJudge(), problem, sol, CASES[:2], 1000)
        assert [o.status for o in outs] == ["bad_output"] * 2


def test_run_solution_runtime_error_and_timeout_pass_through(problem):
    fake = FakeJudge()
    crash = fn_sol("def solution(a):\n    if len(a) == 1:\n        raise ValueError('boom')\n    return max(a)\n", label="crash")
    outs = run_solution(fake, problem, crash, CASES, 1000)
    assert [o.status for o in outs] == ["ok", "ok", "runtime_error", "ok", "runtime_error"]
    fake.register([crash])
    fake.time_ms["crash"] = lambda inputs: 1200 if len(inputs[0]) == 3 else 10
    outs = run_solution(fake, problem, crash, CASES, 1000)
    assert [o.status for o in outs] == ["ok", "timeout", "runtime_error", "timeout", "runtime_error"]


def test_run_solution_syntax_error_is_runtime_error_everywhere(problem):
    outs = run_solution(FakeJudge(), problem, fn_sol("def solution(a:\n"), CASES, 1000)
    assert [o.status for o in outs] == ["runtime_error"] * 5


def test_run_solution_maps_judge_statuses(problem):
    judge = Scripted(
        reply_run(
            {"status": "ran", "time_ms": 7, "got": 7},
            {"status": "ok", "time_ms": 8, "got": 1},
            {"status": "wrong", "time_ms": 9},
            {"status": "timeout", "time_ms": 1000},
            {"status": "memory", "time_ms": 50},
            {"status": "runtime_error", "time_ms": 3, "error": "x"},
            {"status": "ran", "time_ms": 1},  # `ran` nhưng thiếu `got` (không nên xảy ra) → bad_output
        )
    )
    outs = run_solution(judge, problem, fn_sol("x"), CASES + CASES[:2], 1000)
    assert outs == [
        Outcome("ok", 7, 7), Outcome("ok", 1, 8), Outcome("bad_output", None, 9), Outcome("timeout", None, 1000),
        Outcome("memory", None, 50), Outcome("runtime_error", None, 3), Outcome("bad_output", None, 1),
    ]  # fmt: skip


def test_run_solution_compile_error_makes_every_test_runtime_error(problem):
    judge = Scripted(reply_run({"status": "runtime_error", "time_ms": 0}, {"status": "runtime_error", "time_ms": 0}, compile_error="SyntaxError"))
    outs = run_solution(judge, problem, fn_sol("x"), CASES[:2], 1000)
    assert [o.status for o in outs] == ["runtime_error"] * 2
    stdin_judge = Scripted({"judge_version": "1.0.0", "compile_error": "error: expected ;", "results": []})
    outs = run_solution(stdin_judge, problem, stdin_sol("int main(){"), CASES[:3], 1000)
    assert [o.status for o in outs] == ["runtime_error"] * 3


def test_run_solution_rejects_a_reply_of_the_wrong_shape(problem):
    with pytest.raises(JudgeFailure):
        run_solution(Scripted(reply_run({"status": "ran", "time_ms": 1, "got": 1})), problem, fn_sol("x"), CASES[:2], 1000)


# ---------------------------------------------------------------------------------------------------------------- chia lô

def test_run_solution_splits_by_test_count(problem):
    fake = FakeJudge()
    stats = RunStats()
    cases = CASES * 3  # 15 test
    outs = run_solution(fake, problem, ref_a(problem), cases, 1000, limits=BatchLimits(fn_batch=4), stats=stats)
    assert [c.tests for c in fake.calls] == [4, 4, 4, 3]
    assert [o.value for o in outs] == ANSWERS * 3  # đúng thứ tự
    assert stats.batches == 4 and stats.judge_calls == 4 and stats.oversized == 0
    fake = FakeJudge()
    run_solution(fake, problem, stdin_sol(), cases, 1000, limits=BatchLimits(stdin_batch=6))
    assert [c.tests for c in fake.calls] == [6, 6, 3] and all(c.path == "/run_stdin" for c in fake.calls)


def test_default_limits_are_the_pipeline_limits():
    lim = BatchLimits()
    assert lim.fn_batch == 300 and lim.stdin_batch == 2000
    assert lim.batch_bytes < 8 * 1024 * 1024 and lim.batch_bytes > 7 * 1024 * 1024
    assert lim.body_values == int(4_000_000 * 0.8) and lim.output_values == int(4_000_000 * 0.8)
    assert lim.run_result_bytes < 32 * 1024 * 1024 and lim.stdin_result_bytes < 64 * 1024 * 1024


def test_run_solution_splits_by_request_bytes(problem):
    fake = FakeJudge()
    cases = [[[i % 7 - 3] * 60] for i in range(12)]  # mỗi test ~ 200 byte
    limit = 1500
    outs = run_solution(fake, problem, ref_a(problem), cases, 1000, limits=BatchLimits(batch_bytes=limit))
    assert len(fake.calls) > 1 and all(c.body_bytes <= limit for c in fake.calls) and sum(c.tests for c in fake.calls) == 12
    assert [o.value for o in outs] == [60 * (i % 7 - 3) if i % 7 - 3 > 0 else i % 7 - 3 for i in range(12)]
    assert all(o.status == "ok" for o in outs)


def test_run_solution_splits_by_json_value_count(problem):
    fake = FakeJudge()
    cases = [[list(range(1, 31))] for _ in range(10)]  # mỗi test 30 giá trị
    run_solution(fake, problem, ref_a(problem), cases, 1000, limits=BatchLimits(body_values=100))
    assert len(fake.calls) >= 3 and all(c.body_values <= 100 for c in fake.calls) and sum(c.tests for c in fake.calls) == 10


def test_run_solution_splits_by_expected_output_values(problem):
    fake = FakeJudge()
    cases = CASES * 2
    expected = [[0] * 100 for _ in cases]  # chỉ để ước lượng cỡ output: mỗi output 100 giá trị
    run_solution(fake, problem, ref_a(problem), cases, 1000, expected=expected, limits=BatchLimits(output_values=250))
    assert [c.tests for c in fake.calls] == [2] * 5


def test_run_solution_splits_by_expected_output_bytes(problem):
    cases = CASES * 2
    expected = [1 for _ in cases]
    fake = FakeJudge()
    run_solution(fake, problem, ref_a(problem), cases, 1000, expected=expected, limits=BatchLimits(run_result_bytes=2000, result_overhead=300))
    assert [c.tests for c in fake.calls] == [6, 4]  # (2000 / (300 + 1 + 1)) = 6 test mỗi lô; ước lượng đúng công thức
    fake = FakeJudge()
    run_solution(fake, problem, stdin_sol(), cases, 1000, expected=expected, limits=BatchLimits(stdin_result_bytes=1000, result_overhead=300))
    assert [c.tests for c in fake.calls] == [3, 3, 3, 1]


def test_run_solution_oversized_test_is_bad_output_and_counted(problem):
    fake = FakeJudge()
    stats = RunStats()
    big = [[1] * 700]  # một mình đã vượt batch_bytes
    cases = [CASES[0], big, CASES[1], big, CASES[2]]
    outs = run_solution(fake, problem, ref_a(problem), cases, 1000, limits=BatchLimits(batch_bytes=1500), stats=stats)
    assert [o.status for o in outs] == ["ok", "bad_output", "ok", "bad_output", "ok"]
    assert [o.value for o in outs if o.status == "ok"] == [7, -1, 5] and stats.oversized == 2
    assert [o.note for o in outs] == ["", "oversized", "", "oversized", ""]  # phân biệt được với kiểu trả về sai
    assert sum(c.tests for c in fake.calls) == 3  # test quá cỡ không bao giờ được gửi
    # quá số giá trị JSON / quá ngân sách output cũng vậy
    outs = run_solution(FakeJudge(), problem, ref_a(problem), [[[1] * 100], CASES[0]], 1000, limits=BatchLimits(body_values=60), stats=stats)
    assert [o.status for o in outs] == ["bad_output", "ok"]
    outs = run_solution(FakeJudge(), problem, ref_a(problem), CASES[:2], 1000, expected=[[0] * 500, 1], limits=BatchLimits(output_values=100), stats=stats)
    assert [o.status for o in outs] == ["bad_output", "ok"] and stats.oversized == 4


def test_run_solution_oversized_code_is_bad_output(problem):
    fake = FakeJudge()
    stats = RunStats()
    outs = run_solution(fake, problem, fn_sol("x = 1\n" * 20_000 + "def solution(a): return 0\n"), CASES, 1000, stats=stats)  # > 64 KiB
    assert [o.status for o in outs] == ["bad_output"] * 5 and fake.calls == [] and stats.oversized == 5 and {o.note for o in outs} == {"oversized"}


# ---------------------------------------------------------------------------------------------------------------- lỗi của judge

def test_run_solution_retries_503_with_backoff_then_succeeds(problem):
    fake = FakeJudge()
    fake.inject(JudgeUnavailable(503, "runner down"), JudgeUnavailable(None, "ReadTimeout"))
    slept: list = []
    stats = RunStats()
    outs = run_solution(fake, problem, ref_a(problem), CASES, 1000, limits=BatchLimits(retry_delays_s=(0.5, 2.0, 8.0), sleep=slept.append), stats=stats)
    assert [o.value for o in outs] == ANSWERS and slept == [0.5, 2.0] and stats.retries == 2 and stats.judge_calls == 3


def test_run_solution_503_after_all_retries_raises_judge_failure(problem):
    fake = FakeJudge()
    fake.fail_always(JudgeUnavailable(503, "runner down"))
    slept: list = []
    with pytest.raises(JudgeFailure, match="unavailable"):
        run_solution(fake, problem, ref_a(problem), CASES, 1000, limits=BatchLimits(retry_delays_s=(1, 2, 3), sleep=slept.append))
    assert slept == [1, 2, 3]


@pytest.mark.parametrize("status", [500, 422, 413, 401])
def test_run_solution_other_errors_are_not_retried(problem, status):
    fake = FakeJudge()
    fake.inject(JudgeError(status, "x"))
    slept: list = []
    with pytest.raises(JudgeFailure, match=str(status)):
        run_solution(fake, problem, ref_a(problem), CASES, 1000, limits=BatchLimits(retry_delays_s=(1, 2), sleep=slept.append))
    assert slept == []


def test_run_solution_adapter_failure_is_an_adapter_error(problem, monkeypatch):
    def boom(inputs):
        raise RuntimeError("adapter bug")

    monkeypatch.setattr(problem.adapter, "to_stdin", boom)
    with pytest.raises(runs.AdapterError, match="to_stdin"):
        run_solution(FakeJudge(), problem, stdin_sol(), CASES, 1000)


# ---------------------------------------------------------------------------------------------------------------- chế độ stdin

def test_run_solution_stdin_values_times_and_request_shape(problem):
    fake = FakeJudge(default_time_ms=11, record_requests=True)
    outs = run_solution(fake, problem, stdin_sol(), CASES, 1500, memory_mb=512)
    assert [o.value for o in outs] == ANSWERS and all(o.time_ms == 11 for o in outs)
    req = fake.calls[0].request
    assert fake.calls[0].path == "/run_stdin" and req["language"] == "python3" and req["memory_mb"] == 512 and req["time_limit_ms"] == 1500
    assert req["tests"][0]["stdin"] == "1\n5\n1 -2 3 4 -1\n"  # adapter.to_stdin


def test_run_solution_stdin_runtime_error_and_timeout(problem):
    fake = FakeJudge()
    crash = stdin_sol("import sys\nsys.exit(3)\n", label="exit")
    assert [o.status for o in run_solution(fake, problem, crash, CASES[:2], 1000)] == ["runtime_error"] * 2
    slow = stdin_sol(CORRECT_000, label="slow_stdin")
    fake.register([slow])
    fake.time_ms["slow_stdin"] = 5000
    assert [o.status for o in run_solution(fake, problem, slow, CASES[:2], 1000)] == ["timeout"] * 2


def test_run_stdin_text_returns_raw_stdout(problem):
    fake = FakeJudge()
    outs = run_stdin_text(fake, problem, stdin_sol(), ["2\n1\n5\n2\n3 -4\n", "garbage"], 1000)
    assert [o.status for o in outs] == ["ok", "runtime_error"] and outs[0].value == "5\n3\n"
    assert run_stdin_text(fake, problem, stdin_sol(), [], 1000) == []


# ---------------------------------------------------------------------------------------------------------------- same

class _Stub:
    def __init__(self, spec):
        self._spec = spec

    def checker_spec(self):
        return self._spec


def test_same_uses_the_problem_checker():
    exact, flt, unordered = (_Stub(CheckerSpec(type=t)) for t in ("exact", "float", "unordered"))
    assert same(exact, [], 3, 3) and not same(exact, [], 3, 4) and not same(exact, [], True, 1)
    assert same(flt, [], 1.0, 1.0 + 1e-9) and not same(flt, [], 1.0, 1.001)
    assert same(unordered, [], [1, 2, 3], [3, 1, 2]) and not same(unordered, [], [1, 2], [1, 2, 2])


def test_same_custom_runs_the_trusted_checker_locally():
    code = "def check(inputs, expected, got):\n    return sorted(got) == sorted(inputs[0]) and sum(got) == expected\n"
    custom = _Stub(CheckerSpec(type="custom", code=code))
    assert same(custom, [[3, 1, 2]], 6, [1, 2, 3]) and not same(custom, [[3, 1, 2]], 6, [1, 2, 4]) and not same(custom, [[3, 1, 2]], 5, [1, 2, 3])
    broken = _Stub(CheckerSpec(type="custom", code="def check(inputs, expected, got):\n    raise RuntimeError\n"))
    assert same(broken, [], 1, 1) is False


def test_same_all_batches_cases_in_order():
    custom = _Stub(CheckerSpec(type="custom", code="def check(inputs, expected, got):\n    return expected == got\n"))
    assert runs.same_all(custom, [([], 1, 1), ([], 1, 2), ([], 3, 3)]) == [True, False, True]
    assert runs.same_all(_Stub(CheckerSpec(type="exact")), [([], 1, 1), ([], 1, 2)]) == [True, False]
    assert runs.same_all(custom, []) == []
