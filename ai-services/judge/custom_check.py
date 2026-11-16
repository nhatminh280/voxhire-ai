"""Chạy checker tuỳ chỉnh. Chỉ stdlib, không import module khác của judge: harness chạy bằng `python3 -I -S -B`."""


def load_check(code: str):
    """Nạp `code` và trả hàm `check`. Ném (Exception | SystemExit) nếu code không biên dịch / nạp được hoặc không có `check` gọi được."""
    ns: dict = {}
    exec(compile(code, "<checker>", "exec"), ns)
    check = ns["check"]
    if not callable(check):
        raise TypeError("check is not callable")
    return check


def run_check_cases(check, cases: list[tuple[list, object, object]]) -> list[bool]:
    """`check(inputs, expected, got)` cho từng ca. Ngoại lệ ở một ca → False cho ca đó; chỉ `True` mới đạt."""
    out = []
    for inputs, expected, got in cases:
        try:
            out.append(check(inputs, expected, got) is True)
        except (Exception, SystemExit):
            out.append(False)
    return out


def run_custom_local(code: str, cases: list[tuple[list, object, object]]) -> list[bool]:
    """Chạy `check(inputs, expected, got)` của `code` cho từng ca. Lỗi → False; chỉ `True` mới đạt. Code không nạp được thì mọi ca False.

    Thực thi code tuỳ ý: chỉ gọi với code tin cậy hoặc bên trong sandbox của judge. (Harness `py_checker.py` dùng `load_check` riêng để báo lỗi nạp
    thành `load_error` thay vì chấm sai cả lô.)
    """
    try:
        check = load_check(code)
    except (Exception, SystemExit):
        return [False] * len(cases)
    return run_check_cases(check, cases)
