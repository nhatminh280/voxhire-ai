"""Định dạng stdin / stdout của team (SOW-03 §3.1; quyết định D1) và starter theo ngôn ngữ (D3) cho lệnh `export-team`.

    encode_stdin(sig, inputs) -> str                 # các tham số theo thứ tự chữ ký
    encode_stdout(returns, value) -> str             # giá trị trả về
    starter(sig, language) -> str                    # đọc stdin, gọi `solve` rỗng, in kết quả
    with_solution(sig, language, code) -> str        # starter mà `solve` rỗng được thay bằng lời giải tham chiếu (D4)

Codec (chung cho mọi ngôn ngữ, chỉ là văn bản). Mọi starter đọc TOÀN BỘ stdin, tách theo khoảng trắng thành token rồi đọc tuần tự:
  * stdin, mỗi tham số: `int` → 1 dòng `str(v)`; `float` → 1 dòng `repr(v)`; `bool` → `true` / `false`; `string` → 1 dòng chính chuỗi;
    `list[T]` → dòng `n` rồi 1 dòng n phần tử cách 1 dấu cách (n = 0 → dòng trống); `list[list[T]]` → dòng `n` rồi n dòng `k e1 … ek`.
  * stdout: vô hướng như trên; `list[T]` → 1 dòng (rỗng → dòng trống); `list[list[T]]` → mỗi hàng 1 dòng. Các dòng nối bằng `\n`, kết thúc bằng `\n`.
  * chuỗi (kể cả phần tử) phải khác rỗng và không chứa khoảng trắng (Unicode, cả BOM / zero-width space) hay ký tự điều khiển: nếu không token không tách
    lại đúng được → `CodecError` (bài đó không xuất được). Kiểu khác (`parse_type` chỉ cho vô hướng, list[vô hướng], list[list[vô hướng]]) cũng `CodecError`.

Starter: một lớp `_Lang` mỗi ngôn ngữ trong `LANGS` (python, javascript), mang cả file lời giải tham chiếu, ngôn ngữ của judge và hệ số thời gian.
Java / C++ hoãn tới khi team duyệt T19: thêm một lớp là đủ, không đổi codec hay exporter. Mỗi starter chia ba phần `head` + `stub` (hàm `solve` rỗng:
comment + giá trị mặc định đúng kiểu) + `tail` (đọc / in); lời giải tham chiếu thay đúng phần `stub`. Phần đọc-in không phụ thuộc tên tham số: biến của
nó được đổi tên cho khỏi trùng (`_Lang.params`) và nó không dùng tên toàn cục nào mà code phía trên có thể đặt lại (trừ `solve`).
"""
import ast
import keyword
import math
import re

from judge.types import _JS_RESERVED, Signature, TypeNode, parse_type

SCALARS = ("int", "float", "bool", "string")
_BAD_CHAR = re.compile(r"[\s\x00-\x1f\x7f-\x9f\u200b\ufeff]")  # \s của str là khoảng trắng Unicode; JS `\s` thêm \ufeff


class CodecError(ValueError):
    """Giá trị không biểu diễn được trong định dạng stdin / stdout của team (lý do ngắn, không có nội dung test)."""


# ---------------------------------------------------------------- codec

def shape(t: TypeNode) -> int:
    """0: vô hướng, 1: list[vô hướng], 2: list[list[vô hướng]]; kiểu khác → CodecError."""
    if t.kind in SCALARS:
        return 0
    if t.kind == "list" and t.elem.kind in SCALARS:
        return 1
    if t.kind == "list" and t.elem.kind == "list" and t.elem.elem.kind in SCALARS:
        return 2
    raise CodecError(f"type {t} is not supported by the stdin / stdout format")


def scalar_kind(t: TypeNode) -> str:
    while t.kind == "list":
        t = t.elem
    return t.kind


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _token(kind: str, v: object, where: str) -> str:
    if kind == "int":
        if not _is_int(v):
            raise CodecError(f"{where}: not an integer")
        return str(v)
    if kind == "float":
        if not (_is_int(v) or isinstance(v, float)):
            raise CodecError(f"{where}: not a number")
        try:
            f = float(v)
        except OverflowError:
            raise CodecError(f"{where}: number too large for a float") from None
        if not math.isfinite(f):
            raise CodecError(f"{where}: not a finite number")
        return repr(f)
    if kind == "bool":
        if not isinstance(v, bool):
            raise CodecError(f"{where}: not a boolean")
        return "true" if v else "false"
    if not isinstance(v, str):
        raise CodecError(f"{where}: not a string")
    if not v:
        raise CodecError(f"{where}: empty string (a whitespace-separated token cannot be empty)")
    if _BAD_CHAR.search(v):
        raise CodecError(f"{where}: string contains whitespace or a control character (tokens are separated by whitespace)")
    return v


