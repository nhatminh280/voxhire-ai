"""Schema gói bài (ProblemMeta, TestEntry, SourceLock, Report, Solution) và bộ nạp `package.load_problem`."""
import ast
import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from bank import package, schema
from bank.package import PackageError, load_problem
from judge.checker import CheckerSpec

BI = {"vi": "tiếng Việt", "en": "english"}


def valid_meta(**over) -> dict:
    d = {
        "id": "p-0001",
        "version": 1,
        "title": {"vi": "Tổng hai số", "en": "Sum of two"},
        "statement": {"vi": "Cộng a và b.", "en": "Add a and b."},
        "interviewer_notes": BI,
        "level": "junior",
        "difficulty": "easy",
        "topics": ["array-string"],
        "skills": ["array-traversal", "arithmetic"],
        "signature": {"name": "solution", "params": [{"name": "a", "type": "int"}, {"name": "b", "type": "int"}], "returns": "int"},
        "constraints": BI,
        "limits": [{"name": "a", "min": -1000, "max": 1000}, {"name": "b", "min": -1000, "max": 1000}],
        "examples": [
            {"inputs": [1, 2], "output": 3, "explanation": BI},
            {"inputs": [5, 6], "output": 11, "explanation": BI},
        ],
        "checker": {"type": "exact"},
        "languages": ["python", "javascript"],
        "memory_mb": 256,
        "source": {
            "dataset": "deepmind/code_contests",
            "revision": "802411c3010cb00d1b05bad57ca77365a3c699d6",
            "original_id": "1000_A. Sum of Two",
            "url": "https://codeforces.com/contest/1000/problem/A",
            "license": "cc-by-4.0",
            "attribution": "DeepMind CodeContests (CC BY 4.0)",
        },
        "provenance": {"adapter.py": "opus-main", "problem.json": "sonnet-clean"},
        "approved": None,
    }
    d.update(over)
    return d


# ---------------------------------------------------------------- ProblemMeta

def test_problem_meta_accepts_valid_and_roundtrips():
    m = schema.ProblemMeta.model_validate(valid_meta())
    assert m.id == "p-0001" and m.memory_mb == 256 and m.approved is None
    assert schema.ProblemMeta.model_validate(json.loads(m.model_dump_json())) == m
    m2 = schema.ProblemMeta.model_validate(valid_meta(approved={"by": "minh", "at": "2026-11-20", "package_digest": "a" * 64}))
    assert m2.approved.by == "minh" and m2.approved.package_digest == "a" * 64


def test_problem_meta_rejects_unknown_topic_and_bad_id():
    with pytest.raises(ValidationError, match="topics"):
        schema.ProblemMeta.model_validate(valid_meta(topics=["quantum-computing"]))
    for bad in ("p-12", "P-0001", "p-00001", "p0001", "p-000a", "../p-0001", "p-0001\n"):
        with pytest.raises(ValidationError, match="id"):
            schema.ProblemMeta.model_validate(valid_meta(id=bad))
    assert set(schema.TOPICS) == {
        "array-string", "hash-table", "two-pointers-sliding-window", "sorting-binary-search",
        "stack-queue", "graph-bfs-dfs", "dynamic-programming", "greedy",
    }  # fmt: skip


def test_problem_meta_field_limits():
    bad = [
        {"topics": []}, {"topics": ["greedy", "array-string", "hash-table", "stack-queue"]}, {"topics": ["greedy", "greedy"]},
        {"version": 0}, {"level": "principal"}, {"difficulty": "extreme"}, {"memory_mb": 512},
        {"languages": []}, {"languages": ["ruby"]}, {"languages": ["python", "python"]},
        {"skills": ["Not A Slug"]}, {"examples": [valid_meta()["examples"][0]]},
        {"title": {"vi": "chỉ có vi"}}, {"approved": {"by": "x"}}, {"approved": {"by": "x", "at": "y"}}, {"approved": {"by": "x", "at": "y", "package_digest": "zz"}},
        {"limits": [{"name": "a", "min": 5, "max": 1}]},
        {"extra_field": 1},
    ]  # fmt: skip
    for over in bad:
        with pytest.raises(ValidationError):
            schema.ProblemMeta.model_validate(valid_meta(**over))


