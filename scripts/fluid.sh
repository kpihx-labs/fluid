#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=lib.sh
source "$ROOT/scripts/lib.sh"

cmd="${1:-status}"
shift || true
case "$cmd" in
  status)   fluid_status "$@" ;;
  check)    fluid_check "${1:?stack name required}" ;;
  carry)    fluid_carry "${1:?stack name required}" ;;
  release)  fluid_release "${1:?stack name required}" ;;
  peers)    fluid_peers "$@" ;;
  watch)    fluid_watch "$@" ;;
  ready)    fluid_tailscale_ready "$@" ;;
  *)
    echo "usage: $0 status|check|carry|release|peers|watch|ready [stack]"
    exit 2
    ;;
esac
