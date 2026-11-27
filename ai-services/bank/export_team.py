"""`export-team` / `check-team`: xuất kho đã kiểm định sang định dạng coding của team (SOW-03 §3.1: item `kind = dsa`, stdin / stdout) và kiểm bản xuất.

    export(problems_root, data_dir, out_path, lang="both", include_unapproved=False) -> ExportReport   # ghi out_path + <tên>.export.json
    check(path, judge, node=...) -> dict                                                              # kết quả (CLI ghi <tên>.check.json)

Bài nào được xuất (như `build`): `report.json` `pass`, còn mới (`stale_files` rỗng), đã `approve` (`approval_state == "approved"`). `include_unapproved`: thêm bài
pass chưa duyệt (hoặc duyệt cũ) với `status: "draft"`. Khác `build`, lỗi của một bài KHÔNG làm hỏng cả lần xuất: bài đó không được xuất, lý do ghi vào báo cáo.

Mỗi item (quyết định D1–D7 trong .superpowers/sdd/kho-de/export-team-brief.md):
  * `tests`: mọi test cuối (`build.collect_tests`), stdin / stdout theo `team_codec`; `hidden: false` cho nhóm `sample` (= `examples`), `true` cho còn lại;
    `weight: 1`. Test có stdin > `STDIN_MAX_BYTES` hoặc stdout > `STDOUT_MAX_BYTES` (runner team chỉ giữ 64 KB stdout) bị bỏ, đếm theo nhóm. Rồi ngân sách
    của item: tổng stdin + stdout ≤ `ITEM_MAX_BYTES`, bỏ test `large` không phải "cỡ xuất" (`covers` export-size), lớn nhất trước (đếm riêng: `budget`);
    vẫn vượt thì bài không xuất. Sau đó phải còn ≥ 6 test, ≥ 2 ẩn, ≥ 1 mẫu; cảnh báo khi nhóm `large` bị bỏ hết.
  * `checker`: exact → `tokens` (trừ khi trả về có float: chữ của số thực khác nhau giữa các ngôn ngữ → không xuất); float → `float:1e-6` khi rel_tol và
    abs_tol ≥ 1e-6; unordered / custom → không xuất. Trả về `list[list[T]]` → không xuất (checker của team bỏ qua xuống dòng: không phân biệt được các hàng).
  * Trường chỉ cho admin (`ADMIN_ONLY_FIELDS`, ghi ở `description` và `admin_only_fields` của file): `reference_solution`, `source` (lộ bài gốc
    Codeforces), mọi test `hidden: true`, và `topic` / `tags` (gọi tên cách giải: "dynamic-programming", "two-pointers") không bao giờ được tới trình
    duyệt của ứng viên. Ứng viên chỉ thấy `title`, `statement`, `starter_code`, test `hidden: false`, `limits`, `languages`, `difficulty`, `est_minutes`;
    phần còn lại là sổ sách cho BE / nhân viên (nối, chấm, lọc), không để hiển thị.
  * `languages` / `starter_code` / `reference_solution`: python, + javascript khi `report.languages` còn javascript. Reference = starter với `solve`
    rỗng thay bằng `refs/ref_a.{py,js}`. Java / C++: hoãn tới khi team duyệt T19 (thêm một lớp vào `team_codec.LANGS`: lớp mang file lời giải,
    ngôn ngữ của judge và hệ số thời gian).
  * `statement` (Markdown, `lang`): đề, `solution` → `solve`, + `## Constraints`, `## Input`, `## Output`, `## Example`. Không bao giờ có
    `interviewer_notes`, `hidden.*` hay lời giải.
  * Một item mỗi (bài, ngôn ngữ đề) — `lang` en | vi | both (mặc định both): `language`, `title`, `statement` theo ngôn ngữ; test, starter, reference,
    checker, limits giống hệt nhau. `id` = UUIDv5(`NAMESPACE`, "voxhire-bank:<mã bài>:<en|vi>"), `bank_id` = mã bài (nối các item của một bài).
  * `limits.time_ms` = `time_limit_ms` python của báo cáo, `status`, `source` (ngoài schema team: ghi công CC BY 4.0).

`check`: mỗi item — kiểm hình dạng; các item cùng `bank_id` có test / code / checker / limits giống hệt nhau được chấm MỘT lần, kết quả ghi cho từng item
(`judged_with`); mỗi starter chạy hết mọi test không lỗi (output không xét); mỗi reference qua MỌI test theo `checker`, dưới
`limits.time_ms`. Python qua judge (`/run_stdin` python3); JavaScript: judge không có stdin cho JS nên chạy `node` CỤC BỘ (code do mình sinh, tin cậy) với
hạn `time_ms` tính cả khởi động node — thời gian là số đo cục bộ.

Quiz (cùng lệnh `export-team`, phần cuối file): `export_quiz(quiz_root, out_path, lang)` ghi `quiz.json` cạnh `coding.json` (SOW-03 §3.1 quiz) từ kho `bank/quiz`,
chỉ khi `bank.quiz.check_quiz` sạch (có vấn đề: không ghi và XOÁ quiz.json cũ, để file lỗi thời không tới tay team); mỗi câu → một item `kind: "quiz"` mỗi ngôn ngữ
(en | vi), nối bằng `bank_id`; `answer` là chỉ số 0–3 (1 đáp án). Chỉ admin thấy `answer`, `explanation`, `source`, `tags` (skill / tag có thể gọi tên đáp án).
"""
import copy
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from bank import paths
from bank import quiz as bank_quiz
from bank import team_codec as codec
from bank.build import BuildError, _languages, approval_state, collect_tests, problem_label, read_report, stale_files
from bank.package import PackageError, Problem, load_problem
from bank.schema import Solution
from bank.verify import runs
from bank.verify.pipeline import _atomic_write
from bank.verify.steps import GROUPS
from judge.types import parse_type

