"""Kiểm trên host những phần của runner / harness chỉ cần stdlib (không jail, không docker): lời cảnh báo Yama, định dạng bytes harness Python ghi vào fd 3,
cờ chạy Node. Phần cần sandbox thật nằm ở judge/tests_sandbox/."""
import importlib.util
import json
from pathlib import Path

import pytest

from judge.runner import languages, server

JUDGE = Path(__file__).resolve().parents[2] / "judge"


def load_harness(name: str):
    spec = importlib.util.spec_from_file_location(f"harness_{name}", JUDGE / "harness" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---- #13: lời cảnh báo ptrace_scope nói đúng điều gì bảo vệ ------------------------------------------------------------------------

def test_ptrace_warning_names_dumpable_not_seccomp_as_the_protection(tmp_path):
    scope = tmp_path / "ptrace_scope"
    scope.write_text("0\n")
    for path in (scope, tmp_path / "missing"):
        text = server.ptrace_scope_warning(str(path))
        assert text is not None and "PR_SET_DUMPABLE" in text and "not seccomp" in text, text
        assert "only stopped by seccomp" not in text and "stops same-uid" not in text and "nothing but seccomp" not in text
    for ok in ("1\n", "2\n", "3\n"):
        scope.write_text(ok)
        assert server.ptrace_scope_warning(str(scope)) is None


# ---- M5: harness Python ghi JSON gọn, đúng với ước lượng của bộ chia lô (separators=(",", ":")) ---------------------------------------

@pytest.mark.parametrize(
    "value",
    [5, -3, 0.5, "x", None, True, [], [1, 2, 3], [[1, 2], [3]], ["a", "b"], [1.5, 2.5], {"a": [1, 2]}, (1, (2, 3)), [True, None, "é"], list(range(50))],
)
def test_py_harness_writes_compact_json(value):
    mod = load_harness("py_function")
    out = mod.dumps_result(value).decode()
    assert out == json.dumps({"value": mod.to_json_value(value)}, allow_nan=False, separators=(",", ":")), out
    assert ", " not in out and ": " not in out.replace('"é"', "")


def test_py_harness_slow_path_is_compact_too():
    mod = load_harness("py_function")
    assert mod.dumps_result({1: 2}).decode() == '{"value":{"1":2}}'  # khoá không phải str: đi đường json chuẩn
    assert mod.dumps_result([{1: 2}, 3]).decode() == '{"value":[{"1":2},3]}'


# ---- I4 + M10: cờ chạy Node ---------------------------------------------------------------------------------------------------------

def node_flags(memory_mb: int) -> dict:
    argv = languages.LANGS["javascript"].argv(Path("/work/job"), memory_mb)
    assert argv[0] == "node" and argv[-2].endswith("harness/js_function.js") and argv[-1] == "/work/job"
    return dict(a[2:].split("=", 1) for a in argv[1:-2])


def test_node_stack_size_is_set_with_margin_under_the_jails_rlimit_stack():
    from judge.runner.limits import STACK_MB

    kb = int(node_flags(256)["stack-size"])
    assert kb == languages.NODE_STACK_KB
    assert kb >= 100_000  # đệ quy 2×10^5 tầng (mặc định V8 ~984 KB chỉ ~10 800 tầng) cần hàng chục MB
    assert kb * 2 <= STACK_MB * 1024  # nửa RLIMIT_STACK trở xuống: V8 ghi đè vượt rlimit là SIGSEGV (đo: 262144 KB = rlimit đã segfault), lề cho phần native V8 không tính


@pytest.mark.parametrize("memory_mb, heap", [(256, 192), (128, 64), (1024, 960), (96, 32), (32, 32)])
def test_node_old_space_is_memory_mb_minus_64_with_a_floor(memory_mb, heap):
    assert node_flags(memory_mb)["max-old-space-size"] == str(heap)
