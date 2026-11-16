#!/usr/bin/env bash
# Chạy judge/tests_sandbox trong container pipeline với cờ cứng hoá của compose (runner). Thêm tmpfs /run/judge (thư mục socket) để
# test_server dựng được socket tạm; tests_sandbox/conftest.py khoá nó 0550 như production:
#   scripts/test-sandbox.sh [pytest -k <biểu thức>]
# Cần ảnh voxhire-judge:pipeline (scripts/build.sh pipeline). tests_sandbox mount chỉ đọc nên sửa test không cần build lại.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
pytest_args=(-p no:cacheprovider -q -ra /tests_sandbox)
if [ "$#" -gt 0 ]; then pytest_args+=(-k "$1"); fi
exec docker run --rm \
  --network none --ipc none --read-only --user 10001:10000 --cap-drop ALL --security-opt no-new-privileges \
  --pids-limit 256 --memory 2g --tmpfs /work:rw,exec,nosuid,size=512m,uid=10001,gid=10000,mode=0750 \
  --tmpfs /run/judge:rw,nosuid,size=1m,uid=10001,gid=10000,mode=0770 \
  -e PYTHONDONTWRITEBYTECODE=1 -e TMPDIR=/work \
  -v "$here/tests_sandbox:/tests_sandbox:ro" \
  "${JUDGE_TEST_IMAGE:-voxhire-judge:pipeline}" python -m pytest "${pytest_args[@]}"