def test_problem_meta_examples_must_match_signature():
    ex = valid_meta()["examples"]
    wrong_arity = [{"inputs": [1], "output": 3, "explanation": BI}, ex[1]]
    wrong_type = [{"inputs": ["1", 2], "output": 3, "explanation": BI}, ex[1]]
    wrong_out = [{"inputs": [1, 2], "output": True, "explanation": BI}, ex[1]]  # bool không phải int
    for bad in (wrong_arity, wrong_type, wrong_out):
        with pytest.raises(ValidationError, match="example"):
            schema.ProblemMeta.model_validate(valid_meta(examples=bad))


def test_checker_in_meta_never_carries_code_and_converts_to_spec():
    with pytest.raises(ValidationError):
        schema.ProblemMeta.model_validate(valid_meta(checker={"type": "custom", "code": "def check(i, e, g): return True"}))
    m = schema.ProblemMeta.model_validate(valid_meta(checker={"type": "float", "rel_tol": 1e-4}))
    spec = m.checker.to_spec()
    assert isinstance(spec, CheckerSpec) and spec.type == "float" and spec.rel_tol == 1e-4 and spec.code is None
    custom = schema.ProblemMeta.model_validate(valid_meta(checker={"type": "custom"}))
    assert custom.checker.to_spec("def check(i, e, g): return True").code.startswith("def check")
    with pytest.raises(ValueError):
        custom.checker.to_spec()  # custom mà không có code → CheckerSpec từ chối


# ---------------------------------------------------------------- TestEntry / SourceLock / Report / Solution

def test_test_entry_validation():
    ok = {"id": "basic-001", "group": "basic", "sha256": "a" * 64, "bytes": 12, "covers": "n=1", "origin": "generator", "stored": True}
    assert schema.TestEntry.model_validate(ok).stored is True
    assert schema.TestEntry.model_validate(ok).inputs_sha256 is None and schema.TestEntry.model_validate({**ok, "inputs_sha256": "b" * 64}).inputs_sha256 == "b" * 64
    for over in ({"origin": "random"}, {"group": "huge"}, {"sha256": "xyz"}, {"bytes": -1}, {"inputs_sha256": "xyz"}):
        with pytest.raises(ValidationError):
            schema.TestEntry.model_validate({**ok, **over})


def test_test_entry_regen_describes_a_stress_stream_input():
    ok = {"id": "edge/013", "group": "edge", "sha256": "a" * 64, "bytes": 12, "covers": "targeted:x", "origin": "targeted", "stored": False}
    assert schema.TestEntry.model_validate(ok).regen is None
    entry = schema.TestEntry.model_validate({**ok, "regen": {"stream": "stress-large", "index": 7}})
    assert (entry.regen.stream, entry.regen.index) == ("stress-large", 7)
    for bad in ({"stream": "random", "index": 1}, {"stream": "stress-small", "index": -1}, {"stream": "stress-small"}):
        with pytest.raises(ValidationError):
            schema.TestEntry.model_validate({**ok, "regen": bad})


def test_problem_meta_step6_exclusions_are_reviewed_entries():
    assert schema.ProblemMeta.model_validate(valid_meta()).step6_exclusions == []
    m = schema.ProblemMeta.model_validate(valid_meta(step6_exclusions=[{"solution": "correct/004", "reason": "prints the wrong sign on case 12 of the source judge: reviewed"}]))
    assert (m.step6_exclusions[0].solution, m.step6_exclusions[0].reason.startswith("prints")) == ("correct/004", True)
    for bad in (
        [{"solution": "correct/004", "reason": ""}], [{"solution": "correct/004"}], [{"solution": "incorrect/004", "reason": "x"}], [{"solution": "../correct/004", "reason": "x"}],
        [{"solution": "correct/004", "reason": "x"}, {"solution": "correct/004", "reason": "y"}], [{"solution": "correct/004", "reason": "x", "extra": 1}],
    ):  # fmt: skip
        with pytest.raises(ValidationError):
            schema.ProblemMeta.model_validate(valid_meta(step6_exclusions=bad))


