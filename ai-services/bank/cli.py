"""CLI de dây chuyền kho đề. Chạy từ ai-services/:  .venv/bin/python -I bank/cli.py <lệnh> [tuỳ chọn]

Lệnh hiện có: fetch, candidates, extract. Thêm lệnh = thêm MỘT hàm `@command("tên", "mô tả", arg(...), ...)` bên dưới (Task 6–8: verify,
build, calibrate, report). Tuỳ chọn chung (đứng trước hoặc sau tên lệnh đều được): --problems-root, --data-dir, --judge-url, --judge-key-file.
"""
import argparse
import sys
from collections.abc import Callable
from pathlib import Path

# `python -I` bỏ thư mục của script khỏi sys.path → tự thêm gốc ai-services (cha của bank/) để import `bank.*` và `judge.*`
_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from bank import paths  # noqa: E402

_COMMANDS: dict[str, tuple[str, list[tuple[tuple, dict]], Callable[[argparse.Namespace], int]]] = {}


def arg(*flags: str, **kwargs) -> tuple[tuple, dict]:
    return flags, kwargs


def command(name: str, help: str, *args: tuple[tuple, dict]):
    def register(fn: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
        _COMMANDS[name] = (help, list(args), fn)
        return fn

    return register


def _common() -> argparse.ArgumentParser:
    # default=SUPPRESS: giá trị chỉ vào namespace khi được truyền, nên tuỳ chọn ở subparser không ghi đè tuỳ chọn ở parser cha
    p = argparse.ArgumentParser(add_help=False)
    s = argparse.SUPPRESS
    p.add_argument("--problems-root", type=Path, default=s, help="thư mục gói bài (mặc định bank/problems)")
    p.add_argument("--data-dir", type=Path, default=s, help="thư mục dữ liệu nguồn (mặc định $BANK_DATA_DIR hoặc ~/datasets/voxhire-kho-de)")
    p.add_argument("--judge-url", default=s, help=f"URL của judge (mặc định {paths.DEFAULT_JUDGE_URL})")
    p.add_argument("--judge-key-file", type=Path, default=s, help="file chứa JUDGE_KEY (mặc định judge/.env.judge)")
    return p


def build_parser() -> argparse.ArgumentParser:
    common = _common()
    parser = argparse.ArgumentParser(prog="bank/cli.py", description="Dây chuyền kho đề kiểm định", parents=[common])
    sub = parser.add_subparsers(dest="command", required=True, metavar="<lệnh>")
    for name, (help_, args, _fn) in _COMMANDS.items():
        p = sub.add_parser(name, help=help_, description=help_, parents=[common])
        for flags, kwargs in args:
            p.add_argument(*flags, **kwargs)
    return parser


def parse_args(argv: "list[str] | None" = None) -> argparse.Namespace:
    ns = build_parser().parse_args(argv)
    ns.problems_root = getattr(ns, "problems_root", None) or paths.problems_root()
    ns.data_dir = getattr(ns, "data_dir", None) or paths.data_dir()
    ns.judge_url = getattr(ns, "judge_url", None) or paths.DEFAULT_JUDGE_URL
    ns.judge_key_file = getattr(ns, "judge_key_file", None) or paths.judge_key_file()
    return ns


def main(argv: "list[str] | None" = None) -> int:
    args = parse_args(argv)
    from bank.sources.codecontests import SourceError

    try:
        return _COMMANDS[args.command][2](args)
    except (SourceError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


# ---------------------------------------------------------------- lệnh

@command("fetch", "tải CodeContests (revision ghim, kiểm sha256) vào <data-dir>/raw/", arg("--split", action="append", dest="splits", help="valid | test (lặp lại được; mặc định cả hai)"))
def cmd_fetch(args: argparse.Namespace) -> int:
    from bank.sources import codecontests as cc

    for split in args.splits or list(cc.FILES):
        path = cc.fetch(split, args.data_dir)
        print(f"{split}: {path.name} ok")
    return 0


@command("candidates", "liệt kê ứng viên ra CSV và in số bài mỗi khoảng rating", arg("--out", type=Path, default=None, help="mặc định <data-dir>/candidates.csv"))
def cmd_candidates(args: argparse.Namespace) -> int:
    from bank.sources import codecontests as cc

    files = []
    for split in cc.FILES:
        path = cc.verified_path(split, args.data_dir)
        if path is not None:
            files.append(path)
    if not files:
        raise cc.ExtractError(f"no CodeContests files in {paths.raw_dir(args.data_dir)} (run fetch first)")
    out = args.out or Path(args.data_dir) / "candidates.csv"
    n = cc.candidates(files, out)
    s = cc.summarize_candidates(out)
    print(f"candidates: {n} problems -> {out}")
    for band in cc.BANDS:
        print(f"  {band:>9}: {s['bands'][band]:4d} problems, {s['enough_by_band'][band]:4d} with >= {cc.MIN_CORRECT_RUNNABLE} runnable correct and >= {cc.MIN_INCORRECT_RUNNABLE} incorrect")
    print(f"  total with >= {cc.MIN_CORRECT_RUNNABLE} runnable correct and >= {cc.MIN_INCORRECT_RUNNABLE} incorrect: {s['enough']} of {s['total']}")
    return 0


@command("extract", "trích một bài (theo tên CodeContests) thành work/<id> + source.lock.json", arg("name", help="tên bài trong CodeContests, ví dụ '1548_C. The Three Little Pigs'"), arg("problem_id", help="mã gói bài, ví dụ p-0001"))
def cmd_extract(args: argparse.Namespace) -> int:
    from bank.sources import codecontests as cc

    work = cc.extract(args.name, args.problem_id, args.data_dir, problems_root=args.problems_root)
    print(f"extracted {args.problem_id}: {work} (lock: {Path(args.problems_root) / args.problem_id / 'source.lock.json'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
