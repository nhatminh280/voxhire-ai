"""`export-team` / `check-team`: định dạng stdin / stdout của team (codec + starter), exporter trên bài đồ chơi đã kiểm định, kiểm bản xuất bằng FakeJudge.

Không mạng, không `load_dotenv`. Starter Python chạy bằng `python -I`; JavaScript bằng `node` nếu có (không thì skip)."""
import json
import shutil
import subprocess
import sys
import uuid

import pytest

from bank import cli
from bank import export_team as team
from bank import team_codec as codec
from bank.build import collect_tests, read_report
from bank.package import load_problem
from bank.schema import CheckerDecl
from judge.types import Signature

from .fake_judge import FakeJudge
from .test_build import approve, clone, edit_json, read_json, repin
from .toy import TOY_ID

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")

ITEM_KEYS = {
    "id", "kind", "title", "statement", "difficulty", "topic", "tags", "est_minutes", "languages", "starter_code", "tests", "checker", "limits",
    "reference_solution", "status", "source",
}  # fmt: skip


def sig(params: "list[tuple[str, str]]", returns: str) -> Signature:
    return Signature.model_validate({"name": "solution", "params": [{"name": n, "type": t} for n, t in params], "returns": returns})


def run_python(code: str, stdin: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", "-c", code], input=stdin.encode(), capture_output=True, timeout=60)


def run_js(code: str, stdin: str) -> subprocess.CompletedProcess:
    return subprocess.run([NODE, "-e", code], input=stdin.encode(), capture_output=True, timeout=60)


# ---------------------------------------------------------------------------------------------------------------- codec

@pytest.mark.parametrize(
    "typ, value, text",
    [
        ("int", 5, "5\n"), ("int", -12345678901234567890, "-12345678901234567890\n"),
        ("float", 2.5, "2.5\n"), ("float", 3, "3.0\n"), ("float", 1e-7, "1e-07\n"),
        ("bool", True, "true\n"), ("bool", False, "false\n"), ("string", "abc", "abc\n"),
        ("list[int]", [1, -2, 3], "3\n1 -2 3\n"), ("list[int]", [], "0\n\n"), ("list[float]", [1, 0.5], "2\n1.0 0.5\n"),
        ("list[bool]", [True, False], "2\ntrue false\n"), ("list[string]", ["x", "yz"], "2\nx yz\n"), ("list[string]", [], "0\n\n"),
        ("list[list[int]]", [[1, 2], [], [3]], "3\n2 1 2\n0\n1 3\n"), ("list[list[int]]", [], "0\n"), ("list[list[string]]", [["a"], ["b", "c"]], "2\n1 a\n2 b c\n"),
        ("list[list[bool]]", [[True]], "1\n1 true\n"), ("list[list[float]]", [[0.25, 2]], "1\n2 0.25 2.0\n"),
    ],
)  # fmt: skip
def test_stdin_encodes_every_type(typ, value, text):
    assert codec.encode_stdin(sig([("x", typ)], "int"), [value]) == text


def test_stdin_puts_the_parameters_in_signature_order():
    s = sig([("a", "list[int]"), ("k", "int"), ("name", "string"), ("g", "list[list[int]]")], "int")
    assert codec.encode_stdin(s, [[4, 5], 7, "bob", [[1], []]]) == "2\n4 5\n7\nbob\n2\n1 1\n0\n"


@pytest.mark.parametrize(
    "typ, value, text",
    [
        ("int", 42, "42\n"), ("float", 0.1, "0.1\n"), ("float", 2, "2.0\n"), ("bool", False, "false\n"), ("string", "xy", "xy\n"),
        ("list[int]", [3, 1], "3 1\n"), ("list[int]", [], "\n"), ("list[bool]", [True], "true\n"), ("list[string]", ["a", "b"], "a b\n"),
        ("list[list[int]]", [[1, 2], [], [3]], "1 2\n\n3\n"), ("list[list[int]]", [], "\n"), ("list[list[string]]", [["p", "q"]], "p q\n"),
    ],
)  # fmt: skip
def test_stdout_encodes_every_type(typ, value, text):
    assert codec.encode_stdout(typ, value) == text


@pytest.mark.parametrize("value", ["a b", "", "tab\there", "line\nbreak", "nbsp x", "﻿bom", "zero​width", "ctl\x01x", "　"])
def test_codec_rejects_strings_that_are_not_one_token(value):
    for s, inputs in ((sig([("s", "string")], "int"), [value]), (sig([("w", "list[string]")], "int"), [["ok", value]]), (sig([("g", "list[list[string]]")], "int"), [[[value]]])):
        with pytest.raises(codec.CodecError) as e:
            codec.encode_stdin(s, inputs)
        assert ("empty" in str(e.value) if value == "" else "whitespace" in str(e.value)) and (not value.strip() or value not in str(e.value))
    with pytest.raises(codec.CodecError, match="output"):
        codec.encode_stdout("list[string]", ["fine", value])


@pytest.mark.parametrize(
    "typ, value",
    [("int", True), ("int", 1.5), ("int", "1"), ("float", float("nan")), ("float", float("inf")), ("float", 10**400), ("bool", 1), ("string", 3), ("list[int]", 3), ("list[int]", [1, "2"]), ("list[list[int]]", [1, 2])],
)  # fmt: skip
def test_codec_rejects_values_of_the_wrong_type(typ, value):
    with pytest.raises(codec.CodecError):
        codec.encode_stdin(sig([("x", typ)], "int"), [value])
    with pytest.raises(codec.CodecError):
        codec.encode_stdout(typ, value)


def test_codec_rejects_a_wrong_number_of_inputs():
    with pytest.raises(codec.CodecError, match="expected 2 inputs"):
        codec.encode_stdin(sig([("a", "int"), ("b", "int")], "int"), [1])


# ---------------------------------------------------------------------------------------------------------------- starter

ALL_TYPES = [
    ("int", 7), ("float", 2.5), ("bool", True), ("string", "hello"),
    ("list[int]", [5, -1, 9007199254740991]), ("list[float]", [0.5, -2.25]), ("list[bool]", [False, True]), ("list[string]", ["ab", "c"]),
    ("list[list[int]]", [[1, 2], [], [3]]), ("list[list[float]]", [[1.5], [0.25, 3.5]]), ("list[list[bool]]", [[True, False]]), ("list[list[string]]", [["x"], ["y", "z"]]),
]  # fmt: skip
EMPTY = [("list[int]", []), ("list[string]", []), ("list[list[int]]", []), ("list[list[int]]", [[]])]
ECHO = {"python": "def solution(x):\n    return x\n", "javascript": "function solution(x) {\n  return x;\n}\n"}


def _same(typ: str, expected: str, got: str) -> bool:
    return team.outputs_match(team.FLOAT_CHECKER if "float" in typ else "tokens", expected, got) and got.endswith("\n")


@pytest.mark.parametrize("typ, value", ALL_TYPES + EMPTY)
def test_python_starter_reads_and_prints_every_type(typ, value):
    s = sig([("x", typ)], typ)
    stdin = codec.encode_stdin(s, [value])
    stub = run_python(codec.starter(s, "python"), stdin)
    assert stub.returncode == 0 and stub.stdout.decode().endswith("\n"), stub.stderr.decode()
    echo = run_python(codec.with_solution(s, "python", ECHO["python"]), stdin)
    assert echo.returncode == 0, echo.stderr.decode()
    assert echo.stdout.decode() == codec.encode_stdout(typ, value)  # Python in đúng như codec (repr cho float)


@needs_node
@pytest.mark.parametrize("typ, value", ALL_TYPES + EMPTY)
def test_javascript_starter_reads_and_prints_every_type(typ, value):
    s = sig([("x", typ)], typ)
    stdin = codec.encode_stdin(s, [value])
    stub = run_js(codec.starter(s, "javascript"), stdin)
    assert stub.returncode == 0 and stub.stdout.decode().endswith("\n"), stub.stderr.decode()
    echo = run_js(codec.with_solution(s, "javascript", ECHO["javascript"]), stdin)
    assert echo.returncode == 0, echo.stderr.decode()
    assert _same(typ, codec.encode_stdout(typ, value), echo.stdout.decode())  # số thực: chữ của JS khác repr (2 vs 2.0) nhưng cùng giá trị


MULTI = sig([("a", "list[int]"), ("k", "int"), ("s", "string"), ("flag", "bool"), ("g", "list[list[int]]")], "list[string]")
MULTI_SOLUTION = {
    "python": "def solution(a, k, s, flag, g):\n    return [str(sum(a) + k), s + s, 'yes' if flag else 'no', str(sum(map(len, g)))]\n",
    "javascript": "function solution(a, k, s, flag, g) {\n  return [String(a.reduce((x, y) => x + y, 0) + k), s + s, flag ? 'yes' : 'no', String(g.reduce((x, r) => x + r.length, 0))];\n}\n",
}


@pytest.mark.parametrize("language", ["python", pytest.param("javascript", marks=needs_node)])
def test_starter_reads_several_parameters_in_order(language):
    stdin = codec.encode_stdin(MULTI, [[1, 2, 3], 10, "ab", False, [[1, 2], [], [3]]])
    run = run_python if language == "python" else run_js
    out = run(codec.with_solution(MULTI, language, MULTI_SOLUTION[language]), stdin)
    assert out.returncode == 0, out.stderr.decode()
    assert out.stdout.decode() == "16 abab no 3\n"


@pytest.mark.parametrize("language", ["python", pytest.param("javascript", marks=needs_node)])
def test_starter_renames_parameters_that_clash_with_its_own_names(language):
    s = sig([("tokens", "list[int]"), ("result", "int"), ("solve", "int")], "int")
    code = {"python": "def solution(tokens, result, solve):\n    return sum(tokens) * result - solve\n", "javascript": "function solution(tokens, result, solve) {\n  return tokens.reduce((x, y) => x + y, 0) * result - solve;\n}\n"}[language]
    run = run_python if language == "python" else run_js
    out = run(codec.with_solution(s, language, code), codec.encode_stdin(s, [[1, 2], 3, 4]))
    assert out.returncode == 0, out.stderr.decode()
    assert out.stdout.decode() == "5\n"
    text = codec.starter(s, language)
    assert "tokens_" in text and "result_" in text and "solve_" in text  # biến của phần đọc-in
    assert ("def solve(tokens: list[int], result: int, solve: int) -> int:" if language == "python" else "function solve(tokens, result, solve) {") in text  # chữ ký giữ tên


def test_starter_text_follows_the_brief():
    s = sig([("a", "list[int]"), ("k", "int")], "list[list[int]]")
    py = codec.starter(s, "python")
    assert "sys.stdin.buffer.read().split()" in py and "def solve(a: list[int], k: int) -> list[list[int]]:\n    # Write your solution here\n    return []\n" in py
    js = codec.starter(s, "javascript")
    assert "require('fs').readFileSync(0, 'utf8')" in js and "function solve(a, k) {\n  // Write your solution here\n  return [];\n}" in js
    assert " * @param {number[]} a\n * @param {number} k\n * @returns {number[][]}" in js
    defaults = {"int": ("return 0\n", "return 0;"), "float": ("return 0.0\n", "return 0;"), "bool": ("return False\n", "return false;"), "string": ('return ""\n', "return '';")}
    for typ, (p, j) in defaults.items():
        assert p in codec.starter(sig([("x", "int")], typ), "python") and j in codec.starter(sig([("x", "int")], typ), "javascript")
    assert set(codec.LANGS) == {"python", "javascript"}  # Java / C++ hoãn tới khi T19 được duyệt


def test_reference_replaces_only_the_stub():
    s = sig([("a", "list[int]")], "int")
    for language, ref in (("python", "def solution(a):\n    return max(a)\n"), ("javascript", "function solution(a) {\n  return Math.max(...a);\n}\n")):
        head, stub, tail = codec.LANGS[language].parts(s)
        full = codec.with_solution(s, language, ref)
        assert full.startswith(head) and full.endswith(tail) and stub not in full and ref.strip() in full
        assert ("solve = solution" if language == "python" else "const solve = solution;") in full


# ---------------------------------------------------------------------------------------------------------------- exporter

def out_of(env):
    return env.problems_root.parent / "dist" / "team" / "coding.json"


def run_export(env, **kw) -> "tuple[team.ExportReport, dict]":
    rep = team.export(env.problems_root, env.data_dir, out_of(env), **kw)
    return rep, read_json(out_of(env))


def collected(env) -> dict:
    return collect_tests(load_problem(env.dir), read_report(env.dir), env.data_dir)


def test_export_item_has_the_team_fields(verified_env):
    env = verified_env
    approve(env)
    rep, doc = run_export(env)
    meta, report = read_json(env.dir / "problem.json"), read_json(env.dir / "report.json")
    assert set(doc) == {"description", "items"} and "SOW-03" in doc["description"] and "source" in doc["description"]
    (item,) = doc["items"]
    assert set(item) == ITEM_KEYS
    assert item["id"] == str(uuid.uuid5(team.NAMESPACE, f"voxhire-bank:{TOY_ID}")) == team.item_id(TOY_ID)
    assert (item["kind"], item["title"], item["difficulty"], item["topic"], item["est_minutes"], item["status"]) == ("dsa", meta["title"]["en"], "easy", "dynamic-programming", 20, "approved")
    assert item["tags"] == ["dynamic-programming", "arrays", "kadane"]
    assert item["limits"] == {"time_ms": report["timing"]["time_limit_ms"]["python"], "memory_mb": 256}
    assert item["checker"] == "tokens" and item["languages"] == ["python"]
    s = load_problem(env.dir).meta.signature
    assert item["starter_code"] == {"python": codec.starter(s, "python")}
    ref = item["reference_solution"]["python"]
    assert set(item["reference_solution"]) == {"python"} and (env.dir / "refs" / "ref_a.py").read_text(encoding="utf-8").strip() in ref and "\nsolve = solution\n" in ref
    assert item["source"] == {k: meta["source"][k] for k in ("dataset", "original_id", "url", "license", "attribution")}

    tests = collected(env)
    want = [(codec.encode_stdin(s, t["inputs"]), codec.encode_stdout(s.returns, t["expected"]), g != "sample") for g in ("sample", "basic", "edge", "large") for t in tests[g]]
    assert [(t["stdin"], t["stdout"], t["hidden"]) for t in item["tests"]] == want and len(want) == sum(report["tests"].values())
    assert all(t["weight"] == 1 and set(t) == {"stdin", "stdout", "hidden", "weight"} for t in item["tests"])
    assert sum(not t["hidden"] for t in item["tests"]) == len(meta["examples"])

    (p,) = rep.problems
    assert p.exported and p.tests_kept == report["tests"] and sum(p.tests_dropped.values()) == 0 and p.reference_languages == ["python"]
    assert p.max_stdin_bytes == max(len(t["stdin"]) for t in item["tests"]) and p.item_bytes > 0 and rep.file_bytes == out_of(env).stat().st_size
    side = read_json(team.sibling(out_of(env), "export"))
    assert side["exported"] == 1 and side["problems"][0]["problem_id"] == TOY_ID and side["caps"] == {"stdin_bytes": 1024 * 1024, "stdout_bytes": 60_000}
    assert team.item_errors(item) == []


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_statement_has_the_sections_and_no_hidden_content(verified_env, lang):
    env = verified_env
    approve(env)
    _rep, doc = run_export(env, lang=lang)
    (item,) = doc["items"]
    meta = read_json(env.dir / "problem.json")
    st = item["statement"]
    assert item["title"] == meta["title"][lang] and st.startswith(meta["statement"][lang].strip())
    for section in ("## Constraints", "## Input", "## Output", "## Example"):
        assert st.count(f"\n{section}\n\n") == 1  # tiêu đề mục (### Example 1 ... là mục con)
    assert meta["constraints"][lang] in st and "`a`" in st and "`solve`" in st
    assert "```text\n5\n1 -2 3 4 -1\n```" in st and "```text\n7\n```" in st  # ví dụ 1: stdin, stdout
    assert all(ex["explanation"][lang] in st for ex in meta["examples"])
    assert ("Example 3" if lang == "en" else "Ví dụ 3") in st and ("standard input" if lang == "en" else "stdin") in st
    text = json.dumps(doc, ensure_ascii=False)
    for secret in (meta["interviewer_notes"]["en"], meta["interviewer_notes"]["vi"], "interviewer_notes", "ref_code", "Kadane"):
        assert secret not in text
    assert "def solution" not in st and "cur + x" not in st  # lời giải không ở trong đề


def test_statement_renames_only_the_function_name():
    text = "Write `solution` so that solution(a) works; a solution is my_solution(x) or `solutions`."
    assert team.rename_function(text, "solution") == "Write `solve` so that solve(a) works; a solution is my_solution(x) or `solutions`."


def test_export_drops_tests_over_the_caps(verified_env, monkeypatch):
    env = verified_env
    approve(env)
    s = load_problem(env.dir).meta.signature
    tests = collected(env)
    cap = max(len(codec.encode_stdin(s, t["inputs"])) for g in ("sample", "basic", "edge") for t in tests[g])
    big = [t for t in tests["large"] if len(codec.encode_stdin(s, t["inputs"])) > cap]
    assert big  # bài đồ chơi có test large lớn hơn mọi test khác
    monkeypatch.setattr(team, "STDIN_MAX_BYTES", cap)
    rep, doc = run_export(env)
    (p,) = rep.problems
    assert p.tests_dropped == {"sample": 0, "basic": 0, "edge": 0, "large": len(big)} and p.tests_kept["large"] == len(tests["large"]) - len(big)
    assert p.dropped_by_cap == {"stdin": len(big), "stdout": 0}
    assert len(doc["items"][0]["tests"]) == sum(len(v) for v in tests.values()) - len(big) and p.max_stdin_bytes <= cap < p.largest_dropped_stdin_bytes
    assert (p.warnings != []) == (len(big) == len(tests["large"]))
    monkeypatch.setattr(team, "STDIN_MAX_BYTES", 0)  # bỏ hết: không còn đủ 6 test → bài không xuất được, không có file
    out_of(env).unlink()
    with pytest.raises(team.ExportError) as e:
        run_export(env)
    assert TOY_ID in str(e.value) and "need >= 6" in str(e.value) and not out_of(env).exists()


def test_export_warns_when_every_large_test_is_dropped(verified_env, monkeypatch):
    env = verified_env
    approve(env)
    s = load_problem(env.dir).meta.signature
    tests = collected(env)
    monkeypatch.setattr(team, "STDIN_MAX_BYTES", min(len(codec.encode_stdin(s, t["inputs"])) for t in tests["large"]) - 1)
    rep, _doc = run_export(env)
    (p,) = rep.problems
    assert p.exported and p.tests_kept["large"] == 0 and p.tests_dropped["large"] == len(tests["large"]) and "large" in p.warnings[0]


def test_export_drops_tests_whose_stdout_is_over_the_cap(verified_env, monkeypatch):
    env = verified_env
    approve(env)
    s = load_problem(env.dir).meta.signature
    sizes = {g: [len(codec.encode_stdout(s.returns, t["expected"])) for t in ts] for g, ts in collected(env).items()}
    cap = max(n for ns in sizes.values() for n in ns) - 1  # bỏ đúng các test có stdout dài nhất
    want = {g: sum(n > cap for n in ns) for g, ns in sizes.items()}
    assert 0 < sum(want.values()) and sum(len(ns) for ns in sizes.values()) - sum(want.values()) >= 6
    monkeypatch.setattr(team, "STDOUT_MAX_BYTES", cap)
    rep, doc = run_export(env)
    assert rep.problems[0].tests_dropped == want and all(len(t["stdout"]) <= cap for t in doc["items"][0]["tests"])
    assert rep.problems[0].dropped_by_cap == {"stdin": 0, "stdout": sum(want.values())}


def test_export_only_approved_by_default(verified_env):
    env = verified_env
    with pytest.raises(team.ExportError) as e:
        run_export(env)
    assert "not approved" in str(e.value) and "--include-unapproved" in str(e.value) and not out_of(env).exists()
    _rep, doc = run_export(env, include_unapproved=True)
    assert doc["items"][0]["status"] == "draft"
    approve(env)
    assert run_export(env)[1]["items"][0]["status"] == "approved"
    assert run_export(env, include_unapproved=True)[1]["items"][0]["status"] == "approved"


def test_export_treats_an_outdated_approval_as_unapproved(verified_env):
    env = verified_env
    approve(env)
    edit_json(env.dir / "problem.json", statement={"vi": "đề đã sửa", "en": "edited statement"})
    repin(env, reapprove=False)  # như một lần verify mới sau khi sửa, chưa duyệt lại
    with pytest.raises(team.ExportError, match="out of date"):
        run_export(env)
    _rep, doc = run_export(env, include_unapproved=True)
    assert doc["items"][0]["status"] == "draft" and doc["items"][0]["statement"].startswith("edited statement")


def test_export_skips_bad_problems_without_failing_the_others(verified_env):
    env = verified_env
    approve(env)
    failed = clone(env, "failed", "p-9003")
    edit_json(failed.dir / "report.json", status="fail", fail_reasons=["step5: kill rate 80.0% (8/10) is below 95%"])
    unverified = clone(env, "unverified", "p-9004")
    (unverified.dir / "report.json").unlink()
    stale = clone(env, "stale", "p-9005")
    (stale.dir / "refs" / "ref_a.py").write_text("def solution(a):\n    return 0\n", encoding="utf-8")
    (env.problems_root / "half-written").mkdir()  # thư mục chưa có problem.json: không phải bài
    rep, doc = run_export(env)
    assert [i["id"] for i in doc["items"]] == [team.item_id(TOY_ID)]
    why = {p.problem_id: p.reason for p in rep.skipped}
    assert set(why) == {"p-9003", "p-9004", "p-9005"}
    assert "fail" in why["p-9003"] and "step5" in why["p-9003"] and "report.json" in why["p-9004"] and "stale" in why["p-9005"] and "refs/ref_a.py" in why["p-9005"]
    assert read_json(team.sibling(out_of(env), "export"))["skipped"] == 3


def test_export_refuses_checkers_without_a_team_equivalent(multi_env):
    with pytest.raises(team.ExportError, match="custom"):
        run_export(multi_env, include_unapproved=True)


@pytest.mark.parametrize(
    "decl, returns, want",
    [
        ({"type": "exact"}, "int", "tokens"), ({"type": "exact"}, "list[list[string]]", "tokens"), ({"type": "float"}, "float", "float:1e-6"),
        ({"type": "float", "rel_tol": 1e-4, "abs_tol": 1e-5}, "list[float]", "float:1e-6"), ({"type": "float", "rel_tol": 1e-7}, "float", None),
        ({"type": "float", "abs_tol": 0}, "float", None), ({"type": "exact"}, "float", None), ({"type": "exact"}, "list[list[float]]", None),
        ({"type": "unordered"}, "list[int]", None), ({"type": "custom"}, "list[int]", None),
    ],
)  # fmt: skip
def test_team_checker_mapping(decl, returns, want):
    checker = CheckerDecl.model_validate(decl)
    if want is None:
        with pytest.raises(team._Skip):
            team.team_checker(checker, returns)
    else:
        assert team.team_checker(checker, returns) == want


def _open_javascript(env, keep: bool) -> None:
    """Như problem.json lúc kiểm định có cả javascript; báo cáo giữ (`keep`) hoặc đã bỏ javascript."""
    edit_json(env.dir / "problem.json", languages=["python", "javascript"])
    report = read_json(env.dir / "report.json")
    timing = report["timing"]
    if keep:
        timing["ref_time_ms"]["javascript"], timing["time_limit_ms"]["javascript"] = 40, 1000
        edit_json(env.dir / "report.json", languages=["python", "javascript"], timing=timing)
    else:
        edit_json(env.dir / "report.json", languages=["python"], languages_dropped={"javascript": "test edge/002 has an integer beyond 2^53"})
    repin(env)


@pytest.mark.parametrize("keep", [True, False])
def test_export_languages_follow_the_report(verified_env, keep):
    env = verified_env
    _open_javascript(env, keep)
    rep, doc = run_export(env, include_unapproved=True)
    (item,) = doc["items"]
    if keep:
        assert item["languages"] == ["python", "javascript"] and set(item["starter_code"]) == set(item["reference_solution"]) == {"python", "javascript"}
        js = item["reference_solution"]["javascript"]
        assert (env.dir / "refs" / "ref_a.js").read_text(encoding="utf-8").strip() in js and "const solve = solution;" in js
    else:
        assert item["languages"] == ["python"] and set(item["starter_code"]) == set(item["reference_solution"]) == {"python"}
    assert rep.problems[0].languages == item["languages"]


def test_export_is_deterministic(verified_env):
    approve(verified_env)
    run_export(verified_env)
    first = out_of(verified_env).read_bytes()
    run_export(verified_env)
    assert out_of(verified_env).read_bytes() == first
    assert sorted(p.name for p in out_of(verified_env).parent.iterdir()) == ["coding.export.json", "coding.json"]  # không sót file tạm


def test_cli_export_team_prints_counts_not_tests(verified_env, capsys):
    env = verified_env
    out = env.problems_root.parent / "x" / "coding.json"
    assert cli.main(["export-team", "--problems-root", str(env.problems_root), "--data-dir", str(env.data_dir), "--out", str(out), "--include-unapproved", "--lang", "vi"]) == 0
    printed = capsys.readouterr().out
    assert f"{TOY_ID} -> " in printed and "draft" in printed and "1 items" in printed and "tests" in printed
    assert "1 -2 3 4 -1" not in printed and "def " not in printed
    assert read_json(out)["items"][0]["title"] == read_json(env.dir / "problem.json")["title"]["vi"]


# ---------------------------------------------------------------------------------------------------------------- check-team

def test_outputs_match_by_checker():
    assert team.outputs_match("tokens", "1 2\n3\n", "1  2 3") and not team.outputs_match("tokens", "1 2", "1 2 3") and not team.outputs_match("tokens", "true", "True")
    assert team.outputs_match("float:1e-6", "0.1 2.0", "0.1000000001 2") and team.outputs_match("float:1e-6", "1000000.0", "1000000.5")
    assert not team.outputs_match("float:1e-6", "0.1", "0.1001") and not team.outputs_match("float:1e-6", "true", "false") and not team.outputs_match("float:1e-6", "1", "nan")
    assert team.outputs_match("exact", "a\n", "a\n") and not team.outputs_match("exact", "a\n", "a")


def _exported(env, js: bool = False) -> "tuple[dict, object]":
    if js:
        _open_javascript(env, True)
    approve(env)
    run_export(env)
    return read_json(out_of(env)), out_of(env)


def _rewrite(path, **changes) -> None:
    doc = read_json(path)
    doc["items"][0].update(changes)
    path.write_text(json.dumps(doc), encoding="utf-8")


def test_check_passes_the_export(verified_env):
    _doc, path = _exported(verified_env)
    judge = FakeJudge()
    result = team.check(path, judge, node=None)
    assert (result["items"], result["ok"], result["failed"]) == (1, 1, 0)
    (r,) = result["results"]
    assert r["problem_id"] == TOY_ID and r["errors"] == [] and r["ok"] is True and set(r["languages"]) == {"python"}
    py = r["languages"]["python"]
    assert py["measured_by"] == "judge /run_stdin python3" and py["starter"]["ok"] and py["reference"]["ok"] and py["reference"]["statuses"] == {"ok": py["reference"]["tests"]}
    assert {c.language for c in judge.calls} == {"python3"} and {c.path for c in judge.calls} == {"/run_stdin"}


def test_check_catches_a_wrong_reference_and_a_crashing_starter(verified_env):
    doc, path = _exported(verified_env)
    item = doc["items"][0]
    _rewrite(path, reference_solution={"python": item["starter_code"]["python"]}, starter_code={"python": "import sys\nsys.stdin.read()\nraise SystemExit(3)\n"})
    result = team.check(path, FakeJudge(), node=None)
    py = result["results"][0]["languages"]["python"]
    assert result["failed"] == 1 and not result["results"][0]["ok"]
    assert py["starter"]["ok"] is False and py["starter"]["statuses"] == {"runtime_error": len(item["tests"])} and py["starter"]["first_failed_test"] == 0
    assert py["reference"]["ok"] is False and py["reference"]["statuses"].get("wrong_answer", 0) > 0  # stub trả 0: sai ở mọi test đáp án khác 0


def test_check_counts_timeouts(verified_env):
    _doc, path = _exported(verified_env)
    judge = FakeJudge(default_time_ms=5000)  # > time_ms: judge trả timeout
    result = team.check(path, judge, node=None)
    py = result["results"][0]["languages"]["python"]
    assert py["reference"]["ok"] is False and set(py["reference"]["statuses"]) == {"timeout"}


def test_check_rejects_an_item_of_the_wrong_shape(verified_env):
    doc, path = _exported(verified_env)
    tests = doc["items"][0]["tests"]
    _rewrite(path, tests=[t for t in tests if t["hidden"]][:5], statement="no sections", checker="fuzzy")
    judge = FakeJudge()
    result = team.check(path, judge, node=None)
    errors = " | ".join(result["results"][0]["errors"])
    assert result["failed"] == 1 and "need >= 6" in errors and "## Input" in errors and "fuzzy" in errors and judge.calls == []


@needs_node
def test_check_runs_javascript_on_local_node(verified_env):
    doc, path = _exported(verified_env, js=True)
    result = team.check(path, FakeJudge(), node=NODE)
    js = result["results"][0]["languages"]["javascript"]
    assert result["ok"] == 1 and "local node" in js["measured_by"] and js["starter"]["ok"] and js["reference"]["ok"] and js["reference"]["tests"] == len(doc["items"][0]["tests"])
    _rewrite(path, reference_solution={**doc["items"][0]["reference_solution"], "javascript": doc["items"][0]["starter_code"]["javascript"]})
    js = team.check(path, FakeJudge(), node=NODE)["results"][0]["languages"]["javascript"]
    assert js["reference"]["ok"] is False and js["reference"]["statuses"].get("wrong_answer", 0) > 0


def test_check_without_node_skips_javascript(verified_env):
    _doc, path = _exported(verified_env, js=True)
    result = team.check(path, FakeJudge(), node=None)
    js = result["results"][0]["languages"]["javascript"]
    assert js["starter"] == {"ok": None, "skipped": "node not installed"} and result["ok"] == 1


def test_cli_check_team_writes_the_result_and_sets_the_exit_code(verified_env, tmp_path, monkeypatch, capsys):
    import judge.client as client

    _doc, path = _exported(verified_env)
    key = tmp_path / ".env.judge"
    key.write_text("JUDGE_KEY=test-key\n", encoding="utf-8")

    class Fake(FakeJudge):
        def __init__(self, url, key_):
            super().__init__()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    monkeypatch.setattr(client, "JudgeClient", Fake)
    argv = ["check-team", "--file", str(path), "--judge-key-file", str(key)]
    assert cli.main(argv) == 0
    printed = capsys.readouterr().out
    assert f"{TOY_ID}: ok" in printed and "1 ok, 0 failed" in printed and "test-key" not in printed
    saved = read_json(team.sibling(path, "check"))
    assert saved["ok"] == 1 and saved["results"][0]["problem_id"] == TOY_ID
    _rewrite(path, reference_solution={"python": read_json(path)["items"][0]["starter_code"]["python"]})
    assert cli.main(argv) == 1 and "FAIL" in capsys.readouterr().out
    assert cli.main(["check-team", "--file", str(path), "--judge-key-file", str(tmp_path / "missing")]) == 2
