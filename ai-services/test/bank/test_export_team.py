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
    "id", "bank_id", "language", "kind", "title", "statement", "difficulty", "topic", "tags", "est_minutes", "languages", "starter_code", "tests", "checker", "limits",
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


CLASHES = [
    (  # builtin mà phần đọc-in Python dùng
        [("next", "list[int]"), ("map", "list[list[int]]"), ("str", "float"), ("int", "int"), ("range", "string"), ("iter", "bool"), ("repr", "list[string]"), ("float", "list[float]")],
        "list[int]", [[1, 2, 3], [[1], [2, 3]], 1.5, 7, "abcd", True, ["x", "y"], [0.5]], "3 3 3 7 4 1 2 1\n",
        "def solution(next, map, str, int, range, iter, repr, float):\n    return [len(next), sum(len(r) for r in map), round(str * 2), int, len(range), 1 if iter else 0, len(repr), len(float)]\n",
        "function solution(next, map, str, int, range, iter, repr, float) {\n  return [next.length, map.reduce((s, r) => s + r.length, 0), Math.round(str * 2), int, range.length, iter ? 1 : 0, repr.length, float.length];\n}\n",
    ),
    (  # biến / import của phần đọc-in, và hai tên trùng nhau sau khi thêm `_`
        [("tokens", "int"), ("tokens_", "int"), ("result", "int"), ("sys", "int"), ("islice", "list[int]"), ("_main", "int"), ("t", "int"), ("x", "int")],
        "float", [1, 2, 3, 4, [5, 6], 7, 8, 9], "317.25\n",
        "def solution(tokens, tokens_, result, sys, islice, _main, t, x):\n    return (tokens * 1000 + tokens_ * 100 + result * 10 + sys + sum(islice) + _main + t + x) / 4\n",
        "function solution(tokens, tokens_, result, sys, islice, _main, t, x) {\n  return (tokens * 1000 + tokens_ * 100 + result * 10 + sys + islice.reduce((a, b) => a + b, 0) + _main + t + x) / 4;\n}\n",
    ),
    (  # tên của phần đọc-in JS và biến toàn cục của node
        [("pos", "int"), ("read", "list[list[int]]"), ("solve", "int"), ("require", "int"), ("process", "int"), ("row", "list[int]"), ("module", "int"), ("exports", "int")],
        "int", [1, [[2, 3], []], 4, 5, 6, [7, 8], 9, 10], "55\n",
        "def solution(pos, read, solve, require, process, row, module, exports):\n    return pos + sum(map(sum, read)) + solve + require + process + sum(row) + module + exports\n",
        "function solution(pos, read, solve, require, process, row, module, exports) {\n  return pos + read.flat().reduce((a, b) => a + b, 0) + solve + require + process + row.reduce((a, b) => a + b, 0) + module + exports;\n}\n",
    ),
]  # fmt: skip


@pytest.mark.parametrize("case", range(len(CLASHES)))
@pytest.mark.parametrize("language", ["python", pytest.param("javascript", marks=needs_node)])
def test_parameter_names_never_break_the_io_code(language, case):
    params, returns, values, want, py, js = CLASHES[case]
    s = sig(params, returns)
    stdin = codec.encode_stdin(s, values)
    run = run_python if language == "python" else run_js
    stub = run(codec.starter(s, language), stdin)
    assert stub.returncode == 0, stub.stderr.decode()
    ref = run(codec.with_solution(s, language, py if language == "python" else js), stdin)
    assert ref.returncode == 0, ref.stderr.decode()
    assert ref.stdout.decode() == want
    names = codec.LANGS[language].params(s)
    local = [v for _, v, _ in names]
    assert [n for n, _, _ in names] == [n for n, _ in params]  # chữ ký `solve` giữ tên gốc
    assert len(set(local)) == len(local) and not set(local) & codec.LANGS[language].io_names


