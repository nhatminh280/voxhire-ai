"""`build`: gói kho `bank-<version>.json` (hợp đồng v2 mục 7.2) từ các bài đã kiểm định.

    build_bundle(problems_root, version, out_dir, allow_unreviewed=False, *, data_dir=None, log=None) -> Path     # out_dir/bank-<version>.json

Bài nào vào gói:
  * `report.json` có `status == "pass"`. Bài `fail` hoặc chưa có report.json bị BỎ QUA (ghi một dòng qua `log`); thư mục không có problem.json không phải bài.
  * `report.package_files` khớp các file hiện tại (gói không đổi từ lần kiểm định; problem.json không tính `approved`), nếu không báo cáo CŨ → lỗi nêu bài và file lệch:
    kết luận "pass" không còn nói về gói này nữa.
  * `approved` có trong problem.json (người duyệt ghi sau kiểm định); chưa thì lỗi, trừ `allow_unreviewed` — khi đó gói có `draft: true` (nếu có bài chưa duyệt).
Lỗi của từng bài được gom lại và báo một lần (mỗi bài một dòng).

Nội dung mỗi bài: trường của hợp đồng 7.2 + `languages`, `skills`, `time_limit_ms` (theo máy kiểm định, dùng công thức của `measure_time`) và `hidden.ref_code` (lời giải tham chiếu theo
ngôn ngữ, cho `calibrate` chạy trên máy chấm; KHÔNG BAO GIỜ tới ứng viên: BE phải loại `hidden` cùng `tests[*].expected` của nhóm ẩn, `interviewer_notes`...). Ngôn ngữ lấy từ `languages`
CỦA BÁO CÁO (kiểm định có thể đã bỏ javascript mà không sửa problem.json), không từ problem.json. `checker.code` chỉ có khi `custom` (từ checker.py).

Test mỗi nhóm `sample|basic|edge|large`, `{id, inputs, expected}`, sắp theo số thứ tự. Nguồn của từng test (manifest `tests/manifest.json`):
  * `stored`: `tests/<nhóm>/NNN.json` trong gói bài; sha256 của file phải bằng `sha256` trong manifest.
  * không `stored`: `<data_dir>/built/<id>/tests/<nhóm>/NNN.json` nếu có và đúng `sha256`. Nếu file đó hỏng (hash lệch) thì sinh lại input — `origin == generator`: generator với seed của nhóm
    (cùng thứ tự / chỉ số như verify); có `regen {stream, index}`: phần tử `index` của luồng stress — kiểm bằng `inputs_sha256`, lấy `expected` từ file cache rồi kiểm lại `sha256` đầy đủ.
    `expected` KHÔNG sinh lại được nếu không chạy ref_a (việc của `verify`; `build` không có judge): thiếu cache thì lỗi, bảo chạy lại `verify` trên máy này.
Ghi qua file tạm + đổi tên. Cùng đầu vào cho cùng đầu ra, trừ `built_at`.
"""
import hashlib
import json
import random
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from bank import paths
from bank.package import PackageError, Problem, load_problem
from bank.schema import Report, TestEntry
from bank.verify.pipeline import _atomic_write, canonical_json, inputs_digest, package_files
from bank.verify.steps import GROUPS
from judge.types import starter_code

LANGUAGES = ("python", "javascript")
_EXT = {"python": "py", "javascript": "js"}
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_PID = re.compile(r"^p-[0-9]{4}$")
_TEST_ID = re.compile(r"^(sample|basic|edge|large)/([0-9]{3,})$")
SHOW = 5  # số mã test tối đa trong một thông điệp lỗi


class BuildError(ValueError):
    """Gói kho không dựng được (nêu mã bài, mã test / tên file; không có code hay dữ liệu test)."""


class _Issue(Exception):
    """Một test không nạp được (lý do ngắn)."""


def _sha(data: "bytes | str") -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def _read(path: Path) -> "bytes | None":
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise _Issue(f"cannot read {path.name} ({type(e).__name__})") from None


def problem_label(problem_dir: Path) -> str:
    """Mã bài trong problem.json (không kiểm schema), không đọc được thì tên thư mục: để gọi tên bài trong thông điệp."""
    try:
        pid = json.loads((Path(problem_dir) / "problem.json").read_text(encoding="utf-8")).get("id")
    except (OSError, ValueError, AttributeError):
        pid = None
    return pid if isinstance(pid, str) and _PID.fullmatch(pid) else Path(problem_dir).name


