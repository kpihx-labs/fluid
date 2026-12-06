#!/usr/bin/env bash
# Continuous Syncthing reconcile for stacks with replication.mode=continuous.
# Usage:
#   continuous-sync.sh apply|status|list|render [stack] [--holder NAME]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=lib.sh
source "$ROOT/scripts/lib.sh"

CMD="${1:-apply}"
shift || true

STACK=""
HOLDER=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --holder) HOLDER="${2:-}"; shift 2 ;;
    --identity) IDENTITY_OVERRIDE="${2:-}"; shift 2 ;;
    -*)
      echo "unknown flag: $1" >&2
      exit 2
      ;;
    *)
      STACK="$1"
      shift
      ;;
  esac
done

IDENTITY="${IDENTITY_OVERRIDE:-${FLUID_IDENTITY:-$(fluid_current_infra | tail -1)}}"
PY=(python3 "$ROOT/scripts/continuous.py")
EXTRA=()
[[ -n "$HOLDER" ]] && EXTRA+=(--holder "$HOLDER")

case "$CMD" in
  list)
    "${PY[@]}" list
    ;;
  render)
    out="${FLUID_SYNCTHING_CONFIG:-$HOME/.local/share/fluid/syncthing/config.xml}"
    mkdir -p "$(dirname "$out")"
    "${PY[@]}" render --identity "$IDENTITY" "${EXTRA[@]}" --output "$out"
    ;;
  apply)
    "${PY[@]}" apply --identity "$IDENTITY" "${EXTRA[@]}"
    # Best-effort: restart user syncthing if unit exists
    if systemctl --user is-enabled syncthing.service >/dev/null 2>&1; then
      systemctl --user restart syncthing.service 2>/dev/null || true
    elif systemctl is-enabled syncthing@*.service >/dev/null 2>&1; then
      true
    fi
    ;;
  status)
    if [[ -n "$STACK" ]]; then
      "${PY[@]}" status --identity "$IDENTITY" --stack "$STACK"
    else
      "${PY[@]}" status --identity "$IDENTITY"
    fi
    ;;
  *)
    echo "usage: continuous-sync.sh apply|status|list|render [stack] [--holder NAME]" >&2
    exit 2
    ;;
esac