SHADOWING = {  # lời giải đặt lại ở mức trên cùng những tên mà phần đọc-in dùng
    "python": "import sys\n\ndef next(i):\n    return i + 1\n\nmap = 'shadowed'\nstr = None\nint = None\ntokens = 'mine'\n\ndef solution(a):\n    return next(sum(a))\n",
    "javascript": "const tokens = 'mine';\nlet pos = 99;\nfunction next(i) {\n  return i + 1;\n}\nfunction solution(a) {\n  return next(a.reduce((x, y) => x + y, 0));\n}\n",
}


@pytest.mark.parametrize("language", ["python", pytest.param("javascript", marks=needs_node)])
def test_solution_globals_do_not_break_the_io_code(language):
    s = sig([("a", "list[int]")], "int")
    run = run_python if language == "python" else run_js
    out = run(codec.with_solution(s, language, SHADOWING[language]), codec.encode_stdin(s, [[1, 2, 3]]))
    assert out.returncode == 0, out.stderr.decode()
    assert out.stdout.decode() == "7\n"


def test_python_reference_may_start_with_future_imports():
    s = sig([("a", "list[int]")], "int")
    out = run_python(codec.with_solution(s, "python", "from __future__ import annotations\n\ndef solution(a: list[int]) -> int:\n    return len(a)\n"), "2\n5 6\n")
    assert out.returncode == 0 and out.stdout.decode() == "2\n", out.stderr.decode()


@pytest.mark.parametrize(
    "language, code, name",
    [
        ("python", "def solve(a):\n    return 0\n\ndef solution(a):\n    return solve(a)\n", "solve"),
        ("python", "def _main():\n    return 0\n\ndef solution(a):\n    return _main()\n", "_main"),
        ("javascript", "function solve(a) {\n  return 0;\n}\nfunction solution(a) {\n  return solve(a);\n}\n", "solve"),
        ("javascript", "const solve = (a) => 0;\nfunction solution(a) {\n  return solve(a);\n}\n", "solve"),
    ],
)  # fmt: skip
def test_reference_that_redefines_a_starter_name_is_refused(language, code, name):
    with pytest.raises(codec.SpliceError, match=name):
        codec.with_solution(sig([("a", "list[int]")], "int"), language, code)


@needs_node
def test_javascript_reference_named_solve_without_semicolon():
    s = Signature.model_validate({"name": "solve", "params": [{"name": "a", "type": "list[int]"}], "returns": "int"})
    out = run_js(codec.with_solution(s, "javascript", "const solve = function (a) {\n  return a.length;\n}\nmodule.exports = solve"), "3\n1 2 3\n")
    assert out.returncode == 0 and out.stdout.decode() == "3\n", out.stderr.decode()


def test_python_starter_round_trips_big_integers():
    s = sig([("x", "list[int]")], "list[int]")
    value = [10**30, -(2**70), 2**63, 0]
    out = run_python(codec.with_solution(s, "python", ECHO["python"]), codec.encode_stdin(s, [value]))
    assert out.returncode == 0 and out.stdout.decode() == codec.encode_stdout("list[int]", value)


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


def run_export(env, lang: str = "en", **kw) -> "tuple[team.ExportReport, dict]":
    """Mặc định một ngôn ngữ (en) để test về một item cho gọn; test của `both` (mặc định của `export`) ở cuối file."""
    rep = team.export(env.problems_root, env.data_dir, out_of(env), lang=lang, **kw)
    return rep, read_json(out_of(env))


def collected(env) -> dict:
    return collect_tests(load_problem(env.dir), read_report(env.dir), env.data_dir)