def read_report(problem_dir: Path) -> "Report | None":
    """`report.json` của gói bài; None nếu chưa có (chưa kiểm định); BuildError nếu hỏng."""
    path = Path(problem_dir) / "report.json"
    if not path.is_file():
        return None
    try:
        return Report.model_validate_json(path.read_bytes())
    except (ValidationError, OSError, ValueError):
        raise BuildError(f"{problem_label(problem_dir)}: report.json is not valid; run verify again") from None


def stale_files(problem_dir: Path, report: Report) -> list[str]:
    """Tên các file của gói khác với lúc kiểm định (thêm / xoá / sửa), theo `report.package_files`. Rỗng = báo cáo còn mới. Báo cáo không ghi `package_files` thì không biết: coi là cũ."""
    if report.package_files is None:
        return ["package_files (not recorded)"]
    recorded, current = report.package_files, package_files(Path(problem_dir))
    return sorted(k for k in set(recorded) | set(current) if recorded.get(k) != current.get(k))


# ---------------------------------------------------------------- test

class _Regen:
    """Sinh lại input của test không lưu: nhóm của generator (seed `<id>:<version>:<nhóm>`), hoặc luồng stress (seed `<id>:stress-small|large`, MỘT rng gọi liên tiếp)."""

    def __init__(self, problem: Problem, entries: list[TestEntry]):
        self.problem = problem
        self.need = {s: 1 + max(e.regen.index for e in entries if e.regen and e.regen.stream == s) for s in ("stress-small", "stress-large") if any(e.regen and e.regen.stream == s for e in entries)}
        self.groups: dict[str, list] = {}
        self.streams: dict[str, list] = {}

    def inputs(self, entry: TestEntry) -> list:
        if entry.regen is not None:
            return self._stream(entry.regen.stream, entry.regen.index)
        group, n = entry.id.split("/")
        return self._group(group, int(n))

    def _group(self, group: str, n: int) -> list:
        meta, gen = self.problem.meta, self.problem.generator
        if group not in self.groups:
            try:
                self.groups[group] = gen.generate(group, random.Random(f"{meta.id}:{meta.version}:{group}"))
            except Exception as e:
                raise _Issue(f"generator.generate({group!r}) raised {type(e).__name__}") from None
        items = self.groups[group]
        if not isinstance(items, list) or not 1 <= n <= len(items) or not isinstance(items[n - 1], dict) or not isinstance(items[n - 1].get("inputs"), list):
            raise _Issue(f"generator.generate({group!r}) has no test number {n}")
        return items[n - 1]["inputs"]

    def _stream(self, stream: str, index: int) -> list:
        if stream not in self.streams:
            make = getattr(self.problem.generator, stream.replace("-", "_"))
            rng = random.Random(f"{self.problem.meta.id}:{stream}")
            try:
                self.streams[stream] = [make(rng) for _ in range(self.need[stream])]
            except Exception as e:
                raise _Issue(f"generator.{stream.replace('-', '_')}() raised {type(e).__name__}") from None
        return self.streams[stream][index]


def _parse(data: bytes) -> "tuple[list, object]":
    try:
        body = json.loads(data)
        if not isinstance(body, dict) or set(body) != {"inputs", "expected"} or not isinstance(body["inputs"], list):
            raise ValueError
    except ValueError:
        raise _Issue("file is not a test ({inputs, expected})") from None
    return body["inputs"], body["expected"]


def _load_test(entry: TestEntry, problem_dir: Path, built_dir: Path, regen: _Regen) -> "tuple[list, object]":
    group, name = entry.id.split("/")
    if entry.stored:
        data = _read(problem_dir / "tests" / group / f"{name}.json")
        if data is None:
            raise _Issue(f"tests/{group}/{name}.json is missing")
        if _sha(data) != entry.sha256:
            raise _Issue(f"sha256 of tests/{group}/{name}.json differs from tests/manifest.json (edited file, or stale manifest)")
        return _parse(data)
    if entry.origin != "generator" and entry.regen is None:
        raise _Issue("manifest says not stored but the test cannot be regenerated")
    data = _read(built_dir / group / f"{name}.json")
    if data is None:
        raise _Issue(f"not stored in the package and no cache file built/{group}/{name}.json (it holds the expected output): run verify again on this machine")
    if _sha(data) == entry.sha256:
        return _parse(data)
    if entry.inputs_sha256 is None:
        raise _Issue("the cache file does not match sha256 and the manifest has no inputs_sha256 to check regenerated inputs: run verify again")
    inputs = regen.inputs(entry)
    if inputs_digest(inputs) != entry.inputs_sha256:
        raise _Issue("regenerated inputs differ from inputs_sha256 (generator or seed changed): run verify again")
    expected = _parse(data)[1]
    if _sha(canonical_json(inputs, expected)) != entry.sha256:
        raise _Issue("sha256 differs: the expected output in the cache file is not the verified one: run verify again")
    return inputs, expected


