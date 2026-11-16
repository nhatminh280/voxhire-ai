# judge (bản nháp Task 2)

Judge chạy mã không tin cậy (lời giải ứng viên và lời giải trong bộ dữ liệu) mà **không cần container đặc quyền**. Bản này có lõi cô lập
(`jail` + `run_tests`), runner server qua unix socket và compose của runner. API (`judge-api`) do Task 4 thêm; README sẽ viết đủ ở Task 4.

## Cấu trúc đã có

| Đường dẫn | Việc |
|---|---|
| `jail/jail.c` | launcher C: rlimit, `oom_score_adj=1000`, `no_new_privs`, seccomp, đóng fd, `execve` |
| `runner/limits.py` | `Limits`, trần đọc pipe |
| `runner/execute.py` | `run_process` (một tiến trình, đọc pipe có trần, kill nhóm) và `run_tests(job)` (một job, tuần tự từng test) |
| `runner/languages.py` | `LANGS`: Python / JavaScript (function), Python 3 / C++17 / Java 17 (stdin), checker |
| `harness/` | `py_function.py`, `js_function.js`, `py_checker.py` (chạy trong jail, chỉ stdlib) |
| `runner/protocol.py` | khung 4 byte độ dài + JSON UTF-8; `send_job(sock, job, timeout_s)`; `RunnerUnavailable` (API đổi thành HTTP 503) |
| `runner/server.py` | `python -m judge.runner.server`: nghe `/run/judge/runner.sock` (0660), worker chạy `run_tests`, `ping`, dọn hậu duệ còn sót |
| `Dockerfile` | target `runtime` (python + node + jail) và `pipeline` (+ g++, JDK 17, pytest) |
| `compose.judge.yml`, `compose.pipeline.yml` | project `voxhire-judge`: `judge-runner` cứng hoá; overlay pipeline (4 worker, `exec`, ảnh pipeline) |
| `scripts/build.sh`, `scripts/up.sh`, `scripts/test-sandbox.sh` | dựng ảnh; bật / tắt stack (`up.sh prod\|pipeline\|down`); chạy `tests_sandbox` trong container cứng hoá |

```bash
judge/scripts/build.sh pipeline           # voxhire-judge:pipeline (runtime: voxhire-judge:runtime)
judge/scripts/test-sandbox.sh             # toàn bộ tests_sandbox; thêm một biểu thức -k làm đối số để lọc
```

`test-sandbox.sh` chạy với cờ cứng hoá của runner: `--network none --ipc none --read-only --user 10001:10000 --cap-drop ALL
--security-opt no-new-privileges --pids-limit 256 --memory 2g --tmpfs /work:rw,exec,nosuid,size=512m,uid=10001,gid=10000,mode=0750`
(thêm tmpfs `/run/judge` thuộc uid runner cho socket tạm của `test_server.py`; `tests_sandbox/conftest.py` khoá nó 0550 như production).
`compose.judge.yml` mang đúng các cờ này: `ipc: none` (không có /dev/shm, SysV IPC riêng) và `/work` là tmpfs thuộc uid runner mode 0750
(`run_tests` từ chối chạy nếu `/work` không thuộc uid của nó, vì nó phải khoá `/work` chỉ đọc trong lúc ứng viên chạy). Socket **không** nằm trong `/work`.

```bash
judge/scripts/up.sh pipeline    # build.sh pipeline + docker compose -p voxhire-judge -f compose.judge.yml -f compose.pipeline.yml up -d
                                # (overlay dùng thẻ `!override`: cần Docker Compose >= 2.24.4)
judge/scripts/up.sh down        # tắt stack (volume judge-sock giữ lại)
```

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
  không nhân ba theo cỡ khung. Bộ đệm nhận lớn dần theo dữ liệu thật đến, không cấp phát theo độ dài khai trong header.
