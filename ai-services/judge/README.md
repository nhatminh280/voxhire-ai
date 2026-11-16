# judge

Judge chạy mã không tin cậy (bài làm của ứng viên, lời giải trong bộ dữ liệu) và chấm theo hợp đồng API mục 7.1
(`docs/orchestrator/hop-dong-api-v2.md`) mà **không cần container đặc quyền**. Hai thứ nói chuyện với nó: BE (chấm bài thi) và dây chuyền kiểm định kho đề
(`bank/`), cả hai qua `judge-api`; không ai nói chuyện thẳng với runner.

```
BE / bank/  ──HTTP 127.0.0.1:8765, X-Service-Key──▶  judge-api   (uid 10002, giữ khoá, không bao giờ chạy mã của ai)
                                                         │ unix socket /run/judge/runner.sock (volume judge-sock, nhóm 10000)
                                                         ▼
                                                    judge-runner (uid 10001, không mạng, không khoá) ──▶ jail ──▶ mã ứng viên
```

## Yêu cầu host

- Linux x86_64, Docker >= 20.10 (seccomp mặc định của Docker bật; jail nạp thêm bộ lọc của chính nó), cgroup v2, Docker Compose >= 2.24.4
  (overlay dùng thẻ `!override`, `env_file.required`).
- **Không** cần `privileged`, gVisor, user namespace hay bất kỳ capability nào: mọi container đều `cap_drop: [ALL]` + `no-new-privileges`.
- Khuyến nghị `kernel.yama.ptrace_scope >= 1` (runner ghi cảnh báo khi là 0). Điều chặn ứng viên đọc / ghi `/proc/<pid>/mem` của runner là `PR_SET_DUMPABLE=0`, không phải seccomp (seccomp chỉ chặn `ptrace` / `process_vm_*`); Yama là lớp thứ hai.
- RAM: runner 2 GiB (trần), API 768 MiB (prod) / 1,5 GiB (pipeline); xem "Bộ nhớ của API".

## Mô hình đe doạ và các lớp chặn

Kẻ tấn công là **mã của ứng viên** (hoặc mã trong bộ dữ liệu ở stack pipeline): chạy được tuỳ ý trong một tiến trình `jail` và muốn (1) ra mạng,
(2) đọc / ghi ngoài thư mục của test, (3) giết hoặc đọc bộ nhớ của runner, của job khác, (4) lấy `JUDGE_KEY`, (5) làm judge sập hoặc treo.
Khoá dịch vụ chỉ có ở `judge-api`, không có trong container runner; client (BE) là bên tin cậy giữ khoá.

| Lớp | Cơ chế | Chặn được gì |
|---|---|---|
| Container `judge-runner` | `network_mode: none`, `ipc: none`, rootfs `read_only`, `cap_drop: [ALL]`, `no-new-privileges`, uid 10001 không root, `pids_limit 256`, `mem_limit 2g` (không swap), `cpus`; `/work` là tmpfs riêng (0750, không `exec` ở prod); không `env_file`, không cổng, không healthcheck | không mạng và không IPC ở cấp container; ghi chỉ trong `/work`; không có khoá để lấy; fork bomb / ăn RAM bị cgroup chặn |
| Container `judge-api` | uid 10002, `read_only`, `cap_drop: [ALL]`, `no-new-privileges`, `pids_limit 128`, `mem_limit 768m`; chỉ publish `127.0.0.1:8765`; không chạy mã nào | lộ cổng ra ngoài host; API bị ép bộ nhớ khi bị gửi body lớn |
| `jail` (C, mỗi test một tiến trình) | rlimit (`CPU`, `AS` = bộ nhớ + 128 MB cho Python / C++, `FSIZE` 16 MB, `NOFILE` 64, `STACK`), `oom_score_adj=1000`, `no_new_privs`, nhóm tiến trình riêng, đóng mọi fd thừa, thư mục làm việc mới (0700) xoá sau test, môi trường con chỉ `PATH LANG PYTHONHASHSEED HOME`, hết giờ thì `SIGKILL` cả nhóm | treo / vòng lặp vô hạn, ăn bộ nhớ, ghi file lớn, rò rỉ biến môi trường, thứ còn sót giữa các test |
| seccomp (`jail.c`) | mặc định cho phép, chặn trả `EPERM`: `socket` (chỉ `socketpair(AF_UNIX)` cho JDK), `ptrace`, `process_vm_*`, `kcmp`, `pidfd_*`, `kill`/`tgkill`/`sched_*`/`prlimit64`/`setpriority` chỉ tới chính mình, `setsid`, `mount`/namespace/`pivot_root`/API mount mới, `bpf`, `perf_event_open`, `io_uring`, `userfaultfd`, `keyctl`, SysV IPC / mqueue, `F_SETOWN`/`F_SETSIG`/`O_ASYNC` (SIGIO tới tiến trình khác), `chmod`/`chown`/xattr (policy exec), `fork`/`vfork` và `clone` không phải thread (policy exec); kiến trúc lạ → kill | mạng, đọc / ghi bộ nhớ hay gửi tín hiệu tới runner và job khác, thoát sandbox qua namespace / mount, mở khoá `/work` hay `/run/judge` |
| runner (`execute.py`, `server.py`) | `PR_SET_DUMPABLE=0` (`/proc/<runner>/{mem,fd,environ}` thuộc root), `PR_SET_CHILD_SUBREAPER` + quét hậu duệ sau mỗi job, `/work` 0550 trong lúc ứng viên chạy (không tạo / đổi tên / xoá được gì ngoài thư mục của nó), mã và file biên dịch chỉ đọc, thư mục socket 0550 sau khi bind, đọc pipe có trần (`output` 16 MB, stdout đuôi 2 KB, stderr đuôi 8 KB), ngân sách byte của trả lời, một worker (chấm thật tuần tự) | ứng viên ghi giả kết quả (chỉ được coi là đáp án của chính nó), flood stdout, tiến trình mồ côi, job này nhìn thấy job kia |
| `judge-api` | khoá `X-Service-Key` (`hmac.compare_digest`) kiểm trước khi đọc body; body <= 16 MiB (prod; trần hợp đồng 64 MB) và <= 4 triệu giá trị JSON, cả hai kiểm TRƯỚC khi parse; `json.loads` chặt + pydantic strict + kiểm theo chữ ký; 422 chỉ có `loc` + `type`; so đáp án luôn ở API (không tin runner / ứng viên về đúng sai); `ok` chỉ khi giá trị trả về đúng kiểu và đúng đáp án | ứng viên tự khai `ok`, kiểu trả về lạ (`3.0` cho `int`, `True`, `NaN`, `set`), dữ liệu người dùng lọt vào thông báo lỗi |