NAMESPACE = uuid.UUID("926f22fa-43bf-40fd-83da-d1b7c7175446")  # cố định: id của item không đổi giữa các lần xuất
STDIN_MAX_BYTES = 1024 * 1024
STDOUT_MAX_BYTES = 60_000
ITEM_MAX_BYTES = 3_000_000  # tổng stdin + stdout của mọi test một item (Claude chọn, 17/11: handoff gợi ý "vài MB mỗi bài")
MIN_TESTS, MIN_HIDDEN, MIN_SAMPLE = 6, 2, 1
EST_MINUTES = {"easy": 20, "medium": 35, "hard": 50}
FLOAT_TOL = 1e-6
FLOAT_CHECKER = "float:1e-6"
TEAM_LANGUAGES = ("python", "javascript", "java", "cpp")  # tập ngôn ngữ của schema team (SOW-03 §3.1)
LANGS = tuple(codec.LANGS)  # ngôn ngữ mình xuất hiện tại (Java / C++: chờ T19)
ADMIN_ONLY_FIELDS = ["reference_solution", "source", "tests[hidden=true]", "topic", "tags"]  # không bao giờ tới trình duyệt của ứng viên (topic / tags gọi tên cách giải)
STATEMENT_LANGS = ("en", "vi")  # thứ tự các item của một bài; `--lang both` = cả hai
SHOW = 5
DESCRIPTION = (
    "VoxHire verified problem bank (ai-services/bank, sourced from deepmind/code_contests and checked against wrong solutions), exported to the "
    "coding item format of SOW-03 §3.1 by `bank.cli export-team`. Statement languages: {langs}. Each problem appears once per statement language, as "
    "separate items with their own `id` and `language` (en | vi); the items of one problem share `bank_id` (the bank problem id, not sensitive) and "
    "have identical tests, starter_code, reference_solution, checker and limits; only title and statement differ. Each item is kind=dsa with stdin/stdout tests; "
    "every starter reads the whole stdin as whitespace-separated tokens (arguments of solve in signature order: a scalar on one line, a list as "
    "its length then its elements, a list of lists as its length then one `k e1 ... ek` line per row). `status` is approved only for items "
    "approved after verification. ADMIN ONLY, never sent to a candidate's browser: `reference_solution`, `source`, every test with "
    "`hidden: true`, and `topic` and `tags` (they name the method, for example dynamic-programming or two-pointers; see `admin_only_fields`). "
    "Meant for candidates, and nothing else: `title`, `statement`, `starter_code`, the tests with `hidden: false`, `limits`, `languages`, `difficulty` and "
    "`est_minutes`; the other fields are bookkeeping for the backend and staff (matching, grading, filtering), not for display. "
    "`source` (dataset, original id, url, license, attribution) is outside the team schema; it names the "
    "original Codeforces problem, whose editorial and accepted solutions are public, so show it only to staff (for example on an admin or credits "
    "page): CC BY 4.0 requires the attribution."
)  # fmt: skip


class ExportError(ValueError):
    """Không xuất được gì (nêu từng bài và lý do)."""


class _Skip(Exception):
    """Bài này không xuất được (lý do ngắn, không có nội dung test hay code)."""


@dataclass
class ProblemExport:
    problem_id: str
    exported: bool
    reason: str = ""  # vì sao không xuất (exported = False)
    item_ids: dict[str, str] = field(default_factory=dict)  # ngôn ngữ đề → id của item
    status: "str | None" = None  # approved | draft
    languages: list[str] = field(default_factory=list)
    reference_languages: list[str] = field(default_factory=list)
    checker: "str | None" = None
    tests_kept: dict[str, int] = field(default_factory=dict)
    tests_dropped: dict[str, int] = field(default_factory=dict)  # vượt trần stdin / stdout
    dropped_by_cap: dict[str, int] = field(default_factory=lambda: {"stdin": 0, "stdout": 0, "budget": 0})  # test bị bỏ vì trần nào (vượt cả stdin và stdout: đếm ở cả hai); budget: vì ngân sách của item
    hidden: int = 0
    max_stdin_bytes: int = 0  # trong các test được giữ
    max_stdout_bytes: int = 0
    largest_dropped_stdin_bytes: int = 0
    tests_bytes: int = 0  # tổng stdin + stdout (UTF-8) của các test được giữ
    item_bytes: dict[str, int] = field(default_factory=dict)  # ngôn ngữ đề → JSON gọn (UTF-8) của item
    warnings: list[str] = field(default_factory=list)


@dataclass
class ExportReport:
    out_path: Path
    lang: str
    include_unapproved: bool
    problems: list[ProblemExport]
    file_bytes: int = 0

    @property
    def exported(self) -> list[ProblemExport]:
        return [p for p in self.problems if p.exported]

    @property
    def skipped(self) -> list[ProblemExport]:
        return [p for p in self.problems if not p.exported]

    @property
    def items(self) -> int:
        return sum(len(p.item_ids) for p in self.exported)

    def to_dict(self) -> dict:
        return {
            "file": self.out_path.name, "lang": self.lang, "statement_languages": _langs(self.lang), "include_unapproved": self.include_unapproved,
            "file_bytes": self.file_bytes, "caps": {"stdin_bytes": STDIN_MAX_BYTES, "stdout_bytes": STDOUT_MAX_BYTES, "item_bytes": ITEM_MAX_BYTES},
            "problems_exported": len(self.exported), "problems_skipped": len(self.skipped), "items": self.items,
            "problems": [asdict(p) for p in self.problems],
        }  # fmt: skip


def default_out() -> Path:
    return paths.dist_dir() / "team" / "coding.json"


def sibling(path: Path, kind: str) -> Path:
    """coding.json → coding.<kind>.json (báo cáo export / check cạnh file xuất)."""
    path = Path(path)
    return path.with_name(f"{path.stem}.{kind}.json")


def item_id(problem_id: str, language: str) -> str:
    """Một item mỗi (bài, ngôn ngữ đề): hai item của cùng bài có id khác nhau, nối với nhau bằng `bank_id`."""
    return str(uuid.uuid5(NAMESPACE, f"voxhire-bank:{problem_id}:{language}"))


def _langs(lang: str) -> list[str]:
    if lang == "both":
        return list(STATEMENT_LANGS)
    if lang in STATEMENT_LANGS:
        return [lang]
    raise ExportError(f"unsupported statement language {lang!r} (en | vi | both)")


