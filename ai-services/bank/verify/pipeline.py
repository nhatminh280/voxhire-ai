"""Dây chuyền kiểm định MỘT bài, từ đầu tới cuối: `verify(problem_dir, judge, data_dir, config)` → `Report` (đồng thời ghi file).

Thứ tự: bước 1 (chuyển đề) → cổng kho lời giải đúng → bước 3 (sinh test) → cổng sức chứa của judge → đo giờ → bước 2/4 (so chéo + stress) → bước 5 (kill rate,
thêm test có mục tiêu) → cổng sức chứa lần cuối (bộ test đầy đủ) → bước 6 (không loại nhầm) → fairness (đường chấm thi). Bước đầu tiên `StepFailed` dừng dây chuyền:
`status: fail` + lý do, và vẫn ghi mọi thứ đã biết (các khối đã tính, test đã sinh).

File ghi ra (mọi thứ chỉ gồm số đếm, mã bài, mã lời giải, mã test; không có code hay input):
  <problem_dir>/report.json                  status, fail_reasons, `languages` (ngôn ngữ còn mở: `build` dùng), judge {version, build_id}, dataset, verified_at, số lần gọi
                                             judge, giây theo bước và mọi khối của bước
  <problem_dir>/tests/manifest.json          {"problem_id", "version", "tests": [TestEntry]}: mã, nhóm, sha256, bytes, covers, origin, stored của MỌI test cuối cùng
  <problem_dir>/tests/<nhóm>/NNN.json        test `stored` (origin != generator HOẶC bytes <= stored_max_bytes): commit vào repo
  <data_dir>/built/<id>/tests/<nhóm>/NNN.json  MỌI test (cho `build`)
Nội dung mỗi file test là JSON chuẩn tắc của {"inputs", "expected"} (sort_keys, dấu phân cách gọn, UTF-8, không xuống dòng cuối) nên sha256 của file == `sha256` trong manifest.
File test cũ của lần chạy trước (không còn trong bộ test mới) bị xoá.
"""
import hashlib
import json
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

from bank.package import PackageError
from bank.schema import DatasetInfo, JudgeInfo, Report, StepTiming, TestEntry
from bank.verify import steps
from bank.verify.steps import GROUPS, StepFailed, Test, VerifyConfig
from judge.client import JudgeError

STORED_NOTE = "stored: nội dung nằm trong tests/<nhóm>/NNN.json (commit); không thì `build` sinh lại bằng generator và so sha256"


def canonical_json(inputs: object, expected: object) -> str:
    """JSON chuẩn tắc của một test: dùng cho sha256, cho `bytes`, và là nội dung file test."""
    return json.dumps({"inputs": inputs, "expected": expected}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest_of(inputs: object, expected: object) -> "tuple[str, int]":
    """(sha256 hex, số byte) của JSON chuẩn tắc của một test."""
    data = canonical_json(inputs, expected).encode("utf-8")
    return hashlib.sha256(data).hexdigest(), len(data)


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


def _entry(t: Test, config: VerifyConfig) -> TestEntry:
    sha, nbytes = digest_of(t["inputs"], t["expected"])
    return TestEntry(id=t["id"], group=t["group"], sha256=sha, bytes=nbytes, covers=t["covers"], origin=t["origin"], stored=t["origin"] != "generator" or nbytes <= config.stored_max_bytes)


def _write_tests(problem_dir: Path, data_dir: Path, problem_id: "str | None", tests: "list[Test] | None", version: "int | None", config: VerifyConfig) -> None:
    """Xoá file test cũ rồi ghi manifest + test `stored` vào gói bài và MỌI test vào <data_dir>/built/<id>/tests/. `tests=None`: chỉ xoá (không có test nào đáng tin)."""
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
    built = Path(data_dir) / "built" / problem_id / "tests" if problem_id else None
    if built is not None:
        shutil.rmtree(built, ignore_errors=True)
    if tests is None or problem_id is None:
        return
    entries = []
    for t in tests:
        entry = _entry(t, config)
        entries.append(entry)
        group, name = t["id"].split("/", 1)
        text = canonical_json(t["inputs"], t["expected"])
        targets = [built / group / f"{name}.json"] + ([tests_dir / group / f"{name}.json"] if entry.stored else [])
        for path in targets:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    tests_dir.mkdir(parents=True, exist_ok=True)
    manifest = {"problem_id": problem_id, "version": version, "stored": STORED_NOTE, "tests": [e.model_dump(mode="json") for e in entries]}
    (tests_dir / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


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
        state["step"] = "judge"
        version = getattr(judge, "version", None)
        if version is not None:
            try:
                info = version()
            except JudgeError as e:
                raise StepFailed(f"GET /version failed (HTTP {e.status or 'no answer'})") from None
            judge_info = JudgeInfo(version=str(info.get("judge_version", "unknown")), build_id=str(info.get("build_id", "unknown")))
        else:
            judge_info = JudgeInfo(version="unknown", build_id="unknown")
        try:
            ctx = step("load", None, lambda: steps.load_context(problem_dir, counting, data_dir, config))
        except PackageError as e:
            raise StepFailed(f"package: {e}") from None
        state["ctx"] = ctx
        step1 = blocks["step1"] = step("step1", "step1", lambda: steps.step1_convert(ctx))
        step("corpus", None, lambda: steps.gate_corpus(ctx, step1))
        tests, blocks["step3"] = step("step3", "step3", lambda: steps.step3_generate(ctx))
        state["tests"] = tests  # step 5 thêm test có mục tiêu vào chính danh sách này
        blocks["capacity"] = step("capacity", "capacity", lambda: steps.capacity_check(ctx, tests))
        blocks["timing"] = step("timing", "timing", lambda: steps.measure_time(ctx, tests))
        blocks["stress"] = step("step24", "stress", lambda: steps.step24_cross_check(ctx, tests))
        _, blocks["kill"] = step("step5", "kill", lambda: steps.step5_kill(ctx, tests))
        blocks["capacity"] = step("capacity_final", "capacity", lambda: steps.capacity_check(ctx, tests))
        blocks["false_reject"] = step("step6", "false_reject", lambda: steps.step6_false_reject(ctx, tests))
        blocks["fairness"] = step("fairness", "fairness", lambda: steps.fn_fairness(ctx, tests))
    except StepFailed as e:
        reasons.append(f"{state['step']}: {e.reason}")

    ctx = state["ctx"]
    tests = state["tests"]
    counts = {g: sum(1 for t in tests if t["group"] == g) for g in GROUPS} if tests else None
    report = Report(
        status="fail" if reasons else "pass", fail_reasons=reasons,
        problem_id=ctx.problem.meta.id if ctx else None, version=ctx.problem.meta.version if ctx else None,
        languages=ctx.open_languages if ctx else None, judge=judge_info,
        dataset=DatasetInfo(name=ctx.lock.dataset, revision=ctx.lock.revision, license=ctx.lock.license, split=ctx.lock.split, file_sha256=ctx.lock.file_sha256) if ctx else None,
        verified_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        judge_calls={"run": counting.run_calls, "run_stdin": counting.stdin_calls, "total": counting.total},
        steps=timings, wall_seconds=round(time.monotonic() - started, 3), tests=counts,
        targeted=sum(1 for t in tests if t["origin"] == "targeted") if tests else None,
        **blocks,
    )  # fmt: skip
    if problem_dir.is_dir():
        _write_tests(problem_dir, data_dir, report.problem_id, tests, report.version, config)
        (problem_dir / "report.json").write_text(json.dumps(report.model_dump(mode="json", exclude_none=True), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return report