Chi tiết từng lớp: xem "Chi tiết các lớp chặn của runner / jail" bên dưới và `jail/jail.c`.

## Chạy

```bash
judge/scripts/new-key.sh              # ghi judge/.env.judge (mode 600, git bỏ qua) với JUDGE_KEY ngẫu nhiên; KHÔNG in khoá; từ chối ghi đè (thêm --force)
judge/scripts/up.sh prod              # dựng ảnh runtime + bật stack chấm thật: 1 worker, 1 yêu cầu cùng lúc, /run_stdin tắt (404)
judge/scripts/up.sh pipeline          # ảnh pipeline (g++, JDK 17) + overlay: 4 worker, 4 yêu cầu cùng lúc, /run_stdin bật, API 1536m
judge/scripts/up.sh down              # tắt stack (giữ volume judge-sock)
curl -s http://127.0.0.1:8765/health  # {"ok":true,"runner":true}
```

`judge-api` từ chối khởi động khi `JUDGE_KEY` rỗng / thiếu (compose cho phép `up` / `config` / `down` khi chưa có file khoá; `up.sh` cảnh báo). Đổi khoá: `new-key.sh --force`
rồi `up.sh` lại. Không bao giờ `cat` / in `.env.judge`; code đọc khoá bằng `judge.client.load_key`.

```python
from judge.client import JudgeClient, load_key
judge = JudgeClient("http://127.0.0.1:8765", load_key("judge/.env.judge"))     # timeout_s=None: hạn chờ tính theo từng yêu cầu (cùng công thức với hạn job của server); đặt số để ghi đè
out = judge.run({"language": "python", "code": "...", "signature": {...}, "tests": [...], "time_limit_ms": 1500, "memory_mb": 256, "reveal": ["sample"]})
judge.run_stdin({...}); judge.version()          # JudgeUnavailable (503 / không nối được / quá hạn) và JudgeError (mã khác 200: .status, .detail)
```

Test (từ `ai-services/`; `pytest.ini` chỉ liệt kê test của app trong `testpaths`, nên `test/judge` và `test/bank` luôn phải truyền theo đường dẫn):

```bash
(ulimit -v 4000000; timeout 900 .venv/bin/python -m pytest test/judge test/bank -q)           # host: runner giả + FakeJudge, không docker (trừ ghi chú dưới)
judge/scripts/build.sh pipeline && judge/scripts/test-sandbox.sh                               # tests_sandbox trong container runner cứng hoá (dựng lại ảnh khi sửa code judge)
judge/scripts/up.sh pipeline                                                                   # e2e trên stack thật: bật stack pipeline rồi chạy marker judge_docker
(export JUDGE_URL=http://127.0.0.1:8765; ulimit -v 4000000; timeout 900 .venv/bin/python -m pytest test/judge -m judge_docker -q)   # JUDGE_KEY_FILE đổi đường dẫn khoá
judge/scripts/up.sh down
```

`test/judge/test_compose.py` gọi `docker compose config --format json --no-env-resolution` (chỉ đọc, không tạo gì) khi có docker CLI; không có thì các test đó tự skip. Test KHÔNG bao giờ giữ `JUDGE_KEY`:
`render_services` bỏ nó khỏi mọi `environment` ngay sau `json.loads`.

## API

Mọi POST cần header `X-Service-Key`. `/health` và `/version` không cần khoá.

### `POST /run`: chấm hàm (Python | JavaScript)

Request như hợp đồng 7.1: `language` (`python` | `javascript`), `code`, `signature` (`judge.types.Signature`), `tests` `[{id, group, inputs, expected?}]`,
`checker` (`exact` mặc định | `float` | `unordered` | `custom` + `code`), `time_limit_ms`, `memory_mb`, `reveal`. Trả lời: `{judge_version, results, groups, score, compile_error}`.

Kiểm request (sai → 422, thân `{"detail": [{"loc": [...], "type": "..."}]}`, **không** có `input` / `msg`, tối đa 50 lỗi): `code` <= 64 KB (byte UTF-8);
1-300 test; `id` 1-64 ký tự và không trùng; `group` thuộc `sample|basic|edge|large|custom`; số input bằng số tham số và đúng kiểu từng tham số (`bool` không phải `int`, `3.0`
không phải `int`, `int` nhận cho `float`, NaN / Infinity không hợp lệ); `expected` đúng kiểu `returns`, và **bắt buộc** với nhóm `sample|basic|edge|large` (thiếu / `null` → 422 `type: missing`, `loc: ["body","tests",i,"expected"]`; chỉ `custom` được vắng); `time_limit_ms` 100-20 000; `memory_mb` 32-1 024;
`reveal` chỉ chứa tên nhóm hợp lệ; `checker.type = custom` phải kèm `code` <= 64 KB; JavaScript: mọi số nguyên trong `inputs` / `expected` trong ±(2^53 − 1) (`judge.types.js_safe`).
Parse chặt (`json.loads` + `model_validate`, không phải `model_validate_json`): NaN / Infinity / -Infinity, surrogate lẻ (`"\ud800"` hay byte CESU-8), UTF-8 hỏng, số nguyên > 4300 chữ số làm cả body bị từ chối (`json_invalid`, `loc: ["body"]`).
`expected: null` **là** "không có expected" (BE Python phát `null` mặc định). Vì thiếu `expected` ở nhóm chấm điểm sẽ cho `ran`, rơi khỏi `groups` và làm `score` chuẩn hoá lại (một nhóm ẩn biến mất trong im lặng) nên chỉ
`custom` (input tự nhập) được vắng; dây chuyền muốn lấy giá trị thô thì gửi test nhóm `custom` và `custom` trong `reveal`.
Loại lỗi `type`: các mã của pydantic (`missing`, `int_type`, `literal_error`, `too_short`, `too_long`, `json_invalid`...) và `type_mismatch`, `wrong_arity`,
`unsafe_integer`, `duplicate_id`, `too_long` (mã quá cỡ). Khoá thừa trong body bị bỏ qua.

