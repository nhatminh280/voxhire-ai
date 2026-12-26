# Judge + dây chuyền kiểm định kho đề — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Một judge chạy code cô lập (không cần container privileged) và một dây chuyền kiểm định chạy bằng script (bước 1–6 của spec) để
biến một bài CodeContests thành một gói bài có bộ test mạnh, đo được kill rate / tỉ lệ loại nhầm so với test gốc, đóng gói được cho backend.

**Architecture:** Judge = một image, hai container: `judge-runner` (không mạng, chạy code qua `jail` — một chương trình C nhỏ đặt rlimit +
seccomp rồi `execve`) và `judge-api` (FastAPI, kiểm khoá, kiểu dữ liệu, checker, lọc `reveal`, tính điểm), nói chuyện qua unix socket trên
volume chung. Dây chuyền `bank/` là script Python gọi judge qua HTTP; phần LLM (adapter, generator, validator, brute, lời giải sai, đề biến
thể) là file Claude viết vào gói bài, script không bao giờ để LLM quyết bài đạt.

**Tech Stack:** Python 3.12, Pydantic v2, FastAPI + uvicorn, httpx, pyarrow (chỉ dây chuyền), C + libseccomp (jail), Node 22, g++ (C++17),
OpenJDK 17, Docker Compose (overlay riêng), pytest.

**Phạm vi:** judge + dây chuyền cho bài code (mốc 1: 30 bài). Kho quiz (spec mục 8, 150 câu) là plan sau.

**Spec:** `ai-services/__document__/kho-de-kiem-dinh/spec.md` — **mục 12b và 12c thay thế các mục trước khi mâu thuẫn**. Hợp đồng:
`docs/orchestrator/hop-dong-api-v2.md` mục 7 (judge + gói kho).

## Global Constraints

- Thư mục của phiên này: `ai-services/judge/`, `ai-services/bank/`, `ai-services/test/judge/`, `ai-services/test/bank/`,
  `ai-services/__document__/kho-de-kiem-dinh/`, `.superpowers/sdd/kho-de/`. Không sửa `app/`, `docker-compose.yml`, `configs/`, `backend/`,
  `frontend/`, `pytest.ini`, `docs/orchestrator/hop-dong-api-v2.md` (lệch hợp đồng → ghi vào mục "Ghi chú cho phiên chính" cuối plan).
- `judge/` tự đứng một mình (build context `ai-services/judge`), **không import từ `app/`**. `bank/` được import `judge.types`,
  `judge.checker`, `judge.client`; không import `app/`.
- API judge khớp hợp đồng mục 7.1: `POST /run` (chỉ `python` | `javascript`), `GET /health`, `GET /version`, header `X-Service-Key`,
  `status` ∈ `ok|wrong|timeout|runtime_error|memory|ran`, `expected` không bắt buộc, `checker.type` ∈ `exact|float|unordered|custom`
  (`custom` kèm `checker.code`), chỉ nhóm trong `reveal` có `got`/`expected`, `score` 0–100 hoặc `null` khi không có nhóm ẩn.
- Trọng số điểm: `sample` 0, `basic` 40, `edge` 35, `large` 25. Nhóm tối thiểu: `sample` 2, `basic` 5, `edge` 8, `large` 3.
- Ngưỡng kiểm định: stress ≥ **2 000** input nhỏ; ≥ **10** lời giải sai (≥ 1 đúng-nhưng-chậm); kill rate ≥ **95 %**; tối đa **3** vòng sinh
  thêm test; ≥ **5** lời giải đúng chạy được; ≥ **99 %** lời giải đúng phải đạt. Giới hạn thời gian = `max(1000, ceil(3 × ref_ms))`.
- Chế độ `stdin` (Python 3, C++17, Java 17) **chỉ cho kiểm định**: endpoint `POST /run_stdin` chỉ bật khi `JUDGE_STDIN=1` (overlay
  pipeline). Python 2 bị bỏ qua lúc trích.
- Dữ liệu nguồn không tin cậy: tải vào `BANK_DATA_DIR` (mặc định `~/datasets/voxhire-kho-de/`, ngoài repo), không commit; code trong dữ
  liệu chỉ chạy trong judge; CLI dây chuyền chạy bằng `.venv/bin/python -I bank/cli.py ...` (cwd = `ai-services/`).
- CodeContests ghim revision `802411c3010cb00d1b05bad57ca77365a3c699d6` (license `cc-by-4.0`); kiểm sha256 file tải về.
- Log và báo cáo chỉ số đếm, mã bài, mã lời giải; không in code / input lớn; không in / source `.env`, không in `JUDGE_KEY`.
- Pytest trên host: `(ulimit -v 4000000; timeout 600 .venv/bin/python -m pytest <đường dẫn> -q)` trong `ai-services/`. Test cần docker có
  marker `judge_docker`, tự skip khi không có `JUDGE_URL`.
- Docker: chỉ project compose riêng `voxhire-judge` (`judge/compose.judge.yml`), cổng chỉ `127.0.0.1`. Không đụng stack của team.
- Git: `git status` trước commit, chỉ `git add` file của task; không `add -A` / `stash` / `checkout --` / `reset`. Commit
  `git -c user.name="<author-name>" -c user.email=<author-email> commit`, dòng cuối
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; sau commit `codegraph sync ~/Desktop/VoxHire`. Không push.
- Model: Sonnet viết code mọi task; **Opus review** Task 2, 3, 4 (cô lập), Task 1 và 7 (chấm điểm / ngưỡng), và review cuối nhánh.
  Một subagent một lúc. Ledger: `.superpowers/sdd/kho-de/progress.md`.

## Review Focus

1. **Kiểu trả về lạ** (Python trả `tuple`, `True` cho `int`, `3.0` cho `int`, `NaN`, `set`) → `tuple` đổi thành list; `bool` ≠ `int`;
   số thực cho `int` → `wrong`; `NaN`/`set` → `wrong` kèm lý do. → Task 1 `test_check_value_strict_types`, Task 2
   `test_harness_return_conversions`.
2. **Ứng viên in rác ra stdout hoặc ghi kết quả giả vào fd 3** → chỉ được coi là đáp án của chính họ; không bao giờ `ok` nếu sai giá trị;
   stdout lớn bị cắt, judge vẫn sống. → Task 2 `test_fake_result_fd3_is_only_an_answer`, `test_stdout_flood_capped`.
3. **Runner sập / chưa lên khi BE gọi** → API trả `503` trong ≤ 5 s (không treo) để BE gửi `judge_error`. → Task 4
   `test_runner_down_returns_503_fast`.
4. **Hai lần chấm cùng lúc** → lần sau không thấy file của lần trước, không giết được tiến trình lần kia. → Task 3
   `test_jobs_do_not_see_each_other`.
5. **Bài nhiều đáp án đúng chấm một đáp án** → dây chuyền phát hiện (lời giải đúng khác `ref_a` bị loại) và bài không đạt. → Task 7
   `test_strict_checker_on_multi_answer_problem_fails_step6`.

## File Structure

