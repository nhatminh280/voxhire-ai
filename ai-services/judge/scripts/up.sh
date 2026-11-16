#!/usr/bin/env bash
# Dựng ảnh và bật stack judge (project compose riêng `voxhire-judge`):
#   scripts/up.sh prod        ảnh runtime, 1 worker (chấm thật)
#   scripts/up.sh pipeline    ảnh pipeline + overlay compose.pipeline.yml (g++, JDK, 4 worker song song, /run_stdin)
#   scripts/up.sh down        tắt stack, prod hay pipeline đều được (giữ volume judge-sock)
# Không đụng container / ảnh / volume nào ngoài project này.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
project=voxhire-judge
usage() { echo "usage: $0 prod|pipeline|down" >&2; exit 2; }
[ "$#" -eq 1 ] || usage
case "$1" in
  prod) target=runtime; files=(-f "$here/compose.judge.yml") ;;
  pipeline) target=pipeline; files=(-f "$here/compose.judge.yml" -f "$here/compose.pipeline.yml") ;;
  down) exec docker compose -p "$project" -f "$here/compose.judge.yml" -f "$here/compose.pipeline.yml" down ;;
  *) usage ;;
esac
if [ ! -s "$here/.env.judge" ]; then
  echo "warning: $here/.env.judge is missing or empty: judge-api refuses to start without a key (run scripts/new-key.sh)" >&2
fi
"$here/scripts/build.sh" "$target"
exec docker compose -p "$project" "${files[@]}" up -d --no-build
