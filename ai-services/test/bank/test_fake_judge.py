"""FakeJudge và bài đồ chơi: các giả định mà test dây chuyền (Task 6–7) dựa vào."""
import json
import random

import pytest

from bank.package import load_problem
from bank.verify import runs
from judge.client import JudgeError, JudgeUnavailable

from .fake_judge import HAS_NODE, FakeJudge
from .toy import TOY_DIR, make_ctx

SIG = {"name": "solution", "params": [{"name": "a", "type": "list[int]"}], "returns": "int"}
KADANE = "def solution(a):\n    best = cur = a[0]\n    for x in a[1:]:\n        cur = max(x, cur + x)\n        best = max(best, cur)\n    return best\n"


def req(tests, code=KADANE, language="python", reveal=(), **kw):
    r = {"language": language, "code": code, "signature": SIG, "tests": tests, "time_limit_ms": 1000, "memory_mb": 256, "reveal": list(reveal)}
    r.update(kw)
    return r


def t(i, group, inputs, **kw):
    return {"id": f"t{i}", "group": group, "inputs": inputs, **kw}


def test_scored_group_without_expected_is_422_and_custom_is_ran():
    fake = FakeJudge()
    with pytest.raises(JudgeError) as e:
        fake.run(req([t(1, "basic", [[1, 2]])]))
    assert e.value.status == 422 and e.value.detail == [{"loc": ["body", "tests", 0, "expected"], "type": "missing"}]
    out = fake.run(req([t(1, "custom", [[1, -2, 3]])], reveal=["custom"]))
    assert out["results"][0]["status"] == "ran" and out["results"][0]["got"] == 3 and out["score"] is None and out["groups"] == {}


def test_scored_run_grades_and_reveals_like_the_api():
    fake = FakeJudge()
    out = fake.run(req([t(1, "sample", [[1, 2]], expected=3), t(2, "basic", [[1, 2]], expected=4), t(3, "basic", [[-1]], expected=-1)], reveal=["sample"]))
    assert [r["status"] for r in out["results"]] == ["ok", "wrong", "ok"]
    assert out["results"][0]["got"] == 3 and "got" not in out["results"][1] and out["groups"]["basic"] == {"passed": 1, "total": 2}
    assert out["score"] == 50  # chỉ nhóm basic có mặt: 1/2 chuẩn hoá về 100


def test_custom_checker_is_run_through_a_check_job():
    fake = FakeJudge()
    checker = {"type": "custom", "code": "def check(inputs, expected, got):\n    return got >= expected\n"}
    out = fake.run(req([t(1, "basic", [[1, 2]], expected=1), t(2, "basic", [[1, 2]], expected=9)], checker=checker))
    assert [r["status"] for r in out["results"]] == ["ok", "wrong"]


def test_stdin_endpoint_and_flag():
    fake = FakeJudge()
    out = fake.run_stdin({"language": "python3", "code": "print(int(input()) * 2)", "tests": [{"id": "a", "stdin": "21\n"}], "time_limit_ms": 1000, "memory_mb": 256})
    assert out["results"][0] == {"id": "a", "status": "ok", "time_ms": 5, "stdout": "42\n", "stderr": ""}
    with pytest.raises(JudgeError) as e:
        FakeJudge(stdin_enabled=False).run_stdin({"language": "python3", "code": "", "tests": [{"id": "a", "stdin": ""}], "time_limit_ms": 1000, "memory_mb": 256})
    assert e.value.status == 404
    with pytest.raises(NotImplementedError):
        fake.run_stdin({"language": "cpp17", "code": "int main(){}", "tests": [{"id": "a", "stdin": ""}], "time_limit_ms": 1000, "memory_mb": 256})


def test_body_caps_return_413():
    with pytest.raises(JudgeError) as e:
        FakeJudge(max_body_bytes=500).run(req([t(1, "custom", [[1] * 300])]))
    assert e.value.status == 413
    with pytest.raises(JudgeError) as e:
        FakeJudge().run(req([t(1, "custom", [[1] * 5])], code="x = [" + ",".join(["0"] * 4_100_000) + "]\ndef solution(a):\n    return 0\n"))
    assert e.value.status == 413


def test_invalid_request_is_422_with_only_loc_and_type():
    fake = FakeJudge()
    with pytest.raises(JudgeError) as e:
        fake.run(req([t(1, "custom", [["secret"]])]))
    assert e.value.status == 422 and all(set(d) == {"loc", "type"} for d in e.value.detail) and "secret" not in json.dumps(e.value.detail)
    with pytest.raises(JudgeError) as e:
        fake.run(req([t(1, "custom", [[1]])], time_limit_ms=50))
    assert e.value.status == 422


