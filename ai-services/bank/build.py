"""`build`: gói kho `bank-<version>.json` (hợp đồng v2 mục 7.2) từ các bài đã kiểm định.

    build_bundle(problems_root, version, out_dir, allow_unreviewed=False, *, data_dir=None, log=None) -> Path     # out_dir/bank-<version>.json

Bài nào vào gói:
  * `report.json` có `status == "pass"`. Bài `fail` hoặc chưa có report.json bị BỎ QUA (ghi một dòng qua `log`); thư mục không có problem.json không phải bài.
  * `report.package_files` khớp các file hiện tại (gói không đổi từ lần kiểm định; problem.json không tính `approved`) và `report.tests_digest` khớp tests/manifest.json (test không đổi),
    nếu không báo cáo CŨ → lỗi nêu bài và file lệch: kết luận "pass" không còn nói về gói này nữa.
  * `approved` trong problem.json do lệnh `approve` ghi SAU kiểm định, kèm `package_digest` của nội dung đã kiểm định. Chưa có, hoặc digest không còn khớp (bài đã sửa và kiểm định lại) thì lỗi,
    trừ `allow_unreviewed` — khi đó gói có `draft: true` (nếu có bài chưa duyệt).
Lỗi của từng bài được gom lại và báo một lần (mỗi bài một dòng).

Nội dung mỗi bài: trường của hợp đồng 7.2 + `judge_build_id` (bản judge đã đo giờ; mọi bài trong một gói phải cùng bản, gói ghi lại ở cấp trên cùng) + `constraints` (vi / en: ứng viên cần thấy ràng buộc; `limits` của problem.json thì không), `languages`, `skills`, `time_limit_ms` (theo máy kiểm định, dùng công thức của `measure_time`) và `hidden.ref_code` (lời giải tham chiếu theo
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
from bank.schema import ProblemMeta, Report, TestEntry
from bank.verify.pipeline import _atomic_write, canonical_json, inputs_digest, manifest_digest, package_digest, package_files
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


def _manifest_digest_on_disk(problem_dir: Path) -> "str | None":
    """`manifest_digest` của tests/manifest.json hiện có; None nếu chưa có file; chuỗi "unreadable" nếu không đọc được (không bao giờ khớp một digest thật)."""
    path = Path(problem_dir) / "tests" / "manifest.json"
    if not path.is_file():
        return None
    try:
        return manifest_digest(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return "unreadable"


def stale_files(problem_dir: Path, report: Report) -> list[str]:
    """Tên các file của gói khác với lúc kiểm định (thêm / xoá / sửa), theo `report.package_files`, và `tests/manifest.json` nếu khác `report.tests_digest` (manifest mang hash của từng test).
    Rỗng = báo cáo còn mới. Báo cáo không ghi `package_files` thì không biết: coi là cũ; báo cáo cũ không có `tests_digest` mà gói đã có manifest cũng là cũ."""
    if report.package_files is None:
        return ["package_files (not recorded)"]
    recorded, current = report.package_files, package_files(Path(problem_dir))
    stale = [k for k in set(recorded) | set(current) if recorded.get(k) != current.get(k)]
    if report.tests_digest != _manifest_digest_on_disk(problem_dir):
        stale.append("tests/manifest.json")
    return sorted(stale)


def approval_state(meta: ProblemMeta, report: "Report | None") -> str:
    """"approved": `approved.package_digest` bằng dấu vân tay của lần kiểm định trong báo cáo VÀ báo cáo đó `pass`; "outdated": có `approved` nhưng nội dung đã khác, báo cáo không `pass`
    (kiểm định lại rồi trượt: lần duyệt không còn nói về một bài đạt), hoặc chưa có báo cáo; "none": chưa duyệt."""
    if meta.approved is None:
        return "none"
    if report is None or report.package_files is None or report.status != "pass":
        return "outdated"
    return "approved" if meta.approved.package_digest == package_digest(report.package_files, report.tests_digest) else "outdated"


_APPROVED = re.compile(r'"approved"\s*:\s*(?:null|\{[^{}]*\})')


def approve_problem(problem_dir: Path, by: "str | None", at: "str | None" = None) -> dict:
    """Ghi `approved {by, at, package_digest}` vào problem.json của một bài: chỉ khi `report.json` là `pass` và còn mới (`stale_files` rỗng). Không sửa gì khác của problem.json:
    thay `"approved": null` (hoặc mục cũ) tại chỗ, không định dạng lại phần còn lại (không có mục đó thì ghi lại cả file). Ghi qua file tạm + đổi tên. Trả mục đã ghi.
    Hash của problem.json trong `package_files` không tính `approved` nên báo cáo không cũ đi."""
    d = Path(problem_dir)
    pid = problem_label(d)
    if not isinstance(by, str) or not by.strip():
        raise BuildError(f"{pid}: approve needs --by <name> (who reviewed it)")
    report = read_report(d)
    if report is None:
        raise BuildError(f"{pid}: no report.json: run verify first")
    if report.status != "pass":
        raise BuildError(f"{pid}: report.json says {report.status}: only a problem that passed can be approved (fix it and run verify again)")
    stale = stale_files(d, report)
    if stale or report.tests_digest is None:
        raise BuildError(f"{pid}: report.json is stale: {', '.join(stale[:SHOW]) or 'tests_digest (not recorded)'} changed since the verification; run verify again before approving")
    path = d / "problem.json"
    try:
        text = path.read_text(encoding="utf-8")
        before = json.loads(text)
        ProblemMeta.model_validate(before | {"approved": None})
    except (OSError, ValueError):
        raise BuildError(f"{pid}: problem.json is not valid") from None
    approved = {"by": by.strip(), "at": at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "package_digest": package_digest(report.package_files or {}, report.tests_digest)}
    found = list(_APPROVED.finditer(text))
    if len(found) == 1:
        new = text[: found[0].start()] + '"approved": ' + json.dumps(approved, ensure_ascii=False) + text[found[0].end() :]
    else:
        new = json.dumps({**before, "approved": approved}, indent=2, ensure_ascii=False) + "\n"
    after = json.loads(new)
    if {k: v for k, v in after.items() if k != "approved"} != {k: v for k, v in before.items() if k != "approved"} or after.get("approved") != approved:
        raise BuildError(f"{pid}: could not write `approved` without changing other fields of problem.json")
    _atomic_write(path, new)
    return approved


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


def collect_tests(problem: Problem, report: Report, data_dir: Path) -> dict[str, list[dict]]:
    """Mọi test cuối của một bài đã kiểm định, `{nhóm: [{id, inputs, expected}]}` theo thứ tự nhóm rồi số thứ tự (xem docstring của module: lưu, cache `built/`, sinh lại). BuildError nếu thiếu / lệch."""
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
    judge_build_id: str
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
    state = approval_state(meta, report)
    approved = state == "approved"
    if not approved and not allow_unreviewed:
        how = f"review it and run `approve {pid} --by <name>`, or pass --allow-unreviewed for a draft bundle"
        if state == "outdated":
            raise BuildError(f"{pid}: approved but out of date (the package or its tests changed after the approval): {how}")
        raise BuildError(f"{pid}: not approved (`approved` is empty in problem.json): {how}")
    langs = _languages(report, problem, pid)
    timing = report.timing
    tests = collect_tests(problem, report, data_dir)
    refs = {}
    for lang in langs:
        ref = problem.dir / "refs" / f"ref_a.{_EXT[lang]}"
        if not ref.is_file():
            raise BuildError(f"{pid}: refs/ref_a.{_EXT[lang]} not found")
        refs[lang] = ref.read_text(encoding="utf-8")
    entry = {
        "id": pid, "version": meta.version,
        "title": meta.title.model_dump(), "statement": meta.statement.model_dump(), "constraints": meta.constraints.model_dump(),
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
        "judge_build_id": report.judge.build_id,  # bản judge đã đo `ref_time_ms` / `time_limit_ms` (M8): `calibrate` cảnh báo khi judge của máy chấm là bản khác
    }  # fmt: skip
    return _Built(entry, report.judge.version, report.judge.build_id, approved)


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
    builds = {b.problem["id"]: b.judge_build_id for b in built}
    if len(set(builds.values())) > 1:  # số đo thời gian của hai bản judge khác nhau không đặt chung một gói được: kiểm định lại bài cũ hơn
        raise BuildError("problems were verified with different judge builds: " + ", ".join(f"{i} {v}" for i, v in builds.items()))
    bundle = {
        "bank_version": version,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "judge_version": built[0].judge_version,
        "judge_build_id": built[0].judge_build_id,
        "draft": any(not b.approved for b in built),
        "problems": [b.problem for b in built],
        "quiz": [],
    }  # fmt: skip
    path = Path(out_dir) / f"bank-{version}.json"
    _atomic_write(path, json.dumps(bundle, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n")
    return path
