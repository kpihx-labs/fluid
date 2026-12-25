#!/bin/sh
set -e

run_occ() {
  if [ "$(id -u)" = "0" ]; then
    su -s /bin/sh www-data -c "php /var/www/html/occ $*"
  else
    php /var/www/html/occ "$@"
  fi
}

# Apply reproducible Nextcloud system defaults idempotently on every start.
if run_occ status --output=json 2>/dev/null | grep -q '"installed":true'; then
  PHONE_REGION="${NEXTCLOUD_PHONE_REGION:-FR}"
  MAINT_WINDOW="${NEXTCLOUD_MAINTENANCE_WINDOW:-2}"
  MAIL_SYNC_INTERVAL="${NEXTCLOUD_MAIL_SYNC_INTERVAL:-300}"
  run_occ config:system:set default_phone_region --value="$PHONE_REGION" >/dev/null
  run_occ config:system:set maintenance_window_start --type=integer --value="$MAINT_WINDOW" >/dev/null
  run_occ config:system:set app.mail.background-sync-interval --type=integer --value="$MAIL_SYNC_INTERVAL" >/dev/null
  if [ -d /var/www/html/custom_apps/calendar_labels ]; then
    run_occ app:enable calendar_labels >/dev/null 2>&1 || true
  fi
fi
