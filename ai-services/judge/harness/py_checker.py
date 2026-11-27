"""Harness chế độ check: chạy checker tuỳ chỉnh. `python3 -I -S -B py_checker.py <workdir>`; chỉ stdlib.

stdin: [{"inputs": [...], "expected": ..., "got": ...}, ...]; code checker ở <workdir>/checker.py (hàm check(inputs, expected, got)).
Ghi list bool ra fd 3. Lỗi trong checker ở một ca → False cho ca đó (xem judge.custom_check). Checker không biên dịch / nạp được (hoặc không có `check`)
là lỗi của gói kho chứ không phải của ứng viên: thoát với mã 4 (runner báo `load_error`, API trả 500) thay vì chấm sai mọi ca.
"""
import json
import os
import sys

# `-I` bỏ PYTHONPATH và thư mục script khỏi sys.path. Chèn thư mục gốc gói (thư mục CHỨA judge/), không bao giờ judge/ hay
# judge/harness/: judge/types.py sẽ che module types của stdlib.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from judge.custom_check import load_check, run_check_cases  # noqa: E402


def main() -> None:
    workdir = sys.argv[1]
    with open(os.path.join(workdir, "checker.py"), encoding="utf-8") as f:
        code = f.read()
    cases = [(c["inputs"], c["expected"], c["got"]) for c in json.loads(sys.stdin.buffer.read())]
    try:
        check = load_check(code)
    except (Exception, SystemExit) as e:
        sys.stderr.write(f"checker failed to load: {type(e).__name__}\n")
        sys.stderr.flush()
        os._exit(4)
    data = json.dumps(run_check_cases(check, cases)).encode("utf-8")
    view = memoryview(data)
    while view:
        view = view[os.write(3, view) :]
    os._exit(0)


main()
