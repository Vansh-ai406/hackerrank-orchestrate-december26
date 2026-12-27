#!/bin/sh
set -eu

# On Railway, persistent volumes mount as root:root (0755), overriding build-time chown.
# If PID 1 starts as root, fix ownership ONLY on the writable SQLite state directory,
# then drop privileges permanently to appuser (10001:10001) with --no-new-privs.
if [ "$(id -u)" = "0" ]; then
  mkdir -p /app/backend/data
  chown -R 10001:10001 /app/backend/data
  chmod 700 /app/backend/data

  if [ -n "${CAMPAIGN_RUN_DB_PATH:-}" ]; then
    CUSTOM_DIR="$(dirname "$CAMPAIGN_RUN_DB_PATH")"
    if [ "$CUSTOM_DIR" != "/" ] && [ "$CUSTOM_DIR" != "/app" ]; then
      mkdir -p "$CUSTOM_DIR"
      chown 10001:10001 "$CUSTOM_DIR"
      chmod 700 "$CUSTOM_DIR"
      for dbfile in "${CAMPAIGN_RUN_DB_PATH}"*; do
        if [ -e "$dbfile" ]; then
          chown 10001:10001 "$dbfile"
        fi
      done
    fi
  fi

  exec setpriv --reuid=10001 --regid=10001 --clear-groups --no-new-privs "$0" "$@"
fi

LISTEN_PORT="${PORT:-8080}"
sed "s/__PORT__/${LISTEN_PORT}/g" /app/deploy/cloud-nginx.conf.template > /tmp/nginx.conf

mkdir -p /tmp/nginx_client_body /tmp/nginx_proxy /tmp/nginx_fastcgi /tmp/nginx_uwsgi /tmp/nginx_scgi

python -m uvicorn backend.app.main:app \
  --host 127.0.0.1 \
  --port 8000 \
  --proxy-headers \
  --forwarded-allow-ips=127.0.0.1 &
UVICORN_PID=$!

cleanup() {
  if kill -0 "$UVICORN_PID" 2>/dev/null; then
    kill -TERM "$UVICORN_PID" 2>/dev/null || true
    wait "$UVICORN_PID" || true
  fi
}
trap cleanup INT TERM

python -c "
import time, urllib.request
for _ in range(60):
    try:
        with urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2) as r:
            if r.status == 200:
                raise SystemExit(0)
    except Exception:
        time.sleep(0.5)
raise SystemExit('Backend failed to become healthy within 30s')
"

nginx -e stderr -c /tmp/nginx.conf -g "daemon off;" &
NGINX_PID=$!

wait "$NGINX_PID"
STATUS=$?
cleanup
exit "$STATUS"