def test_export_item_has_the_team_fields(verified_env):
    env = verified_env
    approve(env)
    rep, doc = run_export(env)
    meta, report = read_json(env.dir / "problem.json"), read_json(env.dir / "report.json")
    assert set(doc) == {"description", "admin_only_fields", "items"} and "SOW-03" in doc["description"]
    assert doc["admin_only_fields"] == ["reference_solution", "source", "tests[hidden=true]", "topic", "tags"]  # topic / tags gọi tên cách giải
    assert all(f"`{f}`" in doc["description"] for f in ("reference_solution", "source", "hidden: true", "topic", "tags")) and "ADMIN ONLY" in doc["description"]
    (item,) = doc["items"]
    assert set(item) == ITEM_KEYS
    assert item["id"] == str(uuid.uuid5(team.NAMESPACE, f"voxhire-bank:{TOY_ID}:en")) == team.item_id(TOY_ID, "en") and (item["bank_id"], item["language"]) == (TOY_ID, "en")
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
    assert p.max_stdin_bytes == max(len(t["stdin"]) for t in item["tests"]) and p.item_bytes["en"] > 0 and rep.file_bytes == out_of(env).stat().st_size
    side = read_json(team.sibling(out_of(env), "export"))
    assert (side["problems_exported"], side["items"], side["statement_languages"]) == (1, 1, ["en"]) and side["problems"][0]["problem_id"] == TOY_ID and side["caps"] == {"stdin_bytes": 1024 * 1024, "stdout_bytes": 60_000, "item_bytes": 3_000_000}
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
    for secret in (meta["interviewer_notes"]["en"], meta["interviewer_notes"]["vi"], "interviewer_notes", "ref_code"):
        assert secret not in text
    assert "kadane" not in st.lower()  # thuật toán chỉ ở `tags` (D7: topics + skills), không ở đề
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
    assert p.dropped_by_cap == {"stdin": len(big), "stdout": 0, "budget": 0}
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
    assert rep.problems[0].dropped_by_cap == {"stdin": 0, "stdout": sum(want.values()), "budget": 0}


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
    assert [i["id"] for i in doc["items"]] == [team.item_id(TOY_ID, "en")]
    why = {p.problem_id: p.reason for p in rep.skipped}
    assert set(why) == {"p-9003", "p-9004", "p-9005"}
    assert "fail" in why["p-9003"] and "step5" in why["p-9003"] and "report.json" in why["p-9004"] and "stale" in why["p-9005"] and "refs/ref_a.py" in why["p-9005"]
    assert read_json(team.sibling(out_of(env), "export"))["problems_skipped"] == 3


def test_export_refuses_checkers_without_a_team_equivalent(multi_env):
    with pytest.raises(team.ExportError, match="custom"):
        run_export(multi_env, include_unapproved=True)


