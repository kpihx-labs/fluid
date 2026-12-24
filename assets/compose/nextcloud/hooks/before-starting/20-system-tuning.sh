#!/bin/sh
set -e

# Apply reproducible Nextcloud system defaults idempotently on every start.
if php /var/www/html/occ status --output=json 2>/dev/null | grep -q '"installed":true'; then
  PHONE_REGION="${NEXTCLOUD_PHONE_REGION:-FR}"
  MAINT_WINDOW="${NEXTCLOUD_MAINTENANCE_WINDOW:-2}"
  php /var/www/html/occ config:system:set default_phone_region --value="$PHONE_REGION" >/dev/null 2>&1 || true
  php /var/www/html/occ config:system:set maintenance_window_start --type=integer --value="$MAINT_WINDOW" >/dev/null 2>&1 || true
fi