Luồng: khoá → body (> `JUDGE_MAX_BODY_BYTES`: 413) → số giá trị JSON (> 4 triệu: 413, chưa parse) → parse + kiểm request → `coerce` (int → float ở vị trí `float`) → job `function` → runner → với mỗi test:

| Runner | `status` của API |
|---|---|
| `ok` + `{"value": v}` đúng kiểu `returns`, test không có `expected` | `ran` (chỉ trả `got`) |
| `ok` + đúng kiểu + có `expected` | `ok` / `wrong` theo `checker` (custom: **một** job `check` cho cả lô các test đã chạy `ok` và có `expected`, dùng `checker.code`, hạn 10 s + 50 ms mỗi ca (tối đa 60 s). Checker ném ngoại lệ ở một ca thì ca đó `wrong`. Lô quá hạn / hết bộ nhớ (do `got` của ứng viên rơi vào đường chậm / lớn của checker) **không** là lỗi của judge: chạy lại **từng ca** (mỗi ca 10 s / 1024 MB) trong một hạn tổng ≈ một hạn lô, ca hỏng khi chạy riêng hoặc chưa tới trước hạn là `wrong`, các test khác chấm bình thường. Chỉ **lỗi của chính checker** (không biên dịch / nạp được hoặc thiếu `check`: harness thoát mã 4 = `load_error`; harness chết; trả sai hình) là lỗi của judge / gói kho: ghi một dòng đếm và trả **500** để BE báo `judge_error`) |
| `ok` nhưng không giải mã được `value`, thiếu `value`, sai kiểu (`3.0` cho `int`, `True` cho `int`, `NaN`, list lồng sai...) | `wrong`; nhóm trong `reveal` có `error: "kiểu trả về không khớp: cần <kiểu>"` |
| `timeout`, `memory`, `runtime_error` | giữ nguyên |
| `output_limit` (output quá trần hoặc hết ngân sách trả lời) | `runtime_error` |
| `ok` nhưng `{"value": ...}` có quá nhiều giá trị JSON (ngân sách 4 triệu giá trị cho cả request, tiêu theo thứ tự test; đếm trên văn bản thô, **không parse**) | `runtime_error`; nhóm trong `reveal` có `error: "output vượt giới hạn"`. Các test sau vẫn được thử với phần ngân sách còn lại |
| `load_error` ở **test thăm dò** | `compile_error`, **mọi** test `runtime_error`, các test còn lại không chạy. Thông điệp thật (<= 2 KB) chỉ khi test thăm dò thuộc nhóm trong `reveal`; không thì thông điệp hằng "không nạp được code (lỗi cú pháp hoặc thiếu hàm solution)" |
| `load_error` ở test khác | `runtime_error`; stderr của nó chỉ xuất hiện ở `error` khi test thuộc nhóm trong `reveal` |

"Không chạy tiếp" nhờ lượt thăm dò: **test đầu tiên thuộc nhóm trong `reveal`** (không có thì test 0) chạy một mình trong một job; nếu nạp được thì các test còn lại chạy trong job thứ hai (cùng một khe, ngân sách byte của
trả lời là của cả request). Chọn test revealed làm thăm dò vì mã ứng viên tự viết được thông điệp lỗi nạp (`print(repr(inputs), file=sys.stderr); os._exit(4)` là một `load_error` hợp lệ của runner): thăm dò là test ẩn thì
input ẩn lọt ra `compile_error`; với test revealed thì ứng viên chỉ nhận lại input mình đã thấy. `groups` đếm theo `judge.scoring.group_counts` trên các test **có `expected`** (không tính `ran`, cũng không tính test `custom`
không có expected dù nó trả sai kiểu), `score` theo `judge.scoring.score` (công thức một chỗ; ví dụ hợp đồng `88` là sai số học, công thức cho `87`;
`null` khi không có nhóm ẩn). Chỉ nhóm trong `reveal` mới có `got` / `expected`.

**Bổ sung so với hợp đồng 7.1 (đã duyệt, cần báo cho phiên chính):** với test trong nhóm `reveal`, và chỉ khi có: `error` (<= 2 KB đuôi stderr, hoặc câu "kiểu trả về không khớp...",
hoặc "output vượt giới hạn") và `stdout` (<= 2 KB đuôi stdout của ứng viên); `compile_error` là thông điệp nạp lỗi (cú pháp / thiếu hàm; chỉ khi thăm dò thuộc nhóm revealed, không thì thông điệp hằng) thay vì luôn `null`; `expected: null` = vắng, và nhóm chấm điểm bắt buộc có `expected`.

### `POST /run_stdin`: chấm chương trình stdin (chỉ dây chuyền kiểm định)

Chỉ có khi `JUDGE_STDIN=1` (overlay pipeline); tắt thì route không tồn tại (404, kể cả khi thiếu khoá). Request `{language: python3|cpp17|java17, code, tests: [{id, stdin}], time_limit_ms, memory_mb}`:
`code` <= 256 KB, 1-2 000 test, `id` không trùng, cùng giới hạn thời gian / bộ nhớ như `/run`. Trả lời `{judge_version, compile_error, results: [{id, status, time_ms, stdout, stderr}]}`;
`status` ∈ `ok|timeout|memory|runtime_error` (`output_limit` → `runtime_error`), `stdout` chỉ có ở test `ok` (<= 64 MiB cho cả request), `stderr` là đuôi 8 KB. Lỗi biên dịch: `compile_error` (<= 4 000 ký tự) và mọi test `runtime_error`.

### `GET /health`, `GET /version`

`/health`: API gửi runner `{"op": "ping"}` (runner trả lời ngay cả khi mọi worker bận, API không chiếm khe): `200 {"ok": true, "runner": true}` hoặc `503 {"ok": false, "runner": false}`
(trong <= 3 s). `/version`: `{judge_version, build_id, toolchains}` đọc từ `/opt/judge/BUILD.json` (`build_id` = hash cây `judge/` lúc dựng ảnh; `toolchains` = python, node, và g++ / java ở ảnh pipeline).