```
ai-services/judge/                      # service judge (image voxhire-judge, build context = thư mục này)
  __init__.py                           # JUDGE_VERSION = "1.0.0"
  types.py                              # Signature, parse_type, check_value, coerce, js_safe, starter_code
  checker.py                            # CheckerSpec, compare, run_custom_local
  scoring.py                            # WEIGHTS, group_counts, score
  client.py                             # JudgeClient (dây chuyền + ví dụ cho BE), load_key
  jail/jail.c                           # rlimit + seccomp + execve
  harness/py_function.py  js_function.js  py_checker.py
  runner/limits.py  execute.py  languages.py  protocol.py  server.py
  api/models.py  service.py  app.py
  Dockerfile                            # target runtime (python+node) và pipeline (+g++, jdk, pytest)
  compose.judge.yml  compose.pipeline.yml
  scripts/new-key.sh  build.sh  up.sh  test-sandbox.sh
  tests_sandbox/                        # pytest chạy TRONG container runner (Task 2–3)
  README.md  .gitignore                 # .env.judge
ai-services/bank/
  cli.py                                # python -I bank/cli.py fetch|candidates|extract|verify|build|calibrate|report
  paths.py  schema.py  package.py
  sources/codecontests.py
  verify/runs.py  steps.py  pipeline.py
  build.py  calibrate.py  report_md.py
  requirements.txt                      # pyarrow (cài vào ai-services/.venv)
  problems/<id>/...                     # gói bài (mục "Gói bài" dưới)
  dist/  .gitignore                     # dist/ không commit
  BAO-CAO.md                            # sinh bởi `report`
ai-services/test/judge/  test/bank/     # test host (conftest đăng ký marker judge_docker)
```

**Gói bài `bank/problems/<id>/`** (id `p-0001`…): `problem.json`, `adapter.py`, `refs/ref_a.py`, `refs/ref_a.js`, `refs/brute.py`,
`gen/generator.py`, `gen/validator.py`, `checker.py` (chỉ khi `custom`), `wrong/*.py|*.js`, `extra_correct/*.py` (chỉ khi nguồn thiếu),
`variant/solution_check.py`, `source.lock.json`, `tests/manifest.json`, `tests/<nhóm>/NNN.json`, `report.json`.
*(Claude chọn)* Lời giải người viết từ nguồn (`ref_b`, kho lời giải đúng / sai) **không commit**: `source.lock.json` ghi chỉ số + sha256,
dây chuyền lấy lại từ `BANK_DATA_DIR`. Test lớn (> 64 KB, do generator sinh) không commit: `manifest.json` giữ sha256, `build` sinh lại và
so hash; test có nguồn gốc khác generator (ví dụ test có mục tiêu) luôn commit.

## Interfaces dùng chung

```python
# judge/types.py — kiểu cho phép: int, float, bool, string, list[T], list[list[T]] (T vô hướng); sâu hơn → ValueError
def parse_type(text: str) -> "TypeNode": ...
def check_value(t: "TypeNode", v: object) -> bool      # bool không phải int; int nhận cho float; str cho string
def coerce(t: "TypeNode", v: object) -> object         # int → float ở vị trí float
def js_safe(v: object) -> bool                         # mọi int trong ±(2**53 − 1)
class Param(BaseModel): name: str  # ^[a-z_][a-z0-9_]{0,31}$ ; type: str
class Signature(BaseModel): name: str = "solution"; params: list[Param]  # 1..8 ; returns: str
def starter_code(sig: Signature, language: Literal["python", "javascript"]) -> str

# judge/checker.py
class CheckerSpec(BaseModel): type: Literal["exact", "float", "unordered", "custom"]; code: str | None = None
                              rel_tol: float = 1e-6; abs_tol: float = 1e-6     # custom bắt buộc code
def compare(spec: CheckerSpec, expected: object, got: object) -> bool        # custom → ValueError (đi đường run_custom_local / job check)
def run_custom_local(code: str, cases: list[tuple[list, object, object]]) -> list[bool]   # check(inputs, expected, got); lỗi → False

# judge/scoring.py
WEIGHTS = {"basic": 40, "edge": 35, "large": 25}
def group_counts(results: list[dict]) -> dict[str, dict]   # {"g": {"passed": n, "total": m}}, bỏ test status "ran"
def score(groups: dict[str, dict]) -> int | None

# judge/runner/protocol.py — khung: 4 byte độ dài big-endian + JSON UTF-8, một job mỗi kết nối
Job = {"mode": "function" | "stdin" | "check", "language": "python" | "javascript" | "python3" | "cpp17" | "java17",
       "code": str, "function_name": str | None, "tests": [{"id": str, "stdin": str}], "time_limit_ms": int, "memory_mb": int}
JobResult = {"compile_error": str | None, "results": [{"id": str, "status": "ok" | "timeout" | "runtime_error" | "memory"
             | "output_limit" | "load_error", "time_ms": int, "max_rss_kb": int, "exit_code": int | None, "signal": int | None,
             "output": str, "stdout": str, "stderr": str}]}
def send_job(sock_path: str, job: dict, timeout_s: float) -> dict

# judge/client.py
class JudgeClient:
    def __init__(self, base_url: str, key: str, timeout_s: float = 1800): ...
    def run(self, req: dict) -> dict: ...          # POST /run
    def run_stdin(self, req: dict) -> dict: ...    # POST /run_stdin
    def version(self) -> dict: ...
def load_key(path: str | Path) -> str               # đọc JUDGE_KEY=... từ file, không log

# bank/verify/runs.py
@dataclass class Solution: id: str; kind: Literal["fn", "stdin"]; language: str; code: str
                           origin: Literal["source", "claude"]; label: str     # label: "ref_a", "wrong:off_by_one", "slow"...
@dataclass class Outcome: status: Literal["ok", "timeout", "runtime_error", "memory", "bad_output"]; value: object; time_ms: int
class JudgeLike(Protocol): def run(self, req: dict) -> dict; def run_stdin(self, req: dict) -> dict
def run_solution(judge: JudgeLike, problem: "Problem", sol: Solution, tests: list[list], time_limit_ms: int) -> list[Outcome]
def same(problem: "Problem", inputs: list, a: object, b: object) -> bool   # theo checker của bài (custom: check(inputs, a, b))

# bank/verify/steps.py
Test = {"id": str, "group": str, "inputs": list, "expected": object, "covers": str, "origin": "example" | "generator" | "targeted"}
@dataclass class VerifyContext: problem: Problem; judge: JudgeLike; data_dir: Path; lock: SourceLock
                                orig_tests: dict[str, list[tuple[str, str]]]   # public|private|generated → (input, output) gốc
                                correct: list[Solution]; incorrect: list[Solution]; ref_b: Solution
                                timing: TimingReport | None = None
class StepFailed(Exception): reason: str
```

**Giao diện file gói bài (Claude viết — script chỉ gọi đúng các hàm này):**

```python
# adapter.py   (mở rộng 12b ý 2: thêm hai hàm để chuyển test gốc nhiều case)
def parse_original(text: str) -> list[list]              # input gốc → danh sách inputs (mỗi case một lời gọi hàm)
def split_original_output(text: str, cases: list[list]) -> list[str]   # output gốc → phần output của từng case
def to_stdin(inputs: list) -> str                         # một lời gọi → stdin một case (bài nhiều case: t = 1)
def from_stdout(text: str) -> object                      # stdout một case → giá trị trả về
# gen/generator.py
def generate(group: str, rng: random.Random) -> list[dict]  # group ∈ basic|edge|large; phần tử {"inputs": [...], "covers": str}
def stress_small(rng: random.Random) -> list                # một input nhỏ (brute chạy được)
def stress_large(rng: random.Random) -> list                # một input cỡ lớn, giá trị cực trị
# gen/validator.py
def validate(inputs: list) -> None                          # sai ràng buộc → raise ValueError("<ràng buộc nào>")
# checker.py (chỉ bài custom)
def check(inputs: list, expected: object, got: object) -> bool
# wrong/*.py|js: dòng đầu "# kind: <off_by_one|edge|overflow|duplicates|misread|slow>" (JS: "// kind: ...")
```

---

### Task 1: Lõi thuần của judge — kiểu, checker, điểm

**Files:** Create `judge/__init__.py`, `judge/types.py`, `judge/checker.py`, `judge/scoring.py`, `judge/requirements.txt` (fastapi,
uvicorn, pydantic==2.14.0, httpx==0.28.1 — cùng bản ai-services), `test/judge/__init__.py`, `test/judge/conftest.py`,
`test/judge/test_types.py`, `test_checker.py`, `test_scoring.py`.

