#!/usr/bin/env bash
# Fluid CLI — git-style groups, zero aliases (one name per intent)
# Entry: scripts/cli/fluid.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
# shellcheck source=../core/lib.sh
source "$ROOT/scripts/core/lib.sh"

fluid_usage_error() {
  echo "error: $*" >&2
  echo "Try 'fluid.sh --help' or 'fluid.sh help <group>'." >&2
  exit 2
}

# ── top-level help ──────────────────────────────────────────────────────────
if [[ $# -eq 0 || "${1:-}" == "-h" || "${1:-}" == "--help" || "${1:-}" == "help" ]]; then
  if [[ "${1:-}" == "help" || "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    shift || true
  fi
  if [[ $# -eq 0 ]]; then
    fluid_help
    exit 0
  fi
  fluid_cmd_help "$@"
  exit 0
fi

group="$1"
shift || true

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  fluid_cmd_help "$group"
  exit 0
fi

if [[ $# -ge 2 && ( "${2:-}" == "-h" || "${2:-}" == "--help" ) && "${1:0:1}" != "-" ]]; then
  fluid_cmd_help "$group" "$1"
  exit 0
fi

fluid_log_session_start "fluid.sh" "$group" "$@"
fluid_log_install_exit_trap

case "$group" in
  ready) fluid_tailscale_ready "$@" ;;
  status)
    case "${1:-}" in
      ""|overview) fluid_status ;;
      peers) fluid_peers ;;
      leases) fluid_leases ;;
      auto) fluid_auto status ;;
      all) fluid_check_all ;;
      *)
        [[ -n "${1:-}" ]] || fluid_usage_error "status requires overview|peers|leases|auto|all|<stack>"
        fluid_check "$1"
        ;;
    esac
    ;;
  where)
    [[ -n "${1:-}" ]] || fluid_usage_error "where requires <stack> — see: fluid.sh where --help"
    fluid_where "$1"
    ;;
  place)
    case "${1:-}" in
      all) shift || true; fluid_place_all "$@" ;;
      adopt)
        shift || true
        [[ -n "${1:-}" ]] || fluid_usage_error "place adopt requires <stack>"
        fluid_adopt "$1"
        ;;
      hold)
        shift || true
        [[ -n "${1:-}" ]] || fluid_usage_error "place hold requires <stack>"
        fluid_hold_only "$1"
        ;;
      ""|-h|--help) fluid_cmd_help place; exit 0 ;;
      *) fluid_place "$@" ;;
    esac
    ;;
  release)
    case "${1:-}" in
      all) shift || true; fluid_release_all "$@" ;;
      ""|-h|--help) fluid_cmd_help release; exit 0 ;;
      *) fluid_release "$@" ;;
    esac
    ;;
  watch) fluid_watch "$@" ;;
  auto) fluid_auto "${1:-status}" ;;
  deploy) fluid_deploy "${1:-}" ;;
  setup)
    case "${1:-install}" in
      install|status|runner|"") fluid_setup "${1:-install}" "${@:2}" ;;
      --dry-run|--skip-syncthing|--skip-backup|--skip-runner) fluid_setup install "$@" ;;
      *) fluid_usage_error "setup actions: install|status|runner — see: fluid.sh setup --help" ;;
    esac
    ;;
  ci)
    case "${1:-validate}" in
      validate|list|render|"") fluid_ci "${1:-validate}" "${@:2}" ;;
      *) fluid_usage_error "ci actions: validate|list|render — see: fluid.sh ci --help" ;;
    esac
    ;;
  reload) fluid_reload "$@" ;;
  snapshot)
    [[ -n "${1:-}" ]] || fluid_usage_error "snapshot requires <stack> — see: fluid.sh snapshot --help"
    fluid_snapshot "$1"
    ;;
  continuous) fluid_continuous "${1:-status}" "${@:2}" ;;
  backup) fluid_backup "${1:-all}" "${@:2}" ;;
  *) fluid_usage_error "unknown group '$group'" ;;
esac