def test_source_lock_roundtrip_and_strictness():
    lock = {
        "dataset": "deepmind/code_contests", "revision": "r" * 40, "license": "cc-by-4.0", "split": "valid", "file": "v.parquet",
        "file_sha256": "b" * 64, "name": "n", "problem_id": "p-0001",
        "selection": {"seed": "p-0001", "max_correct": 40, "max_incorrect": 30},
        "correct": [{"file": "solutions/correct/000.cpp", "index": 3, "language": "cpp17", "sha256": "c" * 64}],
        "incorrect": [], "ref_b": "solutions/correct/000.cpp",
        "tests": {"tests/public/000.in": "d" * 64},
    }  # fmt: skip
    m = schema.SourceLock.model_validate(lock)
    assert m.ref_b == "solutions/correct/000.cpp" and m.correct[0].language == "cpp17"
    assert schema.SourceLock.model_validate({**lock, "ref_b": None}).ref_b is None
    bad = copy.deepcopy(lock)
    bad["correct"][0]["language"] = "python2"
    with pytest.raises(ValidationError):
        schema.SourceLock.model_validate(bad)


def test_report_is_minimal_and_open():
    r = schema.Report.model_validate({"status": "pass", "fail_reasons": [], "later_block": {"n": 2000}})
    assert r.status == "pass" and r.model_extra == {"later_block": {"n": 2000}} and r.stress is None and r.kill is None  # khối của Task 7 có kiểu, mặc định vắng
    assert schema.Report(status="fail", fail_reasons=["kill_rate"]).fail_reasons == ["kill_rate"]
    with pytest.raises(ValidationError):
        schema.Report.model_validate({"status": "maybe", "fail_reasons": []})


def test_solution_dataclass():
    s = schema.Solution(id="refs/ref_a.py", kind="fn", language="python", code="x", origin="claude", label="ref_a")
    assert (s.id, s.kind, s.language, s.code, s.origin, s.label) == ("refs/ref_a.py", "fn", "python", "x", "claude", "ref_a")


# ---------------------------------------------------------------- package.load_problem

ADAPTER = '''\
def parse_original(text):
    return [[int(x) for x in text.split()]]

def split_original_output(text, cases):
    return [text]

def to_stdin(inputs):
    return " ".join(map(str, inputs)) + "\\n"

def from_stdout(text):
    return int(text)

MARK = "{mark}"
'''
GENERATOR = "def generate(group, rng):\n    return [{'inputs': [1, 2], 'covers': 'x'}]\n\ndef stress_small(rng):\n    return [1, 2]\n\ndef stress_large(rng):\n    return [10**9, 10**9]\n"
VALIDATOR = "def validate(inputs):\n    if len(inputs) != 2:\n        raise ValueError('need two ints')\n"
CHECKER = "def check(inputs, expected, got):\n    return expected == got\n"


def make_package(root: Path, name: str = "p-0001", *, meta: "dict | None" = None, checker: "str | None" = None, mark: str = "A") -> Path:
    d = root / name
    (d / "gen").mkdir(parents=True)
    (d / "problem.json").write_text(json.dumps(meta or valid_meta()), encoding="utf-8")
    (d / "adapter.py").write_text(ADAPTER.format(mark=mark), encoding="utf-8")
    (d / "gen" / "generator.py").write_text(GENERATOR, encoding="utf-8")
    (d / "gen" / "validator.py").write_text(VALIDATOR, encoding="utf-8")
    if checker is not None:
        (d / "checker.py").write_text(checker, encoding="utf-8")
    return d


