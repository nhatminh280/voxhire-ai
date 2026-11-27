#!/usr/bin/env bash
# Dựng ảnh judge: scripts/build.sh [runtime|pipeline]  (mặc định runtime). Gắn nhãn voxhire-judge:<target>.
# JUDGE_BUILD_ID = sha256 (16 ký tự đầu) cây judge/ không tính thứ không vào ảnh (test, script, README, compose, khoá).
set -euo pipefail
target="${1:-runtime}"
case "$target" in runtime | pipeline) ;; *) echo "usage: $0 [runtime|pipeline]" >&2; exit 2 ;; esac
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
build_id="$(cd "$here" && find . -type f \
  ! -path './tests_sandbox/*' ! -path './scripts/*' ! -name README.md ! -name 'compose*.yml' ! -name '.env.judge*' \
  ! -name .gitignore ! -name .dockerignore ! -path '*/__pycache__/*' ! -name '*.pyc' -print0 \
  | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -c1-16)"
echo "building voxhire-judge:${target} (build id ${build_id})" >&2
exec docker build --target "$target" --build-arg "JUDGE_BUILD_ID=${build_id}" -t "voxhire-judge:${target}" -f "$here/Dockerfile" "$here"
