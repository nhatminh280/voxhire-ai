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

Starter: một lớp mỗi ngôn ngữ trong `LANGS` (python, javascript). Java / C++ hoãn tới khi team duyệt T19: thêm một lớp (`parts` + `solution_block`)
là đủ, không đổi codec hay exporter. Mỗi starter chia ba phần `head` + `stub` (hàm `solve` rỗng: comment + giá trị mặc định đúng kiểu) + `tail` (đọc / in);
lời giải tham chiếu thay đúng phần `stub`.
"""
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


def _ident(name: str, reserved: "frozenset[str]") -> str:
    while name in reserved:
        name += "_"
    return name


def _params(sig: Signature, lang) -> list[tuple[str, str, TypeNode]]:
    """(tên trong chữ ký `solve`, tên biến của phần đọc-in, kiểu). Tên giữ như chữ ký, thêm `_` nếu trùng từ khoá của ngôn ngữ; biến của phần đọc-in
    thêm `_` cả khi trùng tên mà phần đó đã dùng (`tokens`, `result`...)."""
    out = []
    for p in sig.params:
        t = parse_type(p.type)
        shape(t)
        name = _ident(p.name, lang.keywords)
        out.append((name, _ident(name, lang.keywords | lang.reserved), t))
    return out


def _alias(sig: Signature, line: str) -> str:
    return "" if sig.name == SOLVE else line.format(name=sig.name)


class _Python:
    """Python 3.12: `sys.stdin.buffer.read().split()`, `def solve(a: list[int]) -> int:`."""

    name = "python"
    keywords = frozenset(keyword.kwlist)
    reserved = frozenset({"sys", "islice", "tokens", "result", SOLVE, "_main"})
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
        params = _params(sig, self)
        ret = parse_type(sig.returns)
        head = "import sys\n" + ("from itertools import islice\n" if any(shape(t) for _, _, t in params) else "") + "\n\n"
        args = ", ".join(f"{n}: {self._type(t)}" for n, _, t in params)
        default = "[]" if ret.kind == "list" else self._default[ret.kind]
        stub = f"def {SOLVE}({args}) -> {self._type(ret)}:\n    # Write your solution here\n    return {default}\n"
        body = [f"    {v} = {self._read(t)}" for _, v, t in params]
        tail = (
            f"\n\n# {IO_COMMENT}\ndef _main() -> None:\n    tokens = iter(sys.stdin.buffer.read().split())\n" + "\n".join(body) + "\n"
            f"    result = {SOLVE}({', '.join(v for _, v, _ in params)})\n"
            f'    sys.stdout.write({self._write(ret)} + "\\n")\n'
            '\n\nif __name__ == "__main__":\n    _main()\n'
        )  # fmt: skip
        return head, stub, tail

    def solution_block(self, sig: Signature, code: str) -> str:
        """`refs/ref_a.py` + `solve = <tên hàm>`."""
        return code.rstrip() + "\n" + _alias(sig, "\n\n" + SOLVE + " = {name}\n")


class _JavaScript:
    """Node 22: `require('fs').readFileSync(0, 'utf8')`, `function solve(a) { ... }` (JSDoc theo kiểu)."""

    name = "javascript"
    keywords = _JS_RESERVED
    reserved = frozenset({"tokens", "pos", "next", "readList", "result", SOLVE, "require", "process"})
    _doc = {"int": "number", "float": "number", "bool": "boolean", "string": "string"}
    _default = {"int": "0", "float": "0", "bool": "false", "string": "''"}
    _conv = {"int": "Number(next())", "float": "Number(next())", "bool": "next() === 'true'", "string": "next()"}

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
        params = _params(sig, self)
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
        tail = f"\n\n// {IO_COMMENT}\n(() => {{\n" + "\n".join(lines) + "\n})();\n"
        return "", stub, tail

    def solution_block(self, sig: Signature, code: str) -> str:
        """`refs/ref_a.js` + `const solve = <tên hàm>;`."""
        return code.rstrip() + "\n" + _alias(sig, "\nconst " + SOLVE + " = {name};\n")


LANGS = {"python": _Python(), "javascript": _JavaScript()}  # thứ tự của `languages` trong item


def starter(sig: Signature, language: str) -> str:
    head, stub, tail = LANGS[language].parts(sig)
    return head + stub + tail


def with_solution(sig: Signature, language: str, code: str) -> str:
    lang = LANGS[language]
    head, _stub, tail = lang.parts(sig)
    return head + lang.solution_block(sig, code) + tail
