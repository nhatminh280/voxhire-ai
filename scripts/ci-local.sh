#!/usr/bin/env bash
# Run the jobs of .github/workflows/ci.yml locally, on a clean copy of HEAD (git archive: commit first).
#
#   scripts/ci-local.sh                    all jobs
#   scripts/ci-local.sh --only frontend    some jobs (--only / --skip repeat or take a,b)
#   scripts/ci-local.sh --skip smoke
#   scripts/ci-local.sh --list
#
# Jobs: shellcheck, lint, frontend, bank, code-runner, backend-unit, ai-services, smoke; backend-pg is opt-in (--only).
# smoke and backend-pg use their own throw-away containers; a running "voxhire" stack is never touched.
# Works with bash 3.2. Exit 0 when every job that ran passed.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# ai-services before smoke: smoke writes a dummy .env into the copy.
ALL_JOBS=(shellcheck lint frontend bank code-runner backend-unit ai-services smoke backend-pg)
OPT_IN_JOBS=" backend-pg "
ONLY=""   # space-separated strings, not arrays: an empty array breaks `set -u` on bash 3.2
SKIP=""
CI_PROJECT="voxhire-ci"
RUNNER_NAME="runner-test"
PORTS=(8010 8025 5180 18080)

usage() { sed -n '2,/^[^#]/{/^#/s/^# \{0,1\}//p;}' "${BASH_SOURCE[0]}"; }

