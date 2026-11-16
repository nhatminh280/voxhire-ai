"""Ngôn ngữ chạy được: chuẩn bị mã nguồn (kể cả biên dịch) và lệnh chạy một test. Chỉ stdlib."""
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

from .limits import compile_limits

HARNESS_DIR = Path(__file__).resolve().parent.parent / "harness"
COMPILE_MSG_MAX = 4000

# Không dùng `-I`: nó ngầm bật `-E` nên PYTHONHASHSEED bị bỏ qua và băm chuỗi ngẫu nhiên giữa các lần chạy. `-s -S -P -B` cô lập tương đương
# (không site / user site, không thêm thư mục script vào sys.path, không ghi .pyc) vì môi trường con đã sạch chỉ còn 4 khoá.
_PY = ["python3", "-s", "-S", "-P", "-B"]
_RE_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_RE_PUBLIC_CLASS = re.compile(r"\bpublic\s+(?:(?:final|abstract|strictfp)\s+)*(?:class|interface|enum|record)\s+([A-Za-z_$][A-Za-z0-9_$]*)")
_RE_CLASS = re.compile(r"\b(?:class|interface|enum|record)\s+([A-Za-z_$][A-Za-z0-9_$]*)")
_RE_MAIN = re.compile(r"\bstatic\s+void\s+main\s*\(")


@dataclass(frozen=True)
class LangSpec:
    name: str
    mode: Literal["function", "stdin", "check"]
    with_as: bool  # RLIMIT_AS = memory_mb + 128 (Python, C++); Node và Java dựa vào cờ của runtime
    prepare: Callable[[str, Path, "str | None"], "str | None"]  # (code, workdir, function_name) → lỗi biên dịch / nạp | None
    argv: Callable[[Path, int], list[str]]  # (workdir, memory_mb) → lệnh chạy một test


def _compile(argv: list[str], workdir: Path) -> "str | None":
    """Chạy bước biên dịch trong jail (policy compile). Trả thông điệp lỗi hoặc None."""
    from .execute import CHILD_ENV, run_process  # nhập muộn: execute.py cần languages.py

    env = dict(CHILD_ENV, TMPDIR=str(workdir))  # g++ / javac cần chỗ ghi tạm; rootfs chỉ đọc
    r = run_process(argv, b"", compile_limits(), workdir, False, env=env, stderr_keep="head")
    if r["status"] == "ok":
        return None
    msg = (r["stderr"] + r["output"][:2000]).strip()
    if r["status"] == "timeout":
        msg = "compile timeout\n" + msg
    elif r["status"] == "memory":
        msg = "compile out of memory\n" + msg
    elif r["status"] == "output_limit":
        msg = "compile output too large\n" + msg
    msg = (msg or f"compile failed (exit {r['exit_code']}, signal {r['signal']})").replace(str(workdir) + "/", "")
    return msg[:COMPILE_MSG_MAX]


# ---- Python (function) / JavaScript (function) / checker -------------------------------------------------------------


def _function_name(name: "str | None") -> str:
    if not name or not _RE_IDENT.fullmatch(name):
        raise ValueError(f"invalid function_name: {name!r}")
    return name


def _prepare_py_function(code: str, workdir: Path, function_name: "str | None") -> "str | None":
    (workdir / "solution.py").write_text(code, encoding="utf-8")
    (workdir / "function").write_text(_function_name(function_name), encoding="utf-8")
    return None


def _prepare_js_function(code: str, workdir: Path, function_name: "str | None") -> "str | None":
    name = _function_name(function_name)
    suffix = f'\nmodule.exports = {{f: typeof {name} !== "undefined" ? {name} : undefined}};\n'
    (workdir / "solution.js").write_text(code + suffix, encoding="utf-8")
    return None


def _prepare_checker(code: str, workdir: Path, function_name: "str | None") -> "str | None":
    (workdir / "checker.py").write_text(code, encoding="utf-8")
    return None


# ---- stdin: Python 3 / C++17 / Java 17 -----------------------------------------------------------------------------


def _prepare_py_stdin(code: str, workdir: Path, function_name: "str | None") -> "str | None":
    (workdir / "main.py").write_text(code, encoding="utf-8")
    return None


def _prepare_cpp(code: str, workdir: Path, function_name: "str | None") -> "str | None":
    (workdir / "main.cpp").write_text(code, encoding="utf-8")
    return _compile(["g++", "-std=gnu++17", "-O2", "-pipe", "-o", str(workdir / "prog"), str(workdir / "main.cpp")], workdir)


def java_main_class(code: str) -> str:
    """`public class X` → X; không có thì lớp (khai báo ngay trước) `static void main`; cuối cùng "Main"."""
    if m := _RE_PUBLIC_CLASS.search(code):
        return m.group(1)
    if m := _RE_MAIN.search(code):
        before = [c for c in _RE_CLASS.finditer(code, 0, m.start())]
        if before:
            return before[-1].group(1)
    return "Main"


def _prepare_java(code: str, workdir: Path, function_name: "str | None") -> "str | None":
    cls = java_main_class(code)
    (workdir / f"{cls}.java").write_text(code, encoding="utf-8")
    (workdir / "mainclass").write_text(cls, encoding="utf-8")
    return _compile(["javac", "-encoding", "UTF-8", "-J-Xmx512m", "-J-XX:-UsePerfData", "-d", str(workdir), str(workdir / f"{cls}.java")], workdir)


LANGS: dict[str, LangSpec] = {
    "python": LangSpec(
        "python", "function", True, _prepare_py_function, lambda wd, mem: [*_PY, str(HARNESS_DIR / "py_function.py"), str(wd)]
    ),
    "javascript": LangSpec(
        "javascript",
        "function",
        False,
        _prepare_js_function,
        lambda wd, mem: ["node", f"--max-old-space-size={mem}", str(HARNESS_DIR / "js_function.js"), str(wd)],
    ),
    "python3": LangSpec("python3", "stdin", True, _prepare_py_stdin, lambda wd, mem: [*_PY, str(wd / "main.py")]),
    "cpp17": LangSpec("cpp17", "stdin", True, _prepare_cpp, lambda wd, mem: [str(wd / "prog")]),
    "java17": LangSpec(
        "java17",
        "stdin",
        False,
        _prepare_java,
        lambda wd, mem: [
            "java", f"-Xmx{mem}m", "-Xss64m", "-XX:+UseSerialGC", "-XX:-UsePerfData",
            "-cp", str(wd), (wd / "mainclass").read_text(encoding="utf-8"),
        ],
    ),
}

# Job mode "check": language "python", code là checker; chạy py_checker.py.
CHECKER = LangSpec(
    "python-checker", "check", True, _prepare_checker, lambda wd, mem: [*_PY, str(HARNESS_DIR / "py_checker.py"), str(wd)]
)

MODE_LANGUAGES = {"function": ("python", "javascript"), "stdin": ("python3", "cpp17", "java17"), "check": ("python",)}


def spec_for(mode: str, language: str) -> LangSpec:
    if language not in MODE_LANGUAGES.get(mode, ()):
        raise ValueError(f"unsupported mode/language: {mode}/{language}")
    return CHECKER if mode == "check" else LANGS[language]
