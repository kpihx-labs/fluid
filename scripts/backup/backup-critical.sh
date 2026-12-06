#!/usr/bin/env bash
# Fluid critical backup — adapts k-dockerhost vault backup pattern (sqlite+GPG+rclone)
# without reinventing notifier/rclone. Backs up Fluid volumes on the current carrier.
#
# Usage: backup-critical.sh [vault|postgres|n8n|adguard|traefik-acme|all]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
AGENTS_DIR="${AGENTS_DIR:-$HOME/.agents}"
STAMP="$(date +%Y%m%d_%H%M%S)"
OUT_BASE="${FLUID_BACKUP_DIR:-/var/tmp/fluid-backup}"
mkdir -p "$OUT_BASE"

# Reuse kernel notifier if present
if [[ -f "$AGENTS_DIR/libs/notif/notifier.sh" ]]; then
  # shellcheck source=/dev/null
  source "$AGENTS_DIR/libs/notif/notifier.sh" || true
fi

RCLONE_DRIVE="${RCLONE_DRIVE:-gdrive-x}"
RCLONE_CONFIG="${RCLONE_CONFIG:-$HOME/.config/rclone/rclone.conf}"
RCLONE_REMOTE="${RCLONE_REMOTE:-${RCLONE_DRIVE}:Backups/PVE/Fluid}"

vol_path() {
  local name="$1"
  docker volume inspect "$name" --format '{{.Mountpoint}}' 2>/dev/null
}

backup_vault() {
  local mp archive
  mp="$(vol_path vaultwarden_data || vol_path fluid-vaultwarden_vaultwarden_data || true)"
  [[ -n "${mp:-}" && -d "$mp" ]] || { echo "vault volume mount not found"; return 1; }
  local tmp="$OUT_BASE/vault_$STAMP"
  mkdir -p "$tmp"
  if command -v sqlite3 >/dev/null && [[ -f "$mp/db.sqlite3" ]]; then
    sqlite3 "$mp/db.sqlite3" ".backup '$tmp/db.sqlite3'"
  else
    cp -a "$mp/." "$tmp/"
  fi
  cp -a "$mp/config.json" "$tmp/" 2>/dev/null || true
  cp -a "$mp/rsa_key.pem" "$tmp/" 2>/dev/null || true
  cp -a "$mp/rsa_key.pub" "$tmp/" 2>/dev/null || true
  [[ -d "$mp/attachments" ]] && cp -a "$mp/attachments" "$tmp/"
  archive="$OUT_BASE/vault_backup_${STAMP}.tar.gz"
  tar czf "$archive" -C "$tmp" .
  rm -rf "$tmp"
  if [[ -f "${FLUID_VAULT_SECRET:-$HOME/.vault_secret}" ]]; then
    gpg --batch --yes --passphrase-file "${FLUID_VAULT_SECRET:-$HOME/.vault_secret}" \
      -c -o "${archive}.gpg" "$archive"
    rm -f "$archive"
    archive="${archive}.gpg"
  fi
  if [[ -f "$RCLONE_CONFIG" ]]; then
    rclone --config "$RCLONE_CONFIG" copy "$archive" "$RCLONE_REMOTE/Vault/" --stats-one-line
  fi
  echo "OK vault -> $archive"
}

backup_postgres() {
  local archive="$OUT_BASE/pg_dumpall_${STAMP}.sql.gz"
  docker exec postgres pg_dumpall -U "${POSTGRES_USER:-fluid}" | gzip -c >"$archive"
  if [[ -f "$RCLONE_CONFIG" ]]; then
    rclone --config "$RCLONE_CONFIG" copy "$archive" "$RCLONE_REMOTE/Postgres/" --stats-one-line
  fi
  echo "OK postgres -> $archive"
}

backup_n8n() {
  local mp archive
  mp="$(vol_path n8n_data || vol_path fluid-n8n_n8n_data || true)"
  [[ -n "${mp:-}" ]] || { echo "n8n volume missing"; return 1; }
  archive="$OUT_BASE/n8n_data_${STAMP}.tar.gz"
  tar czf "$archive" -C "$mp" .
  if [[ -f "$RCLONE_CONFIG" ]]; then
    rclone --config "$RCLONE_CONFIG" copy "$archive" "$RCLONE_REMOTE/N8n/" --stats-one-line
  fi
  echo "OK n8n -> $archive"
}

backup_adguard() {
  local dir="$ROOT/assets/compose/adguard"
  local archive="$OUT_BASE/adguard_${STAMP}.tar.gz"
  tar czf "$archive" -C "$dir" conf work 2>/dev/null || tar czf "$archive" -C "$dir" .
  if [[ -f "$RCLONE_CONFIG" ]]; then
    rclone --config "$RCLONE_CONFIG" copy "$archive" "$RCLONE_REMOTE/AdGuard/" --stats-one-line
  fi
  echo "OK adguard -> $archive"
}

backup_acme() {
  local dir="$ROOT/assets/compose/traefik/letsencrypt"
  local archive="$OUT_BASE/acme_${STAMP}.tar.gz"
  [[ -d "$dir" ]] || { echo "letsencrypt dir missing: $dir"; return 1; }
  tar czf "$archive" -C "$dir" .
  if [[ -f "$RCLONE_CONFIG" ]]; then
    rclone --config "$RCLONE_CONFIG" copy "$archive" "$RCLONE_REMOTE/Traefik/" --stats-one-line
  fi
  echo "OK acme -> $archive"
}

target="${1:-all}"
case "$target" in
  vault) backup_vault ;;
  postgres) backup_postgres ;;
  n8n) backup_n8n ;;
  adguard) backup_adguard ;;
  traefik-acme|acme) backup_acme ;;
  all)
    backup_vault || true
    backup_postgres || true
    backup_n8n || true
    backup_adguard || true
    backup_acme || true
    ;;
  *)
    echo "usage: $0 [vault|postgres|n8n|adguard|traefik-acme|all]"
    exit 2
    ;;
esac