def _row(kind: str, v: object, where: str) -> list[str]:
    if not isinstance(v, list):
        raise CodecError(f"{where}: not a list")
    return [_token(kind, x, where) for x in v]


def _lines(t: TypeNode, v: object, where: str, *, counts: bool) -> list[str]:
    """Các dòng của một giá trị. `counts`: stdin (list có dòng `n`, hàng có `k` đứng đầu); stdout thì không."""
    depth, kind = shape(t), scalar_kind(t)
    if depth == 0:
        return [_token(kind, v, where)]
    if depth == 1:
        row = _row(kind, v, where)
        return [str(len(row)), " ".join(row)] if counts else [" ".join(row)]
    if not isinstance(v, list):
        raise CodecError(f"{where}: not a list")
    rows = [_row(kind, r, where) for r in v]
    if counts:
        return [str(len(rows))] + [" ".join([str(len(r)), *r]) for r in rows]
    return [" ".join(r) for r in rows]


def encode_stdin(sig: Signature, inputs: list) -> str:
    params = [(p.name, parse_type(p.type)) for p in sig.params]
    if not isinstance(inputs, list) or len(inputs) != len(params):
        raise CodecError(f"expected {len(params)} inputs")
    lines: list[str] = []
    for (name, t), v in zip(params, inputs):
        lines += _lines(t, v, f"input `{name}`", counts=True)
    return "\n".join(lines) + "\n"


def encode_stdout(returns: str, value: object) -> str:
    return "\n".join(_lines(parse_type(returns), value, "output", counts=False)) + "\n"


def check_signature(sig: Signature) -> None:
    """CodecError nếu một kiểu của chữ ký không có trong định dạng."""
    for p in sig.params:
        shape(parse_type(p.type))
    shape(parse_type(sig.returns))


# ---------------------------------------------------------------- starter theo ngôn ngữ

SOLVE = "solve"
IO_COMMENT = "Reads the input, calls solve and prints the result. You do not need to change the code below."


class SpliceError(CodecError):
    """Lời giải tham chiếu không ghép được vào starter (định nghĩa lại tên mà phần đọc-in cần)."""


def _alias(sig: Signature, line: str) -> str:
    return "" if sig.name == SOLVE else line.format(name=sig.name)


class _Lang:
    """Một ngôn ngữ của starter. Lớp con đặt: `name`, `ref_file` (lời giải tham chiếu trong gói bài), `judge_language` (ngôn ngữ của `/run_stdin`;
    None = judge không chạy được, `check` dùng đường khác), `time_factor` (hệ số của `limits.time_ms`), `keywords`, `io_names` (mọi tên mà phần đọc-in
    dùng hoặc khai báo), và `parts` / `solution_block` / `defined_names`."""

    name: str
    ref_file: str
    judge_language: "str | None"
    time_factor: int = 1
    keywords: "frozenset[str]"
    io_names: "frozenset[str]"

    def params(self, sig: Signature) -> list[tuple[str, str, TypeNode]]:
        """(tên trong chữ ký `solve`, tên biến của phần đọc-in, kiểu). Tên trong chữ ký giữ như chữ ký (thêm `_` nếu trùng từ khoá của ngôn ngữ).
        Biến của phần đọc-in: giữ tên nếu không trùng từ khoá / `io_names`, không thì thêm `_` tới khi không trùng `io_names`, tên gốc của tham số
        nào khác hay biến đã cấp: luôn đôi một khác nhau và khác mọi tên của phần đọc-in."""
        names, types = [p.name for p in sig.params], [parse_type(p.type) for p in sig.params]
        for t in types:
            shape(t)
        shown = [self._fresh(n, self.keywords, set()) for n in names]
        banned = self.keywords | self.io_names
        taken: set[str] = set(names) | set(shown)
        local: list[str] = []
        for n in shown:
            v = n if n not in banned and n not in local else self._fresh(n + "_", banned, taken | set(local))
            local.append(v)
        assert len(set(local)) == len(local) and not set(local) & banned
        return list(zip(shown, local, types))

    @staticmethod
    def _fresh(name: str, banned: "frozenset[str] | set[str]", taken: set[str]) -> str:
        while name in banned or name in taken:
            name += "_"
        return name

    def check_solution(self, sig: Signature, code: str) -> None:
        """SpliceError nếu lời giải định nghĩa ở mức trên cùng một tên mà phần ghép thêm cũng định nghĩa (`solve` khi cần dòng gán, tên của phần đọc-in)."""
        clash = sorted(self.defined_names(code) & (self.top_names | ({SOLVE} if sig.name != SOLVE else set())))
        if clash:
            raise SpliceError(f"{self.ref_file} defines {', '.join(clash)} at the top level, which the starter defines too")


