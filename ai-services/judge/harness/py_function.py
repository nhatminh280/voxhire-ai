"""Harness chế độ function (Python). Chạy bằng `python3 -I -S -B py_function.py <workdir>` trong jail; chỉ stdlib.

stdin: {"inputs": [...]} (API đã coerce). Nạp <workdir>/solution.py, gọi hàm tên trong <workdir>/function, ghi
{"value": ...} vào fd 3. Thoát: 0 = đã ghi kết quả; 4 = lỗi nạp (cú pháp / lỗi khi nạp / thiếu hàm);
5 = lỗi lúc chạy hoặc giá trị trả về không đổi được sang JSON.

Tốc độ khởi động: `import json` kéo theo `re` + `enum` (~35 ms, gần gấp ba thời gian cả harness). Đường nhanh dùng thẳng module C `_json`
(đọc) và bộ ghi tối giản (ghi) cho các kiểu API cho phép; kiểu lạ rơi về `json.dumps(allow_nan=False)` để lỗi giống hệt như thường.

Đầu ra là JSON GỌN (dấu phân cách `,` và `:` không khoảng trắng), như `JSON.stringify` của harness JavaScript và như bộ chia lô của dây chuyền ước lượng
(`json.dumps(..., separators=(",", ":"))`): mỗi dấu cách thừa cộng thêm byte vào ngân sách trả lời mà bộ chia lô không tính.
"""
import os
import sys

EXIT_LOAD = 4
EXIT_RUNTIME = 5
RESULT_FD = 3

try:
    from _json import encode_basestring_ascii as _enc_str
    from _json import make_scanner as _make_scanner
except ImportError:  # không phải CPython: dùng json chuẩn
    _enc_str = _make_scanner = None


def _reject_constant(name):
    raise ValueError(f"unexpected constant {name}")


class _ScanContext:
    strict = True
    object_hook = None
    object_pairs_hook = None
    parse_float = float
    parse_int = int
    parse_constant = staticmethod(_reject_constant)


def loads(text: str):
    if _make_scanner is None:
        import json

        return json.loads(text)
    i, n = 0, len(text)
    while i < n and text[i] in " \t\n\r":
        i += 1
    try:
        obj, _ = _make_scanner(_ScanContext())(text, i)
    except StopIteration as e:
        raise ValueError(f"invalid JSON at {e.value}") from None
    return obj


def to_json_value(v):
    """tuple → list (đệ quy); các kiểu khác để bộ ghi tự xử lý hoặc từ chối."""
    if isinstance(v, (tuple, list)):
        return [to_json_value(x) for x in v]
    if isinstance(v, dict):
        return {k: to_json_value(x) for k, x in v.items()}
    return v


class _Unsupported(Exception):
    pass


def _enc(v) -> str:
    """Giống json.dumps (allow_nan=False, separators=(",", ":")) cho None/bool/int/float hữu hạn/str/list/dict khoá str."""
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    t = type(v)
    if t is int:
        return int.__repr__(v)
    if t is float:
        if v != v or v in (float("inf"), float("-inf")):
            raise _Unsupported
        return float.__repr__(v)
    if t is str:
        return _enc_str(v)
    if t is list or t is tuple:  # tuple → list
        if all(type(x) is int for x in v):  # đường nhanh cho danh sách số nguyên lớn
            return "[" + ",".join(map(int.__repr__, v)) + "]"
        return "[" + ",".join([_enc(x) for x in v]) + "]"
    if t is dict:
        parts = []
        for k, x in v.items():
            if type(k) is not str:
                raise _Unsupported
            parts.append(_enc_str(k) + ":" + _enc(x))
        return "{" + ",".join(parts) + "}"
    raise _Unsupported


def dumps_result(value) -> bytes:
    if _enc_str is not None:
        try:
            return ('{"value":' + _enc(value) + "}").encode("ascii")
        except _Unsupported:
            pass
    import json

    return json.dumps({"value": to_json_value(value)}, allow_nan=False, separators=(",", ":")).encode("utf-8")


def fail(code: int, msg: str) -> None:
    sys.stderr.write(msg[:2000].rstrip("\n") + "\n")
    sys.stderr.flush()
    os._exit(code)


def write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


def main() -> None:
    workdir = sys.argv[1]
    sys.setrecursionlimit(100000)
    try:
        with open(os.path.join(workdir, "function"), encoding="utf-8") as f:
            name = f.read().strip()
        inputs = loads(sys.stdin.buffer.read().decode("utf-8"))["inputs"]
        if not isinstance(inputs, list):
            raise TypeError("inputs must be a list")
    except Exception as e:  # lỗi của runner/API, không phải của ứng viên
        fail(EXIT_RUNTIME, f"bad harness input: {type(e).__name__}: {e}")

    # Nạp code. __name__ khác "__main__" để khối `if __name__ == "__main__"` không chạy.
    try:
        with open(os.path.join(workdir, "solution.py"), encoding="utf-8") as f:
            src = f.read()
        ns = {"__name__": "solution", "__file__": "solution.py"}
        exec(compile(src, "solution.py", "exec"), ns)
        fn = ns.get(name)
        if not callable(fn):
            raise NameError(f"function '{name}' not found")
    except BaseException as e:  # kể cả SystemExit khi nạp
        if isinstance(e, SyntaxError):
            fail(EXIT_LOAD, f"SyntaxError: {e.msg} (line {e.lineno})")
        fail(EXIT_LOAD, f"{type(e).__name__}: {e}")

    try:
        value = fn(*inputs)
    except BaseException:
        import traceback  # nhập muộn: chỉ cần khi có lỗi

        sys.stderr.write(traceback.format_exc()[-6000:])
        sys.stderr.flush()
        os._exit(EXIT_RUNTIME)

    try:
        data = dumps_result(value)
    except BaseException as e:  # set, NaN/inf, bytes, object tuỳ ý, vòng lặp tham chiếu...
        fail(EXIT_RUNTIME, f"giá trị trả về không đổi được sang JSON ({type(e).__name__})")

    try:
        write_all(RESULT_FD, data)
    except OSError as e:
        fail(EXIT_RUNTIME, f"cannot write result: {e}")
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)  # không chờ thread nền / dọn dẹp của ứng viên


if __name__ == "__main__":
    main()