def test_time_injection_forms_and_precedence():
    fake = FakeJudge(default_time_ms=7)
    fake.labels[KADANE] = "k"
    call = lambda: fake.run(req([t(1, "custom", [[1, 2, 3]])]))["results"][0]["time_ms"]  # noqa: E731
    assert call() == 7
    fake.time_ms["k"] = 40
    assert call() == 40
    fake.time_ms["k:python"] = lambda inputs: 10 * len(inputs[0])
    assert call() == 30
    fake.time_ms.pop("k:python")
    fake.time_ms["k"] = [100, 200, 300]
    assert [call(), call(), call(), call()] == [100, 200, 300, 100]  # lần gọi thứ n của cùng một test
    fake.time_ms["k"] = 5000  # quá hạn → timeout, code không chạy
    assert fake.run(req([t(1, "custom", [[1, 2, 3]])]))["results"][0]["status"] == "timeout"


def test_error_injection():
    fake = FakeJudge()
    fake.inject(JudgeUnavailable(503, "x"), JudgeError(500, "y"))
    with pytest.raises(JudgeUnavailable):
        fake.run(req([t(1, "custom", [[1]])]))
    with pytest.raises(JudgeError):
        fake.run(req([t(1, "custom", [[1]])]))
    assert fake.run(req([t(1, "custom", [[1]])]))["results"][0]["status"] == "ran"
    fake.fail_always(JudgeUnavailable(503, "down"))
    for _ in range(2):
        with pytest.raises(JudgeUnavailable):
            fake.run(req([t(1, "custom", [[1]])]))
    fake.fail_always(None)
    assert fake.calls_to("/run")[-1].tests == 1


@pytest.mark.skipif(not HAS_NODE, reason="node is not installed")
def test_javascript_function_mode():
    code = "function solution(a) {\n  return a.reduce((x, y) => x + y, 0);\n}\n"
    out = FakeJudge().run(req([t(1, "custom", [[1, 2, 3]]), t(2, "custom", [[]])], code=code, language="javascript", reveal=["custom"]))
    assert [(r["status"], r["got"]) for r in out["results"]] == [("ran", 6), ("ran", 0)]
    broken = FakeJudge().run(req([t(1, "custom", [[1]])], code="function solution(a) { throw new Error('x'); }", language="javascript", reveal=["custom"]))
    assert broken["results"][0]["status"] == "runtime_error"


# ---------------------------------------------------------------------------------------------------------------- bài đồ chơi

def test_toy_package_is_a_realistic_fixture():
    problem = load_problem(TOY_DIR)
    assert problem.meta.id == "p-9001" and problem.meta.checker.type == "exact" and problem.meta.languages == ["python", "javascript"]
    labels = [(s.id, s.label) for s in problem.fn_solutions()]
    assert labels[:3] == [("refs/ref_a.py", "ref_a"), ("refs/ref_a.js", "ref_a"), ("refs/brute.py", "brute")]
    assert {lbl for _, lbl in labels} >= {"slow", "wrong:off_by_one", "wrong:edge", "wrong:overflow", "wrong:duplicates", "wrong:misread", "variant_check"}
    sols = {s.id: s for s in problem.fn_solutions()}
    fns = {}
    for sid, s in sols.items():
        if s.language == "python":
            scope: dict = {}
            exec(s.code, scope)
            fns[sid] = scope["solution"]
    rng = random.Random(7)
    small = [[[rng.randint(-10, 10) for _ in range(rng.randint(1, 8))]] for _ in range(500)]
    for good in ("refs/ref_a.py", "refs/brute.py", "variant/solution_check.py", "wrong/slow.py"):
        assert all(fns[good](*i) == fns["refs/brute.py"](*i) for i in small), good
    for bad in ("off_by_one", "edge", "duplicates", "misread"):
        assert any(fns[f"wrong/{bad}.py"](*i) != fns["refs/brute.py"](*i) for i in small), bad
    big = [[10**9] * 50]
    assert fns["wrong/overflow.py"](*big) != fns["refs/ref_a.py"](*big) and fns["wrong/overflow.py"](*small[0]) == fns["refs/ref_a.py"](*small[0])


def test_toy_source_corpus_matches_what_the_pipeline_tests_assume(toy_env):
    """7 lời giải đúng qua mọi test gốc; trong 10 lời giải sai, đúng 2 (mod 10^9+7 và tràn int32) sống sót test gốc nhỏ → baseline yếu hơn bộ test của ta."""
    ctx = make_ctx(toy_env)
    texts = [i for g in ("public", "private", "generated") for i, _ in ctx.orig_tests[g]]
    wants = [o for g in ("public", "private", "generated") for _, o in ctx.orig_tests[g]]
    ad = ctx.problem.adapter

    def passes(sol):
        outs = runs.run_stdin_text(ctx.judge, ctx.problem, sol, texts, 2000)
        for o, w, text in zip(outs, wants, texts):
            if o.status != "ok":
                return False
            cases = ad.parse_original(text)
            try:
                got = [ad.from_stdout(p) for p in ad.split_original_output(o.value, cases)]
            except ValueError:
                return False
            if got != [ad.from_stdout(p) for p in ad.split_original_output(w, cases)]:
                return False
        return True

    assert all(passes(s) for s in ctx.correct)
    survivors = [s.id for s in ctx.incorrect if passes(s)]
    assert survivors == ["solutions/incorrect/007.py", "solutions/incorrect/008.py"]
