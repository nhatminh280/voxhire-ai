"""CLI de dây chuyền kho đề. Chạy từ ai-services/:  .venv/bin/python -I bank/cli.py <lệnh> [tuỳ chọn]

Lệnh hiện có: fetch, candidates, extract, verify, approve, build, export-team, check-team, quiz-check, calibrate, report. Thêm lệnh = thêm MỘT hàm `@command("tên", "mô tả", arg(...), ...)` bên dưới.
Tuỳ chọn chung (đứng trước hoặc sau tên lệnh đều được): --problems-root, --data-dir, --judge-url, --judge-key-file.
"""
import argparse
import json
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


def _problem_dir(root: Path, name: str) -> Path:
    """`name` là tên thư mục trong `root` hoặc mã bài (`id` trong problem.json của một thư mục con). Tên chứa dấu phân cách đường dẫn hoặc `..` bị từ chối (không thoát khỏi `root`)."""
    if not name or "/" in name or "\\" in name or ".." in name or name.startswith("."):
        raise ValueError(f"invalid problem name {name!r}: use a problem id (p-0001) or a directory name inside the problems root")
    direct = Path(root) / name
    if direct.is_dir():
        return direct
    if Path(root).is_dir():
        for child in sorted(Path(root).iterdir()):
            meta = child / "problem.json"
            if meta.is_file():
                try:
                    if json.loads(meta.read_text(encoding="utf-8")).get("id") == name:
                        return child
                except (OSError, ValueError, AttributeError):
                    continue
    raise ValueError(f"no problem {name!r} in {root} (a directory name or a problem id)")


@command("verify", "kiểm định một bài từ đầu tới cuối (bước 1-6 + fairness); ghi report.json và tests/; thoát 0 khi đạt, 1 khi bài không đạt, 2 khi lỗi môi trường (không ghi gì)", arg("problem", help="mã bài (p-0001) hoặc tên thư mục trong --problems-root"), arg("--no-kill", action="store_true", help="bước 5 rút gọn: chỉ kiểm slow bị loại ở large, không đo kill rate (cách B, 17/11/2026)"))
def cmd_verify(args: argparse.Namespace) -> int:
    from bank.verify import pipeline
    from bank.verify.steps import EnvFailure, VerifyConfig
    from judge.client import JudgeClient, load_key

    problem_dir = _problem_dir(args.problems_root, args.problem)
    try:
        key = load_key(args.judge_key_file)
    except (OSError, ValueError):
        print(f"error: cannot read the judge key file {args.judge_key_file}", file=sys.stderr)  # không bao giờ in nội dung file
        return 2
    try:
        with JudgeClient(args.judge_url, key) as judge:
            report = pipeline.verify(problem_dir, judge, args.data_dir, VerifyConfig(measure_kill=not args.no_kill))  # ngưỡng mặc định đúng spec; CLI không cho hạ ngưỡng
    except EnvFailure as e:
        print("error: " + " ".join(e.reason.split()), file=sys.stderr)  # một dòng; môi trường hỏng không phải kết luận về bài: không ghi gì
        return 2
    pid = report.problem_id or problem_dir.name
    if report.tests:
        print(f"{pid}: tests " + " ".join(f"{g}={n}" for g, n in report.tests.items()) + f" (targeted {report.targeted or 0})")
    if report.kill:
        k = report.kill
        print(
            f"{pid}: kill rate {k.kill_rate:.1%} (round 0 {k.kill_rate_round0:.1%}, {k.rounds} rounds), baseline original {k.baseline_original.rate:.1%} / +generated {k.baseline_generated.rate:.1%}, "
            f"W {k.w_runnable} runnable of {k.w_total}, equivalent {len(k.equivalent)}, unverified {len(k.unverified)}, survivors {len(k.survivors)}"
        )  # fmt: skip
    if report.slow_check:
        print(f"{pid}: kill rate not measured (--no-kill); slow " + ", ".join(f"{r.id} died_in_large={r.died_in_large}" for r in report.slow_check.slow))
    if report.false_reject:
        f = report.false_reject
        print(
            f"{pid}: correct corpus {f.corpus}: pass {len(f.passed)}, slow_only {len(f.slow_only)}, excluded {sum(e.applied for e in f.exclusions)}, "
            f"false_reject {len(f.false_reject)} of {f.evaluated} ({f.false_reject_rate:.1%}; {len(f.truly_wrong)} labelled truly_wrong), original tests rejected {f.baseline_rejected} of {f.baseline_total}"
        )  # fmt: skip
    if report.judge_calls:
        print(f"{pid}: judge calls run={report.judge_calls['run']} run_stdin={report.judge_calls['run_stdin']}, {report.wall_seconds}s")
    print(f"{pid}: {report.status}" + ("" if report.status == "pass" else " - " + "; ".join(report.fail_reasons)))
    return 0 if report.status == "pass" else 1