- **Tuần tự theo mặc định.** Ứng viên của hai job chạy song song cùng uid 10001 nên không cô lập được nhau (thấy file, pipe, tiến trình của nhau);
  chấm thật phải tuần tự. Server từ chối khởi động với `JUDGE_WORKERS>1` trừ khi `JUDGE_ALLOW_PARALLEL=1` (chỉ overlay pipeline đặt, `JUDGE_WORKERS=4`:
  dây chuyền chạy mã trong bộ dữ liệu, không phải bài nộp). Nếu sau này cần chấm thật song song thì mỗi worker phải có uid riêng.
- Khởi động: `PR_SET_DUMPABLE=0`, `PR_SET_CHILD_SUBREAPER`, dọn `/work`, rồi `chmod 0750 /run/judge`, gỡ socket cũ, bind, socket 0660 (nhóm judge 10000
  để uid 10002 của API kết nối được), `chmod 0550 /run/judge`. Ứng viên cùng uid nhưng không chmod được (seccomp) nên không xoá / đổi tên / thay socket được.
- Sau mỗi job, khi không còn job nào chạy (nghĩa là ngay sau job nếu một worker), server SIGKILL mọi hậu duệ còn sót (quét `/proc/*/stat` theo chuỗi ppid),
  thu xác zombie và dọn `/work`, **rồi mới** trả kết quả. Với nhiều worker việc quét chờ lúc rảnh hoàn toàn để không giết job đang chạy.
- `run_tests` chạy trong luồng worker sống suốt đời server (jail dùng `PR_SET_PDEATHSIG`, gắn với luồng đã spawn nó).
- Khởi động ghi cảnh báo (không từ chối) nếu `/proc/sys/kernel/yama/ptrace_scope` là 0 hoặc không có.
- **Không `docker exec` vào runner dưới uid 10001, và compose không có healthcheck cho runner.** Một tiến trình `docker exec` chạy ngoài sandbox, cùng uid với ứng viên
  và dumpable: ứng viên đọc được `/proc/<pid>/{mem,environ,maps}` của nó và, khi `ptrace_scope = 0`, ghi đè được để chạy mã không bị seccomp. Server và `jail` đặt
  `PR_SET_DUMPABLE=0` nên không bị lộ như vậy. Cần vào runner thì dùng `docker exec -u 10002` (uid của API: nối được socket nhờ nhóm 10000, không cùng uid ứng viên).
  `GET /health` của `judge-api` (Task 4) ping qua socket thay cho healthcheck; `judge-api` nên `depends_on: condition: service_started`.
- Chỉ đọc `JUDGE_SOCKET` (mặc định `/run/judge/runner.sock`), `JUDGE_WORKERS`, `JUDGE_ALLOW_PARALLEL`; container runner không có `env_file` và không giữ khoá nào.

## Mô hình bảo vệ (tóm tắt)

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

- Cùng uid: không còn đường ghi ra ngoài thư mục của test trong `/work`; `/run/judge` (socket của runner) được server đặt 0550 sau khi bind,
  chmod / chown / xattr / mount bị seccomp chặn nên ứng viên không tự mở khoá được.
- Khoá `/work` có hiệu lực trong một tiến trình runner; nhiều job song song trong cùng tiến trình (`JUDGE_ALLOW_PARALLEL`) chỉ còn một khe ngắn lúc
  tạo / xoá thư mục và không dọn dư thừa khi còn job khác chạy.
- Thread mặc định của glibc dùng `RLIMIT_STACK` (256 MB) làm kích thước stack, nên Python / C++ (có `RLIMIT_AS = memory_mb + 128`) không
  tạo được thread nếu không đặt stack nhỏ (`threading.stack_size`).
- Node dùng stack mặc định của V8 (~10 800 khung đệ quy), không theo `RLIMIT_STACK`.
- Node và JVM không có `RLIMIT_AS`: giới hạn bộ nhớ là cờ runtime + luật `rss > memory_mb` + OOM killer của container (ứng viên có `oom_score_adj=1000`).
- `PR_SET_PDEATHSIG` gắn với *thread* đã spawn: server gọi `run_tests` từ luồng worker sống suốt đời, không từ luồng dùng một lần.
