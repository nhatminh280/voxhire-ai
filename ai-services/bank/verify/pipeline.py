"""Dây chuyền kiểm định MỘT bài, từ đầu tới cuối: `verify(problem_dir, judge, data_dir, config)` → `Report` (đồng thời ghi file).

Thứ tự: bước 1 (chuyển đề) → cổng kho lời giải đúng → bước 3 (sinh test) → cổng sức chứa của judge → đo giờ → bước 2/4 (so chéo + stress) → bước 5 (kill rate,
thêm test có mục tiêu) → cổng sức chứa lần cuối (bộ test đầy đủ) → bước 6 (không loại nhầm) → fairness (đường chấm thi). Bước đầu tiên `StepFailed` (kết luận về BÀI) dừng
dây chuyền: `status: fail` + lý do, và vẫn ghi mọi thứ đã biết (các khối đã tính, test đã sinh).
Lỗi của MÔI TRƯỜNG (`EnvFailure`: gói / dữ liệu nguồn không nạp được, judge không tới được ở `/version` hoặc giữa chừng) thì `verify` ném nó ra ngoài và KHÔNG ghi gì: không
report.json, không xoá test đã commit. Mọi file ghi qua file tạm + đổi tên (hỏng giữa chừng thì file cũ còn nguyên).

File ghi ra (mọi thứ chỉ gồm số đếm, mã bài, mã lời giải, mã test; không có code hay input):
  <problem_dir>/report.json                  status, fail_reasons, `languages` (ngôn ngữ còn mở: `build` dùng) + `languages_dropped`, judge {version, build_id}, dataset,
                                             verified_at, số lần gọi judge, giây theo bước, sha256 mọi file của gói (`package_files`), sha256 của manifest test (`tests_digest`: ghim mọi test) và mọi khối của bước
  <problem_dir>/tests/manifest.json          {"problem_id", "version", "tests": [TestEntry]}: mã, nhóm, sha256, inputs_sha256, bytes, covers, origin, stored của MỌI test cuối cùng
  <problem_dir>/tests/<nhóm>/NNN.json        test `stored`: commit vào repo. Sinh lại được (origin generator, hoặc có `regen` từ luồng stress) thì chỉ lưu khi bytes <= stored_max_bytes;
                                             còn lại (ví dụ của đề, test có mục tiêu sinh từ ca gốc) LUÔN lưu
  <data_dir>/built/<id>/tests/<nhóm>/NNN.json  MỌI test (cho `build`)
Nội dung mỗi file test là JSON chuẩn tắc của {"inputs", "expected"} (sort_keys, dấu phân cách gọn, UTF-8, không xuống dòng cuối) nên sha256 của file == `sha256` trong manifest.
File test cũ của lần chạy trước (không còn trong bộ test mới) bị xoá.
"""
import hashlib
import json
import os
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from bank.package import PackageError
from bank.schema import DatasetInfo, JudgeInfo, Report, StepTiming, TestEntry
from bank.verify import steps
from bank.verify.steps import GROUPS, EnvFailure, StepFailed, Test, VerifyConfig
from judge.client import JudgeError

STORED_NOTE = "stored: nội dung nằm trong tests/<nhóm>/NNN.json (commit); không thì `build` sinh lại (generator, hoặc `regen`: input thứ `index` của luồng stress) và so sha256"