@command(
    "approve", "ghi `approved` (người duyệt + digest nội dung đã kiểm định) vào problem.json của một bài pass có báo cáo còn mới; không sửa gì khác; sửa bài rồi kiểm định lại thì phải duyệt lại",
    arg("problem", help="mã bài (p-0001) hoặc tên thư mục trong --problems-root"),
    arg("--by", required=True, help="tên người duyệt"),
)  # fmt: skip
def cmd_approve(args: argparse.Namespace) -> int:
    from bank import build as bank_build

    problem_dir = _problem_dir(args.problems_root, args.problem)
    approved = bank_build.approve_problem(problem_dir, args.by)
    print(f"{bank_build.problem_label(problem_dir)} approved by {approved['by']} at {approved['at']} (package {approved['package_digest'][:12]})")
    return 0


@command(
    "build", "dựng gói kho bank/dist/bank-<version>.json từ các bài đã kiểm định (pass, báo cáo còn mới, đã duyệt bằng `approve`); bài chưa duyệt chỉ vào được với --allow-unreviewed (gói nháp)",
    arg("--version", dest="bank_version", required=True, help="phiên bản gói, ví dụ 1 hoặc 2026.11 (tên file bank-<version>.json)"),
    arg("--allow-unreviewed", action="store_true", help="cho bài chưa `approved` vào gói; gói có draft: true"),
    arg("--out", type=Path, default=None, help="thư mục ghi (mặc định bank/dist/)"),
)  # fmt: skip
def cmd_build(args: argparse.Namespace) -> int:
    from bank.build import build_bundle

    path = build_bundle(args.problems_root, args.bank_version, args.out or paths.dist_dir(), args.allow_unreviewed, data_dir=args.data_dir, log=print)
    bundle = json.loads(path.read_text(encoding="utf-8"))  # chỉ để đếm (và chứng tỏ file ghi ra đọc lại được)

    def mb(nbytes: int) -> str:
        return f"{nbytes / 1024 ** 2:.2f} MB"

    total_tests = 0
    for p in bundle["problems"]:
        n = sum(len(group) for group in p["tests"].values())
        total_tests += n
        size = len(json.dumps(p, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        print(f"  {p['id']} v{p['version']}: {n} tests, {', '.join(p['languages'])}, {mb(size)}")
    draft = " (draft: has unreviewed problems)" if bundle["draft"] else ""
    print(f"{path}: {len(bundle['problems'])} problems, {total_tests} tests, {mb(path.stat().st_size)}{draft}")
    return 0


@command(
    "calibrate", "đo ref_a của gói kho trên judge của máy này để đặt giới hạn thời gian theo máy chấm; ghi <bank>.calibrate.json (hoặc --out); thoát 0 khi mọi bài / ngôn ngữ đều đo được, 3 khi có mục unsupported (kết quả vẫn được ghi), 2 khi lỗi môi trường",
    arg("--bank", type=Path, required=True, help="gói kho bank-<version>.json (do build ghi)"),
    arg("--out", type=Path, default=None, help="file kết quả (mặc định cạnh gói: bank-<version>.calibrate.json)"),
)  # fmt: skip
def cmd_calibrate(args: argparse.Namespace) -> int:
    from bank import calibrate as cal
    from bank.verify import pipeline, runs
    from judge.client import JudgeClient, JudgeError, load_key

    try:
        key = load_key(args.judge_key_file)
    except (OSError, ValueError):
        print(f"error: cannot read the judge key file {args.judge_key_file}", file=sys.stderr)  # không bao giờ in nội dung file
        return 2
    try:
        with JudgeClient(args.judge_url, key) as judge:
            result = cal.calibrate(args.bank, judge)  # reps = 3
    except (JudgeError, runs.RunError) as e:
        print("error: " + " ".join(str(e).split()), file=sys.stderr)  # judge không tới được / lỗi giữa chừng: môi trường, không ghi gì
        return 2
    out = args.out or args.bank.with_suffix(".calibrate.json")
    pipeline._atomic_write(out, json.dumps(result, indent=1, ensure_ascii=False) + "\n")
    print(f"calibrate {result['bank_version']}: {len(result['problems'])} measured, {len(result['unsupported'])} unsupported -> {out}")
    if result["build_id_warning"]:
        print(f"  warning: {result['build_id_warning']}")
    for u in result["unsupported"]:
        print(f"  unsupported {u['id']} {u['language']}: {u['reason']}")
    return 3 if result["unsupported"] else 0  # 0 chỉ khi mọi bài / ngôn ngữ đều đo được


def _mb(nbytes: int) -> str:
    return f"{nbytes / 1024 ** 2:.2f} MB"


@command(
    "export-team", "xuất các bài đã kiểm định sang định dạng coding của team (SOW-03 §3.1: stdin/stdout, starter python/javascript gọi solve; một item mỗi ngôn ngữ đề, nối bằng bank_id); mặc định chỉ bài pass, còn mới, đã `approve`; ghi bank/dist/team/coding.json + coding.export.json; rồi xuất kho quiz sang quiz.json cạnh coding.json, chỉ khi quiz-check sạch (quiz có vấn đề: coding vẫn xuất, quiz.json cũ bị xoá, không ghi quiz.json mới, thoát 1); --out không được tên quiz.json",
    arg("--lang", choices=["en", "vi", "both"], default="both", help="ngôn ngữ của title / statement (coding) và question / options (quiz): một item mỗi ngôn ngữ (mặc định both: en + vi)"),
    arg("--include-unapproved", action="store_true", help="thêm bài pass chưa duyệt, với status: draft"),
    arg("--out", type=Path, default=None, help="file coding ghi (mặc định bank/dist/team/coding.json); quiz.json nằm cạnh nó"),
    arg("--quiz-root", type=Path, default=None, help="thư mục kho quiz (mặc định bank/quiz)"),
)  # fmt: skip
def cmd_export_team(args: argparse.Namespace) -> int:
    from bank import quiz as bank_quiz
    from bank.export_team import ExportError, default_out, export, export_quiz, quiz_out, sibling

    out = args.out or default_out()
    quiz_path = quiz_out(out)  # ExportError nếu --out tên quiz.json: kiểm trước khi ghi bất cứ thứ gì
    try:
        rep = export(args.problems_root, args.data_dir, out, lang=args.lang, include_unapproved=args.include_unapproved)
    except ExportError as e:
        coding_error = e  # coding không xuất được không chặn quiz: hai file độc lập; lỗi vẫn được báo (thoát 1) sau khi quiz đã xử lý
    else:
        coding_error = None
        for p in rep.problems:
            if not p.exported:
                print(f"  skip {p.problem_id}: {p.reason}")
                continue
            kept, dropped = sum(p.tests_kept.values()), sum(p.tests_dropped.values())
            drop = ", ".join(f"{g} {n}" for g, n in p.tests_dropped.items() if n) or "none"
            print(
                f"  {p.problem_id} -> " + ", ".join(f"{lang} {i[:8]}" for lang, i in p.item_ids.items()) + f" {p.status}: {kept} tests ({p.hidden} hidden; " + " ".join(f"{g}={n}" for g, n in p.tests_kept.items())
                + f"), dropped {dropped} ({drop}; by stdin / stdout cap / item budget: {p.dropped_by_cap['stdin']} / {p.dropped_by_cap['stdout']} / {p.dropped_by_cap['budget']}), max stdin {p.max_stdin_bytes} B, tests {_mb(p.tests_bytes)}, item {' / '.join(_mb(n) for n in p.item_bytes.values())}, {p.checker}, {', '.join(p.languages)}"
            )  # fmt: skip
            for w in p.warnings:
                print(f"    warning: {w}")
        print(f"{out}: {rep.items} items from {len(rep.exported)} problems ({sum(p.status == 'draft' for p in rep.exported)} draft problems), {len(rep.skipped)} problems skipped, {_mb(rep.file_bytes)} (report {sibling(out, 'export').name})")
    quiz_root = args.quiz_root or bank_quiz.default_root()
    quiz = export_quiz(quiz_root, quiz_path, lang=args.lang)
    if quiz.written:
        print(f"{quiz.out_path}: {quiz.items} items from {quiz.questions} questions, {_mb(quiz.file_bytes)}")
    else:
        for problem in quiz.problems:
            print(f"  quiz: {problem}")
        removed = f"; the previous {quiz.out_path.name} was removed (it no longer matches the bank)" if quiz.removed else ""
        print(f"{quiz.out_path}: NOT written, {len(quiz.problems)} problems in the quiz bank {quiz_root} (run quiz-check){removed}")
    if coding_error is not None:
        raise coding_error
    return 0 if quiz.written else 1  # coding đã xuất; thoát 1 để `export-team && đẩy dist/team/*` không đẩy kho quiz hỏng


@command(
    "check-team", "kiểm file của export-team: starter chạy hết mọi test không lỗi, reference qua mọi test theo checker dưới time_ms (python qua judge /run_stdin, javascript bằng node cục bộ); ghi <file>.check.json; thoát 0 khi mọi item đạt, 1 khi có item trượt, 2 khi lỗi môi trường",
    arg("--file", type=Path, default=None, help="file xuất (mặc định bank/dist/team/coding.json)"),
)  # fmt: skip
def cmd_check_team(args: argparse.Namespace) -> int:
    from bank import export_team as team
    from bank.verify import pipeline, runs
    from judge.client import JudgeClient, JudgeError, load_key

    path = args.file or team.default_out()
    try:
        key = load_key(args.judge_key_file)
    except (OSError, ValueError):
        print(f"error: cannot read the judge key file {args.judge_key_file}", file=sys.stderr)  # không bao giờ in nội dung file
        return 2
    try:
        with JudgeClient(args.judge_url, key) as judge:
            result = team.check(path, judge)
    except (JudgeError, runs.RunError) as e:
        print("error: " + " ".join(str(e).split()), file=sys.stderr)
        return 2
    out = team.sibling(path, "check")
    pipeline._atomic_write(out, json.dumps(result, indent=1, ensure_ascii=False) + "\n")
    for r in result["results"]:
        name = f"{r['problem_id'] or r['id']} {r['language'] or ''}".rstrip()
        if r["errors"]:
            print(f"  {name}: FAIL invalid item: {'; '.join(r['errors'])}")
            continue
        parts = []
        for lang, e in r["languages"].items():
            for role in ("starter", "reference"):
                s = e[role]
                if s["ok"] is None:
                    parts.append(f"{lang} {role} {s['skipped']}")
                else:
                    bad = {k: v for k, v in s["statuses"].items() if k != "ok"}
                    parts.append(f"{lang} {role} " + ("ok" if s["ok"] else "FAIL " + ", ".join(f"{k} {v}" for k, v in bad.items()) + f" (first test #{s['first_failed_test']})") + f" max {s['max_time_ms']} ms")
        shared = f" (result of {r['judged_with'][:8]}: same tests and code)" if r.get("judged_with") not in (None, r["id"]) else ""
        print(f"  {name}: {'ok' if r['ok'] else 'FAIL'} - " + "; ".join(parts) + (f" ({r['not_checked']})" if r.get("not_checked") else "") + shared)
    print(f"check-team {path.name}: {result['ok']} ok, {result['failed']} failed of {result['items']} items ({result['problems_judged']} judged once each); judge calls {result['judge_calls']}; javascript: {result['node'] or 'skipped (node not installed)'} -> {out}")
    return 0 if result["failed"] == 0 else 1


@command(
    "quiz-check", "kiểm kho quiz bank/quiz/*.json (hình dạng, id duy nhất, 4 phương án khác nhau, không all / none of the above, khối code giống nhau giữa en / vi, câu gần trùng): in tóm tắt (đếm) và từng vấn đề; thoát 0 khi sạch, 1 khi có vấn đề",
    arg("--quiz-root", type=Path, default=None, help="thư mục kho quiz (mặc định bank/quiz)"),
)  # fmt: skip
def cmd_quiz_check(args: argparse.Namespace) -> int:
    from bank import quiz as bank_quiz

    root = args.quiz_root or bank_quiz.default_root()
    questions, problems = bank_quiz.check_root(root)
    if questions:
        s = bank_quiz.summary(questions)
        print(f"quiz-check {root}: {s['total']} questions in {len(s['by_area'])} areas")
        for area, row in s["by_area"].items():
            print(f"  {area:22} {row['total']:3d}  (easy {row['easy']}, medium {row['medium']}, hard {row['hard']})")
        print("  difficulty: " + ", ".join(f"{d} {n}" for d, n in s["by_difficulty"].items()))
        print("  answer: " + ", ".join(f"{letter} {n}" for letter, n in s["by_answer"].items()))
    for problem in problems:
        print(f"  PROBLEM {problem}")
    if not questions:
        print(f"quiz-check {root}: {len(problems)} problems (no question could be loaded)")
    else:
        print(f"quiz-check: {'clean' if not problems else f'{len(problems)} problems'}")
    return 1 if problems else 0


@command("report", "tổng hợp report.json của mọi bài thành bank/BAO-CAO.md (kill rate vòng 0 / cuối so với baseline, loại nhầm, caveat)", arg("--out", type=Path, default=None, help="file ghi (mặc định bank/BAO-CAO.md)"))
def cmd_report(args: argparse.Namespace) -> int:
    from bank.report_md import write_bao_cao

    out = args.out or paths.report_path()
    n = write_bao_cao(args.problems_root, out)
    print(f"BAO-CAO: {n} problems -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
