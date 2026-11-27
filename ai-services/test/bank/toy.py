"""Bài đồ chơi `fixtures/toy` ("tổng đoạn con lớn nhất") + dữ liệu nguồn giả `fixtures/toy_data`, dùng chung cho test dây chuyền.

`copy_toy(tmp_path)` chép cả hai vào thư mục tạm để test sửa tuỳ ý; `relock(env)` tính lại sha256 trong source.lock.json sau khi sửa file nguồn.
`make_ctx(env, ...)` dựng `VerifyContext` với `FakeJudge` đã đăng ký nhãn lời giải và mô phỏng thời gian (`slow` tuyến tính theo n).
"""
import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from .fake_judge import FakeJudge

FIXTURES = Path(__file__).parent / "fixtures"
TOY_DIR = FIXTURES / "toy"
TOY_DATA = FIXTURES / "toy_data"
TOY_ID = "p-9001"
MULTI_DIR = FIXTURES / "toy_multi"
MULTI_DATA = FIXTURES / "toy_multi_data"
MULTI_ID = "p-9002"


@dataclass
class ToyEnv:
    problems_root: Path
    data_dir: Path
    name: str = "toy"  # thư mục của gói trong problems_root
    pid: str = TOY_ID

    @property
    def dir(self) -> Path:
        return self.problems_root / self.name

    @property
    def work(self) -> Path:
        return self.data_dir / "work" / self.pid

    @property
    def lock_path(self) -> Path:
        return self.dir / "source.lock.json"

    def lock(self) -> dict:
        return json.loads(self.lock_path.read_text(encoding="utf-8"))

    def write_lock(self, lock: dict) -> None:
        self.lock_path.write_text(json.dumps(lock, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def copy_toy(tmp_path: Path) -> ToyEnv:
    root, data = tmp_path / "problems", tmp_path / "data"
    shutil.copytree(TOY_DIR, root / "toy", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(TOY_DATA, data)
    return ToyEnv(root, data)


def copy_multi(tmp_path: Path) -> ToyEnv:
    """Bài nhiều đáp án đúng `toy_multi` (chỉ số của phần tử lớn nhất; chỉ Python; `checker` = exact: test đổi sang custom) + dữ liệu nguồn giả."""
    root, data = tmp_path / "problems", tmp_path / "data"
    shutil.copytree(MULTI_DIR, root / "toy_multi", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(MULTI_DATA, data)
    return ToyEnv(root, data, name="toy_multi", pid=MULTI_ID)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def relock(env: ToyEnv) -> None:
    """Tính lại sha256: mọi lời giải trong lock, và `tests` = mọi file `tests/**` đang có trong work dir."""
    lock = env.lock()
    for kind in ("correct", "incorrect"):
        for s in lock[kind]:
            s["sha256"] = _sha(env.work / s["file"])
    lock["tests"] = {p.relative_to(env.work).as_posix(): _sha(p) for p in sorted((env.work / "tests").rglob("*")) if p.is_file()}
    env.write_lock(lock)


def put_test(env: ToyEnv, group: str, name: str, stdin: str, stdout: str) -> None:
    d = env.work / "tests" / group
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.in").write_text(stdin, encoding="utf-8")
    (d / f"{name}.out").write_text(stdout, encoding="utf-8")
    relock(env)


def put_solution(env: ToyEnv, kind: str, name: str, code: str) -> None:
    (env.work / "solutions" / kind / name).write_text(code, encoding="utf-8")
    relock(env)


def slow_time(inputs: list) -> int:
    return 2 * len(inputs[0])  # `slow` tuyến tính theo n: n = 2000 → 4 000 ms, test nhỏ → vài chục ms


def make_judge(**kw) -> FakeJudge:
    fake = FakeJudge(**kw)
    fake.time_ms.setdefault("slow", slow_time)
    return fake


def make_ctx(env: ToyEnv, judge: "FakeJudge | None" = None, config=None):
    """-> `steps.VerifyContext`. `config` mặc định: không ngủ khi thử lại 503 (test không chờ)."""
    from bank.verify import steps

    judge = judge or make_judge()
    config = config or steps.VerifyConfig(retry_delays_s=())
    ctx = steps.load_context(env.dir, judge, env.data_dir, config)
    judge.register(ctx.problem.fn_solutions())
    judge.register(ctx.correct)
    judge.register(ctx.incorrect)
    return ctx