def _mb(n: int) -> float:
    return round(n / 1024**2, 3)


def _size(obj: object) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


# ---------------------------------------------------------------- checker, đề

def team_checker(checker, returns: str) -> str:
    """`CheckerDecl` của bài → checker của team; `_Skip` khi không có tương đương (D2)."""
    if codec.shape(parse_type(returns)) == 2:
        raise _Skip(f"returns {returns}: the team checkers compare whitespace-separated tokens and ignore line breaks, so rows cannot be told apart ([[1, 2], [3]] = [[1], [2, 3]]); waiting for the team's decision")
    if checker.type == "exact":
        if codec.scalar_kind(parse_type(returns)) == "float":
            raise _Skip(f"checker exact on a {returns} result: the text of a real number differs between languages, so `tokens` would reject correct answers")
        return "tokens"
    if checker.type == "float":
        if checker.rel_tol >= FLOAT_TOL and checker.abs_tol >= FLOAT_TOL:
            return FLOAT_CHECKER
        raise _Skip(f"checker float with rel_tol {checker.rel_tol:g} / abs_tol {checker.abs_tol:g}: the team checker {FLOAT_CHECKER} cannot ask for less than 1e-6")
    raise _Skip(f"checker {checker.type} has no equivalent in the team format (tokens | exact | float:1e-6)")


def rename_function(text: str, name: str) -> str:
    """Tên hàm của chữ ký (`solution`) → `solve`, chỉ ở chỗ là tên hàm: `` `solution` `` và `solution(`."""
    if name == codec.SOLVE:
        return text
    text = text.replace(f"`{name}`", f"`{codec.SOLVE}`")
    return re.sub(rf"(?<![A-Za-z0-9_]){re.escape(name)}\(", f"{codec.SOLVE}(", text)


_NOUN = {
    "en": {"int": "an integer", "float": "a real number", "bool": "a boolean (`true` or `false`)", "string": "a string"},
    "vi": {"int": "một số nguyên", "float": "một số thực", "bool": "một giá trị logic (`true` hoặc `false`)", "string": "một chuỗi"},
}
_PLURAL = {
    "en": {"int": "integers", "float": "real numbers", "bool": "booleans (`true` / `false`)", "string": "strings"},
    "vi": {"int": "số nguyên", "float": "số thực", "bool": "giá trị logic (`true` / `false`)", "string": "chuỗi"},
}
_TEXT = {
    "en": {
        "in_scalar": "{noun}, on one line.",
        "in_list": "a list of {plural}: a line with the number of elements n, then a line with the n elements separated by single spaces (an empty line when n = 0).",
        "in_rows": "a list of lists of {plural}: a line with the number of rows n, then n lines; each line holds the length k of the row followed by its k elements, separated by single spaces.",
        "out_scalar": "{noun}, on one line.",
        "out_list": "a list of {plural}: its elements on one line, separated by single spaces (an empty line for an empty list).",
        "out_rows": "a list of lists of {plural}: one line per row, the elements of a row separated by single spaces.",
        "input": "The input is read from standard input. It holds the arguments of `solve`, in this order:",
        "strings": "Strings are never empty and contain no whitespace.",
        "reads": "The starter code already reads the input and calls `solve`: you only write `solve`.",
        "output": "Print the value returned by `solve`: {what}",
        "tolerance": "Real numbers are compared with a tolerance of 1e-6.",
        "prints": "The starter code already prints it.",
        "example": "Example", "stdin": "Input:", "stdout": "Output:",
    },
    "vi": {
        "in_scalar": "{noun}, trên một dòng.",
        "in_list": "một danh sách {plural}: một dòng chứa số phần tử n, rồi một dòng gồm n phần tử cách nhau một dấu cách (dòng trống khi n = 0).",
        "in_rows": "một danh sách các danh sách {plural}: một dòng chứa số hàng n, rồi n dòng; mỗi dòng gồm độ dài k của hàng rồi k phần tử của hàng, cách nhau một dấu cách.",
        "out_scalar": "{noun}, trên một dòng.",
        "out_list": "một danh sách {plural}: các phần tử trên một dòng, cách nhau một dấu cách (dòng trống nếu danh sách rỗng).",
        "out_rows": "một danh sách các danh sách {plural}: mỗi hàng một dòng, các phần tử trong hàng cách nhau một dấu cách.",
        "input": "Dữ liệu vào đọc từ đầu vào chuẩn (stdin), gồm các đối số của `solve` theo thứ tự:",
        "strings": "Chuỗi không bao giờ rỗng và không chứa khoảng trắng.",
        "reads": "Mã khởi đầu đã đọc sẵn dữ liệu vào và gọi `solve`: bạn chỉ cần viết `solve`.",
        "output": "In giá trị `solve` trả về: {what}",
        "tolerance": "Số thực được so với sai số cho phép 1e-6.",
        "prints": "Mã khởi đầu đã in sẵn kết quả.",
        "example": "Ví dụ", "stdin": "Đầu vào:", "stdout": "Đầu ra:",
    },
}  # fmt: skip


def _describe(t, lang: str, side: str) -> str:
    kind = codec.scalar_kind(t)
    key = f"{side}_" + ("scalar", "list", "rows")[codec.shape(t)]
    return _TEXT[lang][key].format(noun=_NOUN[lang][kind], plural=_PLURAL[lang][kind])


def _fence(text: str) -> str:
    """Khối ```text``` an toàn: rào dài hơn mọi chuỗi dấu ` trong nội dung."""
    run = max((len(m) for m in re.findall(r"`+", text)), default=0)
    bar = "`" * max(3, run + 1)
    return f"{bar}text\n{text.removesuffix(chr(10))}\n{bar}"