def _collect_tests(problem: Problem, report: Report, data_dir: Path) -> dict[str, list[dict]]:
    meta, pid = problem.meta, problem.meta.id
    path = problem.dir / "tests" / "manifest.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        entries = [TestEntry.model_validate(e) for e in raw["tests"]]
    except FileNotFoundError:
        raise BuildError(f"{pid}: tests/manifest.json not found; run verify again") from None
    except (OSError, ValueError, KeyError, TypeError, ValidationError):
        raise BuildError(f"{pid}: tests/manifest.json is not valid; run verify again") from None
    if raw.get("problem_id") != pid or raw.get("version") != meta.version:
        raise BuildError(f"{pid}: tests/manifest.json is for {raw.get('problem_id')} version {raw.get('version')}; run verify again")
    ids = [e.id for e in entries]
    bad_ids = [e.id for e in entries if not (m := _TEST_ID.match(e.id)) or m.group(1) != e.group]
    if bad_ids or len(set(ids)) != len(ids):
        raise BuildError(f"{pid}: tests/manifest.json has malformed or duplicate test ids ({', '.join((bad_ids or ids)[:SHOW])}); run verify again")
    counts = Counter(e.group for e in entries)
    want = report.tests or {}
    if {g: counts.get(g, 0) for g in GROUPS} != {g: want.get(g, 0) for g in GROUPS}:
        raise BuildError(f"{pid}: tests/manifest.json has {dict(counts)} tests per group but report.json says {want}; run verify again")

    built_dir = Path(data_dir) / "built" / pid / "tests"
    regen = _Regen(problem, entries)
    out: dict[str, list[dict]] = {g: [] for g in GROUPS}
    issues: list[str] = []
    for e in sorted(entries, key=lambda e: (GROUPS.index(e.group), int(e.id.split("/")[1]))):
        try:
            inputs, expected = _load_test(e, problem.dir, built_dir, regen)
        except _Issue as why:
            issues.append(f"{e.id} ({why})")
            continue
        out[e.group].append({"id": e.id, "inputs": inputs, "expected": expected})
    if issues:
        more = f" (+{len(issues) - SHOW} more)" if len(issues) > SHOW else ""
        raise BuildError(f"{pid}: {len(issues)} of {len(entries)} tests cannot be loaded or do not match tests/manifest.json: " + "; ".join(issues[:SHOW]) + more)
    return out


# ---------------------------------------------------------------- bài và gói

@dataclass
class _Built:
    problem: dict
    judge_version: str
    approved: bool


def _languages(report: Report, problem: Problem, pid: str) -> list[str]:
    declared = report.languages
    if not declared or "python" not in declared or not set(declared) <= set(problem.meta.languages):
        raise BuildError(f"{pid}: report.json has no usable `languages` ({declared}); run verify again")
    timing = report.timing
    langs = [lang for lang in LANGUAGES if lang in declared]
    if timing is None or any(lang not in timing.ref_time_ms or lang not in timing.time_limit_ms for lang in langs):
        raise BuildError(f"{pid}: report.json has no measured time limit for {', '.join(langs)}; run verify again")
    return langs


