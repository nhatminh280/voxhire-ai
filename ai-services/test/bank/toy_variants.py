"""Biến thể của bài đồ chơi cho test bước 1 với đáp án thay thế: ghi đè gói / dữ liệu / lock trong một `ToyEnv` đã chép ra thư mục tạm.

    distinct(env, checker)   trả các giá trị phân biệt của mảng, thứ tự BẤT KỲ (checker `unordered` hoặc `exact`); output gốc: tăng dần, mỗi ca một dòng
    yesno(env)               "tổng đoạn con lớn nhất có dương không?" → bool; adapter chuẩn hoá YES/yes/Yes; output gốc "YES" / "NO"

Mỗi biến thể dựng kho lời giải riêng (đúng với chỉ `correct[0]` = ref_b) và `relock`.
"""
import json

from .toy import ToyEnv, relock

TEMPLATE_READ = '''import sys

data = sys.stdin.read().split()
t = int(data[0])
pos = 1
for _ in range(t):
    n = int(data[pos])
    a = [int(x) for x in data[pos + 1 : pos + 1 + n]]
    pos += 1 + n
'''

ADAPTER_COMMON = '''

def parse_original(text):
    tokens = text.split()
    t = int(tokens[0])
    pos = 1
    cases = []
    for _ in range(t):
        n = int(tokens[pos])
        pos += 1
        a = [int(x) for x in tokens[pos : pos + n]]
        if len(a) != n:
            raise ValueError("truncated input")
        cases.append([a])
        pos += n
    if pos != len(tokens):
        raise ValueError("trailing tokens")
    return cases


def split_original_output(text, cases):
    lines = [line for line in text.split("\\n") if line.strip()]
    if len(lines) != len(cases):
        raise ValueError("number of output lines differs from number of cases")
    return lines


def to_stdin(inputs):
    a = inputs[0]
    return f"1\\n{len(a)}\\n{' '.join(str(x) for x in a)}\\n"
'''


def _kadane(a: list[int]) -> int:
    best = cur = a[0]
    for x in a[1:]:
        cur = max(x, cur + x)
        best = max(best, cur)
    return best


def _cases(text: str) -> list[list[int]]:
    tokens = text.split()
    out, pos = [], 1
    for _ in range(int(tokens[0])):
        n = int(tokens[pos])
        out.append([int(x) for x in tokens[pos + 1 : pos + 1 + n]])
        pos += 1 + n
    return out


def _patch_meta(env: ToyEnv, *, returns: str, examples: list, checker: str) -> None:
    path = env.dir / "problem.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    meta["signature"]["returns"] = returns
    meta["examples"] = [{"inputs": i, "output": o, "explanation": {"vi": "ví dụ", "en": "example"}} for i, o in examples]
    meta["checker"] = {"type": checker}
    path.write_text(json.dumps(meta), encoding="utf-8")


def _rewrite_outputs(env: ToyEnv, render) -> None:
    for out in sorted((env.work / "tests").rglob("*.out")):
        cases = _cases(out.with_suffix(".in").read_text(encoding="utf-8"))
        out.write_text("".join(render(a) + "\n" for a in cases), encoding="utf-8")


def _install_solutions(env: ToyEnv, correct: list[str]) -> None:
    """Thay kho lời giải: `correct` = mã nguồn; không có lời giải sai. `correct[0]` là ref_b."""
    for kind in ("correct", "incorrect"):
        for f in (env.work / "solutions" / kind).glob("*"):
            f.unlink()
    lock = env.lock()
    lock["correct"] = [{"file": f"solutions/correct/{i:03d}.py", "index": i, "language": "python3", "sha256": "0" * 64} for i in range(len(correct))]
    lock["incorrect"] = []
    lock["ref_b"] = lock["correct"][0]["file"]
    env.write_lock(lock)
    for entry, code in zip(lock["correct"], correct):
        (env.work / entry["file"]).write_text(code, encoding="utf-8")
    relock(env)


def distinct(env: ToyEnv, checker: str = "unordered", extra_correct: "list[str] | None" = None) -> list[str]:
    """Trả các lời giải đúng đã cài: 0 = tăng dần (ref_b), 1 = giảm dần, 2 = theo thứ tự xuất hiện, rồi `extra_correct`."""
    _patch_meta(env, returns="list[int]", examples=[([[3, 1, 3, 2]], [1, 2, 3]), ([[5, 5]], [5]), ([[-1]], [-1])], checker=checker)
    (env.dir / "adapter.py").write_text(
        ADAPTER_COMMON + '\n\ndef from_stdout(text):\n    return [int(x) for x in text.split()]\n', encoding="utf-8",
    )
    (env.dir / "refs" / "ref_a.py").write_text("def solution(a):\n    return sorted(set(a))\n", encoding="utf-8")
    _rewrite_outputs(env, lambda a: " ".join(str(x) for x in sorted(set(a))))
    sols = [
        TEMPLATE_READ + "    print(*sorted(set(a)))\n",
        TEMPLATE_READ + "    print(*sorted(set(a), reverse=True))\n",
        TEMPLATE_READ + "    print(*dict.fromkeys(a))\n",
        *(extra_correct or []),
    ]
    _install_solutions(env, sols)
    return sols


def yesno(env: ToyEnv, extra_correct: "list[str] | None" = None) -> list[str]:
    _patch_meta(env, returns="bool", examples=[([[1, -2, 3, 4, -1]], True), ([[-3, -1, -2]], False), ([[5]], True)], checker="exact")
    (env.dir / "adapter.py").write_text(
        ADAPTER_COMMON
        + '''

def from_stdout(text):
    word = text.strip().lower()
    if word not in ("yes", "no"):
        raise ValueError("expected YES or NO")
    return word == "yes"
''',
        encoding="utf-8",
    )
    (env.dir / "refs" / "ref_a.py").write_text("def solution(a):\n    best = cur = a[0]\n    for x in a[1:]:\n        cur = max(x, cur + x)\n        best = max(best, cur)\n    return best > 0\n", encoding="utf-8")
    _rewrite_outputs(env, lambda a: "YES" if _kadane(a) > 0 else "NO")
    body = "    best = cur = a[0]\n    for x in a[1:]:\n        cur = max(x, cur + x)\n        best = max(best, cur)\n"
    sols = [
        TEMPLATE_READ + body + '    print("YES" if best > 0 else "NO")\n',
        TEMPLATE_READ + body + '    print("Yes" if best > 0 else "No")\n',
        TEMPLATE_READ + body + '    print("yes" if best > 0 else "no")\n',
        *(extra_correct or []),
    ]
    _install_solutions(env, sols)
    return sols