def statement(meta, lang: str, checker: str, examples: list[tuple[str, str]]) -> str:
    """Đề Markdown của item (D6). `examples`: (stdin, stdout) của từng `meta.examples`."""
    name, t = meta.signature.name, _TEXT[lang]
    params = [(p.name, parse_type(p.type)) for p in meta.signature.params]
    ret = parse_type(meta.signature.returns)
    inputs = [f"- `{n}` — {_describe(ty, lang, 'in')}" for n, ty in params]
    notes = [t["strings"]] if any(codec.scalar_kind(ty) == "string" for _, ty in params) else []
    out = t["output"].format(what=_describe(ret, lang, "out"))
    if checker.startswith("float"):
        out += " " + t["tolerance"]
    parts = [
        rename_function(getattr(meta.statement, lang).strip(), name),
        "## Constraints\n\n" + rename_function(getattr(meta.constraints, lang).strip(), name),
        "## Input\n\n" + t["input"] + "\n\n" + "\n".join(inputs) + "\n\n" + " ".join([*notes, t["reads"]]),
        "## Output\n\n" + out + " " + t["prints"],
    ]
    blocks = []
    for i, ((stdin, stdout), ex) in enumerate(zip(examples, meta.examples, strict=True), 1):
        block = f"### {t['example']} {i}\n\n{t['stdin']}\n\n{_fence(stdin)}\n\n{t['stdout']}\n\n{_fence(stdout)}"
        explanation = getattr(ex.explanation, lang, "").strip()
        blocks.append(block + (f"\n\n{rename_function(explanation, name)}" if explanation else ""))
    parts.append("## Example\n\n" + "\n\n".join(blocks))
    return "\n\n".join(parts) + "\n"


# ---------------------------------------------------------------- một bài

def _load(child: Path, include_unapproved: bool) -> "tuple[Problem, object, bool]":
    report = read_report(child)  # BuildError: report.json hỏng
    if report is None:
        raise _Skip("no report.json (not verified yet)")
    if report.status != "pass":
        raise _Skip(f"report status fail ({'; '.join(report.fail_reasons)[:200]})")
    stale = stale_files(child, report)
    if stale:
        raise _Skip(f"report.json is stale: {', '.join(stale[:SHOW])}{' ...' if len(stale) > SHOW else ''} changed since the verification; run verify again")
    try:
        problem = load_problem(child)
    except PackageError as e:
        raise _Skip(str(e)) from None
    meta = problem.meta
    if report.problem_id != meta.id or report.version != meta.version:
        raise _Skip(f"report.json is for {report.problem_id} version {report.version}, not {meta.id} version {meta.version}; run verify again")
    if report.judge is None:
        raise _Skip("report.json has no judge version; run verify again")
    state = approval_state(meta, report)
    if state != "approved" and not include_unapproved:
        why = "approved but out of date (changed after the approval)" if state == "outdated" else "not approved"
        raise _Skip(f"{why}: run `approve {meta.id} --by <name>`, or pass --include-unapproved for a draft item")
    return problem, report, state == "approved"


def export_size(covers: str) -> bool:
    """Test "cỡ xuất" (hướng dẫn tác giả, quy tắc 11): `covers` là `export-size` hoặc bắt đầu bằng `export-size:` — không bao giờ bị bỏ vì ngân sách."""
    return covers.split(":", 1)[0].strip() == "export-size"


def _encode_tests(problem: Problem, tests: dict[str, list[dict]], covers: dict[str, str], rec: ProblemExport) -> list[dict]:
    """Test của item: bỏ test vượt trần stdin / stdout, rồi (nếu tổng stdin + stdout vượt `ITEM_MAX_BYTES`) bỏ test `large` không phải "cỡ xuất",
    lớn nhất trước, tới khi vừa. Không bao giờ bỏ test sample / basic / edge / cỡ xuất vì ngân sách."""
    sig = problem.meta.signature
    kept: list[tuple[str, dict, int, int]] = []  # (nhóm, test, byte stdin, byte stdout) theo thứ tự xuất
    for group in GROUPS:
        rec.tests_kept[group] = rec.tests_dropped[group] = 0
        for t in tests.get(group, []):
            try:
                stdin, stdout = codec.encode_stdin(sig, t["inputs"]), codec.encode_stdout(sig.returns, t["expected"])
            except codec.CodecError as e:
                raise _Skip(f"test {t['id']}: {e}") from None
            n_in, n_out = len(stdin.encode("utf-8")), len(stdout.encode("utf-8"))
            if n_in > STDIN_MAX_BYTES or n_out > STDOUT_MAX_BYTES:
                rec.tests_dropped[group] += 1
                rec.dropped_by_cap["stdin"] += n_in > STDIN_MAX_BYTES
                rec.dropped_by_cap["stdout"] += n_out > STDOUT_MAX_BYTES
                rec.largest_dropped_stdin_bytes = max(rec.largest_dropped_stdin_bytes, n_in)
                continue
            kept.append((group, {"id": t["id"], "stdin": stdin, "stdout": stdout, "hidden": group != "sample", "weight": 1}, n_in, n_out))
    total = sum(n_in + n_out for _, _, n_in, n_out in kept)
    if total > ITEM_MAX_BYTES:
        droppable = sorted((i for i, (g, t, _, _) in enumerate(kept) if g == "large" and not export_size(covers.get(t["id"], ""))), key=lambda i: (-(kept[i][2] + kept[i][3]), i))
        gone: set[int] = set()
        for i in droppable:
            if total <= ITEM_MAX_BYTES:
                break
            gone.add(i)
            total -= kept[i][2] + kept[i][3]
            rec.tests_dropped["large"] += 1
            rec.dropped_by_cap["budget"] += 1
            rec.largest_dropped_stdin_bytes = max(rec.largest_dropped_stdin_bytes, kept[i][2])
        kept = [k for i, k in enumerate(kept) if i not in gone]
        if total > ITEM_MAX_BYTES:
            raise _Skip(f"tests hold {total} bytes of stdin + stdout after dropping every large test that is not export-size: over the item budget of {ITEM_MAX_BYTES} bytes")
    for group, _t, n_in, n_out in kept:
        rec.tests_kept[group] += 1
        rec.max_stdin_bytes, rec.max_stdout_bytes = max(rec.max_stdin_bytes, n_in), max(rec.max_stdout_bytes, n_out)
    rec.tests_bytes = total
    items = [{k: v for k, v in t.items() if k != "id"} for _, t, _, _ in kept]
    rec.hidden = sum(t["hidden"] for t in items)
    sample = len(items) - rec.hidden
    if len(items) < MIN_TESTS or rec.hidden < MIN_HIDDEN or sample < MIN_SAMPLE:
        dropped = sum(rec.tests_dropped.values())
        raise _Skip(f"after dropping {dropped} tests (stdin / stdout caps and item budget) only {len(items)} remain ({rec.hidden} hidden, {sample} sample); need >= {MIN_TESTS}, >= {MIN_HIDDEN} hidden, >= {MIN_SAMPLE} sample")
    if rec.tests_dropped["large"] and not rec.tests_kept["large"]:
        rec.warnings.append(f"every large test was dropped ({rec.tests_dropped['large']} over the stdin / stdout caps or the item budget): no large input left to tell slow solutions apart")
    return items