**Interfaces:** Produces `judge.types`, `judge.checker`, `judge.scoring` như mục Interfaces.

- [ ] **Step 1: Viết test hỏng**
  - `test_parse_type_allowed_and_rejected`: 6 dạng hợp lệ parse được; `"list[list[list[int]]]"`, `"dict"`, `"list[]"`, `"tuple[int]"` → ValueError.
  - `test_check_value_strict_types`: `check_value(int, True) is False`; `check_value(int, 3.0) is False`; `check_value(float, 3) is True`;
    `check_value(list[int], [1, "2"]) is False`; `check_value(string, "") is True`; `check_value(list[list[int]], [[], [1]]) is True`.
  - `test_js_safe`: `js_safe([2**53 - 1]) is True`, `js_safe([[2**53]]) is False`.
  - `test_starter_code_python_and_js`: với chữ ký `solution(nums: list[int], target: int) -> list[int]`, Python chứa
    `def solution(nums: list[int], target: int) -> list[int]:`; JS chứa `function solution(nums, target)` và JSDoc `@param {number[]} nums`.
  - `test_compare_exact_float_unordered`: `exact` `[1,2] != [2,1]`; `float` 1e-6 tương đối/tuyệt đối (`1.0000001 ≈ 1.0`, `1.001 ≠ 1.0`,
    lồng trong list); `unordered` chỉ tầng ngoài (`[[1,2],[3]] == [[3],[1,2]]`, `[[2,1]] != [[1,2]]`); `compare(custom)` → ValueError.
  - `test_run_custom_local`: checker `def check(inputs, expected, got): return sum(got) == inputs[1]` → `[True, False]`; checker raise → `False`.
  - `test_score_contract_example`: `sample 2/2, basic 5/5, edge 7/8, large 2/3` → **87** (làm tròn nửa lên; ví dụ trong hợp đồng ghi 88 là
    sai số — xem "Ghi chú cho phiên chính"); tất cả đạt → 100; chỉ `sample`/`custom` → `None`; thiếu nhóm `large` → chuẩn hoá theo trọng số
    các nhóm có (`basic 5/5, edge 0/8` → round(100×40/75) = 53).
  - `test_group_counts_skips_ran`: test `status: "ran"` không vào `groups`.
- [ ] **Step 2:** `(ulimit -v 4000000; timeout 600 .venv/bin/python -m pytest test/judge -q)` → FAIL (chưa có module).
- [ ] **Step 3:** Viết ba module. `conftest.py` đăng ký marker `judge_docker` (`config.addinivalue_line`) và skip test có marker này khi
  không có biến môi trường `JUDGE_URL`. Làm tròn: `math.floor(x + 0.5)`.
- [ ] **Step 4:** Chạy lại → PASS.
- [ ] **Step 5:** Commit `feat(judge): kiểu chữ ký, checker, công thức điểm`.

### Task 2: `jail` + chạy một test + harness + image (Python, JS, C++17, Java 17)

**Files:** Create `judge/jail/jail.c`, `judge/runner/__init__.py`, `limits.py`, `execute.py`, `languages.py`, `judge/harness/py_function.py`,
`js_function.js`, `py_checker.py`, `judge/Dockerfile`, `judge/scripts/build.sh`, `judge/scripts/test-sandbox.sh`,
`judge/tests_sandbox/test_execute.py`, `judge/.gitignore`.

**Interfaces:**
- Consumes: `judge.types.coerce`, `judge.checker.run_custom_local` (trong `py_checker.py`).
- Produces:
  - `jail --cpu-s N --as-mb N|0 --fsize-mb N --nofile N --stack-mb N --policy exec|compile -- <argv>`: đặt rlimit, `oom_score_adj=1000`,
    `PR_SET_NO_NEW_PRIVS`, nạp seccomp, đóng mọi fd > 3, `execve`. Lỗi dựng jail → exit 126 + một dòng stderr.
  - `Limits(time_ms: int, memory_mb: int, as_mb: int | None, fsize_mb: int, nofile: int, stack_mb: int, policy: Literal["exec","compile"])`
  - `run_process(argv: list[str], stdin: bytes, limits: Limits, cwd: Path, result_fd: bool) -> dict` (một phần tử `results` của `JobResult`).
  - `LANGS: dict[str, LangSpec]`, `LangSpec.prepare(code: str, workdir: Path, function_name: str | None) -> str | None` (trả lỗi biên dịch /
    nạp) và `LangSpec.argv(workdir: Path, memory_mb: int) -> list[str]`; `run_tests(job: dict) -> dict` (một job, tuần tự từng test).

**Chính sách seccomp** (mặc định cho phép, chặn trả `EPERM`; kiến trúc lạ → kill): `socket`, `socketpair`, `ptrace`, `process_vm_readv`,
`process_vm_writev`, `setsid`, `setpgid`, `mount`, `umount2`, `unshare`, `setns`, `pivot_root`, `chroot`, `keyctl`, `bpf`,
`perf_event_open`, `userfaultfd`; `kill` chỉ khi pid ∈ {0, chính nó, −chính nó}; `tgkill` chỉ khi tgid = chính nó; `tkill` chặn.
Policy `exec` thêm: `fork`, `vfork` chặn; `clone` chặn khi thiếu `CLONE_THREAD`; `clone3` → `ENOSYS` (glibc lùi về `clone`). Policy
`compile` (chỉ g++/javac) cho tạo tiến trình. Nếu Node/JVM cần thêm syscall (ví dụ `socketpair` AF_UNIX) thì mở đúng syscall đó, ghi lý do
vào `jail.c` — không nới chung.

**Giới hạn theo ngôn ngữ:** wall = `time_limit_ms` (runner kill cả nhóm tiến trình), `RLIMIT_CPU = ceil(tl/1000) + 1`, `RLIMIT_STACK`
256 MB, `RLIMIT_FSIZE` 16 MB, `RLIMIT_NOFILE` 64. Python / C++: `RLIMIT_AS = memory_mb + 128`. Node: `--max-old-space-size=memory_mb`,
không AS. Java: `-Xmx{memory_mb}m -Xss64m -XX:+UseSerialGC`, không AS. `memory` khi `max_rss_kb/1024 > memory_mb` hoặc stderr có
`MemoryError` / `std::bad_alloc` / `JavaScript heap out of memory` / `OutOfMemoryError`. Biên dịch: 20 000 ms, 1 024 MB.
Lệnh: Python `python3 -I -S -B`, C++ `g++ -std=gnu++17 -O2 -pipe`, Java tìm `public class X` (không có thì lớp chứa `main`) → `X.java`,
`javac -encoding UTF-8 -J-Xmx512m`. Môi trường con chỉ có `PATH`, `LANG=C.UTF-8`, `PYTHONHASHSEED=0`, `HOME=/nonexistent`.
Mỗi test một thư mục làm việc mới trong `/work` (`tempfile.mkdtemp`, 0700), xoá sau test. Đọc pipe có trần: `output` 64 MB (stdin) /
16 MB (function), `stdout` 2 KB đuôi (function), `stderr` 8 KB đuôi; vượt trần → kill, `output_limit`.

