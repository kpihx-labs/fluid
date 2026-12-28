#!/bin/sh
# Declarative entrypoint for nextcloud-cron:
#   1. Runs standard Nextcloud busybox crond (cron.php every 5 min)
#   2. Runs a low-priority (nice 19) serialized 60s IMAP fast-sync + stale-account watchdog
set -eu

SYNC_INTERVAL="${NEXTCLOUD_MAIL_FAST_SYNC_SEC:-60}"
LOCK_FILE="/tmp/mail-fast-sync.lock"

cleanup() {
  [ -n "${CROND_PID:-}" ] && kill "$CROND_PID" 2>/dev/null || true
  [ -n "${LOOP_PID:-}" ] && kill "$LOOP_PID" 2>/dev/null || true
  exit 0
}
trap cleanup INT TERM

mail_sync_loop() {
  # Give Nextcloud and Postgres a brief moment on container boot.
  sleep 15
  # Guarantee native background-sync-interval=300 in config.php even across restarts.
  su -s /bin/sh www-data -c "php /var/www/html/occ config:system:set app.mail.background-sync-interval --type=integer --value=300" >/dev/null 2>&1 || true

  while true; do
    flock -n "$LOCK_FILE" su -s /bin/sh www-data -c "php /usr/local/bin/mail-fast-sync.php" || true
    sleep "$SYNC_INTERVAL"
  done
}

busybox crond -f -L /dev/stdout &
CROND_PID=$!

mail_sync_loop &
LOOP_PID=$!

wait "$CROND_PID"
