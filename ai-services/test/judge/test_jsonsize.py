"""judge/jsonsize.py: bộ đếm giá trị JSON dùng chung (body guard của API, ngân sách output, bộ chia lô của Task 6). Chỉ stdlib."""
import subprocess
import sys
from pathlib import Path

from judge import jsonsize

MODULE = Path(jsonsize.__file__)


def test_count_json_values_counts_commas_brackets_and_braces_in_bytes_and_str():
    assert jsonsize.count_json_values("") == 0 and jsonsize.count_json_values(b"") == 0
    assert jsonsize.count_json_values("[1,2,3]") == 1 + 2 == jsonsize.count_json_values(b"[1,2,3]")
    assert jsonsize.count_json_values('{"a": [1, 2], "b": {"c": []}}') == 2 + 2 + 2  # `{` x2, `[` x2, `,` x2
    assert jsonsize.count_json_values(b"[[0],[0],[0]]") == 1 + 3 + 2
    assert jsonsize.count_json_values(("[0], " * 10).encode()) == 20


def test_constants_are_the_documented_budgets():
    assert jsonsize.MAX_BODY_VALUES == 4_000_000 and jsonsize.MAX_OUTPUT_VALUES == 4_000_000


def test_module_is_stdlib_only():
    # `-I -S`: không có site-packages (pydantic, fastapi...), nạp thẳng từ file; Task 6 và harness có thể import mà không cần gì thêm
    code = (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('jsonsize', {str(MODULE)!r})\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        "print(m.count_json_values(b'[1,2]'), sorted(x for x in sys.modules if x in ('pydantic', 'fastapi', 'httpx')))\n"
    )
    out = subprocess.run([sys.executable, "-I", "-S", "-c", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split(None, 1)[1].strip() == "[]" and out.stdout.startswith("2")