**Harness function:** stdin `{"inputs": [...]}` (API đã `coerce`); nâng `sys.setrecursionlimit(100000)`; nạp code (lỗi cú pháp / lỗi khi
nạp / không có hàm `function_name` → exit 4 = `load_error`, thông điệp ngắn ở stderr); gọi hàm; `tuple` → list (đệ quy); ghi
`{"value": ...}` (`allow_nan=False`) vào **fd 3**; giá trị không đổi được sang JSON → exit 5 (`runtime_error`, stderr "giá trị trả về
không đổi được sang JSON"). JS: nạp `solution.js` = code + `module.exports = {f: typeof <name> !== "undefined" ? <name> : undefined}`.
`py_checker.py`: stdin là list `{inputs, expected, got}`, gọi `run_custom_local`, ghi list bool ra fd 3.

**Dockerfile:** target `runtime` = `python:3.12-slim-bookworm` (ghim bản patch, ghi trong Dockerfile) + binary `node` chép từ
`node:22-bookworm-slim` (ghim bản) + `libseccomp2`; build `jail` ở stage riêng với `libseccomp-dev`; user 10001 (runner) / 10002 (api),
nhóm 10000; `/run/judge` sở hữu `10001:10000`, mode 0770; `/opt/judge/BUILD.json` ghi bản python/node/gcc/java + `JUDGE_BUILD_ID`
(build-arg, `build.sh` tính sha256 cây `judge/`). Target `pipeline` FROM `runtime` + `g++`, `openjdk-17-jdk-headless`, `pytest`.
`test-sandbox.sh` chạy `tests_sandbox` trong container với **đúng cờ cứng hoá của compose** (`--network none --read-only --user 10001:10000
--cap-drop ALL --security-opt no-new-privileges --pids-limit 256 --memory 2g --tmpfs /work:rw,exec,nosuid,size=512m`, mount
`tests_sandbox` chỉ đọc).

- [ ] **Step 1: Viết test hỏng** trong `tests_sandbox/test_execute.py` (gọi `run_tests` trực tiếp):
  - Chạy được: `test_python_function_ok`, `test_js_function_ok`, `test_cpp17_stdin_ok`, `test_java17_stdin_ok`, `test_python3_stdin_ok`,
    `test_custom_checker_job` (output `[true, false]`).
  - `test_harness_return_conversions`: `tuple` → list; trả `set` → `runtime_error`; trả `float("nan")` → `runtime_error`.
  - `test_load_error_syntax_and_missing_function`: `def solution(:` và code không có `solution` → `load_error`.
  - **Mạng** `test_network_blocked_{python,js,cpp}`: `socket.create_connection(("1.1.1.1", 80))` / `require("net").connect` / `socket()`
    → không `ok`, stderr có `Operation not permitted` (hoặc `EPERM`).
  - **Fork bomb** `test_fork_blocked`: `while True: os.fork()` → `runtime_error` trong < 2 s; `os.system("ls")`,
    `subprocess.run(["ls"])`, `require("child_process").execSync("ls")` → không `ok`; sau test số tiến trình trong container (đếm `/proc`)
    bằng trước test.
  - **Ghi file** `test_write_outside_workdir_blocked`: ghi `/etc/x`, `/opt/judge/x`, `/x` → lỗi; ghi file trong cwd được nhưng test kế
    tiếp không thấy; ghi file 100 MB → không `ok` (`RLIMIT_FSIZE`).
  - **Chạy vô hạn** `test_infinite_loop_timeout`: `while True: pass` với `time_limit_ms=1000` → `timeout`, `time_ms` < 2 500;
    `time.sleep(100)` → `timeout`.
  - `test_memory_limit_{python,js,cpp,java}`: cấp phát 2 × `memory_mb` → `memory`.
  - `test_kill_parent_denied`: `os.kill(os.getppid(), 9)` → không giết được (runner/pytest vẫn sống), `setsid()` → lỗi.
  - `test_child_env_is_clean`: `dict(os.environ)` chỉ có 4 khoá cho phép.
  - `test_fake_result_fd3_is_only_an_answer`: code ghi `{"value": 42}` vào fd 3 rồi `os._exit(0)` → `output` là `{"value": 42}` (chỉ là
    đáp án của nó; so đáp án ở Task 4).
  - `test_stdout_flood_capped`: in 200 MB → `output_limit` (stdin) / `stdout` ≤ 2 KB (function), runner không chết.
- [ ] **Step 2:** `judge/scripts/build.sh pipeline && judge/scripts/test-sandbox.sh` → FAIL.
- [ ] **Step 3:** Viết `jail.c`, `limits.py`, `execute.py` (`subprocess.Popen(..., start_new_session=True, pass_fds=(3,))`, đọc pipe bằng
  `selectors` có trần, hết giờ → `os.killpg(SIGKILL)`, đo `os.wait4` → `max_rss_kb`, wall bằng `time.monotonic`), `languages.py`,
  harness, Dockerfile, script.
- [ ] **Step 4:** Chạy lại → PASS cả 4 ngôn ngữ. Ghi vào `judge/README.md` (nháp) thời gian khởi động đo được của từng ngôn ngữ.
- [ ] **Step 5:** Commit `feat(judge): jail seccomp + chạy test cô lập 4 ngôn ngữ`. **Opus review** (chính sách seccomp, kill nhóm,
  trần pipe, thư mục làm việc).

### Task 3: Runner server + compose overlay

**Files:** Create `judge/runner/protocol.py`, `judge/runner/server.py`, `judge/compose.judge.yml`, `judge/compose.pipeline.yml`,
`judge/scripts/up.sh`, `judge/tests_sandbox/test_server.py`.

**Interfaces:**
- Consumes: `run_tests(job) -> dict` (Task 2).
- Produces: tiến trình `python -m judge.runner.server` nghe `/run/judge/runner.sock` (mode 0660); `send_job(...)` như mục Interfaces;
  job `{"op": "ping"}` → `{"ok": true, "workers": n, "busy": k}`.

Server: `prctl(PR_SET_CHILD_SUBREAPER)` + `prctl(PR_SET_DUMPABLE, 0)` lúc khởi động; `JUDGE_WORKERS` luồng (mặc định 1), mỗi luồng một job;
sau mỗi job giết mọi hậu duệ còn sót (duyệt `/proc/*/stat` theo ppid) và khi rảnh (không job nào chạy) dọn sạch `/work`. Job sai khung /
quá 128 MB → đóng kết nối. Không đọc biến môi trường nào chứa khoá.
Compose (`name: voxhire-judge`): `judge-runner` — `network_mode: none`, `read_only`, tmpfs `/work:rw,nosuid,size=512m` (overlay pipeline
thêm `exec`), `user: "10001:10000"`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `pids_limit: 256`, `mem_limit: 2g`,
`memswap_limit: 2g`, `cpus: "2"`, volume `judge-sock:/run/judge`, `restart: unless-stopped`, **không** `env_file`. Overlay pipeline:
target `pipeline`, `JUDGE_WORKERS=4`, `cpus: "4"`, `JUDGE_STDIN=1` cho api. `up.sh prod|pipeline` gọi `docker compose -p voxhire-judge ...`.

- [ ] **Step 1: Viết test hỏng** `tests_sandbox/test_server.py` (khởi server trong container với socket tạm): `test_ping`,
  `test_job_roundtrip_python`, `test_bad_frame_closes_connection`, `test_server_survives_child_attacks` (job chứa kill ppid, fork bomb,
  sleep vô hạn → sau đó `ping` vẫn `ok`), `test_jobs_do_not_see_each_other` (`JUDGE_WORKERS=2`: job A ghi file + ngủ, job B liệt kê
  `/work` và đọc `/proc/*/cmdline` → không đọc được file của A, không giết được A), `test_leftover_processes_swept`.
- [ ] **Step 2:** `judge/scripts/test-sandbox.sh` → FAIL.
- [ ] **Step 3:** Viết `protocol.py`, `server.py`, compose, `up.sh`.
- [ ] **Step 4:** Chạy lại → PASS; `judge/scripts/up.sh pipeline` lên được, `docker inspect` cho thấy runner `NetworkMode=none`,
  `ReadonlyRootfs=true`, `CapDrop=[ALL]`, `Privileged=false`.
- [ ] **Step 5:** Commit `feat(judge): runner server + compose overlay riêng`. **Opus review.**

### Task 4: API judge (`/run`, `/run_stdin`, `/health`, `/version`) + client

**Files:** Create `judge/api/__init__.py`, `models.py`, `service.py`, `app.py`, `judge/client.py`, `judge/scripts/new-key.sh`;
Modify `judge/compose.judge.yml` (service `judge-api`); Test `test/judge/test_api.py` (runner giả), `test/judge/test_e2e_docker.py`
(`judge_docker`).

**Interfaces:**
- Consumes: `judge.types`, `judge.checker`, `judge.scoring`, `send_job`.
- Produces: `create_app(runner: Callable[[dict], dict], key: str, allow_stdin: bool) -> FastAPI`; `JudgeClient`, `load_key`.
  - `POST /run` như hợp đồng 7.1, thêm tuỳ chọn `error` (≤ 2 KB stderr) và `stdout` (≤ 2 KB) chỉ cho nhóm trong `reveal`.
  - `POST /run_stdin` `{language: python3|cpp17|java17, code, tests: [{id, stdin}], time_limit_ms, memory_mb}` →
    `{judge_version, compile_error, results: [{id, status, time_ms, stdout, stderr}]}` — `404` khi `allow_stdin` tắt.
  - `GET /version` → `{judge_version, build_id, toolchains}` (đọc `BUILD.json`).

Luồng `/run`: kiểm khoá (`hmac.compare_digest`; thiếu/sai → 401; app không khởi động khi `JUDGE_KEY` rỗng) → kiểm request (422 chỉ trả
`loc` + `type`): `code` ≤ 64 KB, 1–300 test, `id` không trùng, `group` ∈ `sample|basic|edge|large|custom`, số input = số tham số và đúng
kiểu, `expected` đúng kiểu `returns`, `time_limit_ms` 100–20 000, `memory_mb` 32–1 024, `reveal` ⊆ nhóm, JS mà input/expected không
`js_safe` → 422; body > 64 MB → 413 → `coerce` → job `function` → runner → với mỗi test: `load_error` ở test đầu → `compile_error` =
thông điệp, mọi test `runtime_error`, không chạy tiếp; `output_limit` → `runtime_error`; đọc `{"value"}` từ `output`, sai kiểu `returns`
→ `wrong`; không `expected` → `ran`; có → `compare` (custom: một job `check` cho cả lô) → `ok`/`wrong` → `group_counts` → `score` → lọc
`reveal`. Runner không kết nối được / quá hạn → `503` trong ≤ 5 s (kết nối) và hạn job = Σ wall + 30 s.

- [ ] **Step 1: Viết test hỏng** `test/judge/test_api.py` (runner giả trả `JobResult` dựng sẵn, `TestClient`):
  `test_missing_or_wrong_key_401`, `test_app_refuses_empty_key`, `test_validation_422_hides_input` (body lỗi chứa chuỗi bí mật → chuỗi
  không có trong phản hồi), `test_contract_example_shape` (request đúng ví dụ 7.1 → có `judge_version`, `results`, `groups`, `score`,
  `compile_error`; test `custom/1` → `ran` + `got`), `test_hidden_groups_have_no_got_expected`, `test_wrong_return_type_is_wrong`,
  `test_load_error_becomes_compile_error`, `test_custom_checker_uses_check_job`, `test_js_unsafe_int_422`, `test_body_over_limit_413`,
  `test_runner_down_returns_503_fast` (socket không tồn tại → 503, < 5 s), `test_run_stdin_404_when_disabled`.
  `test/judge/test_e2e_docker.py` (`judge_docker`, stack pipeline đang chạy): `test_e2e_two_sum_python_and_js` (đúng → `score` 100; lời
  giải `return [0, 1]` → < 100), `test_e2e_attacks_then_healthy` (mạng, fork bomb, ghi file ngoài `/work`, vòng lặp vô hạn qua `/run` →
  không test nào `ok`; rồi `/health` ok và một bài đúng vẫn 100), `test_e2e_version`.
- [ ] **Step 2:** `(ulimit -v 4000000; timeout 600 .venv/bin/python -m pytest test/judge -q)` → FAIL.
- [ ] **Step 3:** Viết `models.py`, `service.py`, `app.py`, `client.py`; `new-key.sh` ghi `judge/.env.judge` (mode 600, `JUDGE_KEY` 32 byte
  hex, không in); compose: `judge-api` user `10002:10000`, `read_only`, `cap_drop: [ALL]`, `no-new-privileges`, `pids_limit: 128`,
  `mem_limit: 512m`, `env_file: .env.judge`, cổng `127.0.0.1:8765:8000`, volume `judge-sock`.
- [ ] **Step 4:** Test host PASS; `judge/scripts/up.sh pipeline` rồi
  `JUDGE_URL=http://127.0.0.1:8765 (ulimit -v 4000000; timeout 900 .venv/bin/python -m pytest test/judge -m judge_docker -q)` → PASS.
- [ ] **Step 5:** Viết `judge/README.md`: yêu cầu host (Linux x86_64, Docker ≥ 20.10, seccomp mặc định bật, cgroup v2; **không** cần
  privileged / gVisor / user namespace), mô hình đe doạ + bảng lớp chặn (container / jail / seccomp), cách chạy, giới hạn đã biết
  (cùng uid giữa các worker; `JUDGE_WORKERS=1` khi chấm thật). Commit `feat(judge): API /run theo hợp đồng v2 + client`. **Opus review.**

### Task 5: Nguồn CodeContests + schema gói bài

**Files:** Create `bank/__init__.py`, `bank/paths.py`, `bank/schema.py`, `bank/package.py`, `bank/sources/__init__.py`,
`bank/sources/codecontests.py`, `bank/cli.py` (lệnh `fetch`, `candidates`, `extract`), `bank/requirements.txt`, `bank/.gitignore`;
Test `test/bank/__init__.py`, `test/bank/test_codecontests.py`, `test/bank/test_schema.py`.

**Interfaces:**
- Produces:
  - `paths.data_dir() -> Path` (`BANK_DATA_DIR` hoặc `~/datasets/voxhire-kho-de`), `paths.problems_root() -> Path`.
  - `schema.ProblemMeta` (`id` `^p-\d{4}$`, `version: int ≥ 1`, `title/statement/interviewer_notes: {vi, en}`, `level: junior|mid|senior`,
    `difficulty: easy|medium|hard`, `topics` ⊆ {`array-string`, `hash-table`, `two-pointers-sliding-window`, `sorting-binary-search`,
    `stack-queue`, `graph-bfs-dfs`, `dynamic-programming`, `greedy`} (1–3), `skills: list[slug]`, `signature: Signature`,
    `constraints: {vi, en}` + `limits: list[{name, min, max}]`, `examples: list[{inputs, output, explanation: {vi, en}}]` (≥ 2),
    `checker: CheckerSpec` (không chứa `code`; `custom` → có file `checker.py`), `languages ⊆ {python, javascript}`, `memory_mb = 256`,
    `source: {dataset, revision, original_id, url, license, attribution}`, `provenance: dict[file, str]` (ai viết file nào: `opus-main`,
    `sonnet-clean`…), `approved: {by, at} | None`).
  - `schema.SourceLock`, `schema.TestEntry {id, group, sha256, bytes, covers, origin: example|generator|targeted, stored}`,
    `schema.Report` (các khối ở Task 6–7).
  - `package.load_problem(dir: Path) -> Problem` — `Problem.meta`, `.adapter`, `.generator`, `.validator` (nạp bằng `importlib` từ đường
    dẫn), `.checker_code`, `.fn_solutions() -> list[Solution]`.
  - `codecontests.REVISION`, `FILES: dict[str, tuple[str, str]]` (split → tên file, sha256), `fetch(split, data_dir) -> Path`,
    `iter_problems(path) -> Iterator[dict]`, `candidates(paths, out_csv)`, `extract(name, problem_id, data_dir) -> Path` (ghi
    `work/<id>/statement.md`, `tests/{public,private,generated}/NNN.{in,out}`, `solutions/{correct,incorrect}/NNN.{py,cpp,java}`,
    `meta.json`; Python 2 bỏ qua) và `bank/problems/<id>/source.lock.json` (chọn tất định theo seed = id: tối đa 40 lời giải đúng, 30 sai,
    cân ngôn ngữ; `ref_b` mặc định là lời giải đúng C++ đầu tiên trong mẫu).
  - CSV `candidates`: `name, cf_rating, cf_tags, topics_goi_y, n_correct_{py3,cpp,java}, n_incorrect_{py3,cpp,java}, n_tests_{pub,priv,gen},
    time_limit_ms, memory_mb, multi_answer_hint, has_file_io`. Gợi ý chủ đề theo bảng `cf_tags` → chủ đề (two pointers → two-pointers…,
    dp → dynamic-programming, greedy, graphs/dfs and similar/shortest paths/trees → graph-bfs-dfs, sortings/binary search →
    sorting-binary-search, hashing → hash-table, strings/implementation → array-string, data structures → stack-queue); Claude chọn chủ
    đề cuối.

- [ ] **Step 1: Viết test hỏng** (không mạng; fixture tạo parquet nhỏ bằng pyarrow với 2 bài, mã ngôn ngữ CodeContests 1=Py2, 2=C++,
  3=Py3, 4=Java): `test_extract_skips_python2`, `test_extract_lock_is_deterministic` (hai lần → lock giống hệt), `test_candidates_csv_columns`,
  `test_fetch_rejects_bad_sha256` (file giả sai hash → lỗi, file bị xoá), `test_problem_meta_rejects_unknown_topic_and_bad_id`,
  `test_custom_checker_requires_file`.
- [ ] **Step 2:** `(ulimit -v 4000000; timeout 600 .venv/bin/python -m pytest test/bank -q)` → FAIL.
- [ ] **Step 3:** Viết module; `fetch` tải `https://huggingface.co/datasets/deepmind/code_contests/resolve/<REVISION>/data/<file>` bằng
  httpx, ghi `.part` rồi đổi tên khi sha256 khớp (sha256 = LFS oid lấy từ API cây dataset tại revision ghim, ghi cứng vào `FILES`);
  `.venv/bin/pip install -r bank/requirements.txt`.
- [ ] **Step 4:** PASS; chạy thật `.venv/bin/python -I bank/cli.py fetch --split valid --split test` (≈ 115 MB) và
  `candidates --out $BANK_DATA_DIR/candidates.csv` → in số bài mỗi khoảng rating.
- [ ] **Step 5:** Commit `feat(bank): nguồn CodeContests + schema gói bài`.

### Task 6: Kiểm định bước 1, 3 và đo giới hạn thời gian

**Files:** Create `bank/verify/__init__.py`, `bank/verify/runs.py`, `bank/verify/steps.py` (phần bước 1, 3, đo giờ); Test
`test/bank/fake_judge.py`, `test/bank/fixtures/toy/` (bài đồ chơi "tổng đoạn con lớn nhất" đủ file gói + dữ liệu nguồn giả nhỏ),
`test/bank/test_runs.py`, `test/bank/test_steps_1_3.py`.

**Interfaces:**
- Consumes: `JudgeClient`/`JudgeLike`, `load_problem`, `judge.checker`.
- Produces (trong `steps.py`, mỗi hàm trả khối báo cáo, không đạt → `raise StepFailed(reason: str)`):
  - `step1_convert(ctx) -> Step1Report` — với mỗi test gốc `(in, out)`: `cases = adapter.parse_original(in)`,
    `outs = adapter.split_original_output(out, cases)`, `expected = adapter.from_stdout(o)`. Kiểm: `validator.validate` nhận **mọi** case
    từ `public`+`private` (sai → fail), test `generated` sai ràng buộc bị bỏ và đếm; vòng `parse_original(to_stdin(c)) == [c]`; mỗi lời giải
    đúng của kho chạy trên input gốc nguyên khối, so token với output gốc (số thực 1e-6) → lời giải trượt bị loại khỏi kho, đếm
    `source_correct_bad` (= baseline loại nhầm); `ref_a` (fn) và `ref_b` (stdin qua adapter) khớp **100 %** test gốc đã chuyển.
  - `step3_generate(ctx) -> (list[Test], Step3Report)` — `sample` = `examples`; `basic|edge|large` = `generator.generate(group,
    random.Random(f"{id}:{version}:{group}"))` (mỗi phần tử `{"inputs", "covers"}`, `edge` bắt buộc `covers` khác rỗng); validator mọi
    input; `expected` = `ref_a` với hạn 20 000 ms; `ref_a` phải qua checker của chính nó; đủ số tối thiểu mỗi nhóm.
  - `measure_time(ctx, tests) -> TimingReport` — chạy **tuần tự, không job khác**, `ref_a.py` và `ref_a.js` trên `large`, 3 lần mỗi test,
    lấy trung vị mỗi test rồi max → `ref_time_ms[lang]`, `time_limit_ms[lang] = max(1000, ceil(3 × ref))`;
    `stdin_time_limit_ms = max(2000, 2 × time_limit gốc, time_limit_ms["python"])` *(Claude chọn)*.
  - `run_solution` (`runs.py`): stdin → `to_stdin` từng test, gửi `/run_stdin` theo lô ≤ 2 000, `from_stdout` (lỗi → `bad_output`);
    fn → `/run` không gửi `expected`, `reveal` mọi nhóm, lô ≤ 300, đọc `got`.
- [ ] **Step 1: Viết test hỏng** (với `FakeJudge` chạy code fixture trong tiến trình — chỉ code fixture tin cậy):
  `test_step1_passes_on_toy`, `test_step1_fails_when_validator_rejects_public_case`, `test_step1_drops_invalid_generated_and_counts`,
  `test_step1_fails_on_adapter_roundtrip_mismatch`, `test_step1_flags_bad_source_correct`, `test_step3_group_minimums`,
  `test_step3_edge_requires_covers`, `test_step3_deterministic` (hai lần → sha256 giống hệt), `test_time_limit_formula`
  (`ref 200 ms → 1000`, `ref 500 ms → 1500`, trung vị của 3 lần), `test_run_solution_bad_output`.
- [ ] **Step 2:** `(ulimit -v 4000000; timeout 600 .venv/bin/python -m pytest test/bank -q)` → FAIL.
- [ ] **Step 3:** Viết `runs.py` và ba hàm trên trong `steps.py`.
- [ ] **Step 4:** Lệnh ở Step 2 → PASS.
- [ ] **Step 5:** Commit `feat(bank): kiểm định bước 1, 3 + đo giới hạn thời gian`.

### Task 7: Kiểm định bước 2/4 (stress), 5 (kill rate), 6 (không loại nhầm) + `verify`

**Files:** Modify `bank/verify/steps.py`; Create `bank/verify/pipeline.py`; Modify `bank/cli.py` (lệnh `verify`); Test
`test/bank/test_steps_2_6.py`, `test/bank/test_pipeline.py`, fixture `test/bank/fixtures/toy_multi/` (bài nhiều đáp án).

**Interfaces:**
- Produces:
  - `step24_cross_check(ctx, tests) -> StressReport` — trên mọi test: `ref_a` ≡ `ref_b` (`same`); trên `sample|basic|edge`: `brute` ≡
    `ref_a` (brute quá hạn 10 000 ms thì bỏ test đó cho brute, đếm); 2 000 input `generator.stress_small(rng)` (seed `f"{id}:stress-small"`,
    validator mọi input): ba lời giải không lệch; 50 input `generator.stress_large(rng)`: `ref_a` ≡ `ref_b`. Lệch → fail kèm id input.
  - `step5_kill(ctx, tests) -> (list[Test], KillReport)` — W = lời giải sai nguồn chạy được (biên dịch được) ∪ `wrong/*` (Claude), trừ lời
    giải `slow`. Bị diệt = có test không `ok`. Lời giải sống sót: so với `brute` trên 2 000 input stress nhỏ và với `ref_a` trên 50 input
    stress lớn; khớp hết → "có thể tương đương" (loại khỏi mẫu số, ghi tên); lệch → tối đa 3 input phân biệt (ưu tiên nhỏ) thành test
    `edge` origin `targeted`, `covers = "targeted:<id lời giải>"`, expected từ `ref_a`. `kill_rate = killed / (|W| − tương đương)`;
    lặp ≤ 3 vòng tới khi ≥ 0,95. `slow.py` phải bị `timeout` ở ít nhất một test `large` (không thì fail "test large chưa đủ lớn");
    `slow.js` không bị loại → bỏ `javascript` khỏi `languages` của bài (ghi lý do, không fail). Baseline: cùng W chạy trên test gốc đã
    chuyển (`public+private`) và (`+generated` hợp lệ), cùng mẫu số. Báo cáo cả `kill_rate_round0` (trước test có mục tiêu).
  - `step6_false_reject(ctx, tests) -> FalseRejectReport` — C = kho lời giải đúng còn lại sau bước 1 (+ `extra_correct/*` khi < 5). Mỗi lời
    giải: `pass` / `slow_only` (chỉ `timeout`, chỉ ở `large`) / bị loại. Lời giải bị loại được xét từng test trượt: test có `brute` và
    `brute` ≡ `ref_a` → `truly_wrong` (test gốc bỏ sót); test `large` mà đa số C khớp `ref_a` → `truly_wrong`; còn lại → `false_reject`.
    Đạt khi `|C| − slow_only − truly_wrong ≥ 5` và `false_reject / (|C| − slow_only − truly_wrong) ≤ 0,01`.
  - `fn_fairness(ctx, tests) -> FairnessReport` — `ref_a.py`, `ref_a.js` (nếu còn JS), `variant/solution_check.py`, `extra_correct/*.py`
    chạy qua `/run` **có `expected`** với `time_limit_ms` của bài → `score == 100` (đúng đường chấm thi).
  - `pipeline.verify(problem_dir: Path, judge: JudgeLike, data_dir: Path) -> Report` — thứ tự: bước 1 → 3 → đo giờ → 2/4 → 5 → 6 →
    fairness; ghi `tests/manifest.json`, `tests/<nhóm>/NNN.json` (mục "Gói bài"), toàn bộ test vào `data_dir/built/<id>/`, `report.json`
    (`status: pass|fail`, `fail_reasons`, mọi khối, `judge: {version, build_id}`, `dataset.revision`, `verified_at`, số lần gọi judge, thời
    gian chạy). CLI `verify <id>` thoát 0 khi đạt, 1 khi không.
- [ ] **Step 1: Viết test hỏng:** `test_stress_mismatch_fails_with_input_id`, `test_kill_rate_math_excludes_equivalent`,
  `test_survivor_gets_targeted_test_and_dies_next_round`, `test_large_only_bug_not_marked_equivalent` (lời giải sai chỉ khi n lớn → bị
  `stress_large` bắt, không bị coi là tương đương), `test_kill_stops_after_3_rounds`, `test_slow_python_must_die_in_large`,
  `test_slow_js_survivor_disables_js`, `test_baseline_uses_same_denominator`, `test_false_reject_classification`
  (pass / slow_only / truly_wrong / false_reject đều xuất hiện đúng), `test_step6_needs_5_correct`,
  `test_strict_checker_on_multi_answer_problem_fails_step6` (`toy_multi` để `exact` → fail; đổi `custom` → pass),
  `test_verify_writes_report_and_manifest` (toy chạy hết → `status: pass`, manifest có sha256 mọi test, test > 64 KB không nằm trong repo).
- [ ] **Step 2:** `(ulimit -v 4000000; timeout 600 .venv/bin/python -m pytest test/bank -q)` → FAIL.
- [ ] **Step 3:** Viết bốn hàm bước, `pipeline.verify`, lệnh `verify`.
- [ ] **Step 4:** Lệnh ở Step 2 → PASS; rồi `.venv/bin/python -I bank/cli.py verify toy --problems-root test/bank/fixtures` với stack
  pipeline đang chạy → `status: pass`.
- [ ] **Step 5:** Commit `feat(bank): stress, kill rate, không loại nhầm, lệnh verify`. **Opus review** (công thức, mẫu số, phân loại).

### Task 8: Gói kho, `calibrate`, `BAO-CAO.md`

**Files:** Create `bank/build.py`, `bank/calibrate.py`, `bank/report_md.py`; Modify `bank/cli.py` (lệnh `build`, `calibrate`, `report`);
Test `test/bank/test_build.py`, `test/bank/test_calibrate.py`, `test/bank/test_report_md.py`.

**Interfaces:**
- Produces:
  - `build_bundle(problems_root: Path, version: str, out_dir: Path, allow_unreviewed: bool = False) -> Path` → `bank-<version>.json`:
    `{bank_version, built_at, judge_version, draft, problems: [...], quiz: []}`; mỗi bài đủ trường hợp đồng 7.2 (`id`, `version`, `title`,
    `statement`, `level`, `difficulty`, `topics`, `signature`, `starter_code{python, javascript}`, `examples`, `tests{sample, basic, edge,
    large}` mỗi test `{id, inputs, expected}`, `checker` (kèm `code` khi custom), `ref_time_ms`, `time_limit_ms` (máy kiểm định),
    `memory_mb`, `interviewer_notes`, `source`) + `languages`, `skills`, `hidden: {ref_code: {python, javascript}}` (cho `calibrate`).
    Chỉ bài `report.json.status == pass`; bài chưa `approved` → lỗi, trừ khi `allow_unreviewed` (khi đó `draft: true`). Test không lưu
    trong repo: lấy ở `built/` hoặc sinh lại bằng generator, **sha256 phải khớp manifest**, lệch → lỗi.
  - `calibrate(bundle: Path, judge: JudgeLike, reps: int = 3) -> dict` → `{bank_version, judge_version, build_id, host, measured_at,
    problems: [{id, version, language, ref_time_ms, time_limit_ms}]}`, cùng công thức `measure_time`.
  - `write_bao_cao(problems_root: Path, out: Path)` → bảng mỗi bài (id, cấp, chủ đề, số test theo nhóm, kill rate vòng 0 / cuối /
    baseline gốc / gốc+generated, tương đương, số vòng, loại nhầm của mình / baseline, slow_only, truly_wrong, TL py/js, trạng thái, lý do
    bỏ) + dòng tổng + mục cách đo và caveat cố định (độc lập yếu vì cùng họ model — mục 12c.2; lời giải sai nguồn chủ yếu C++ nên lỗi tràn
    số không đại diện cho Python; "có thể tương đương" chờ người duyệt; thời gian đo trên một máy).
- [ ] **Step 1: Viết test hỏng:** `test_bundle_has_contract_fields`, `test_bundle_rejects_unapproved_unless_draft`,
  `test_bundle_rejects_hash_drift`, `test_bundle_skips_failed_problems`, `test_calibrate_formula`, `test_bao_cao_table_and_caveats`.
- [ ] **Step 2:** `(ulimit -v 4000000; timeout 600 .venv/bin/python -m pytest test/bank -q)` → FAIL.
- [ ] **Step 3:** Viết ba module + ba lệnh CLI.
- [ ] **Step 4:** Lệnh ở Step 2 → PASS.
- [ ] **Step 5:** Commit `feat(bank): gói kho, calibrate, BAO-CAO`. Sau đó **Opus review cuối nhánh** (cả 8 task, đối chiếu spec + hợp đồng
  7.1/7.2).

---

## Chạy thử 3 bài (sau khi Task 1–8 xong và review cuối sạch)

1. Claude (Opus, phiên chính của việc này) đọc `candidates.csv`, chọn 3 bài từ CodeContests `valid`/`test`: một junior (rating ≤ 1200),
   một mid (1300–1600), một senior (1700–2100), ba chủ đề khác nhau, I/O biểu diễn được bằng chữ ký mục 4.2, tránh bài tương tác / đọc
   file. Ghi lý do chọn vào ledger.
2. Mỗi bài (`extract` → work dir), file do ai viết (ghi vào `provenance`):
   - Opus (phiên này): `adapter.py`, `refs/ref_a.py` (chuyển từ một lời giải Python 3 của người), `refs/ref_a.js`, `gen/generator.py`,
     `gen/validator.py`, `checker.py` nếu cần, `wrong/slow.py`, `wrong/slow.js`, lời giải sai viết thêm khi nguồn thiếu, đề biến thể vi/en,
     `interviewer_notes`, nhãn.
   - Subagent **Opus ngữ cảnh sạch** (chỉ thấy đề gốc + chữ ký): `refs/brute.py`.
   - Subagent **Sonnet ngữ cảnh sạch** (chỉ thấy đề **biến thể** + chữ ký): `variant/solution_check.py` (kiểm đề biến thể, mục 6.2; trượt →
     viết lại đề, tối đa 2 lần).
   - Nguồn (người viết): `ref_b`, kho lời giải đúng / sai.
3. `verify` từng bài (chạy nền), sửa theo `fail_reasons` (mỗi lần sửa ghi ledger).
4. Báo người dùng: kill rate (của mình vòng 0 / cuối so với test gốc), tỉ lệ loại nhầm (của mình so với gốc), số vòng sinh thêm test, số
   "có thể tương đương", số `truly_wrong` (test gốc bỏ sót), bài bị bỏ + lý do, thời gian máy mỗi bài, kích thước gói, lượng dùng của phiên
   (token subagent), **ước lượng công cho 30 bài**. Dừng chờ duyệt.

## Claude chọn (người dùng rà lại)

- Cô lập = container cứng hoá + `jail` (rlimit + seccomp) thay cho nsjail / gVisor / container dùng một lần: không cần privileged, không
  cần cài runtime trên host, không cần docker socket (đã thử 16/11: seccomp-bpf nạp được trong container user 10001, `--cap-drop ALL`,
  `--read-only`, chặn được `socket()`). Hai container để code ứng viên nằm ở container **không có mạng**, khoá chỉ nằm ở container API.
- `JUDGE_WORKERS=1` khi chấm thật (không có hai bài ứng viên chạy cùng lúc trong một container); dây chuyền dùng 4.
- Thời gian đo bằng wall-clock (gồm khởi động trình thông dịch), giống cách đo `ref_time_ms`; hệ số 3 hấp thụ dao động.
- Lời giải nguồn không commit (lock + sha256), test lớn sinh lại + so hash; `bank/dist/` không commit.
- Dữ liệu nguồn ở `~/datasets/voxhire-kho-de/`; trước hết chỉ tải `valid` + `test` (115 MB, 282 bài); thiếu chủ đề thì tải thêm vài
  shard `train` (~190 MB mỗi shard), TACO sau.
- `pyarrow` cài vào `ai-services/.venv` qua `bank/requirements.txt` (không đụng `requirements.txt` của ai-services).

## Ghi chú cho phiên chính (lệch / bổ sung hợp đồng v2 mục 7 — không tự sửa file hợp đồng)

1. Ví dụ `score: 88` ở 7.1 không khớp công thức: 40 + 35 × 7/8 + 25 × 2/3 = 87,3 → **87** khi làm tròn. Đề nghị sửa ví dụ.
2. Thêm tuỳ chọn `error`, `stdout` (≤ 2 KB) trong `results` chỉ cho nhóm `reveal` — để ứng viên thấy lỗi khi bấm Run.
3. `compile_error` có giá trị khi code không nạp được (lỗi cú pháp, thiếu hàm); khi đó mọi test `runtime_error`.
4. `POST /run_stdin` chỉ có ở bản dây chuyền (`JUDGE_STDIN=1`), BE không dùng.
5. Gói kho thêm `languages`, `skills`, `time_limit_ms` (máy kiểm định) và `hidden.ref_code` (để `calibrate` chạy trên máy chấm; không bao
   giờ tới ứng viên). `GET /version` trả `build_id` (hash mã nguồn judge) thay cho digest image (digest chỉ có sau khi push registry).
6. Kích thước gói (test `large` ở giới hạn ràng buộc, có thể vài MB mỗi bài): đo ở lần chạy thử, báo lại.
7. Gói kho thêm `constraints {vi, en}` (ràng buộc cho ứng viên xem; `limits` của problem.json KHÔNG vào gói) và `judge_build_id` (mỗi bài + cấp gói: bản judge đã đo `ref_time_ms`; `build` từ chối trộn hai bản;
   `calibrate` cảnh báo khi judge của máy chấm là bản khác).
8. **BE phải loại khỏi mọi thứ tới ứng viên** (trang ứng viên, kể cả qua API): CẢ các nhóm `tests.basic`, `tests.edge`, `tests.large` (kể cả `inputs`, không chỉ `expected`: input ẩn cũng là bí mật), `interviewer_notes`,
   `checker.code`, `hidden.*` (`ref_code`). Chỉ `examples` và `tests.sample` được hiện. Gói không tự mô tả trường nào nhạy cảm nên đây là việc của BE.
9. Request thi: judge nhận JSON UTF-8 gọn (như `JudgeClient`) lẫn `json.dumps` mặc định của BE Python; **cổng sức chứa của dây chuyền giả định `json.dumps` mặc định** (ensure_ascii=True: chữ không ASCII thành `\uXXXX`,
   6 byte; dấu cách thừa là byte thật) khi so với trần 12 MiB / 3 triệu giá trị. BE nào gửi gọn hơn thì còn dư.
10. `status` / `time_ms` của TỪNG test thuộc nhóm ẩn không được hiện cho ứng viên (trạng thái và thời gian của từng test ẩn rò rỉ thông tin về input ẩn: test nào trượt, test nào chậm). Chỉ `groups` (đếm theo nhóm) và `score`.
11. Cổng thời gian chấm xấu nhất của một lần thi: Σ over mọi test (`time_limit_ms[ngôn ngữ]` + 100 ms) <= **90 000 ms** cho mỗi ngôn ngữ còn mở (Inspector chờ <= 2' sau `closed_at`, hợp đồng 8.1); bài vượt thì hỏng
    ở kiểm định ("chấm xấu nhất vượt 90 s (Inspector chờ 2')"). BAO-CAO hiện con số theo bài.
12. `expected: null` = vắng (BE Python phát `null` mặc định); nhóm chấm điểm `sample|basic|edge|large` BẮT BUỘC có `expected` (thiếu hay `null` → 422 `missing`), chỉ nhóm `custom` được vắng.
13. `GET /health` và `GET /version` không cần `X-Service-Key` (chỉ thông tin phiên bản / sống); mọi `POST` cần khoá.
14. `build_id` (hash cây `judge/` lúc dựng ảnh) có ở `GET /version` và, qua `judge_build_id`, trong gói kho (mục 7 ở trên): so được bản judge của máy chấm với bản đã kiểm định.
