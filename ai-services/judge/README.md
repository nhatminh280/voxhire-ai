# judge (bản nháp Task 2)

Judge chạy mã không tin cậy (lời giải ứng viên và lời giải trong bộ dữ liệu) mà **không cần container đặc quyền**. Bản này mới có lõi cô lập:
`jail` + `run_tests`. API, socket server và compose do Task 3–4 thêm; README sẽ viết đủ ở Task 4.

## Cấu trúc đã có

| Đường dẫn | Việc |
|---|---|
| `jail/jail.c` | launcher C: rlimit, `oom_score_adj=1000`, `no_new_privs`, seccomp, đóng fd, `execve` |
| `runner/limits.py` | `Limits`, trần đọc pipe |
| `runner/execute.py` | `run_process` (một tiến trình, đọc pipe có trần, kill nhóm) và `run_tests(job)` (một job, tuần tự từng test) |
| `runner/languages.py` | `LANGS`: Python / JavaScript (function), Python 3 / C++17 / Java 17 (stdin), checker |
| `harness/` | `py_function.py`, `js_function.js`, `py_checker.py` (chạy trong jail, chỉ stdlib) |
| `Dockerfile` | target `runtime` (python + node + jail) và `pipeline` (+ g++, JDK 17, pytest) |
| `scripts/build.sh`, `scripts/test-sandbox.sh` | dựng ảnh; chạy `tests_sandbox` trong container cứng hoá |

```bash
judge/scripts/build.sh pipeline           # voxhire-judge:pipeline (runtime: voxhire-judge:runtime)
judge/scripts/test-sandbox.sh             # toàn bộ tests_sandbox; thêm một biểu thức -k làm đối số để lọc
```

`test-sandbox.sh` chạy với đúng cờ cứng hoá của runner: `--network none --read-only --user 10001:10000 --cap-drop ALL
--security-opt no-new-privileges --pids-limit 256 --memory 2g --tmpfs /work:rw,exec,nosuid,size=512m`.

## Mô hình bảo vệ (tóm tắt)

Ứng viên chạy cùng uid với runner, nên mọi đường chạm tới runner phải bị chặn ở seccomp (không `socket`, `ptrace`, `pidfd_*`,
`kill` chỉ tới chính mình, không `fork`...), và runner đặt `PR_SET_DUMPABLE=0` để `/proc/<runner>/{mem,fd,environ}` thuộc root.
Mỗi test một tiến trình `jail` trong nhóm tiến trình riêng và một thư mục làm việc mới (`/work/t-*`, 0700, xoá sau test). Môi trường con chỉ
có `PATH`, `LANG`, `PYTHONHASHSEED`, `HOME`. Hết giờ thì runner kill cả nhóm bằng `SIGKILL`.

## Thời gian khởi động (đo Task 2)

Đo trong container cứng hoá như trên (host 20 lõi), 20 lần mỗi ngôn ngữ, chương trình "hello" nhỏ nhất; `time_ms` là wall từ lúc spawn
`jail` tới lúc tiến trình thoát (đã gồm dựng jail + nạp seccomp + khởi động runtime). Bước biên dịch chỉ trả một lần cho cả job.

| Ngôn ngữ | Chạy một test (median, min–max) | Biên dịch (một lần / job) | RSS nền |
|---|---|---|---|
| Python function (`python3 -I -S -B` + harness) | 14 ms (12–18) | không | 10 MB |
| JavaScript function (`node` + harness) | 17 ms (14–21) | không | 40 MB |
| Python 3 stdin | 12 ms (10–21) | không | 9 MB |
| C++17 stdin (`g++ -O2`) | 2 ms (2–3) | ~35 ms | 1 MB |
| Java 17 stdin (`java -Xss64m -XX:+UseSerialGC`) | 24 ms (21–34) | ~245 ms (`javac`) | 36 MB |

Tham chiếu không qua jail: `python3 -I -S -B -c pass` 10 ms, `node -e 0` 15 ms, `java -version` 24 ms. Jail thêm vài ms (một lần fork + nạp
~300 lệnh BPF). Harness Python tự đọc JSON bằng module C `_json` và tự ghi cho các kiểu API cho phép vì `import json` kéo theo `re` + `enum`
(~35 ms): bỏ nó đưa một test function Python từ 58 ms xuống 14 ms.

Ảnh: `voxhire-judge:runtime` 284 MB, `voxhire-judge:pipeline` 837 MB.

## Giới hạn đã biết

- Cùng uid: ứng viên của test này không được chạm tới runner, nhưng `/work` là tmpfs ghi được cho cả hai; thứ nó để lại ngoài thư mục của nó
  (ví dụ `/work/x`) còn tới khi container khởi động lại. Cách chặn triệt để là Landlock (việc sau).
- `PYTHONHASHSEED=0` không có tác dụng dưới `python3 -I` (đã đo: băm chuỗi vẫn ngẫu nhiên giữa các lần chạy).
- Thread mặc định của glibc dùng `RLIMIT_STACK` (256 MB) làm kích thước stack, nên Python / C++ (có `RLIMIT_AS = memory_mb + 128`) không
  tạo được thread nếu không đặt stack nhỏ (`threading.stack_size`).
- Node dùng stack mặc định của V8 (~10 800 khung đệ quy), không theo `RLIMIT_STACK`.
- Node và JVM không có `RLIMIT_AS`: giới hạn bộ nhớ là cờ runtime + luật `rss > memory_mb` + OOM killer của container (ứng viên có `oom_score_adj=1000`).
- `PR_SET_PDEATHSIG` gắn với *thread* đã spawn: gọi `run_tests` từ thread chờ kết quả (Task 3 đã phải làm vậy).
