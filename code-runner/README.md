# code-runner (POC sandbox)

Standalone service that compiles and runs candidate code against a list of stdin inputs.
It **only executes**: it never sees expected outputs, so judging happens in the backend.

## API

`GET /health` returns `{"ok": true, "languages": [...]}`. The list holds only the languages whose toolchain is installed.

`POST /run`
```json
{"language": "python|javascript|java|cpp", "code": "...",
 "tests": [{"stdin": "..."}], "limits": {"time_ms": 2000, "memory_mb": 256}}
```
returns
```json
{"compile": {"ok": true, "stderr": "", "time_ms": 0},
 "results": [{"stdout": "", "stderr": "", "exit_code": 0, "time_ms": 12,
              "timed_out": false, "memory_exceeded": false}]}
```
- If compilation fails, `results` has one entry per test: `exit_code: null`, `stdout: ""`, `stderr: "compile error"` and `time_ms: 0`.
- Unknown language, or a language whose toolchain is missing: **501**. More than 2 runs at once: **429**. Bad input: **422**. That covers more than 20 tests, code over 64 KB, stdin over 1 MB, `time_ms` outside 100..10000 and `memory_mb` outside 32..1024.
- `exit_code` is negative when a signal killed the process (for example -9 for SIGKILL).

## Sandbox model (POC, no nsjail)

Each run gets a fresh directory `/tmp/runs/<id>`, owned by the `runner` user and deleted after the run. The service runs as root only so that it can call `setuid()`. Every child process:

- calls `setsid()`, then switches to uid/gid `runner`
- runs with these limits:
  - `RLIMIT_CPU` = ceil(time × mult) + 1 s
  - `RLIMIT_AS` = memory (Java and Node get 4 GB instead; their heaps are capped by `-Xmx192m` and `--max-old-space-size`)
  - `RLIMIT_NPROC` 64 (counted per uid)
  - `RLIMIT_FSIZE` 1 MB (64 MB while compiling)
  - `RLIMIT_NOFILE` 64
- has a wall-clock timeout of time × mult × 2 + 1 s. On timeout, or whenever a test finishes, the whole process group gets SIGKILL.
- gets a minimal environment: `PATH`, `HOME=<run dir>` and `LANG`. The service's own environment is never passed on.
- keeps only the first 64 KB of stdout and of stderr.

The compile step has a 10 s timeout, and it does not count toward test time. `tini` runs as PID 1 and reaps killed or orphaned processes, so zombies never use up the NPROC budget.

`memory_exceeded` is a heuristic. It is true when stderr contains `MemoryError`, `std::bad_alloc`, `OutOfMemoryError`, `JavaScript heap out of memory` or `Array buffer allocation failed`, or when SIGKILL ended the process without a timeout. `timed_out` is true when the wall clock ran out or the CPU limit was hit (SIGXCPU, or SIGKILL near the CPU budget).

| language   | file      | compile                               | run                                                                   | time × | memory  |
|------------|-----------|---------------------------------------|-----------------------------------------------------------------------|--------|---------|
| python     | main.py   | –                                     | `python3 main.py`                                                     | 1      | request |
| javascript | main.js   | –                                     | `node --max-old-space-size=<mem> main.js`                             | 1      | request |
| java       | Main.java | `javac Main.java`                     | `java -Xmx192m -Xss64m -XX:+UseSerialGC -XX:TieredStopAtLevel=1 Main` | 2      | 384 MB  |
| cpp        | main.cpp  | `g++ -O2 -std=c++17 -o main main.cpp` | `./main`                                                              | 1      | request |

Toolchains in the image (`python:3.12-slim-bookworm`, arm64 and amd64): Python 3.12, Node 18, OpenJDK 17 and g++ 12.

### Network isolation is done by compose, not by the app

The runner must sit **only** on an `internal: true` network (see `docker-compose.yml`), which gives it no route to the internet. The backend joins that network too and calls `http://code-runner:8080`. Do not publish a host port in production. Run the container with `--network bridge` (as in the local test below) and user code *can* reach the internet.

The compose file also mounts `/tmp/runs` as tmpfs with the `exec` flag (compiled C++ binaries run from there). It drops all capabilities except SETUID, SETGID, CHOWN, KILL, DAC_OVERRIDE and FOWNER, and it sets `no-new-privileges`, `mem_limit` and `pids_limit`.

### Known POC gaps

- No seccomp, namespaces or chroot. User code can read world-readable files in the image and can see other processes in `/proc`.
- Concurrent runs share the same uid, so they share the NPROC budget. A program that calls `setsid()` itself can escape the process-group kill and is only bounded by its own rlimits.
- Files that one test writes stay visible to the later tests of the same run.

## Running and testing

```sh
docker build -t voxhire-runner code-runner
docker run -d --rm -p 18080:8080 -e SECRET_SHOULD_NOT_LEAK=xyz --name runner-test voxhire-runner
python3 -m venv .venv && .venv/bin/pip install pytest httpx
RUNNER_URL=http://localhost:18080 .venv/bin/pytest -q code-runner/tests
docker stop runner-test
```
The outbound-socket tests skip when the service can reach the internet. To make them mandatory, run the suite from a container attached to the compose internal network with `RUNNER_INTERNAL_NETWORK=1`.
