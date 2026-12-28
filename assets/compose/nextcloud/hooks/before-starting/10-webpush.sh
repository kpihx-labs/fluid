#!/bin/sh
set -e

run_occ() {
  if [ "$(id -u)" = "0" ]; then
    su -s /bin/sh www-data -c "php /var/www/html/occ $*"
  else
    php /var/www/html/occ "$@"
  fi
}

# Enable native WebPush (including browser & PWA clients), mail_notifier and calendar_notifier idempotently on every start.
if run_occ status --output=json 2>/dev/null | grep -q '"installed":true'; then
  run_occ config:app:set notifications webpush_enabled --value=yes >/dev/null
  run_occ config:app:set notifications webpush_browsers_enabled --value=yes >/dev/null
  run_occ app:enable mail_notifier >/dev/null 2>&1 || true
  run_occ config:app:set mail_notifier types --value=logging >/dev/null 2>&1 || true
  run_occ app:enable calendar_notifier >/dev/null 2>&1 || true
  run_occ config:app:set calendar_notifier types --value=logging >/dev/null 2>&1 || true
fi
