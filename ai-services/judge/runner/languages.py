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
# Node. `--stack-size` (KB) là cờ của V8, KHÔNG tự theo RLIMIT_STACK: mặc định ~984 KB chỉ cho ~10 800 khung đệ quy, nên DFS 2×10^5 tầng sập. Đặt 128 MiB = NỬA RLIMIT_STACK của jail
# (256 MiB): đo trong container, đặt 256 MiB (= rlimit) thì SIGSEGV thay vì RangeError, còn 240 MiB thì chạy nhưng chỉ còn 16 MiB cho phần native V8 không tính vào trần của nó
# (JSON, regex, builtin). Đo với 128 MiB: hàm một tham số 10^6 tầng vẫn chạy, hàm có mảng / đối tượng cục bộ mỗi tầng chạy 2×10^5 tầng nhưng 10^6 tầng thì RangeError (runtime_error), không SIGSEGV.
NODE_STACK_KB = 128 * 1024
# `--max-old-space-size` = memory_mb − 64. RSS của Node cao hơn heap V8 khoảng 65-90 MB (binary, young generation, code; đo ở heap 100-250 MB). Trần heap = memory_mb thì V8 chỉ abort
# khi RSS đã 339 MB (memory_mb 256), 193 MB (memory_mb 128): "hết heap thật" và luật `rss > memory_mb` lệch nhau, và chương trình ăn thêm ~80 MB trước khi bị dừng. Với −64 chương trình ăn heap
# vô hạn bị V8 abort (SIGABRT, "JavaScript heap out of memory") ở RSS 264 / 116 MB, tức đúng lúc RSS chạm memory_mb; chương trình giữ ≤ ~150 MB heap (memory_mb 256) vẫn `ok`.
NODE_HEAP_MARGIN_MB = 64
NODE_MIN_HEAP_MB = 32  # memory_mb nhỏ (API cho tới 32): Node tự nó đã ~40 MB RSS nên bài không thể chạy trong 32-64 MB; trần heap không xuống dưới mức này
_RE_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_RE_PUBLIC_CLASS = re.compile(r"\bpublic\s+(?:(?:final|abstract|strictfp)\s+)*(?:class|interface|enum|record)\s+([A-Za-z_$][A-Za-z0-9_$]*)")
_RE_CLASS = re.compile(r"\b(?:class|interface|enum|record)\s+([A-Za-z_$][A-Za-z0-9_$]*)")
_RE_MAIN = re.compile(r"\bstatic\s+void\s+main\s*\(")


def node_heap_mb(memory_mb: int) -> int:
    return max(NODE_MIN_HEAP_MB, memory_mb - NODE_HEAP_MARGIN_MB)


def node_argv(workdir: Path, memory_mb: int) -> list[str]:
    return ["node", f"--max-old-space-size={node_heap_mb(memory_mb)}", f"--stack-size={NODE_STACK_KB}", str(HARNESS_DIR / "js_function.js"), str(workdir)]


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
        node_argv,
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