@pytest.mark.parametrize(
    "decl, returns, want",
    [
        ({"type": "exact"}, "int", "tokens"), ({"type": "exact"}, "list[list[string]]", None), ({"type": "float"}, "float", "float:1e-6"),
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
    assert f"{TOY_ID} -> vi " in printed and "draft" in printed and "1 items from 1 problems" in printed and "tests" in printed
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
    assert f"{TOY_ID} en: ok" in printed and "1 ok, 0 failed" in printed and "test-key" not in printed
    saved = read_json(team.sibling(path, "check"))
    assert saved["ok"] == 1 and saved["results"][0]["problem_id"] == TOY_ID
    _rewrite(path, reference_solution={"python": read_json(path)["items"][0]["starter_code"]["python"]})
    assert cli.main(argv) == 1 and "FAIL" in capsys.readouterr().out
    assert cli.main(["check-team", "--file", str(path), "--judge-key-file", str(tmp_path / "missing")]) == 2

    class Broken(Fake):
        def __init__(self, url, key_):
            super().__init__(url, key_)
            self.fail_always(client.JudgeError(500, "boom"))  # HTTP khác 200: JudgeFailure ngay, không thử lại

    monkeypatch.setattr(client, "JudgeClient", Broken)
    assert cli.main(argv) == 2 and "error: judge answered HTTP 500" in capsys.readouterr().err


# ---------------------------------------------------------------------------------------------------------------- vòng sửa 1 (review M3–M6)

def test_check_does_not_pass_an_item_where_no_reference_ran(verified_env):
    doc, path = _exported(verified_env)
    item = doc["items"][0]
    _rewrite(path, languages=["java"], starter_code={"java": "public class Main {}"}, reference_solution={"java": "public class Main {}"})
    result = team.check(path, FakeJudge(), node=None)
    r = result["results"][0]
    assert r["errors"] == [] and r["ok"] is False and result["failed"] == 1 and "no reference" in r["not_checked"]
    assert r["languages"]["java"]["reference"] == {"ok": None, "skipped": "no runner for this language"}
    _rewrite(path, languages=["python", "javascript"], starter_code={**item["starter_code"], "javascript": "x"}, reference_solution={"javascript": "x"})
    assert team.check(path, FakeJudge(), node=None)["results"][0]["ok"] is False  # reference duy nhất là JS mà không có node


@pytest.mark.parametrize("checker", ["float:.", "float:", "float:nan", "float:-1", "float", "fuzzy"])
def test_item_errors_validates_the_tolerance(verified_env, checker):
    doc, _path = _exported(verified_env)
    assert any("checker" in e for e in team.item_errors({**doc["items"][0], "checker": checker}))
    assert team.item_errors({**doc["items"][0], "checker": "float:1e-6"}) == []


def test_check_with_a_float_checker(verified_env):
    _doc, path = _exported(verified_env)
    _rewrite(path, checker="float:1e-6")
    assert team.check(path, FakeJudge(), node=None)["ok"] == 1


def test_statement_states_the_float_tolerance(verified_env):
    meta = load_problem(verified_env.dir).meta
    examples = [(codec.encode_stdin(meta.signature, ex.inputs), codec.encode_stdout(meta.signature.returns, ex.output)) for ex in meta.examples]
    assert "tolerance of 1e-6" in team.statement(meta, "en", team.FLOAT_CHECKER, examples) and "tolerance" not in team.statement(meta, "en", "tokens", examples)
    assert "sai số cho phép 1e-6" in team.statement(meta, "vi", team.FLOAT_CHECKER, examples)


def test_fence_is_longer_than_any_backtick_run():
    assert team._fence("a\n") == "```text\na\n```"
    assert team._fence("x```y\n") == "````text\nx```y\n````" and team._fence("`````\n").startswith("``````text\n")


def test_export_refuses_a_report_without_a_judge_version(verified_env):
    env = verified_env
    approve(env)
    edit_json(env.dir / "report.json", judge=None)
    with pytest.raises(team.ExportError, match="no judge version"):
        run_export(env)


@pytest.mark.parametrize("name, value, why", [("MIN_SAMPLE", 4, "3 sample"), ("MIN_HIDDEN", 1000, "hidden")])
def test_export_needs_enough_hidden_and_sample_tests(verified_env, monkeypatch, name, value, why):
    approve(verified_env)
    monkeypatch.setattr(team, name, value)
    with pytest.raises(team.ExportError) as e:
        run_export(verified_env)
    assert why in str(e.value) and f">= {value}" in str(e.value)


def test_export_skips_a_problem_whose_test_fails_the_codec(verified_env, monkeypatch):
    env = verified_env
    approve(env)
    clone(env, "bad", "p-9006")
    real = team.collect_tests

    def broken(problem, report, data_dir):
        tests = real(problem, report, data_dir)
        if problem.meta.id == "p-9006":
            tests["edge"][0] = {**tests["edge"][0], "expected": "not an int"}
        return tests

    monkeypatch.setattr(team, "collect_tests", broken)
    rep, doc = run_export(env)
    assert [i["id"] for i in doc["items"]] == [team.item_id(TOY_ID, "en")]
    (bad,) = rep.skipped
    assert bad.problem_id == "p-9006" and "edge/001" in bad.reason and "output: not an integer" in bad.reason and "not an int" not in bad.reason.replace("not an integer", "")


def test_export_removes_the_stale_check_report_and_says_when_the_old_file_stays(verified_env):
    env = verified_env
    approve(env)
    run_export(env)
    team.sibling(out_of(env), "check").write_text("{}", encoding="utf-8")
    run_export(env)
    assert not team.sibling(out_of(env), "check").exists()
    edit_json(env.dir / "report.json", status="fail", fail_reasons=["step3: x"])
    with pytest.raises(team.ExportError, match="left in place"):
        run_export(env)
    assert out_of(env).exists()


# ---------------------------------------------------------------------------------------------------------------- vòng sửa 2: ngân sách của item

def _sizes(env) -> "dict[str, list[tuple[str, int]]]":
    """nhóm → [(id, byte stdin + stdout)] theo thứ tự xuất."""
    s = load_problem(env.dir).meta.signature
    return {g: [(t["id"], len(codec.encode_stdin(s, t["inputs"]).encode()) + len(codec.encode_stdout(s.returns, t["expected"]).encode())) for t in ts] for g, ts in collected(env).items()}


def _mark_export_size(env, test_id: str) -> None:
    manifest = read_json(env.dir / "tests" / "manifest.json")
    for e in manifest["tests"]:
        if e["id"] == test_id:
            e["covers"] = "export-size: n under the caps"
    (env.dir / "tests" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    repin(env)  # như một lần verify mới với manifest này (và duyệt lại)


def test_item_budget_constant():
    assert team.ITEM_MAX_BYTES == 3_000_000 and team.export_size("export-size") and team.export_size("export-size: n=10^5") and not team.export_size("max n, export-size later")


def test_budget_drops_the_largest_large_tests_first(verified_env, monkeypatch):
    env = verified_env
    approve(env)
    sizes = _sizes(env)
    total = sum(n for ts in sizes.values() for _, n in ts)
    large = sorted(sizes["large"], key=lambda x: -x[1])
    monkeypatch.setattr(team, "ITEM_MAX_BYTES", total - 1)
    rep, doc = run_export(env)
    (p,) = rep.problems
    assert p.dropped_by_cap == {"stdin": 0, "stdout": 0, "budget": 1} and p.tests_dropped == {"sample": 0, "basic": 0, "edge": 0, "large": 1}
    assert p.tests_bytes == total - large[0][1] <= team.ITEM_MAX_BYTES and p.largest_dropped_stdin_bytes > 0
    s = load_problem(env.dir).meta.signature
    kept = {t["stdin"] for t in doc["items"][0]["tests"]}
    dropped_test = next(t for t in collected(env)["large"] if t["id"] == large[0][0])
    assert codec.encode_stdin(s, dropped_test["inputs"]) not in kept and len(kept) == sum(len(ts) for ts in sizes.values()) - 1
    assert p.warnings == []


def test_budget_never_drops_export_size_tests(verified_env, monkeypatch):
    env = verified_env
    approve(env)
    sizes = _sizes(env)
    large = sorted(sizes["large"], key=lambda x: -x[1])
    _mark_export_size(env, large[0][0])  # test lớn nhất được giữ: test lớn thứ hai bị bỏ thay
    total = sum(n for ts in sizes.values() for _, n in ts)
    monkeypatch.setattr(team, "ITEM_MAX_BYTES", total - 1)
    rep, _doc = run_export(env)
    (p,) = rep.problems
    assert p.dropped_by_cap["budget"] == 1 and p.tests_bytes == total - large[1][1]
    monkeypatch.setattr(team, "ITEM_MAX_BYTES", sum(n for g in ("sample", "basic", "edge") for _, n in sizes[g]) + large[0][1])
    rep, doc = run_export(env)
    (p,) = rep.problems  # mọi large khác bị bỏ, test cỡ xuất ở lại: còn large, không cảnh báo
    assert p.tests_kept["large"] == 1 and p.dropped_by_cap["budget"] == len(large) - 1 and p.warnings == []


def test_budget_keeps_every_other_group_and_refuses_when_it_cannot_fit(verified_env, monkeypatch):
    env = verified_env
    approve(env)
    sizes = _sizes(env)
    small = sum(n for g in ("sample", "basic", "edge") for _, n in sizes[g])
    monkeypatch.setattr(team, "ITEM_MAX_BYTES", small)  # vừa đủ cho sample + basic + edge: bỏ hết large, cảnh báo
    rep, _doc = run_export(env)
    (p,) = rep.problems
    assert p.exported and p.tests_kept["large"] == 0 and p.dropped_by_cap["budget"] == len(sizes["large"]) and "every large test" in p.warnings[0]
    assert all(p.tests_kept[g] == len(sizes[g]) for g in ("sample", "basic", "edge"))
    monkeypatch.setattr(team, "ITEM_MAX_BYTES", small - 1)  # không bao giờ bỏ sample / basic / edge: không vừa → không xuất
    with pytest.raises(team.ExportError) as e:
        run_export(env)
    assert "item budget" in str(e.value) and TOY_ID in str(e.value)


def test_budget_drops_that_break_the_test_minimum_refuse_the_problem(verified_env, monkeypatch):
    env = verified_env
    approve(env)
    sizes = _sizes(env)
    monkeypatch.setattr(team, "ITEM_MAX_BYTES", sum(n for ts in sizes.values() for _, n in ts) - 1)
    monkeypatch.setattr(team, "MIN_TESTS", sum(len(ts) for ts in sizes.values()))
    with pytest.raises(team.ExportError) as e:
        run_export(env)
    assert "item budget" in str(e.value) and f"need >= {team.MIN_TESTS}" in str(e.value)


def test_cli_prints_the_budget_count(verified_env, capsys, monkeypatch):
    env = verified_env
    sizes = _sizes(env)
    monkeypatch.setattr(team, "ITEM_MAX_BYTES", sum(n for ts in sizes.values() for _, n in ts) - 1)
    out = env.problems_root.parent / "x" / "coding.json"
    assert cli.main(["export-team", "--problems-root", str(env.problems_root), "--data-dir", str(env.data_dir), "--out", str(out), "--include-unapproved"]) == 0
    assert "item budget: 0 / 0 / 1" in capsys.readouterr().out


# ---------------------------------------------------------------------------------------------------------------- vòng 3: một item mỗi ngôn ngữ đề (en + vi)

SHARED_KEYS = ITEM_KEYS - {"id", "language", "title", "statement"}


def test_export_defaults_to_one_item_per_statement_language(verified_env):
    env = verified_env
    approve(env)
    rep = team.export(env.problems_root, env.data_dir, out_of(env))  # mặc định: both
    doc = read_json(out_of(env))
    meta = read_json(env.dir / "problem.json")
    en, vi = doc["items"]
    assert (en["language"], vi["language"]) == ("en", "vi") and set(en) == set(vi) == ITEM_KEYS
    assert en["id"] == team.item_id(TOY_ID, "en") != vi["id"] == team.item_id(TOY_ID, "vi") and en["bank_id"] == vi["bank_id"] == TOY_ID
    assert all(en[k] == vi[k] for k in SHARED_KEYS)  # test, starter, reference, limits, checker... giống hệt
    for item, lang in ((en, "en"), (vi, "vi")):
        assert item["title"] == meta["title"][lang] and item["statement"].startswith(meta["statement"][lang].strip()) and meta["constraints"][lang] in item["statement"]
        assert team.item_errors(item) == []
    assert "standard input" in en["statement"] and "Example 1" in en["statement"] and "đầu vào chuẩn" in vi["statement"] and "Ví dụ 1" in vi["statement"]
    assert "Each problem appears once per statement language" in doc["description"] and "bank_id" in doc["description"] and "en, vi" in doc["description"]
    (p,) = rep.problems
    assert rep.items == 2 and len(rep.exported) == 1 and p.item_ids == {"en": en["id"], "vi": vi["id"]} and set(p.item_bytes) == {"en", "vi"}
    side = read_json(team.sibling(out_of(env), "export"))
    assert (side["problems_exported"], side["problems_skipped"], side["items"], side["statement_languages"], side["lang"]) == (1, 0, 2, ["en", "vi"], "both")


def test_two_language_ids_are_stable_and_distinct():
    ids = {team.item_id(pid, lang) for pid in ("p-0001", "p-0002") for lang in ("en", "vi")}
    assert len(ids) == 4 and team.item_id("p-0001", "en") == str(uuid.uuid5(team.NAMESPACE, "voxhire-bank:p-0001:en"))
    with pytest.raises(team.ExportError, match="en | vi | both"):
        team._langs("fr")


def test_both_languages_share_the_budget_result(verified_env, monkeypatch):
    env = verified_env
    approve(env)
    sizes = _sizes(env)
    monkeypatch.setattr(team, "ITEM_MAX_BYTES", sum(n for ts in sizes.values() for _, n in ts) - 1)
    rep, doc = run_export(env, lang="both")
    en, vi = doc["items"]
    assert en["tests"] == vi["tests"] and len(en["tests"]) == sum(len(ts) for ts in sizes.values()) - 1 and rep.problems[0].dropped_by_cap["budget"] == 1
    assert all(sum(len(t["stdin"].encode()) + len(t["stdout"].encode()) for t in i["tests"]) <= team.ITEM_MAX_BYTES for i in (en, vi))


def test_export_orders_items_by_problem_then_language(verified_env):
    env = verified_env
    approve(env)
    clone(env, "zz", "p-0042")
    _rep, doc = run_export(env, lang="both")
    assert [(i["bank_id"], i["language"]) for i in doc["items"]] == [("p-9001", "en"), ("p-9001", "vi"), ("p-0042", "en"), ("p-0042", "vi")]  # thứ tự thư mục: toy, zz


def test_check_judges_each_problem_once_and_records_both_items(verified_env):
    env = verified_env
    approve(env)
    run_export(env, lang="en")
    single = FakeJudge()
    team.check(out_of(env), single, node=None)
    run_export(env, lang="both")
    judge = FakeJudge()
    result = team.check(out_of(env), judge, node=None)
    en, vi = result["results"]
    assert len(judge.calls) == len(single.calls) and result["problems_judged"] == 1 and "judged once" in result["judging"]
    assert (result["items"], result["ok"], result["failed"]) == (2, 2, 0) and (en["language"], vi["language"]) == ("en", "vi")
    assert en["judged_with"] == vi["judged_with"] == en["id"] and en["languages"] == vi["languages"] and en["problem_id"] == vi["problem_id"] == TOY_ID


def test_check_judges_again_when_the_two_items_differ(verified_env):
    env = verified_env
    approve(env)
    _rep, doc = run_export(env, lang="both")
    doc["items"][1]["reference_solution"] = {"python": doc["items"][1]["starter_code"]["python"]}  # bản vi bị sửa tay: không còn giống bản en
    out_of(env).write_text(json.dumps(doc), encoding="utf-8")
    result = team.check(out_of(env), FakeJudge(), node=None)
    en, vi = result["results"]
    assert result["problems_judged"] == 2 and en["ok"] and not vi["ok"] and vi["judged_with"] == vi["id"]


def test_item_errors_needs_the_statement_language(verified_env):
    _rep, doc = run_export(verified_env, include_unapproved=True)
    item = doc["items"][0]
    assert any("language" in e for e in team.item_errors({**item, "language": "fr"}))
    assert any("bank_id" in e for e in team.item_errors({**item, "bank_id": 3}))


def test_cli_export_team_defaults_to_both(verified_env, capsys):
    env = verified_env
    out = env.problems_root.parent / "x" / "coding.json"
    assert cli.main(["export-team", "--problems-root", str(env.problems_root), "--data-dir", str(env.data_dir), "--out", str(out), "--include-unapproved"]) == 0
    printed = capsys.readouterr().out
    assert f"{TOY_ID} -> en " in printed and ", vi " in printed and "2 items from 1 problems" in printed
    assert [i["language"] for i in read_json(out)["items"]] == ["en", "vi"]
