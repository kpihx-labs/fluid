#!/usr/bin/env bash
# Fluid CLI — manual-first control plane (auto sync optional)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=lib.sh
source "$ROOT/scripts/lib.sh"

usage() {
  fluid_help
  exit 2
}

cmd="${1:-status}"
shift || true

case "$cmd" in
  -h|--help|help)     fluid_help ;;
  ready)              fluid_tailscale_ready "$@" ;;
  status)             fluid_status "$@" ;;
  sync)               fluid_sync_show "$@" ;;
  auto)               fluid_auto "${1:-status}" ;;
  peers)              fluid_peers "$@" ;;
  leases)             fluid_leases "$@" ;;
  where)              fluid_where "${1:?stack required}" ;;
  check)              fluid_check "${1:?stack required}" ;;
  check-all)          fluid_check_all "$@" ;;
  carry)              fluid_carry "${1:?stack required}" ;;
  release)            fluid_release "${1:?stack required}" ;;
  force-carry|up)     fluid_force_carry "${1:?stack required}" ;;
  force-release|down) fluid_force_release "${1:?stack required}" ;;
  migrate)            fluid_migrate "${1:?stack required}" "${2:-}" ;;
  adopt)              fluid_adopt "${1:?stack required}" ;;
  hold)               fluid_hold_only "${1:?stack required}" ;;
  unhold)             fluid_unhold_only "${1:?stack required}" ;;
  carry-all)          fluid_carry_all "$@" ;;
  release-all)        fluid_release_all "$@" ;;
  watch)              fluid_watch "$@" ;;
  snapshot)           fluid_snapshot "${1:?stack required}" ;;
  continuous)         fluid_continuous "$@" ;;
  reload)             fluid_reload "$@" ;;
  deploy)             fluid_deploy "${1:-}" ;;
  *)
    echo "unknown command: $cmd" >&2
    usage
    ;;
esac
