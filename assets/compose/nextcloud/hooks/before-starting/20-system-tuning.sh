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
if run_occ "status --output=json" 2>/dev/null | grep -q '"installed":true'; then
  PHONE_REGION="${NEXTCLOUD_PHONE_REGION:-FR}"
  MAINT_WINDOW="${NEXTCLOUD_MAINTENANCE_WINDOW:-2}"
  run_occ "config:system:set default_phone_region --value=$PHONE_REGION" >/dev/null
  run_occ "config:system:set maintenance_window_start --type=integer --value=$MAINT_WINDOW" >/dev/null
fi
