#!/usr/bin/env bash
# Tạo khoá dịch vụ của judge: ghi `JUDGE_KEY=<32 byte ngẫu nhiên, hex>` vào judge/.env.judge (mode 600, git bỏ qua) mà KHÔNG in ra.
#   scripts/new-key.sh            từ chối nếu file đã có (khoá cũ đang được BE / dây chuyền dùng)
#   scripts/new-key.sh --force    ghi đè (rồi `scripts/up.sh prod|pipeline` lại để judge-api đọc khoá mới)
# Đường dẫn khác: JUDGE_KEY_FILE=/đường/dẫn (dùng cho test; compose chỉ đọc judge/.env.judge).
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
target="${JUDGE_KEY_FILE:-$here/.env.judge}"
usage() { echo "usage: $0 [--force]" >&2; exit 2; }
force=0
case "$#" in
  0) ;;
  1) [ "$1" = "--force" ] || usage; force=1 ;;
  *) usage ;;
esac
if [ -e "$target" ] && [ "$force" != 1 ]; then
  echo "refusing to overwrite existing $target (pass --force to replace it)" >&2
  exit 1
fi
umask 077
tmp="$(mktemp "$(dirname "$target")/.env.judge.XXXXXX")"  # cùng thư mục: mv là nguyên tử; mktemp tạo mode 600; tên khớp `.env.judge*` của .gitignore / .dockerignore
trap 'rm -f "$tmp"' EXIT
{ printf 'JUDGE_KEY='; head -c 32 /dev/urandom | od -An -vtx1 | tr -d ' \n'; printf '\n'; } > "$tmp"
chmod 600 "$tmp"
mv -f "$tmp" "$target"
trap - EXIT
echo "wrote $target (mode 600)"