def test_load_problem_loads_meta_and_modules_by_path(tmp_path):
    d = make_package(tmp_path)
    p = load_problem(d)
    assert p.dir == d and p.meta.id == "p-0001" and p.checker_code is None
    assert p.adapter.to_stdin([1, 2]) == "1 2\n" and p.adapter.from_stdout("7\n") == 7 and p.adapter.parse_original("1 2") == [[1, 2]]
    assert p.generator.stress_small(None) == [1, 2] and p.generator.generate("basic", None)[0]["covers"] == "x"
    with pytest.raises(ValueError, match="need two"):
        p.validator.validate([1])
    assert p.checker_spec().type == "exact" and p.fn_solutions() == []  # thư mục tuỳ chọn thiếu = rỗng
    # hai gói cùng id ở hai thư mục khác nhau: mỗi bên nạp đúng file của mình
    d2 = make_package(tmp_path / "other", mark="B")
    assert load_problem(d).adapter.MARK == "A" and load_problem(d2).adapter.MARK == "B"


def test_custom_checker_requires_file(tmp_path):
    meta = valid_meta(checker={"type": "custom"})
    d = make_package(tmp_path, meta=meta)
    with pytest.raises(PackageError, match="checker.py"):
        load_problem(d)
    (d / "checker.py").write_text(CHECKER, encoding="utf-8")
    p = load_problem(d)
    assert p.checker_code == CHECKER
    spec = p.checker_spec()
    assert spec.type == "custom" and spec.code == CHECKER
    # checker.py phải có hàm check; viết sai cú pháp / thiếu hàm → lỗi rõ ràng (không chạy code)
    (d / "checker.py").write_text("def other(): pass\n", encoding="utf-8")
    with pytest.raises(PackageError, match="check"):
        load_problem(d)
    (d / "checker.py").write_text("def check(:\n", encoding="utf-8")
    with pytest.raises(PackageError, match="checker.py"):
        load_problem(d)