### Mã lỗi

| Mã | Khi nào |
|---|---|
| 401 | thiếu / sai `X-Service-Key` (kiểm trước khi đọc body) |
| 404 | `/run_stdin` khi `JUDGE_STDIN` không bật |
| 408 / 400 | body không nhận đủ trong 120 s / client bỏ giữa chừng |
| 413 | `Content-Length` hoặc số byte thực nhận > `JUDGE_MAX_BODY_BYTES` (mặc định 16 MiB, tối đa 64 MB); `/run` có > 4 triệu giá trị JSON (`,` + `[` + `{`), kiểm trước khi parse; khung job quá 128 MiB (`request too large for the runner`) |
| 422 | request sai (chỉ `loc` + `type`) |
| 503 | runner không tới được (không có socket, từ chối, hàng đợi đầy, đóng không trả lời) hoặc quá hạn job; tới trong vài ms với runner sập (connect unix socket thất bại ngay), không phải đợi hạn job |
| 500 | job do API dựng bị runner từ chối (lỗi của API), runner trả sai hình, job `check` của checker custom hỏng, hoặc lỗi nội bộ; thân chỉ `{"detail": "judge internal error"}` |

Hạn job gửi runner = Σ theo test (`time_limit_ms` + 1 s) + 20 s (biên dịch / nạp) + 30 s: runner **không** huỷ job đang chạy khi API bỏ đi, nên API không bỏ sớm hơn.

## Cấu hình

| Biến | Container | Ý nghĩa |
|---|---|---|
| `JUDGE_KEY` | api (từ `env_file: .env.judge`) | khoá dịch vụ; rỗng → từ chối khởi động |
| `JUDGE_SOCKET` | api, runner | mặc định `/run/judge/runner.sock` |
| `JUDGE_STDIN` | api | `1` bật `/run_stdin` (chỉ overlay pipeline) |
| `JUDGE_API_CONCURRENCY` | api | số yêu cầu chấm cùng lúc (1-32): prod 1, pipeline 4. API chạy **một** tiến trình uvicorn (semaphore nằm trong tiến trình) |
| (hằng) `MAX_BODY_VALUES`, `MAX_OUTPUT_VALUES` | api | cùng 4 000 000, trong `judge/jsonsize.py` (stdlib; `count_json_values`). Task 6 dùng đúng hàm này để chia lô |
| `JUDGE_MAX_BODY_BYTES` | api | trần byte của body: mặc định 16 MiB (prod, đặt tường minh trong compose); overlay pipeline 8 MiB (4 yêu cầu cùng lúc trong 1536m); tối đa 64 MiB (trần hợp đồng) |
| `JUDGE_WORKERS`, `JUDGE_ALLOW_PARALLEL` | runner | prod 1 (chấm thật tuần tự); pipeline 4 + `JUDGE_ALLOW_PARALLEL=1` |

Khe `JUDGE_API_CONCURRENCY` được xin **trước** khi đọc body: tối đa N body (+ bản parse) tồn tại cùng lúc; hàng chờ chỉ là coroutine rỗng. Mỗi yêu cầu `/run` đã có khoá và đã qua khe thì parse /
chấm trong luồng riêng (event loop không bị chặn, `/health` luôn trả lời).

## Bộ nhớ của API

Mọi job mang `result_budget_bytes` (32 MiB cho `/run`, 64 MiB cho `/run_stdin`, 1 MiB cho job `check`): runner cắt trả lời theo byte đã mã hoá, test không còn vừa thì `output_limit`
(→ `runtime_error`). **Nhưng byte không phải thứ tốn bộ nhớ**: JSON được parse thành đối tượng Python và chi phí tỉ lệ với **số giá trị JSON**, phụ thuộc hình dạng (`[0],` là 5 byte cho 2 giá trị, ~110 byte
đối tượng). Có hai đường parse dữ liệu không tin cậy, và cả hai đều bị chặn theo số giá trị bằng cùng một hàm (`judge/jsonsize.py`: `count(",") + count("[") + count("{")` trên văn bản thô, trước khi parse):

1. **Body vào** (`/run`): <= `MAX_BODY_VALUES` = 4 000 000 (413 trước khi parse) và <= `JUDGE_MAX_BODY_BYTES` (16 MiB prod, 8 MiB pipeline). Do client (BE / dây chuyền) kiểm soát.
2. **Output của ứng viên** (`{"value": ...}` trên fd 3, tới 16 MiB mỗi test): tổng <= `MAX_OUTPUT_VALUES` = 4 000 000 cho cả request, tiêu theo thứ tự test; test vượt phần còn lại là `runtime_error` và
   **không bị parse**. Đường này do **ứng viên** kiểm soát: yêu cầu vài trăm byte `return [[0]] * 3_200_000` ở hai test ẩn từng khiến API giải mã cả hai (6,4 triệu giá trị mỗi output) và tăng **+963 MiB** (vượt 768m, OOM).
   Ngoài ngân sách: `coerce` (sao chép cây) chỉ chạy khi kiểu trả về có `float`; `got` của test không thuộc nhóm `reveal` và không chờ checker custom được thả ngay sau khi so, trước khi giải mã test kế tiếp; job `check`
   dựng từ văn bản JSON sẵn có của `inputs` (không giữ bản đã parse).

Đo (đỉnh RSS tăng thêm của toàn đường `POST /run`, một test, runner giả, gồm bản sao của TestClient):

| Hình dạng input, body 6 MiB | Trước (`model_validate_json`) | Sau (`json.loads` + `model_validate`, thả bản parse trước khi chờ runner) |
|---|---|---|
| cạnh `[1234,5678],` (`list[list[int]]`) | 258 MiB (43x) | 102 MiB (17x) |
| `[7],` | 666 MiB (111x) | 176 MiB (29x) |
| `[1,2],` | 446 MiB (74x) | 123 MiB (21x) |
| chuỗi `"ab",` | 115 MiB (19x) | 86 MiB (14x) |
| float `1.5,` | 118 MiB (20x) | 92 MiB (15x) |
| số nguyên rời | 60 MiB (10x) | 48 MiB (8x) |