class _Python(_Lang):
    """Python 3.12: `def solve(a: list[int]) -> int:`; phần đọc-in là hàm `_main` dùng `sys.stdin.buffer.read().split()`, mọi tên nó cần
    (sys, islice, builtins) được import vào hàm: code của ứng viên ở trên có đặt lại `next`, `map`... cũng không ảnh hưởng."""

    name, ref_file, judge_language = "python", "refs/ref_a.py", "python3"
    keywords = frozenset(keyword.kwlist)
    builtins = ("float", "int", "iter", "map", "next", "range", "repr", "str")
    io_names = frozenset({"sys", "islice", "tokens", "result", SOLVE, "_main", "t", "x", "row", "_", *builtins})
    top_names = frozenset({"_main"})
    _ann = {"int": "int", "float": "float", "bool": "bool", "string": "str"}
    _default = {"int": "0", "float": "0.0", "bool": "False", "string": '""'}
    _conv = {"int": "int({t})", "float": "float({t})", "bool": '{t} == b"true"', "string": "{t}.decode()"}

    def _type(self, t: TypeNode) -> str:
        return f"list[{self._type(t.elem)}]" if t.kind == "list" else self._ann[t.kind]

    def _read(self, t: TypeNode) -> str:
        conv = self._conv[scalar_kind(t)]
        row = "[" + conv.format(t="t") + " for t in islice(tokens, int(next(tokens)))]"
        return {0: conv.format(t="next(tokens)"), 1: row, 2: f"[{row} for _ in range(int(next(tokens)))]"}[shape(t)]

    @staticmethod
    def _items(kind: str, var: str) -> str:
        if kind == "int":
            return f'" ".join(map(str, {var}))'
        if kind == "string":
            return f'" ".join({var})'
        elem = "repr(float(x))" if kind == "float" else '"true" if x else "false"'
        return f'" ".join({elem} for x in {var})'

    def _write(self, t: TypeNode) -> str:
        kind = scalar_kind(t)
        return {
            0: {"int": "str(result)", "float": "repr(float(result))", "bool": '("true" if result else "false")', "string": "result"}[kind],
            1: self._items(kind, "result"),
            2: '"\\n".join(' + self._items(kind, "row") + " for row in result)",
        }[shape(t)]  # fmt: skip

    def parts(self, sig: Signature) -> tuple[str, str, str]:
        params = self.params(sig)
        ret = parse_type(sig.returns)
        args = ", ".join(f"{n}: {self._type(t)}" for n, _, t in params)
        default = "[]" if ret.kind == "list" else self._default[ret.kind]
        stub = f"def {SOLVE}({args}) -> {self._type(ret)}:\n    # Write your solution here\n    return {default}\n"
        body = [f"    {v} = {self._read(t)}" for _, v, t in params] + [f"    result = {SOLVE}({', '.join(v for _, v, _ in params)})", f'    sys.stdout.write({self._write(ret)} + "\\n")']
        text = "\n".join(body)
        used = [b for b in self.builtins if re.search(rf"\b{b}\b", text) or b == "iter"]  # biến của phần đọc-in không bao giờ trùng các tên này
        imports = ["    import sys", f"    from builtins import {', '.join(used)}  # local names: the code above may reuse them"]
        if "islice(" in text:
            imports.append("    from itertools import islice")
        tail = (
            f"\n\n# {IO_COMMENT}\ndef _main() -> None:\n" + "\n".join(imports) + "\n\n    tokens = iter(sys.stdin.buffer.read().split())\n" + text + "\n"
            '\n\nif __name__ == "__main__":\n    _main()\n'
        )  # fmt: skip
        return "", stub, tail

    @staticmethod
    def defined_names(code: str) -> set[str]:
        try:
            tree = ast.parse(code)
        except SyntaxError:
            raise SpliceError("refs/ref_a.py does not parse") from None
        names: set[str] = set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                names.update((a.asname or a.name).split(".")[0] for a in node.names)
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    names.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))
        return names

    def solution_block(self, sig: Signature, code: str) -> str:
        """`refs/ref_a.py` + `solve = <tên hàm>` (lời giải đứng đầu file: `from __future__` vẫn hợp lệ)."""
        self.check_solution(sig, code)
        return code.rstrip() + "\n" + _alias(sig, "\n\n" + SOLVE + " = {name}\n")