def test_load_problem_reports_missing_pieces(tmp_path):
    d = make_package(tmp_path)
    (d / "problem.json").write_text(json.dumps(valid_meta(topics=["nope"])), encoding="utf-8")
    with pytest.raises(PackageError, match="problem.json"):
        load_problem(d)
    (d / "problem.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(PackageError, match="problem.json"):
        load_problem(d)
    d2 = make_package(tmp_path / "x")
    (d2 / "gen" / "validator.py").unlink()
    with pytest.raises(PackageError, match="validator.py"):
        load_problem(d2)
    d3 = make_package(tmp_path / "y")
    (d3 / "adapter.py").write_text(ADAPTER.format(mark="A").replace("def from_stdout", "def other"), encoding="utf-8")
    with pytest.raises(PackageError, match="from_stdout"):
        load_problem(d3)
    with pytest.raises(PackageError, match="not found"):
        load_problem(tmp_path / "missing")


def test_fn_solutions_collects_claude_solutions_with_labels(tmp_path):
    d = make_package(tmp_path)
    files = {
        "refs/ref_a.py": "def solution(a, b):\n    return a + b\n",
        "refs/ref_a.js": "function solution(a, b) { return a + b; }\n",
        "refs/brute.py": "def solution(a, b):\n    return a + b\n",
        "wrong/off1.py": "# kind: off_by_one\ndef solution(a, b):\n    return a + b + 1\n",
        "wrong/slow1.py": "# kind: slow\ndef solution(a, b):\n    return a + b\n",
        "wrong/dup.js": "// kind: duplicates\nfunction solution(a, b) { return 0; }\n",
        "extra_correct/e1.py": "def solution(a, b):\n    return b + a\n",
        "variant/solution_check.py": "def solution(a, b):\n    return a + b\n",
        "refs/notes.txt": "ignored",
    }
    for rel, code in files.items():
        (d / rel).parent.mkdir(exist_ok=True)
        (d / rel).write_text(code, encoding="utf-8")
    sols = load_problem(d).fn_solutions()
    got = [(s.id, s.language, s.label) for s in sols]
    assert got == [
        ("refs/ref_a.py", "python", "ref_a"),
        ("refs/ref_a.js", "javascript", "ref_a"),
        ("refs/brute.py", "python", "brute"),
        ("wrong/dup.js", "javascript", "wrong:duplicates"),
        ("wrong/off1.py", "python", "wrong:off_by_one"),
        ("wrong/slow1.py", "python", "slow"),
        ("extra_correct/e1.py", "python", "extra_correct"),
        ("variant/solution_check.py", "python", "variant_check"),
    ]  # fmt: skip
    assert all(s.kind == "fn" and s.origin == "claude" for s in sols)
    assert sols[0].code == files["refs/ref_a.py"]


def test_wrong_solution_needs_kind_header(tmp_path):
    d = make_package(tmp_path)
    (d / "wrong").mkdir()
    (d / "wrong" / "x.py").write_text("def solution(a, b):\n    return 0\n", encoding="utf-8")
    with pytest.raises(PackageError, match="kind"):
        load_problem(d).fn_solutions()


@pytest.mark.parametrize("kind", ["off_by_one", "edge", "overflow", "duplicates", "misread", "slow"])
@pytest.mark.parametrize("ext, prefix", [(".py", "#"), (".js", "//")])
def test_wrong_solution_accepts_exactly_the_six_documented_kinds(tmp_path, kind, ext, prefix):
    d = make_package(tmp_path)
    (d / "wrong").mkdir()
    (d / "wrong" / f"x{ext}").write_text(f"{prefix} kind: {kind}\ndef solution(a, b):\n    return 0\n", encoding="utf-8")
    sols = [s for s in load_problem(d).fn_solutions() if s.id.startswith("wrong/")]
    assert [s.label for s in sols] == ["slow" if kind == "slow" else f"wrong:{kind}"]


@pytest.mark.parametrize("kind", ["rare", "wrong", "off_by_two", "misreads", "other", "x"])
def test_wrong_solution_rejects_a_kind_outside_the_documented_set(tmp_path, kind):
    # #24: trước đây chỉ kiểm bằng regex `[a-z][a-z0-9_]*`, nên `# kind: rare` vẫn qua và thành nhãn `wrong:rare` trong báo cáo
    d = make_package(tmp_path)
    (d / "wrong").mkdir()
    (d / "wrong" / "x.py").write_text(f"# kind: {kind}\ndef solution(a, b):\n    return 0\n", encoding="utf-8")
    with pytest.raises(PackageError, match=r"kind .*off_by_one.*edge.*overflow.*duplicates.*misread.*slow"):
        load_problem(d).fn_solutions()


def test_wrong_solution_kind_is_case_sensitive(tmp_path):
    d = make_package(tmp_path)
    (d / "wrong").mkdir()
    (d / "wrong" / "x.py").write_text("# kind: Edge\ndef solution(a, b):\n    return 0\n", encoding="utf-8")
    with pytest.raises(PackageError, match="first line must be the header"):
        load_problem(d).fn_solutions()


def imported_roots(source: str) -> set[str]:
    """Gốc (phần trước dấu chấm đầu tiên) của mọi module được import ở BẤT KỲ chỗ nào trong `source` (cả import trong hàm); import tương đối không có gốc."""
    roots: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_imported_roots_is_exact_about_names():
    # bản cũ grep chuỗi con 'import app' nên dính cả `import approve_problem`, và bỏ sót mọi thứ không viết đúng một dòng
    assert imported_roots("import app\nfrom app.x import y\nimport app.z as q") == {"app"}
    assert imported_roots("from bank.build import approve_problem\nimport approve_problem\nfrom . import app") == {"bank", "approve_problem"}
    assert imported_roots("def f():\n    from app import config\n") == {"app"}
    assert imported_roots("x = 'import app'  # from app import y\n") == set()


def test_bank_and_judge_modules_do_not_import_app():
    root = Path(package.__file__).resolve().parent.parent  # ai-services/
    files = sorted(p for d in ("bank", "judge") for p in (root / d).rglob("*.py") if "__pycache__" not in p.parts)
    assert len(files) > 30  # quét thật, không phải thư mục rỗng
    offenders = [str(p.relative_to(root)) for p in files if "app" in imported_roots(p.read_text(encoding="utf-8"))]
    assert offenders == []