| Output của ứng viên (`list[list[int]]` nếu không ghi khác) | Trước | Sau |
|---|---|---|
| 2 test ẩn x 15,3 MiB (6,4 triệu giá trị mỗi output) | +963 MiB | +4 MiB (cả hai `runtime_error`, không parse) |
| 2 test ẩn x 7,2 MiB (3 triệu giá trị mỗi output) | +457 MiB (giữ cả hai) | +149 MiB (test 1 so xong rồi thả; test 2 vượt phần còn lại của ngân sách) |
| 1 test ẩn 9,3 MiB (3,9 triệu giá trị, sát ngân sách) | +402 MiB | +208 MiB |
| 2 test `sample` (revealed, giữ `got` để trả về) 4,5 MiB, 1,9 triệu giá trị mỗi output | +283 MiB | +225 MiB (gồm bản JSON của phản hồi) |
| `list[string]` 11,4 MiB (2 triệu giá trị) / `list[float]` 9,5 MiB (2 triệu) / `list[int]` 15,4 MiB (1,8 triệu) | +137 / +106 / +82 MiB | +107 / +106 / +68 MiB |

Body danh sách cạnh 15,6 MiB (sát trần prod 16 MiB, 3,9 triệu giá trị): trước +641 MiB (vượt 768m: cgroup giết `judge-api`), sau +256 MiB (test hồi quy
`test_edge_list_body_at_the_cap_stays_within_the_memory_budget` chặn ở 400 MiB; `test_output_larger_than_the_value_budget_cannot_exhaust_api_memory` và `test_outputs_under_the_budget_are_decoded_one_at_a_time`
chặn đường output ở 150 / 330 MiB). **Chọn 4 triệu cho cả hai ngân sách** (đầu trên của khoảng 2-4 triệu): chi phí xấu nhất đo được trên toàn đường là ~72 byte mỗi giá trị cho body (chuỗi 2 ký tự 72, cạnh 66-68,
`[7]` 58) và ~59 byte cho output (lồng nhau 53, kèm bản JSON của phản hồi 59, chuỗi 53, float 53, số nguyên rời 38), nên 4 triệu giá trị ≤ ~290 MiB mỗi yêu cầu cho mỗi pha; hai pha nối tiếp nhau (body được thả
trước khi chờ runner) nên đỉnh của một yêu cầu là max chứ không phải tổng. Nền ~60 MiB: prod 1 khe ≈ 350 MiB trong 768m; pipeline 4 khe x 290 + 60 ≈ 1,2 GiB trong 1536m. Một test hợp lệ trả được tới ~4 triệu giá trị
(vd. 1 triệu cạnh) ở một request; 4 triệu là trần của CẢ request, nên một lô nhiều test trả output lớn sẽ có test cuối bị `runtime_error`: bộ chia lô phải đếm bằng `count_json_values`.
Đo thật trong container (`memory.peak` của cgroup, gồm nền ~35 MiB): prod (16 MiB) cạnh 14,9 MiB / 3,9 triệu giá trị → 286 MiB; pipeline (8 MiB) `[7],` 7,2 MiB / 3,8 triệu giá trị → 238 MiB.
`/run_stdin` không đếm giá trị (không có trường `Any`, stdout là văn bản không parse; dấu phẩy trong `stdin` / `code` là văn bản) mà chỉ chặn theo byte; với stdout 40 MB đỉnh của API là 150 MiB.

## Cấu trúc đã có

| Đường dẫn | Việc |
|---|---|
| `api/models.py`, `service.py`, `app.py` | `POST /run`, `/run_stdin`, `GET /health`, `/version`: mô hình request (pydantic strict), luồng chấm, FastAPI (`create_app(runner, key, allow_stdin)`, `app_from_env`) |
| `client.py` | `JudgeClient` (`run`, `run_stdin`, `version`), `load_key`; chỉ cần httpx |
| `types.py`, `checker.py`, `custom_check.py`, `scoring.py` | kiểu chữ ký, so đáp án (`exact` / `float` / `unordered` / `custom`), công thức điểm |
| `jail/jail.c` | launcher C: rlimit, `oom_score_adj=1000`, `no_new_privs`, seccomp, đóng fd, `execve` |
| `runner/limits.py` | `Limits`, trần đọc pipe |
| `runner/execute.py` | `run_process` (một tiến trình, đọc pipe có trần, kill nhóm) và `run_tests(job)` (một job, tuần tự từng test) |
| `runner/languages.py` | `LANGS`: Python / JavaScript (function), Python 3 / C++17 / Java 17 (stdin), checker |
| `harness/` | `py_function.py`, `js_function.js`, `py_checker.py` (chạy trong jail, chỉ stdlib) |
| `runner/protocol.py` | khung 4 byte độ dài + JSON UTF-8; `send_job(sock, job, timeout_s)`; `RunnerUnavailable` (API đổi thành 503), `RunnerRejected` |
| `runner/server.py` | `python -m judge.runner.server`: nghe `/run/judge/runner.sock` (0660), worker chạy `run_tests`, `ping`, dọn hậu duệ còn sót |
| `Dockerfile` | target `runtime` (python + node + jail) và `pipeline` (+ g++, JDK 17, pytest) |
| `compose.judge.yml`, `compose.pipeline.yml` | project `voxhire-judge`: `judge-runner` + `judge-api` cứng hoá; overlay pipeline (4 worker, `exec`, ảnh pipeline, `/run_stdin`) |
| `scripts/build.sh`, `up.sh`, `new-key.sh`, `test-sandbox.sh` | dựng ảnh; bật / tắt stack (`up.sh prod\|pipeline\|down`); tạo khoá; chạy `tests_sandbox` trong container cứng hoá |

```bash
judge/scripts/build.sh pipeline           # voxhire-judge:pipeline (runtime: voxhire-judge:runtime)
judge/scripts/test-sandbox.sh             # toàn bộ tests_sandbox; thêm một biểu thức -k làm đối số để lọc
```