def _covers(problem: Problem) -> dict[str, str]:
    """id của test → `covers` trong tests/manifest.json (đã được `collect_tests` kiểm)."""
    try:
        return {e["id"]: e.get("covers", "") for e in json.loads((problem.dir / "tests" / "manifest.json").read_text(encoding="utf-8"))["tests"]}
    except (OSError, ValueError, KeyError, TypeError):
        raise _Skip("tests/manifest.json is not valid; run verify again") from None


def _export_problem(child: Path, data_dir: Path, langs: list[str], include_unapproved: bool, rec: ProblemExport) -> list[dict]:
    """Các item của một bài, một item mỗi ngôn ngữ đề trong `langs`: test, starter, reference, checker, limits dùng chung; title / statement theo ngôn ngữ."""
    problem, report, approved = _load(child, include_unapproved)
    meta = problem.meta
    rec.problem_id = meta.id
    try:
        verified = _languages(report, problem, meta.id)  # python luôn có; báo cáo có thể đã bỏ javascript
        tests = collect_tests(problem, report, data_dir)
    except BuildError as e:
        raise _Skip(str(e).removeprefix(f"{meta.id}: ")) from None
    try:
        codec.check_signature(meta.signature)
    except codec.CodecError as e:
        raise _Skip(str(e)) from None
    checker = team_checker(meta.checker, meta.signature.returns)
    languages = [lng for lng in LANGS if lng in verified]
    items = _encode_tests(problem, tests, _covers(problem), rec)
    try:
        examples = [(codec.encode_stdin(meta.signature, ex.inputs), codec.encode_stdout(meta.signature.returns, ex.output)) for ex in meta.examples]
    except codec.CodecError as e:
        raise _Skip(f"example: {e}") from None
    refs = {}
    for lng in languages:
        ref = codec.LANGS[lng].ref_file
        if not (problem.dir / ref).is_file():
            raise _Skip(f"{ref} not found")
        try:
            refs[lng] = codec.with_solution(meta.signature, lng, (problem.dir / ref).read_text(encoding="utf-8"))
        except codec.CodecError as e:
            raise _Skip(str(e)) from None
    topics = list(meta.topics)
    shared = {
        "difficulty": meta.difficulty,
        "topic": topics[0],
        "tags": list(dict.fromkeys(topics + list(meta.skills))),
        "est_minutes": EST_MINUTES[meta.difficulty],
        "languages": languages,
        "starter_code": {lng: codec.starter(meta.signature, lng) for lng in languages},
        "tests": items,
        "checker": checker,
        "limits": {"time_ms": report.timing.time_limit_ms["python"], "memory_mb": meta.memory_mb},
        "reference_solution": refs,
        "status": "approved" if approved else "draft",
        "source": {k: getattr(meta.source, k) for k in ("dataset", "original_id", "url", "license", "attribution")},  # ngoài schema team: ghi công CC BY 4.0
    }
    out = []
    for lang in langs:
        head = {"id": item_id(meta.id, lang), "bank_id": meta.id, "kind": "dsa", "language": lang, "title": getattr(meta.title, lang), "statement": statement(meta, lang, checker, examples)}
        out.append({**head, **shared})
    rec.exported, rec.status, rec.checker = True, shared["status"], checker
    rec.item_ids = {i["language"]: i["id"] for i in out}
    rec.item_bytes = {i["language"]: _size(i) for i in out}
    rec.languages, rec.reference_languages = list(languages), list(refs)
    return out


