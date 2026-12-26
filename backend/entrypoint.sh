#!/bin/sh
# Start as root only to hand the media volume to `app`, then run as `app`.
set -e
if [ "$(id -u)" = 0 ]; then
  mkdir -p "${MEDIA_DIR:-/data/media}"
  find "${MEDIA_DIR:-/data/media}" ! -user app -exec chown -h app:app {} +
  exec setpriv --reuid=app --regid=app --clear-groups --no-new-privs env HOME=/home/app "$@"
fi
exec "$@"