`test-sandbox.sh` chạy với cờ cứng hoá của runner: `--network none --ipc none --read-only --user 10001:10000 --cap-drop ALL
--security-opt no-new-privileges --pids-limit 256 --memory 2g --tmpfs /work:rw,exec,nosuid,size=512m,uid=10001,gid=10000,mode=0750`
(thêm tmpfs `/run/judge` thuộc uid runner cho socket tạm của `test_server.py`; `tests_sandbox/conftest.py` khoá nó 0550 như production).
`compose.judge.yml` mang đúng các cờ này: `ipc: none` (không có /dev/shm, SysV IPC riêng) và `/work` là tmpfs thuộc uid runner mode 0750
(`run_tests` từ chối chạy nếu `/work` không thuộc uid của nó, vì nó phải khoá `/work` chỉ đọc trong lúc ứng viên chạy). Socket **không** nằm trong `/work`.

`up.sh` dùng `docker compose -p voxhire-judge -f compose.judge.yml [-f compose.pipeline.yml]`; overlay dùng thẻ `!override` nên cần Docker Compose >= 2.24.4. `up.sh` / `build.sh`
chỉ đụng ảnh `voxhire-judge:*` và project `voxhire-judge`, không chạm gì của stack khác.

## Runner server

- Khung: 4 byte độ dài big-endian + JSON UTF-8, một yêu cầu và một trả lời mỗi kết nối. Khung sai (độ dài 0, quá 128 MB, không phải JSON object,
  đứt giữa chừng, im lặng quá 30 s) thì server đóng kết nối không trả lời; job đúng khung nhưng sai nội dung thì trả `{"error": "..."}`.
  `{"op": "ping"}` → `{"ok": true, "workers": n, "busy": k}` (trả lời ngay cả khi mọi worker đang bận).
- `send_job` ném `RunnerUnavailable` khi không kết nối được (không có socket, từ chối, thiếu quyền), runner đóng kết nối không trả lời hoặc quá
  `timeout_s`; khi runner trả `{"error": ...}` (job không hợp lệ / lỗi lúc chạy) thì ném `RunnerRejected`, lớp con của `RunnerUnavailable`, để API phân biệt
  "job sai" với "runner sập". Job bị client bỏ rơi (đóng kết nối) khi còn xếp hàng thì không được chạy.
- **Trần byte của trả lời.** Mỗi trả lời job có ngân sách 256 MiB tính theo byte ĐÃ MÃ HOÁ JSON (`RESULT_BUDGET_BYTES`): một byte điều khiển thành `\u00XX`
  (6 byte), nên đếm ký tự như `JOB_OUTPUT_BUDGET` của Task 2 chưa đủ. Server tính từng test theo độ dài mã hoá của nó; test nào không còn vừa thì bỏ `output` và đổi
  thành `output_limit` trước khi dựng khung. Khung được mã hoá và gửi theo luồng (chuỗi cắt lát 1 Mi ký tự), không bao giờ dựng nguyên khối, nên đỉnh bộ nhớ
  không nhân ba theo cỡ khung. Bộ đệm nhận lớn dần theo dữ liệu thật đến, không cấp phát theo độ dài khai trong header. `send_job` chỉ nhận khung trả lời tới `result_budget_bytes` của chính job
  + 2 MiB dư (`protocol.reply_limit`; job không khai thì 256 MiB + 2 MiB; `ping` 2 MiB), không còn 512 MiB: header khai khung lớn hơn bị từ chối ngay (`RunnerUnavailable`) thay vì để API 768 MiB nhận.
- **Tuần tự theo mặc định.** Ứng viên của hai job chạy song song cùng uid 10001 nên không cô lập được nhau (thấy file, pipe, tiến trình của nhau);
  chấm thật phải tuần tự. Server từ chối khởi động với `JUDGE_WORKERS>1` trừ khi `JUDGE_ALLOW_PARALLEL=1` (chỉ overlay pipeline đặt, `JUDGE_WORKERS=4`:
  dây chuyền chạy mã trong bộ dữ liệu, không phải bài nộp). Nếu sau này cần chấm thật song song thì mỗi worker phải có uid riêng.
- Khởi động: `PR_SET_DUMPABLE=0`, `PR_SET_CHILD_SUBREAPER`, dọn `/work`, rồi `chmod 0750 /run/judge`, gỡ socket cũ, bind, socket 0660 (nhóm judge 10000
  để uid 10002 của API kết nối được), `chmod 0550 /run/judge`. Ứng viên cùng uid nhưng không chmod được (seccomp) nên không xoá / đổi tên / thay socket được.
- Sau mỗi job, khi không còn job nào chạy (nghĩa là ngay sau job nếu một worker), server SIGKILL mọi hậu duệ còn sót (quét `/proc/*/stat` theo chuỗi ppid),
  thu xác zombie và dọn `/work`, **rồi mới** trả kết quả. Với nhiều worker việc quét chờ lúc rảnh hoàn toàn để không giết job đang chạy.
- `run_tests` chạy trong luồng worker sống suốt đời server (jail dùng `PR_SET_PDEATHSIG`, gắn với luồng đã spawn nó).
- Khởi động ghi cảnh báo (không từ chối) nếu `/proc/sys/kernel/yama/ptrace_scope` là 0 hoặc không có. Lời cảnh báo nói rõ lớp bảo vệ còn lại là `PR_SET_DUMPABLE=0` của runner / server / jail (không phải seccomp) và đừng chạy tiến trình dumpable nào dưới uid 10001.
- **Không `docker exec` vào runner dưới uid 10001, và compose không có healthcheck cho runner.** Một tiến trình `docker exec` chạy ngoài sandbox, cùng uid với ứng viên
  và dumpable: ứng viên đọc được `/proc/<pid>/{mem,environ,maps}` của nó và, khi `ptrace_scope = 0`, ghi đè được để chạy mã không bị seccomp. Server và `jail` đặt
  `PR_SET_DUMPABLE=0` nên không bị lộ như vậy. Cần vào runner thì dùng `docker exec -u 10002` (uid của API: nối được socket nhờ nhóm 10000, không cùng uid ứng viên).
  `GET /health` của `judge-api` ping qua socket thay cho healthcheck; `judge-api` dùng `depends_on: condition: service_started`.