class _JavaScript(_Lang):
    """Node 22: `function solve(a) { ... }` (JSDoc theo kiểu); phần đọc-in là một khối `{ ... }` (biến `const` / `let` của khối, không tạo tên
    toàn cục, không phụ thuộc dấu `;` cuối code phía trên) dùng `require('fs').readFileSync(0, 'utf8')`. Judge không có stdin cho JS: `check` chạy node cục bộ."""

    name, ref_file, judge_language = "javascript", "refs/ref_a.js", None
    keywords = _JS_RESERVED | frozenset({"let", "static", "implements", "package", "undefined", "NaN", "Infinity"})
    io_names = frozenset({"tokens", "pos", "next", "readList", "read", "result", SOLVE, "require", "process", "t", "row", "Number", "Array", "String", "module", "exports", "globalThis"})
    top_names: "frozenset[str]" = frozenset()
    _doc = {"int": "number", "float": "number", "bool": "boolean", "string": "string"}
    _default = {"int": "0", "float": "0", "bool": "false", "string": "''"}
    _conv = {"int": "Number(next())", "float": "Number(next())", "bool": "next() === 'true'", "string": "next()"}
    _DECL = re.compile(r"(?:^|[^\w$.])(?:function\s*\*?\s*|class\s+|(?:const|let|var)\s+)([A-Za-z_$][\w$]*)", re.M)

    def _type(self, t: TypeNode) -> str:
        return f"{self._type(t.elem)}[]" if t.kind == "list" else self._doc[t.kind]

    def _read(self, t: TypeNode) -> str:
        conv = self._conv[scalar_kind(t)]
        return {0: conv, 1: f"readList(() => {conv})", 2: f"readList(() => readList(() => {conv}))"}[shape(t)]

    @staticmethod
    def _write(t: TypeNode) -> str:
        # Array.prototype.join đổi số / boolean như String(x): "true" / "false"
        return {0: "String(result)", 1: "result.join(' ')", 2: "result.map((row) => row.join(' ')).join('\\n')"}[shape(t)]

    def parts(self, sig: Signature) -> tuple[str, str, str]:
        params = self.params(sig)
        ret = parse_type(sig.returns)
        doc = "".join(f" * @param {{{self._type(t)}}} {n}\n" for n, _, t in params) + f" * @returns {{{self._type(ret)}}}\n"
        default = "[]" if ret.kind == "list" else self._default[ret.kind]
        stub = f"/**\n{doc} */\nfunction {SOLVE}({', '.join(n for n, _, _ in params)}) {{\n  // Write your solution here\n  return {default};\n}}\n"
        lines = [
            "  const tokens = require('fs').readFileSync(0, 'utf8').split(/\\s+/).filter((t) => t !== '');",
            "  let pos = 0;",
            "  const next = () => tokens[pos++];",
        ]
        if any(shape(t) for _, _, t in params):
            lines.append("  const readList = (read) => Array.from({ length: Number(next()) }, () => read());")
        lines += [f"  const {v} = {self._read(t)};" for _, v, t in params]
        lines += [f"  const result = {SOLVE}({', '.join(v for _, v, _ in params)});", f"  process.stdout.write({self._write(ret)} + '\\n');"]
        tail = f"\n\n// {IO_COMMENT}\n{{\n" + "\n".join(lines) + "\n}\n"
        return "", stub, tail

    def defined_names(self, code: str) -> set[str]:
        """Tên khai báo bằng function / class / const / let / var ở bất cứ đâu (thận trọng: không phân tích cú pháp JS)."""
        return set(self._DECL.findall(code))

    def solution_block(self, sig: Signature, code: str) -> str:
        """`refs/ref_a.js` + `const solve = <tên hàm>;`."""
        self.check_solution(sig, code)
        return code.rstrip() + "\n" + _alias(sig, "\nconst " + SOLVE + " = {name};\n")


LANGS = {"python": _Python(), "javascript": _JavaScript()}  # thứ tự của `languages` trong item


def starter(sig: Signature, language: str) -> str:
    head, stub, tail = LANGS[language].parts(sig)
    return head + stub + tail


def with_solution(sig: Signature, language: str, code: str) -> str:
    lang = LANGS[language]
    head, _stub, tail = lang.parts(sig)
    return head + lang.solution_block(sig, code) + tail
