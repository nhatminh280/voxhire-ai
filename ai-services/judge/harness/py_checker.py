"""Harness chế độ check: chạy checker tuỳ chỉnh. `python3 -I -S -B py_checker.py <workdir>`; chỉ stdlib.

stdin: [{"inputs": [...], "expected": ..., "got": ...}, ...]; code checker ở <workdir>/checker.py (hàm check(inputs, expected, got)).
Ghi list bool ra fd 3. Lỗi trong checker → False cho ca đó (xem judge.custom_check).
"""
import json
import os
import sys

# `-I` bỏ PYTHONPATH và thư mục script khỏi sys.path. Chèn thư mục gốc gói (thư mục CHỨA judge/), không bao giờ judge/ hay
# judge/harness/: judge/types.py sẽ che module types của stdlib.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from judge.custom_check import run_custom_local  # noqa: E402


def main() -> None:
    workdir = sys.argv[1]
    with open(os.path.join(workdir, "checker.py"), encoding="utf-8") as f:
        code = f.read()
    cases = [(c["inputs"], c["expected"], c["got"]) for c in json.loads(sys.stdin.buffer.read())]
    data = json.dumps(run_custom_local(code, cases)).encode("utf-8")
    view = memoryview(data)
    while view:
        view = view[os.write(3, view) :]
    os._exit(0)


main()