- Job có thể mang `result_budget_bytes` (số nguyên dương): runner dùng `min(trường, 256 MiB)` làm ngân sách byte đã mã hoá của trả lời (API đặt 32 MiB cho `/run`,
  64 MiB cho `/run_stdin`, để bộ nhớ của chính nó bị chặn); thiếu trường thì dùng trần 256 MiB.
- Chỉ đọc `JUDGE_SOCKET` (mặc định `/run/judge/runner.sock`), `JUDGE_WORKERS`, `JUDGE_ALLOW_PARALLEL`; container runner không có `env_file` và không giữ khoá nào.

## Chi tiết các lớp chặn của runner / jail

Ứng viên chạy cùng uid với runner, nên mọi đường chạm tới runner phải bị chặn ở seccomp (không `socket`, `ptrace`, `pidfd_*`,
`kill` chỉ tới chính mình, không `fork`; không đặt chủ sở hữu SIGIO của fd (`F_SETOWN`, `FIOSETOWN`...); `setpriority` / `sched_*` / `prlimit64`
chỉ lên chính mình; không SysV IPC / mqueue; không `chmod` / `chown` / xattr), và runner đặt `PR_SET_DUMPABLE=0` để `/proc/<runner>/{mem,fd,environ}` thuộc root.
Mỗi test một tiến trình `jail` trong nhóm tiến trình riêng và một thư mục làm việc mới (`/work/t-*`, 0700, xoá sau test). Trong lúc ứng viên chạy
`/work` là 0550 (không tạo / đổi tên / xoá được gì ngoài thư mục của nó), thư mục job và file mã là chỉ đọc; giữa các test runner mở lại `/work` (0750)
và xoá mọi thứ không thuộc job đang chạy. Môi trường con chỉ có `PATH`, `LANG`, `PYTHONHASHSEED`, `HOME`. Hết giờ thì runner kill cả nhóm bằng `SIGKILL`.
Runner chỉ giữ `output` của test `ok`, tối đa 256 MB cho cả job (quá thì test đó là `output_limit`). Python chạy bằng `-s -S -P -B` (không dùng `-I`
vì nó bỏ qua `PYTHONHASHSEED`).

## Thời gian khởi động (đo Task 2)

Đo trong container cứng hoá như trên (host 20 lõi), 20 lần mỗi ngôn ngữ, chương trình "hello" nhỏ nhất; `time_ms` là wall từ lúc spawn
`jail` tới lúc tiến trình thoát (đã gồm dựng jail + nạp seccomp + khởi động runtime). Bước biên dịch chỉ trả một lần cho cả job.

| Ngôn ngữ | Chạy một test (median, min–max) | Biên dịch (một lần / job) | RSS nền |
|---|---|---|---|
| Python function (`python3 -s -S -P -B` + harness) | 17 ms (13–19) | không | 10 MB |
| JavaScript function (`node` + harness) | 21 ms (17–24) | không | 40 MB |
| Python 3 stdin | 16 ms (13–19) | không | 9 MB |
| C++17 stdin (`g++ -O2`) | 5 ms (3–6) | ~40 ms | 2 MB |
| Java 17 stdin (`java -Xss64m -XX:+UseSerialGC`) | 28 ms (23–37) | ~285 ms (`javac`) | 36 MB |

Tham chiếu không qua jail: `python3 -c pass` 11 ms, `node -e 0` 17 ms, `java -version` 25 ms. Jail + nạp seccomp thêm khoảng 4 ms mỗi lần chạy
(fork + ~600 rule libseccomp, phần lớn là các rule "chỉ lên chính mình" cho `kill` / `sched_*` / `prlimit64` / `setpriority`); `true` chạy qua jail mất 4 ms,
chạy trực tiếp 0.3 ms. Số đo ở vòng 1 (Task 2) trước khi thêm các rule này là 2 ms cho C++ hello; máy đo dùng chung với các phiên khác nên dao động vài ms.
Harness Python tự đọc JSON bằng module C `_json` và tự ghi cho các kiểu API cho phép vì `import json` kéo theo `re` + `enum`
(~35 ms): bỏ nó đưa một test function Python từ 58 ms xuống ~17 ms.

Ảnh: `voxhire-judge:runtime` 284 MB, `voxhire-judge:pipeline` 837 MB.

## Giới hạn đã biết

- **Cùng uid giữa các worker (chỉ stack pipeline).** Ứng viên của hai job chạy song song cùng uid 10001 nên thấy được file, pipe, tiến trình của nhau. Vì vậy chấm thật chạy
  `JUDGE_WORKERS=1` (runner từ chối khởi động với nhiều worker trừ khi `JUDGE_ALLOW_PARALLEL=1`, chỉ overlay pipeline đặt; dây chuyền chỉ chạy mã trong bộ dữ liệu / lời giải do Claude viết).
  Chấm thật song song sau này cần uid riêng cho mỗi worker.
- **Bộ nhớ của API.** Ngân sách trả lời được chặn (32 / 64 MiB); body vào bị chặn theo byte (16 MiB prod, 8 MiB pipeline) và theo số giá trị JSON (4 triệu), **output của ứng viên cũng bị chặn theo số giá trị (4 triệu cho cả request)**,
  nên một yêu cầu tốn tối đa ~290 MiB ở mỗi pha (xem "Bộ nhớ của API"). Trần hợp đồng 64 MB là trần cứng; `JUDGE_MAX_BODY_BYTES` chỉ hạ được thấp hơn. Một body hợp lệ nhưng lớn hơn trần mới (vd. 20 MiB) nhận 413, không phải chấm.
- Một lần chấm giữ một khe cho tới khi job xong: runner không huỷ job khi API / client bỏ đi, nên yêu cầu bị client bỏ vẫn chiếm khe tới hạn của nó (Σ thời gian + 50 s).
- Checker custom chạy cả lô trong một job `check` (hạn 10 s + 50 ms mỗi ca, tối đa 60 s). Một `got` của ứng viên làm lô quá hạn / hết bộ nhớ thì các ca được chạy lại từng cái (10 s / 1024 MB mỗi ca, hạn tổng ≈ một hạn lô): ca hỏng
  hoặc chưa tới là `wrong`, nên ứng viên không ép được `judge_error`; đổi lại một ca chậm đứng trước có thể làm các ca sau chưa tới hạn (`wrong`) — chỉ ảnh hưởng chính ứng viên đó. Checker không nạp được (hoặc thiếu `check`) → harness thoát
  mã 4 → `load_error` → 500 (BE báo `judge_error`), không phải "mọi ca wrong"; gói kho phải qua kiểm định trước khi dùng. Checker là mã trong gói kho, vẫn chạy trong jail, không có quyền gì hơn ứng viên.