check_jobs() {  # check_jobs <comma-separated names>: exit 2 on an unknown name
  local name
  IFS=',' read -ra items <<<"$1"
  for name in "${items[@]}"; do
    [[ " ${ALL_JOBS[*]} " == *" $name "* ]] || { echo "unknown job: $name (jobs: ${ALL_JOBS[*]})" >&2; exit 2; }
  done
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --only) [[ $# -ge 2 ]] || { echo "--only needs a job name" >&2; exit 2; }; check_jobs "$2"; ONLY="$ONLY ${2//,/ }"; shift 2 ;;
    --skip) [[ $# -ge 2 ]] || { echo "--skip needs a job name" >&2; exit 2; }; check_jobs "$2"; SKIP="$SKIP ${2//,/ }"; shift 2 ;;
    --list) printf '%s\n' "${ALL_JOBS[@]}"; exit 0 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

wanted() {  # wanted <job>
  local job="$1"
  if [[ "$OPT_IN_JOBS" == *" $job "* && " $ONLY " != *" $job "* ]]; then return 1; fi
  if [[ -n "${ONLY// /}" && " $ONLY " != *" $job "* ]]; then return 1; fi
  [[ " $SKIP " != *" $job "* ]]
}

RESULT_JOBS=(); RESULT_STATUS=(); RESULT_NOTE=()
record() { RESULT_JOBS+=("$1"); RESULT_STATUS+=("$2"); RESULT_NOTE+=("${3:-}"); }
say() { printf '\n==== %s ====\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }

# port_taken <port>: 0 when something listens on it (ss, else lsof; with neither: warn once, say free)
PORT_TOOL_WARNED=0
port_taken() {
  if command -v ss >/dev/null 2>&1; then
    grep -Eq "[:.]$1$" <<<"$(ss -ltn 2>/dev/null | awk '{print $4}')"
  elif command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
  else
    if [[ $PORT_TOOL_WARNED -eq 0 ]]; then warn "neither ss nor lsof found: the port check is NOT done; make sure 8010 8025 5180 18080 are free"; PORT_TOOL_WARNED=1; fi
    return 1
  fi
}

TIMEOUT_CMD=""
if command -v timeout >/dev/null 2>&1; then TIMEOUT_CMD="timeout"; elif command -v gtimeout >/dev/null 2>&1; then TIMEOUT_CMD="gtimeout"; fi

# ---- clean copy of HEAD --------------------------------------------------------------------------------------------
WORK="$(mktemp -d -t voxhire-ci-XXXXXX)"
COPY="$WORK/repo"
STARTED_STACK=0
STARTED_RUNNER=0
PG_CONTAINER=""

cleanup() {
  local code=$?
  if [[ $STARTED_RUNNER -eq 1 ]]; then docker rm -f "$RUNNER_NAME" >/dev/null 2>&1 || true; fi
  if [[ -n "$PG_CONTAINER" ]]; then docker rm -f "$PG_CONTAINER" >/dev/null 2>&1 || true; fi
  if [[ $STARTED_STACK -eq 1 ]]; then
    (cd "$COPY" && docker compose -p "$CI_PROJECT" down -v --remove-orphans >/dev/null 2>&1) || true
  fi
  rm -rf "$WORK"
  exit "$code"
}
trap cleanup EXIT INT TERM

mkdir -p "$COPY"
git -C "$REPO" archive HEAD | tar -x -C "$COPY" || { echo "git archive failed" >&2; exit 1; }
echo "testing a clean copy of $(git -C "$REPO" rev-parse --short HEAD) in $COPY"
if [[ -n "$(git -C "$REPO" status --porcelain --untracked-files=no)" ]]; then
  warn "the checkout has uncommitted changes; they are NOT in the copy that is tested"
fi

# ---- jobs ----------------------------------------------------------------------------------------------------------
job_shellcheck() {
  if ! command -v shellcheck >/dev/null 2>&1; then
    warn "shellcheck not installed: skipped (CI runs it)"
    RESULT_NOTE_NEXT="skipped, no shellcheck"
    return 0
  fi
  (cd "$COPY" && shellcheck --severity=warning scripts/*.sh)
}

job_lint() {
  if ! command -v ruff >/dev/null 2>&1; then
    warn "ruff not installed: skipped (CI runs it; pip install ruff==0.17.8)"
    RESULT_NOTE_NEXT="skipped, no ruff"
    return 0
  fi
  (cd "$COPY" && ruff check)
}

job_frontend() {
  (cd "$COPY/frontend" && npm ci --no-audit --no-fund && npm test && npm run build)
}

job_bank() {
  local missing=() tool
  for tool in node javac java g++; do command -v "$tool" >/dev/null 2>&1 || missing+=("$tool"); done
  if [[ ${#missing[@]} -gt 0 ]]; then
    warn "not on PATH: ${missing[*]}. Only the bank's schema is checked here; CI (ubuntu-latest has them) compiles and runs every reference and starter."
    (cd "$COPY" && python3 scripts/bank/validate.py --no-run) || return 1
    RESULT_NOTE_NEXT="schema only (no ${missing[*]}); CI checks the rest"
    return 0
  fi
  (cd "$COPY" && python3 scripts/bank/validate.py)
}

job_code_runner() {
  local i cand
  port_taken 18080 && { echo "port 18080 is in use; refusing to start the code-runner test container" >&2; return 1; }
  docker rm -f "$RUNNER_NAME" >/dev/null 2>&1 || true
  docker build -t voxhire-runner "$COPY/code-runner" || return 1
  docker run -d --rm -p 18080:8080 -e SECRET_SHOULD_NOT_LEAK=xyz --name "$RUNNER_NAME" voxhire-runner >/dev/null || return 1
  STARTED_RUNNER=1
  local ok=1
  for i in $(seq 1 30); do curl -fs http://localhost:18080/health >/dev/null && { ok=0; break; }; sleep 1; done
  [[ $ok -eq 0 ]] || { echo "code-runner did not become healthy" >&2; return 1; }
  # a python with pytest + httpx: system python3, else the ai-services venv
  local py=""
  for cand in python3 "$REPO/ai-services/.venv/bin/python"; do
    "$cand" -c "import pytest, httpx" 2>/dev/null && { py="$cand"; break; }
  done
  [[ -n "$py" ]] || { echo "needs a python with pytest and httpx (pip install pytest httpx; a venv is fine)" >&2; return 1; }
  (cd "$COPY" && RUNNER_URL=http://localhost:18080 "$py" -m pytest -q -p no:cacheprovider code-runner/tests)
  local rc=$?
  docker rm -f "$RUNNER_NAME" >/dev/null 2>&1 || true
  STARTED_RUNNER=0
  return "$rc"
}

job_smoke() {
  local p
  for p in "${PORTS[@]}"; do
    port_taken "$p" && { echo "port $p is in use; refusing to start the smoke stack (stop what uses it first)" >&2; return 1; }
  done
  # CI's dummy .env, in the copy only
  printf 'POSTGRES_USER=voxhire\nPOSTGRES_PASSWORD=voxhire\nPOSTGRES_DB=voxhire\nDATABASE_URL=postgresql+psycopg://voxhire:voxhire@postgres:5432/voxhire\nHR_EMAIL=hr@voxhire.local\nHR_PASSWORD=voxhire123\nJWT_SECRET=ci-only\nLIVEKIT_URL=wss://livekit.invalid\nLIVEKIT_API_KEY=ci\nLIVEKIT_API_SECRET=ci-secret-not-real-0123456789\n' >"$COPY/.env"
  STARTED_STACK=1
  local dc=(docker compose -p "$CI_PROJECT")
  (cd "$COPY" && "${dc[@]}" up -d --build postgres mailpit code-runner backend) || return 1
  local ok=1 i
  for i in $(seq 1 60); do curl -fs http://localhost:8010/api/health >/dev/null && { ok=0; break; }; sleep 2; done
  if [[ $ok -ne 0 ]]; then
    echo "backend did not become healthy" >&2
    (cd "$COPY" && "${dc[@]}" logs --no-color backend | tail -50)
    return 1
  fi
  (cd "$COPY" && python3 tests/smoke_api.py http://localhost:8010)
  local rc=$?
  [[ $rc -eq 0 ]] || (cd "$COPY" && "${dc[@]}" logs --no-color backend | tail -100)
  (cd "$COPY" && "${dc[@]}" down -v --remove-orphans >/dev/null 2>&1) && STARTED_STACK=0
  return "$rc"
}

# backend-unit: tests/ on SQLite in a throw-away venv, like CI
job_backend_unit() {
  local venv="$WORK/backend-venv"
  python3 -m venv "$venv" || { echo "python3 -m venv failed (is python3-venv installed?)" >&2; return 1; }
  "$venv/bin/pip" install -q -r "$COPY/backend/requirements.txt" pytest || return 1
  (cd "$COPY" && env -i PATH="$PATH" HOME="${HOME:-/tmp}" LANG=C.UTF-8 "$venv/bin/python" -m pytest -q -p no:cacheprovider tests)
}

# backend-pg (opt-in): tests/test_pg_concurrency.py on its own throw-away postgres (voxhire-pgtest-<pid>, 127.0.0.1:55440+)
job_backend_pg() {
  local venv="$WORK/backend-venv" name="voxhire-pgtest-$$" port="" p i ok=1
  if [[ ! -x "$venv/bin/python" ]]; then
    python3 -m venv "$venv" || { echo "python3 -m venv failed (is python3-venv installed?)" >&2; return 1; }
    "$venv/bin/pip" install -q -r "$COPY/backend/requirements.txt" pytest || return 1
  fi
  for p in $(seq 55440 55459); do port_taken "$p" || { port="$p"; break; }; done
  [[ -n "$port" ]] || { echo "no free port in 55440-55459 for the test postgres" >&2; return 1; }
  # set before it starts, so the EXIT trap removes it even if the start is interrupted
  docker container inspect "$name" >/dev/null 2>&1 && { echo "a container named $name exists already; not touching it" >&2; return 1; }
  PG_CONTAINER="$name"
  docker run --rm -d --name "$name" -e POSTGRES_PASSWORD=pgtest -e POSTGRES_DB=voxhire_pgtest \
    -p "127.0.0.1:$port:5432" postgres:16-alpine >/dev/null || return 1
  # over TCP: initdb's first server listens on the socket only
  for i in $(seq 1 60); do docker exec "$name" pg_isready -q -U postgres -d voxhire_pgtest -h 127.0.0.1 && { ok=0; break; }; sleep 1; done
  local rc=1
  if [[ $ok -eq 0 ]]; then
    (cd "$COPY" && env -i PATH="$PATH" HOME="${HOME:-/tmp}" LANG=C.UTF-8 \
      VOXHIRE_PG_TEST_URL="postgresql+psycopg://postgres:pgtest@127.0.0.1:$port/voxhire_pgtest" \
      "$venv/bin/python" -m pytest -q -p no:cacheprovider -rs tests/test_pg_concurrency.py)
    rc=$?
  else
    echo "the test postgres did not become ready" >&2
  fi
  docker rm -f "$name" >/dev/null 2>&1 || true
  PG_CONTAINER=""
  return "$rc"
}

job_ai_services() {
  local py="$REPO/ai-services/.venv/bin/python"
  if [[ ! -x "$py" ]]; then
    echo "no $py. Create it: cd ai-services && python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt" >&2
    return 1
  fi
  local words="$REPO/ai-services/app/asr_fix/data/vi_words.txt"
  if [[ ! -s "$words" || ! -s "$(dirname "$words")/LICENSE-vi_words.txt" ]]; then
    echo "no $words. Fetch it: cd ai-services && python scripts/fetch_vi_words.py --out app/asr_fix/data" >&2
    return 1
  fi
  # clean env, no keys (like CI); the word list is linked where CI's fetch puts it
  ln -sf "$words" "$COPY/ai-services/app/asr_fix/data/vi_words.txt"
  ln -sf "$(dirname "$words")/LICENSE-vi_words.txt" "$COPY/ai-services/app/asr_fix/data/LICENSE-vi_words.txt"
  local base=(env -i PATH="$PATH" HOME="${HOME:-/tmp}" LANG=C.UTF-8)
  local folders=(test/orchestrator test/interview test/inspector test/proctor test/proctor_video test/bridge test/asr_fix test/evaluation
                 test/planning test/ranking test/layout test/inspector_bench test/judge app/test evaluation/live_session/tests evaluation/voice_check/tests evaluation/proctor_video/tests)
  local folder rc=0 deselect vlimit limit=()
  if [[ -n "$TIMEOUT_CMD" ]]; then limit=("$TIMEOUT_CMD" -s KILL 900)
  else warn "no timeout / gtimeout (macOS: brew install coreutils): running without a time limit"; fi
  for folder in "${folders[@]}"; do
    # flaky real-time race, deselected in CI too
    deselect=""
    [[ $folder == test/interview ]] && deselect="test/interview/integration/test_worker_v2_real_server.py::test_oa_against_the_real_server"
    echo "--- pytest $folder"
    # 4 GB address space; proctor_video imports mediapipe, which maps more
    vlimit=4000000
    [[ $folder == test/proctor_video ]] && vlimit=8000000
    (ulimit -v "$vlimit" 2>/dev/null; cd "$COPY/ai-services" \
      && "${limit[@]+"${limit[@]}"}" "${base[@]}" "$py" -m pytest -q -p no:cacheprovider --tb=short ${deselect:+--deselect "$deselect"} "$folder") || rc=1
  done
  return "$rc"
}

# ---- run -----------------------------------------------------------------------------------------------------------
for job in "${ALL_JOBS[@]}"; do
  if ! wanted "$job"; then record "$job" SKIP "not selected"; continue; fi
  say "$job"
  RESULT_NOTE_NEXT=""
  start=$SECONDS
  "job_${job//-/_}"
  rc=$?
  took=$((SECONDS - start))
  if [[ $rc -eq 0 ]]; then record "$job" PASS "${RESULT_NOTE_NEXT:+$RESULT_NOTE_NEXT, }${took}s"; else record "$job" FAIL "${took}s"; fi
done

say "summary"
printf '%-14s %-6s %s\n' JOB RESULT NOTE
fail=0
for i in "${!RESULT_JOBS[@]}"; do
  printf '%-14s %-6s %s\n' "${RESULT_JOBS[$i]}" "${RESULT_STATUS[$i]}" "${RESULT_NOTE[$i]}"
  [[ "${RESULT_STATUS[$i]}" == FAIL ]] && fail=1
done
exit "$fail"