def canonical_json(inputs: object, expected: object) -> str:
    """JSON chuẩn tắc của một test: dùng cho sha256, cho `bytes`, và là nội dung file test."""
    return json.dumps({"inputs": inputs, "expected": expected}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest_of(inputs: object, expected: object) -> "tuple[str, int]":
    """(sha256 hex, số byte) của JSON chuẩn tắc của một test."""
    data = canonical_json(inputs, expected).encode("utf-8")
    return hashlib.sha256(data).hexdigest(), len(data)


def manifest_digest(manifest: object) -> str:
    """sha256 hex của JSON chuẩn tắc của tests/manifest.json (khoá sắp xếp, gọn, không phụ thuộc định dạng file). `report.tests_digest`: manifest mang sha256 của từng test nên ghim nó là ghim mọi test."""
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def package_digest(files: "dict[str, str]", tests_digest: "str | None") -> str:
    """Dấu vân tay của MỘT lần kiểm định: các file của gói (`report.package_files`) và manifest test (`report.tests_digest`). `Approved.package_digest` ghi giá trị này lúc duyệt."""
    return hashlib.sha256(json.dumps({"package_files": files, "tests_digest": tests_digest}, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def inputs_digest(inputs: object) -> str:
    """sha256 hex của JSON chuẩn tắc của RIÊNG `inputs` (`TestEntry.inputs_sha256`): `build` kiểm input sinh lại bằng generator / luồng stress, không cần `expected`."""
    return hashlib.sha256(json.dumps(inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


class _CountingJudge:
    """Bọc judge để đếm số lần gọi (gồm cả lần thử lại và lần lỗi) theo đường /run và /run_stdin."""

    def __init__(self, inner):
        self.inner = inner
        self.run_calls = 0
        self.stdin_calls = 0

    @property
    def total(self) -> int:
        return self.run_calls + self.stdin_calls

    def run(self, req: dict) -> dict:
        self.run_calls += 1
        return self.inner.run(req)

    def run_stdin(self, req: dict) -> dict:
        self.stdin_calls += 1
        return self.inner.run_stdin(req)


def _atomic_write(path: Path, text: str) -> None:
    """Ghi qua file tạm cùng thư mục rồi `os.replace`: hỏng giữa chừng thì file cũ còn nguyên và không sót file tạm."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        umask = os.umask(0)  # mkstemp tạo 0600; file cuối phải có quyền như file tạo bình thường (bank-<v>.json đưa sang tài khoản khác, ví dụ BE)
        os.umask(umask)
        os.fchmod(fd, 0o666 & ~umask)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _entry(t: Test, config: VerifyConfig) -> TestEntry:
    sha, nbytes = digest_of(t["inputs"], t["expected"])
    regenerable = t["origin"] == "generator" or t.get("regen") is not None  # build sinh lại được (generator / luồng stress) thì chỉ lưu khi nhỏ
    return TestEntry(
        id=t["id"], group=t["group"], sha256=sha, inputs_sha256=inputs_digest(t["inputs"]), bytes=nbytes, covers=t["covers"], origin=t["origin"], regen=t.get("regen"),
        stored=not regenerable or nbytes <= config.stored_max_bytes,
    )  # fmt: skip


PACKAGE_FILES = ("problem.json", "adapter.py", "checker.py", "source.lock.json")
PACKAGE_DIRS = ("refs", "gen", "wrong", "extra_correct", "variant")


def _problem_json_digest(raw: bytes) -> str:
    """sha256 của problem.json KHÔNG tính `approved`: người duyệt ghi `approved` sau khi kiểm định (và `build` đòi nó), việc đó không được làm báo cáo cũ đi.
    Mọi trường khác (kể cả `step6_exclusions`) đổi thì hash đổi. Hash trên JSON chuẩn tắc (khoá sắp xếp), không phụ thuộc định dạng; không đọc được thì băm nguyên byte."""
    try:
        data = json.loads(raw)
    except ValueError:
        return hashlib.sha256(raw).hexdigest()
    if isinstance(data, dict):
        data.pop("approved", None)
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def package_files(problem_dir: Path) -> dict[str, str]:
    """sha256 của mọi file của gói đã kiểm định (không gồm tests/ và report.json là đầu ra). problem.json: hash không tính `approved` (xem `_problem_json_digest`)."""
    out: dict[str, str] = {}
    for name in PACKAGE_FILES:
        path = problem_dir / name
        if path.is_file():
            out[name] = _problem_json_digest(path.read_bytes()) if name == "problem.json" else hashlib.sha256(path.read_bytes()).hexdigest()
    for d in PACKAGE_DIRS:
        for path in sorted((problem_dir / d).rglob("*")) if (problem_dir / d).is_dir() else []:
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                out[path.relative_to(problem_dir).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _write_tests(problem_dir: Path, data_dir: Path, problem_id: str, tests: "list[Test] | None", version: int, config: VerifyConfig) -> "str | None":
    """Xoá file test cũ rồi ghi manifest + test `stored` vào gói bài và MỌI test vào <data_dir>/built/<id>/tests/. `tests=None`: chỉ xoá (không có test nào đáng tin).
    Trả `manifest_digest` của manifest vừa ghi (None nếu không ghi manifest)."""
    tests_dir = problem_dir / "tests"
    for group in GROUPS:
        d = tests_dir / group
        if d.is_dir():
            for f in d.glob("*.json"):
                f.unlink()
            try:
                d.rmdir()
            except OSError:
                pass  # còn file lạ trong thư mục: để nguyên
    (tests_dir / "manifest.json").unlink(missing_ok=True)
    built = Path(data_dir) / "built" / problem_id / "tests"
    shutil.rmtree(built, ignore_errors=True)
    if tests is None:
        return None
    entries = []
    for t in tests:
        entry = _entry(t, config)
        entries.append(entry)
        group, name = t["id"].split("/", 1)
        text = canonical_json(t["inputs"], t["expected"])
        targets = [built / group / f"{name}.json"] + ([tests_dir / group / f"{name}.json"] if entry.stored else [])
        for path in targets:
            _atomic_write(path, text)
    manifest = {"problem_id": problem_id, "version": version, "stored": STORED_NOTE, "tests": [e.model_dump(mode="json") for e in entries]}
    _atomic_write(tests_dir / "manifest.json", json.dumps(manifest, indent=1, ensure_ascii=False) + "\n")
    return manifest_digest(manifest)


def verify(problem_dir: Path, judge, data_dir: Path, config: "VerifyConfig | None" = None) -> Report:
    """Kiểm định một bài và ghi `report.json` / `tests/` (xem docstring của module). `judge`: `JudgeClient` hoặc bản giả có `run`, `run_stdin` (và `version` nếu có)."""
    config = config or VerifyConfig()
    problem_dir, data_dir = Path(problem_dir), Path(data_dir)
    started = time.monotonic()
    counting = _CountingJudge(judge)
    blocks: dict[str, object] = {}
    timings: dict[str, StepTiming] = {}
    reasons: list[str] = []
    state: dict = {"ctx": None, "tests": None, "step": ""}
    judge_info: "JudgeInfo | None" = None

    def step(name: str, key: "str | None", fn):
        state["step"] = name
        t0, c0 = time.monotonic(), counting.total
        try:
            result = fn()
        except StepFailed as e:
            if key and e.partial is not None:
                blocks[key] = e.partial
            raise
        finally:
            timings[name] = StepTiming(seconds=round(time.monotonic() - t0, 3), judge_calls=counting.total - c0)
        return result

    try:
        # môi trường trước: lỗi ở đây KHÔNG phải kết luận về bài → EnvFailure ném ra ngoài, không ghi gì
        version = getattr(judge, "version", None)
        if version is not None:
            try:
                info = version()
            except JudgeError as e:
                raise EnvFailure(f"GET /version failed (HTTP {e.status or 'no answer'})") from None
            judge_info = JudgeInfo(version=str(info.get("judge_version", "unknown")), build_id=str(info.get("build_id", "unknown")))
        else:
            judge_info = JudgeInfo(version="unknown", build_id="unknown")
        try:
            ctx = step("load", None, lambda: steps.load_context(problem_dir, counting, data_dir, config))
        except EnvFailure:
            raise
        except PackageError as e:
            raise EnvFailure(f"package: {e}") from None
        except StepFailed as e:  # thiếu lock / work dir, lệch sha256 của dữ liệu nguồn: môi trường dữ liệu, không phải lỗi của bài
            raise EnvFailure(e.reason) from None
        state["ctx"] = ctx
        files = package_files(problem_dir)
        step("exclusions", None, lambda: steps.check_step6_exclusions(ctx))  # m5a: `step6_exclusions` sai tên → hỏng nhanh, trước các bước tốn kém
        step1 = blocks["step1"] = step("step1", "step1", lambda: steps.step1_convert(ctx))
        step("corpus", None, lambda: steps.gate_corpus(ctx, step1))
        tests, blocks["step3"] = step("step3", "step3", lambda: steps.step3_generate(ctx))
        state["tests"] = tests  # step 5 thêm test có mục tiêu vào chính danh sách này
        blocks["capacity"] = step("capacity", "capacity", lambda: steps.capacity_check(ctx, tests))
        blocks["timing"] = step("timing", "timing", lambda: steps.measure_time(ctx, tests))
        blocks["stress"] = step("step24", "stress", lambda: steps.step24_cross_check(ctx, tests))
        if config.measure_kill:
            _, blocks["kill"] = step("step5", "kill", lambda: steps.step5_kill(ctx, tests))
        else:
            blocks["slow_check"] = step("step5", "slow_check", lambda: steps.step5_slow_only(ctx, tests))
        blocks["capacity"] = step("capacity_final", "capacity", lambda: steps.capacity_check(ctx, tests))
        blocks["false_reject"] = step("step6", "false_reject", lambda: steps.step6_false_reject(ctx, tests))
        blocks["fairness"] = step("fairness", "fairness", lambda: steps.fn_fairness(ctx, tests))
    except EnvFailure:
        raise
    except StepFailed as e:
        reasons.append(f"{state['step']}: {e.reason}")

    ctx = state["ctx"]
    tests = state["tests"]
    counts = {g: sum(1 for t in tests if t["group"] == g) for g in GROUPS} if tests else None
    report = Report(
        status="fail" if reasons else "pass", fail_reasons=reasons, problem_id=ctx.problem.meta.id, version=ctx.problem.meta.version,
        languages=ctx.open_languages, languages_dropped=dict(ctx.languages_dropped) or None, judge=judge_info, package_files=files,
        dataset=DatasetInfo(name=ctx.lock.dataset, revision=ctx.lock.revision, license=ctx.lock.license, split=ctx.lock.split, file_sha256=ctx.lock.file_sha256),
        verified_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        judge_calls={"run": counting.run_calls, "run_stdin": counting.stdin_calls, "total": counting.total},
        steps=timings, wall_seconds=round(time.monotonic() - started, 3), tests=counts,
        targeted=sum(1 for t in tests if t["origin"] == "targeted") if tests else None,
        **blocks,
    )  # fmt: skip
    report.tests_digest = _write_tests(problem_dir, data_dir, report.problem_id, tests, report.version, config)  # chỉ tới đây khi gói đã nạp được: kết luận về bài (pass hoặc fail) mới được ghi
    _atomic_write(problem_dir / "report.json", json.dumps(report.model_dump(mode="json", exclude_none=True), indent=1, ensure_ascii=False) + "\n")
    return report