- `expected: null` = vắng; nhóm `sample|basic|edge|large` bắt buộc có `expected` (422), để một lỗi của BE không biến test ẩn thành `ran` rồi bị bỏ khỏi điểm trong im lặng. Thông điệp lỗi nạp do ứng viên tự viết được nên
  chỉ tin ở test revealed (xem trên).
- API không có TLS và xác thực chỉ bằng khoá dùng chung; cổng chỉ publish ở `127.0.0.1`. Đưa ra ngoài host thì phải đặt sau mạng nội bộ / proxy.
- `judge-api` ở mạng mặc định của compose (cần để publish cổng) nên container có đường ra ngoài; nó không chạy mã của ai và là nơi duy nhất giữ khoá. Runner mới là `network_mode: none`.
- Ứng viên cùng uid với runner nhưng không còn đường ghi ra ngoài thư mục của test trong `/work`; `/run/judge` (socket của runner) được server đặt 0550 sau khi bind,
  chmod / chown / xattr / mount bị seccomp chặn nên ứng viên không tự mở khoá được.
- Khoá `/work` có hiệu lực trong một tiến trình runner; nhiều job song song trong cùng tiến trình (`JUDGE_ALLOW_PARALLEL`) chỉ còn một khe ngắn lúc
  tạo / xoá thư mục và không dọn dư thừa khi còn job khác chạy.
- Thread mặc định của glibc dùng `RLIMIT_STACK` (256 MB) làm kích thước stack, nên Python / C++ (có `RLIMIT_AS = memory_mb + 128`) không
  tạo được thread nếu không đặt stack nhỏ (`threading.stack_size`).
- **Đệ quy Node.** `--stack-size` là cờ của V8 và không tự theo `RLIMIT_STACK`: mặc định V8 (~984 KB) chỉ ~10 800 tầng. Runner đặt `--stack-size=131072` (128 MiB = nửa `RLIMIT_STACK` 256 MiB của jail;
  đo trong container: 262144 KB = bằng rlimit thì SIGSEGV, 245760 chạy nhưng không chừa chỗ cho phần native V8; `NODE_STACK_KB` trong `runner/languages.py`). Đo với 128 MiB: hàm một tham số 10^6 tầng
  chạy, hàm có mảng / đối tượng cục bộ mỗi tầng 2×10^5 tầng chạy (RSS ~120 MB), 10^6 tầng thì `RangeError` (`runtime_error`), không SIGSEGV. Sandbox test: đệ quy 2×10^5 tầng trả `ok`.
- **Heap Node.** `--max-old-space-size = memory_mb − 64` (tối thiểu 32): RSS của Node cao hơn heap V8 ~65-90 MB nên với trần = `memory_mb` V8 chỉ abort khi RSS đã ~340 MB (`memory_mb` 256); với −64 chương trình
  ăn heap vô hạn bị abort (SIGABRT, `JavaScript heap out of memory`) ở RSS ≈ `memory_mb`, khớp luật `rss > memory_mb`. Chương trình giữ 175-190 MB heap (`memory_mb` 256) vẫn có thể vượt luật RSS (`memory`): đó là ranh giới
  chủ ý, không phải lỗi. `memory_mb` < 64 không dùng được cho JavaScript (Node tự đã ~40 MB RSS).
- Node và JVM không có `RLIMIT_AS`: giới hạn bộ nhớ là cờ runtime + luật `rss > memory_mb` + OOM killer của container (ứng viên có `oom_score_adj=1000`).
- **`unordered` so phần tử `float` chính xác.** `checker.type = unordered` so hai danh sách như multiset (đếm phần tử bằng khoá băm), phần tử `float` khớp CHÍNH XÁC (không dung sai). Bài có `list[float]` mà thứ tự đáp án tuỳ ý phải dùng
  `custom` (hoặc `float` nếu thứ tự cố định); dây chuyền kiểm định sẽ lộ ra (lời giải đúng bị loại nhầm ở bước 6).
- **Luồng của ứng viên có thể dùng hết `pids_limit` (256, cả container runner) trong chính job của nó.** Trong lúc đó `Thread.start` của runner cho một kết nối MỚI có thể thất bại: runner không sập, kết nối đó
  không được phục vụ (client / API nhận 503; `GET /health` cũng có thể 503 đúng khoảnh khắc ấy). Hết job, `jail` bị kill cả nhóm và pids được trả lại. Prod chạy một job một lúc nên chỉ chính job đó chịu.
- **`calibrate` đo tập hẹp hơn `verify` (M4).** `verify` đo `ref_a` trên nhóm `large` CỘNG mọi input `stress_large`; `calibrate` chỉ có nhóm `large` cuối cùng trong gói (input stress không nằm trong gói). Trên cùng một máy
  giới hạn đã calibrate ≤ giới hạn đã kiểm định; BAO-CAO có caveat này. Gói còn ghi `judge_build_id` (bản judge đã kiểm định, mọi bài trong gói phải cùng bản; `build` từ chối trộn): `calibrate` ghi
  `build_id_warning` vào kết quả và in một dòng `warning:` khi judge của máy chấm là bản khác (hoặc gói không ghi).
- **Chạy MỘT `verify` một lúc** (một `judge` một lúc cho cả dây chuyền). `measure_time` giả định judge rảnh (đo giờ trên máy đang chấm việc khác cho số đo lớn hơn thật, giới hạn thời gian cao hơn cần); hai `verify` song song
  hoặc `verify` cùng lúc với `calibrate` / chấm thật làm giới hạn đo ra không tin được.
- `PR_SET_PDEATHSIG` gắn với *thread* đã spawn: server gọi `run_tests` từ luồng worker sống suốt đời, không từ luồng dùng một lần.
