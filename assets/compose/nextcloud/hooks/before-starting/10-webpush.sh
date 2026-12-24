#!/bin/sh
set -e

# Enable native WebPush (including browser & PWA clients) idempotently on every start.
if php /var/www/html/occ status --output=json 2>/dev/null | grep -q '"installed":true'; then
  php /var/www/html/occ config:app:set notifications webpush_enabled --value="yes" >/dev/null 2>&1 || true
  php /var/www/html/occ config:app:set notifications webpush_browsers_enabled --value="yes" >/dev/null 2>&1 || true
fi
