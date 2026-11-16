"""Nạp một gói bài `bank/problems/<id>/`: problem.json (kiểm bằng schema) + adapter / generator / validator (nạp bằng importlib từ
đường dẫn) + checker.py (chỉ đọc chữ, kiểm bằng ast, KHÔNG chạy). Các file này do Claude viết (tin cậy); dữ liệu nguồn thì không bao giờ
đi qua đây.

Giao diện file gói bài (script chỉ gọi đúng các hàm này):
  adapter.py        parse_original, split_original_output, to_stdin, from_stdout
  gen/generator.py  generate, stress_small, stress_large
  gen/validator.py  validate
  checker.py        check          (chỉ khi problem.json có checker.type == "custom")
"""
import ast
import hashlib
import importlib.util
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from pydantic import ValidationError

from bank.schema import ProblemMeta, Solution
from judge.checker import CheckerSpec

ADAPTER_FUNCS = ("parse_original", "split_original_output", "to_stdin", "from_stdout")
GENERATOR_FUNCS = ("generate", "stress_small", "stress_large")
VALIDATOR_FUNCS = ("validate",)

_LANG = {".py": "python", ".js": "javascript"}
WRONG_KINDS = ("off_by_one", "edge", "overflow", "duplicates", "misread", "slow")  # giá trị hợp lệ của dòng đầu `# kind: <...>` trong wrong/*
_KIND_RE = {".py": re.compile(r"^#\s*kind:\s*([a-z][a-z0-9_]*)\s*$"), ".js": re.compile(r"^//\s*kind:\s*([a-z][a-z0-9_]*)\s*$")}


class PackageError(ValueError):
    """Gói bài thiếu file, sai schema, hoặc file không có hàm giao diện cần thiết."""


def _load_module(path: Path, role: str, rel: str, pid: str) -> ModuleType:
    # tên duy nhất theo đường dẫn: hai gói cùng id ở hai thư mục khác nhau không đè nhau
    tag = hashlib.sha1(str(path.resolve()).encode()).hexdigest()[:8]
    name = f"bank_pkg_{pid.replace('-', '_')}_{tag}_{role}"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclass / typing tra cứu module qua sys.modules lúc exec
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # không để __pycache__ trong thư mục gói
    try:
        spec.loader.exec_module(module)
    except Exception as e:
        sys.modules.pop(name, None)
        raise PackageError(f"{rel}: failed to load ({type(e).__name__}: {e})") from e
    finally:
        sys.dont_write_bytecode = old
    return module


def _require_funcs(module: ModuleType, rel: str, funcs: tuple[str, ...]) -> None:
    for fn in funcs:
        if not callable(getattr(module, fn, None)):
            raise PackageError(f"{rel}: missing function {fn}()")


def _check_checker_code(code: str) -> None:
    try:
        tree = ast.parse(code, filename="checker.py")
    except SyntaxError as e:
        raise PackageError(f"checker.py: syntax error at line {e.lineno}") from e
    if not any(isinstance(n, ast.FunctionDef) and n.name == "check" for n in tree.body):
        raise PackageError("checker.py: missing function check(inputs, expected, got)")


def _kind_of(path: Path, code: str, rel: str) -> str:
    m = _KIND_RE[path.suffix].match(code.split("\n", 1)[0].strip())
    if not m:
        style = "# kind: <kind>" if path.suffix == ".py" else "// kind: <kind>"
        raise PackageError(f"{rel}: first line must be the header '{style}'")
    if m.group(1) not in WRONG_KINDS:
        raise PackageError(f"{rel}: kind {m.group(1)!r} is not one of {', '.join(WRONG_KINDS)}")
    return m.group(1)


@dataclass
class Problem:
    dir: Path
    meta: ProblemMeta
    adapter: ModuleType
    generator: ModuleType
    validator: ModuleType
    checker_code: "str | None"

    def checker_spec(self) -> CheckerSpec:
        """`CheckerSpec` đầy đủ (custom kèm code của checker.py) để gửi judge."""
        return self.meta.checker.to_spec(self.checker_code)

    def fn_solutions(self) -> list[Solution]:
        """Lời giải dạng hàm do Claude viết trong gói (thứ tự cố định). Thư mục tuỳ chọn thiếu = rỗng."""
        out: list[Solution] = []

        def add(rel: str, label: str) -> None:
            path = self.dir / rel
            if path.is_file():
                out.append(Solution(id=rel, kind="fn", language=_LANG[path.suffix], code=path.read_text(encoding="utf-8"), origin="claude", label=label))

        for rel, label in (("refs/ref_a.py", "ref_a"), ("refs/ref_a.js", "ref_a"), ("refs/brute.py", "brute")):
            add(rel, label)
        wrong = self.dir / "wrong"
        if wrong.is_dir():
            for path in sorted((q for q in wrong.iterdir() if q.is_file() and q.suffix in _LANG), key=lambda q: q.name):
                rel = f"wrong/{path.name}"
                code = path.read_text(encoding="utf-8")
                kind = _kind_of(path, code, rel)
                out.append(Solution(id=rel, kind="fn", language=_LANG[path.suffix], code=code, origin="claude", label="slow" if kind == "slow" else f"wrong:{kind}"))
        extra = self.dir / "extra_correct"
        if extra.is_dir():
            for path in sorted(extra.glob("*.py")):
                add(f"extra_correct/{path.name}", "extra_correct")
        add("variant/solution_check.py", "variant_check")
        return out


def _errors(e: ValidationError) -> str:
    # chỉ vị trí + lý do, không in giá trị đầu vào (có thể dài)
    return "; ".join(f"{'.'.join(str(x) for x in err['loc']) or '<root>'}: {err['msg']}" for err in e.errors(include_input=False))


def load_problem(dir: Path) -> Problem:
    d = Path(dir)
    if not d.is_dir():
        raise PackageError(f"package directory not found: {d}")
    meta_path = d / "problem.json"
    if not meta_path.is_file():
        raise PackageError("problem.json: file not found")
    try:
        meta = ProblemMeta.model_validate_json(meta_path.read_bytes())
    except ValidationError as e:
        raise PackageError(f"problem.json: {_errors(e)}") from e

    checker_code = None
    if meta.checker.type == "custom":
        checker_path = d / "checker.py"
        if not checker_path.is_file():
            raise PackageError("checker.py: required when checker.type is 'custom' (file not found)")
        checker_code = checker_path.read_text(encoding="utf-8")
        _check_checker_code(checker_code)

    modules = {}
    for role, rel, funcs in (("adapter", "adapter.py", ADAPTER_FUNCS), ("generator", "gen/generator.py", GENERATOR_FUNCS), ("validator", "gen/validator.py", VALIDATOR_FUNCS)):
        path = d / rel
        if not path.is_file():
            raise PackageError(f"{rel}: file not found")
        module = _load_module(path, role, rel, meta.id)
        _require_funcs(module, rel, funcs)
        modules[role] = module
    return Problem(dir=d, meta=meta, adapter=modules["adapter"], generator=modules["generator"], validator=modules["validator"], checker_code=checker_code)