def export(problems_root: Path, data_dir: Path, out_path: Path, lang: str = "both", include_unapproved: bool = False) -> ExportReport:
    """Xuất mọi bài xuất được ra `out_path` (`{"description", "admin_only_fields", "items"}`, ghi qua file tạm) và báo cáo `<tên>.export.json` cạnh nó.
    `lang`: en | vi | both (mặc định: một item mỗi ngôn ngữ đề). ExportError khi không có bài nào."""
    langs = _langs(lang)
    root, out_path = Path(problems_root), Path(out_path)
    if not root.is_dir():
        raise ExportError(f"problems root not found: {root}")
    items: list[dict] = []
    records: list[ProblemExport] = []
    seen: set[str] = set()
    for child in sorted(root.iterdir()):
        if not (child / "problem.json").is_file():
            continue
        rec = ProblemExport(problem_id=problem_label(child), exported=False)
        try:
            problem_items = _export_problem(child, Path(data_dir), langs, include_unapproved, rec)
            if rec.problem_id in seen:
                raise _Skip("another package has the same problem id")
        except (_Skip, BuildError) as e:
            rec.exported, rec.reason = False, str(e)
            records.append(rec)
            continue
        seen.add(rec.problem_id)
        items.extend(problem_items)
        records.append(rec)
    report = ExportReport(out_path, lang, include_unapproved, records)
    if not items:
        kept = f"\n(the previous {out_path} was left in place: it does not match the bank any more)" if out_path.exists() else ""
        raise ExportError(("no problem could be exported:\n" + "\n".join(f"  {r.problem_id}: {r.reason}" for r in records) if records else f"no problem package in {root}") + kept)
    text = json.dumps({"description": DESCRIPTION.format(langs=", ".join(langs)), "admin_only_fields": ADMIN_ONLY_FIELDS, "items": items}, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    _atomic_write(out_path, text)
    sibling(out_path, "check").unlink(missing_ok=True)  # kết quả check-team của file cũ không còn nói về file này
    report.file_bytes = len(text.encode("utf-8"))
    _atomic_write(sibling(out_path, "export"), json.dumps(report.to_dict(), ensure_ascii=False, indent=1) + "\n")
    return report


# ---------------------------------------------------------------- kiểm bản xuất

def outputs_match(checker: str, expected: str, got: str) -> bool:
    """`tokens`: cùng dãy token (tách theo khoảng trắng); `exact`: cùng văn bản; `float:<tol>`: cùng số token, từng cặp bằng nhau hoặc là hai số thực hữu hạn
    lệch <= tol · max(1, |expected|) (giả định về ngữ nghĩa của checker team: lệch tuyệt đối hoặc tương đối)."""
    if checker == "exact":
        return expected == got
    a, b = expected.split(), got.split()
    if checker == "tokens":
        return a == b
    tol = float(checker.split(":", 1)[1])
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if x == y:
            continue
        try:
            fx, fy = float(x), float(y)
        except ValueError:
            return False
        if not (math.isfinite(fx) and math.isfinite(fy) and abs(fx - fy) <= tol * max(1.0, abs(fx))):
            return False
    return True


def _checker_ok(checker: str) -> bool:
    if checker in ("tokens", "exact"):
        return True
    kind, _, tol = checker.partition(":")
    try:
        return kind == "float" and math.isfinite(float(tol)) and float(tol) > 0
    except ValueError:
        return False


def item_errors(item: object) -> list[str]:
    """Hình dạng của một item theo SOW-03 §3.1 (+ trần của mình); rỗng = hợp lệ."""
    if not isinstance(item, dict):
        return ["item is not an object"]
    errors = []
    for key, typ in (("id", str), ("title", str), ("statement", str), ("topic", str), ("tags", list), ("est_minutes", int), ("languages", list), ("starter_code", dict), ("tests", list), ("checker", str), ("limits", dict), ("reference_solution", dict)):
        if not isinstance(item.get(key), typ):
            errors.append(f"`{key}` missing or not a {typ.__name__}")
    if errors:
        return errors
    if item.get("kind") != "dsa":
        errors.append("kind is not dsa")
    if item.get("difficulty") not in EST_MINUTES:
        errors.append("difficulty is not easy | medium | hard")
    if item.get("status") not in ("approved", "draft"):
        errors.append("status is not approved | draft")
    if item.get("language") not in STATEMENT_LANGS:
        errors.append(f"language is not {' | '.join(STATEMENT_LANGS)}")
    if "bank_id" in item and not isinstance(item["bank_id"], str):
        errors.append("bank_id is not a string")
    for section in ("## Input", "## Output", "## Example"):
        if section not in item["statement"]:
            errors.append(f"statement has no {section} section")
    langs = item["languages"]
    if not langs or not set(langs) <= set(TEAM_LANGUAGES) or len(set(langs)) != len(langs):
        errors.append(f"languages {langs} is not a non-empty subset of {', '.join(TEAM_LANGUAGES)}")
    if set(item["starter_code"]) != set(langs) or not all(isinstance(c, str) and c for c in item["starter_code"].values()):
        errors.append("starter_code does not have one program per language")
    refs = item["reference_solution"]
    if not refs or not set(refs) <= set(langs) or not all(isinstance(c, str) and c for c in refs.values()):
        errors.append("reference_solution needs >= 1 language of `languages`")
    if not _checker_ok(item["checker"]):
        errors.append(f"checker {item['checker']!r} is not tokens | exact | float:<tol>")
    limits = item["limits"]
    if not (isinstance(limits.get("time_ms"), int) and limits["time_ms"] > 0 and isinstance(limits.get("memory_mb"), int) and limits["memory_mb"] > 0):
        errors.append("limits needs positive integer time_ms and memory_mb")
    tests = item["tests"]
    bad = [i for i, t in enumerate(tests) if not (isinstance(t, dict) and set(t) == {"stdin", "stdout", "hidden", "weight"} and isinstance(t["stdin"], str) and isinstance(t["stdout"], str) and isinstance(t["hidden"], bool) and isinstance(t["weight"], (int, float)) and t["weight"] > 0)]
    if bad:
        return errors + [f"tests {bad[:SHOW]} are not {{stdin, stdout, hidden, weight}}"]
    hidden = sum(t["hidden"] for t in tests)
    if len(tests) < MIN_TESTS or hidden < MIN_HIDDEN or len(tests) - hidden < MIN_SAMPLE:
        errors.append(f"{len(tests)} tests ({hidden} hidden): need >= {MIN_TESTS}, >= {MIN_HIDDEN} hidden, >= {MIN_SAMPLE} sample")
    big = [i for i, t in enumerate(tests) if len(t["stdin"].encode()) > STDIN_MAX_BYTES or len(t["stdout"].encode()) > STDOUT_MAX_BYTES]
    if big:
        errors.append(f"tests {big[:SHOW]} are over the stdin / stdout caps")
    return errors


def _node_version(node: str) -> str:
    try:
        return subprocess.run([node, "--version"], capture_output=True, text=True, timeout=30).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def run_node(node: str, code: str, stdins: list[str], time_ms: int, memory_mb: int) -> list[runs.Outcome]:
    """Chạy `code` (JavaScript do mình sinh: tin cậy) bằng node cục bộ trên từng stdin. Hạn `time_ms` là thời gian thực tính cả khởi động node."""
    out: list[runs.Outcome] = []
    with tempfile.TemporaryDirectory(prefix="check-team-") as d:
        main = Path(d) / "main.js"
        main.write_text(code, encoding="utf-8")
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8"}
        for stdin in stdins:
            start = time.perf_counter()
            try:
                p = subprocess.run([node, f"--max-old-space-size={memory_mb}", str(main)], input=stdin.encode("utf-8"), capture_output=True, timeout=time_ms / 1000, cwd=d, env=env)
            except subprocess.TimeoutExpired:
                out.append(runs.Outcome("timeout", None, time_ms))
                continue
            ms = int((time.perf_counter() - start) * 1000)
            if p.returncode != 0:
                memory = b"heap out of memory" in p.stderr
                out.append(runs.Outcome("memory" if memory else "runtime_error", None, ms))
            else:
                out.append(runs.Outcome("ok", p.stdout.decode("utf-8", "replace"), ms))
    return out


def _summary(outcomes: list[runs.Outcome], expected: "list[str] | None", checker: str) -> dict:
    """Đếm trạng thái (không có nội dung test). `expected`: so đáp án (reference); None: chỉ cần chạy không lỗi (starter)."""
    statuses: Counter = Counter()
    first = None
    for i, o in enumerate(outcomes):
        st = o.status
        if st == "ok" and expected is not None and not outputs_match(checker, expected[i], o.value or ""):
            st = "wrong_answer"
        if o.note == "compile_error":
            st = "compile_error"
        statuses[st] += 1
        if st != "ok" and first is None:
            first = i
    return {
        "ok": statuses["ok"] == len(outcomes), "tests": len(outcomes), "statuses": dict(sorted(statuses.items())),
        "first_failed_test": first, "max_time_ms": max((o.time_ms for o in outcomes), default=0),
    }  # fmt: skip


def _run(judge, node: "str | None", language: str, code: str, stdins: list[str], stdouts: list[str], time_ms: int, memory_mb: int, stats: runs.RunStats) -> "list[runs.Outcome] | None":
    """None: không có cách chạy ngôn ngữ này (ngôn ngữ chưa hỗ trợ, hoặc javascript khi không có node)."""
    lang = codec.LANGS.get(language)
    if lang is not None and lang.judge_language:
        sol = Solution(id=f"team:{language}", kind="stdin", language=lang.judge_language, code=code, origin="claude", label="team")
        return runs.run_stdin_text(judge, None, sol, stdins, time_ms, expected=stdouts, memory_mb=memory_mb, stats=stats)
    if language == "javascript":
        return run_node(node, code, stdins, time_ms, memory_mb) if node else None
    return None


def _labels(path: Path) -> dict[str, str]:
    """id của item → mã bài, từ báo cáo export cạnh file (nếu có), cho item không có `bank_id`: chỉ để gọi tên trong kết quả."""
    try:
        rep = json.loads(sibling(path, "export").read_text(encoding="utf-8"))
        return {i: p["problem_id"] for p in rep["problems"] for i in (p.get("item_ids") or {}).values()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


JUDGED_FIELDS = ("languages", "starter_code", "reference_solution", "tests", "checker", "limits")
JUDGING_NOTE = (
    "Items with the same bank_id whose " + ", ".join(JUDGED_FIELDS) + " are identical (the en and vi items of one problem) are judged once; "
    "the result is recorded for each of them, and `judged_with` names the item whose run it is."
)


def _fingerprint(item: dict) -> str:
    return hashlib.sha256(json.dumps([item.get("bank_id"), *(item[k] for k in JUDGED_FIELDS)], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _judge_item(item: dict, judge, node: "str | None", node_info: "str | None", stats: runs.RunStats) -> dict:
    """Kết quả theo ngôn ngữ lập trình của một item (starter + reference)."""
    stdins, stdouts = [t["stdin"] for t in item["tests"]], [t["stdout"] for t in item["tests"]]
    time_ms, memory_mb = item["limits"]["time_ms"], item["limits"]["memory_mb"]
    out: dict = {}
    for language in item["languages"]:
        lang = codec.LANGS.get(language)
        limit = time_ms * (lang.time_factor if lang else 1)
        measured = f"judge /run_stdin {lang.judge_language}" if lang and lang.judge_language else node_info if language == "javascript" else None
        entry = out[language] = {"measured_by": measured, "time_limit_ms": limit}
        for role, code, expected in (("starter", item["starter_code"][language], None), ("reference", item["reference_solution"].get(language), stdouts)):
            if code is None:
                entry[role] = {"ok": None, "skipped": "no reference"}
                continue
            outcomes = _run(judge, node, language, code, stdins, stdouts, limit, memory_mb, stats)
            entry[role] = {"ok": None, "skipped": "node not installed" if language == "javascript" else "no runner for this language"} if outcomes is None else _summary(outcomes, expected, item["checker"])
    return out


def check(path: Path, judge, node: "str | None" = "auto", log: "Callable[[str], None] | None" = None) -> dict:
    """Kiểm file xuất `path` (xem docstring của module). `node`: đường dẫn node, "auto" (tìm trong PATH) hoặc None (bỏ qua JavaScript).
    Lỗi judge (`runs.RunError`) được ném lên: môi trường, không phải kết luận về item."""
    path, log = Path(path), log or (lambda _m: None)
    node = shutil.which("node") if node == "auto" else node
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        items = doc["items"]
        if not isinstance(items, list):
            raise TypeError
    except (OSError, ValueError, KeyError, TypeError):
        raise ExportError(f"{path} is not an exported bank ({{description, items}})") from None
    labels = _labels(path)
    try:
        judge_info = judge.version()
    except Exception as e:  # noqa: BLE001 — phiên bản chỉ để ghi lại
        judge_info = {"error": type(e).__name__}
    node_info = f"local node {_node_version(node)} (measured locally, not by the judge)" if node else None
    stats = runs.RunStats()
    results = []
    judged: dict[str, tuple[str, dict]] = {}  # dấu vân tay → (id của item đã chạy, kết quả)
    for item in items:
        res = {"id": item.get("id") if isinstance(item, dict) else None, "problem_id": None, "language": None, "title": None, "errors": item_errors(item), "languages": {}}
        results.append(res)
        if res["errors"]:
            res["ok"] = False
            log(f"{res['id']}: invalid item ({'; '.join(res['errors'][:SHOW])})")
            continue
        bank_id = item.get("bank_id")
        res["problem_id"], res["language"], res["title"] = bank_id if isinstance(bank_id, str) else labels.get(item["id"]), item["language"], item["title"]
        key = _fingerprint(item)
        if key not in judged:
            judged[key] = (item["id"], _judge_item(item, judge, node, node_info, stats))
        res["judged_with"], languages = judged[key]
        res["languages"] = copy.deepcopy(languages)
        roles = [r for e in res["languages"].values() for r in (e["starter"], e["reference"])]
        ran_reference = any(e["reference"].get("ok") is True for e in res["languages"].values())
        res["ok"] = all(r.get("ok") is not False for r in roles) and ran_reference  # phải có ít nhất một reference đã thực sự chạy và đạt
        if not ran_reference:
            res["not_checked"] = "no reference solution was run (language without a runner, or node missing)"
        log(f"{res['problem_id'] or res['id']} {res['language']}: {'ok' if res['ok'] else 'FAIL'}")
    return {
        "file": path.name, "items": len(results), "ok": sum(1 for r in results if r["ok"]), "failed": sum(1 for r in results if not r["ok"]),
        "problems_judged": len(judged), "judging": JUDGING_NOTE,
        "judge": judge_info, "node": node_info, "judge_calls": stats.judge_calls, "results": results,
    }  # fmt: skip


# ---------------------------------------------------------------- quiz

QUIZ_NAMESPACE = uuid.UUID("900aa082-3b34-4a51-813b-b7934e50abd3")  # cố định (khác NAMESPACE của coding): id của item quiz không đổi giữa các lần xuất
QUIZ_FILE = "quiz.json"
QUIZ_ADMIN_ONLY_FIELDS = ["answer", "explanation", "source", "tags"]  # không bao giờ tới trình duyệt của ứng viên (tags: skill / tag như `adapter-pattern` gọi tên đáp án)
QUIZ_DESCRIPTION = (
    "VoxHire quiz bank (ai-services/bank/quiz: original multiple-choice questions written for the bank and checked by `bank.cli quiz-check`), exported to the quiz "
    "item format of SOW-03 §3.1 by `bank.cli export-team`. Statement languages: {langs}. Each question appears once per statement language, as separate items "
    "with their own `id` and `language` (en | vi); the items of one question share `bank_id` (the bank question id, not sensitive), `answer`, `topic`, "
    "`difficulty`, `est_seconds` and `level`, and their options are in the same order, so `answer` is the same index in both. Each item is kind=quiz with "
    "exactly one correct option: `answer` is its 0-based index in `options` (4 options). `question`, `options` and `explanation` are Markdown (code in fenced blocks, "
    "identical in both languages). `topic` is the bank area (for example security); `tags` is the skill followed by the question's own tags. "
    "ADMIN ONLY, never sent to a candidate's browser: `answer`, `explanation`, `source` and `tags` (the skill and the tags name the concept the answer is about, "
    "for example adapter-pattern; see `admin_only_fields`). Meant for candidates, and nothing else: `question`, `options`, `difficulty`, `est_seconds` and `topic` "
    "(the area name may be shown); the other fields are bookkeeping for the backend and staff (matching, grading, filtering), not for display."
)  # fmt: skip


@dataclass
class QuizExportReport:
    out_path: Path
    lang: str
    questions: int = 0
    items: int = 0
    file_bytes: int = 0
    written: bool = False
    removed: bool = False  # có vấn đề và đã xoá quiz.json cũ (file lỗi thời không được ở lại)
    problems: list[str] = field(default_factory=list)  # `check_quiz` / nạp kho: khác rỗng thì quiz.json không được ghi


def quiz_out(coding_path: Path) -> Path:
    """coding.json → quiz.json (cùng thư mục, tên cố định). ExportError nếu chính file coding tên `quiz.json`: hai file đè lên nhau."""
    coding_path = Path(coding_path)
    out = coding_path.with_name(QUIZ_FILE)
    if out == coding_path:
        raise ExportError(f"--out {coding_path} is named {QUIZ_FILE}: the quiz export would overwrite the coding export (the quiz goes to {QUIZ_FILE} next to it); choose another file name for the coding file")
    return out


def quiz_item_id(question_id: str, language: str) -> str:
    """Một item mỗi (câu, ngôn ngữ): hai item của cùng câu có id khác nhau, nối với nhau bằng `bank_id`."""
    return str(uuid.uuid5(QUIZ_NAMESPACE, f"voxhire-quiz:{question_id}:{language}"))


def quiz_items(questions: list[bank_quiz.Question], langs: list[str]) -> list[dict]:
    """Item quiz theo SOW-03 §3.1, theo id của câu rồi theo thứ tự `langs`."""
    out = []
    for q in sorted(questions, key=lambda q: q.id):
        for lang in langs:
            out.append({
                "id": quiz_item_id(q.id, lang), "bank_id": q.id, "kind": "quiz", "language": lang,
                "question": getattr(q.prompt, lang), "options": list(getattr(q.options, lang)), "answer": q.answer_index, "explanation": getattr(q.explanation, lang),
                "topic": q.area, "difficulty": q.difficulty, "tags": list(dict.fromkeys([q.skill, *q.tags])), "est_seconds": q.est_seconds,
                "level": q.level, "source": q.source.model_dump(),
            })  # fmt: skip
    return out


def export_quiz(quiz_root: Path, out_path: Path, lang: str = "both") -> QuizExportReport:
    """Ghi `out_path` (`{"description", "admin_only_fields", "items"}`, qua file tạm) từ kho quiz, nhưng chỉ khi kho nạp được và `check_quiz` sạch (`bank.quiz.check_root`).
    Có vấn đề (hoặc kho trống): KHÔNG ghi gì, XOÁ `out_path` cũ nếu có (file lỗi thời không được tới tay team) và `problems` nêu lý do. `lang`: en | vi | both (ExportError nếu khác)."""
    langs = _langs(lang)
    report = QuizExportReport(Path(out_path), lang)
    questions, report.problems = bank_quiz.check_root(quiz_root)
    report.questions = len(questions)
    if report.problems:
        report.removed = report.out_path.exists()
        report.out_path.unlink(missing_ok=True)
        return report
    items = quiz_items(questions, langs)
    text = json.dumps({"description": QUIZ_DESCRIPTION.format(langs=", ".join(langs)), "admin_only_fields": QUIZ_ADMIN_ONLY_FIELDS, "items": items}, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    _atomic_write(report.out_path, text)
    report.items, report.file_bytes, report.written = len(items), len(text.encode("utf-8")), True
    return report