def _bundle_problem(child: Path, data_dir: Path, allow_unreviewed: bool, log: Callable[[str], None]) -> "_Built | None":
    report = read_report(child)
    if report is None:
        log(f"skip {problem_label(child)}: no report.json (not verified yet)")
        return None
    pid = report.problem_id or problem_label(child)
    if report.status != "pass":
        log(f"skip {pid}: status fail ({'; '.join(report.fail_reasons)[:200]})")
        return None
    stale = stale_files(child, report)
    if stale:
        shown = ", ".join(stale[:SHOW]) + (f" (+{len(stale) - SHOW} more)" if len(stale) > SHOW else "")
        raise BuildError(f"{pid}: report.json is stale: {shown} changed since the verification; run verify again")
    try:
        problem = load_problem(child)
    except PackageError as e:
        raise BuildError(f"{pid}: {e}") from None
    meta = problem.meta
    pid = meta.id
    if report.problem_id != meta.id or report.version != meta.version:
        raise BuildError(f"{pid}: report.json is for {report.problem_id} version {report.version}, not {meta.id} version {meta.version}; run verify again")
    if report.judge is None:
        raise BuildError(f"{pid}: report.json has no judge version; run verify again")
    approved = meta.approved is not None
    if not approved and not allow_unreviewed:
        raise BuildError(f"{pid}: not approved (`approved` is empty in problem.json): review it and set `approved`, or pass --allow-unreviewed for a draft bundle")
    langs = _languages(report, problem, pid)
    timing = report.timing
    tests = _collect_tests(problem, report, data_dir)
    refs = {}
    for lang in langs:
        ref = problem.dir / "refs" / f"ref_a.{_EXT[lang]}"
        if not ref.is_file():
            raise BuildError(f"{pid}: refs/ref_a.{_EXT[lang]} not found")
        refs[lang] = ref.read_text(encoding="utf-8")
    entry = {
        "id": pid, "version": meta.version,
        "title": meta.title.model_dump(), "statement": meta.statement.model_dump(),
        "level": meta.level, "difficulty": meta.difficulty, "topics": list(meta.topics), "skills": list(meta.skills),
        "languages": langs,
        "signature": meta.signature.model_dump(mode="json"),
        "starter_code": {lang: starter_code(meta.signature, lang) for lang in langs},
        "examples": [ex.model_dump(mode="json") for ex in meta.examples],
        "tests": tests,
        "checker": problem.checker_spec().model_dump(mode="json", exclude_none=True),
        "ref_time_ms": {lang: timing.ref_time_ms[lang] for lang in langs},
        "time_limit_ms": {lang: timing.time_limit_ms[lang] for lang in langs},
        "memory_mb": meta.memory_mb,
        "interviewer_notes": meta.interviewer_notes.model_dump(),
        "source": meta.source.model_dump(),
        "hidden": {"ref_code": refs},
    }  # fmt: skip
    return _Built(entry, report.judge.version, approved)


def build_bundle(
    problems_root: Path, version: str, out_dir: Path, allow_unreviewed: bool = False, *, data_dir: "Path | None" = None, log: "Callable[[str], None] | None" = None
) -> Path:  # fmt: skip
    """Dựng `out_dir/bank-<version>.json` (xem docstring của module). `data_dir`: nơi có `built/` (mặc định `paths.data_dir()`). `log(dòng)`: bài bị bỏ qua và lý do."""
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise BuildError(f"invalid bank version {version!r}: letters, digits, '.', '_' and '-' only (at most 64, not starting with a symbol)")
    root = Path(problems_root)
    if not root.is_dir():
        raise BuildError(f"problems root not found: {root}")
    data = Path(data_dir) if data_dir is not None else paths.data_dir()
    log = log or (lambda _msg: None)
    built: list[_Built] = []
    errors: list[str] = []
    for child in sorted(root.iterdir()):
        if not (child / "problem.json").is_file():
            continue
        try:
            item = _bundle_problem(child, data, allow_unreviewed, log)
        except BuildError as e:
            errors.append(str(e))
            continue
        if item is not None:
            built.append(item)
    if errors:
        raise BuildError("\n".join(errors))
    if not built:
        raise BuildError(f"no problem with status pass in {root} (verify the problems first)")
    built.sort(key=lambda b: b.problem["id"])
    ids = [b.problem["id"] for b in built]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise BuildError(f"two packages have the same problem id: {', '.join(dup)}")
    judge_versions = {b.problem["id"]: b.judge_version for b in built}
    if len(set(judge_versions.values())) > 1:
        raise BuildError("problems were verified with different judge versions: " + ", ".join(f"{i} {v}" for i, v in judge_versions.items()))
    bundle = {
        "bank_version": version,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "judge_version": built[0].judge_version,
        "draft": any(not b.approved for b in built),
        "problems": [b.problem for b in built],
        "quiz": [],
    }  # fmt: skip
    path = Path(out_dir) / f"bank-{version}.json"
    _atomic_write(path, json.dumps(bundle, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n")
    return path
