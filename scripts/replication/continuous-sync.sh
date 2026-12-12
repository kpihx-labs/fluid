#!/usr/bin/env bash
# Continuous Syncthing reconcile for stacks with replication.mode=continuous.
# Usage:
#   continuous-sync.sh apply|status|list|render [stack] [--holder NAME]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=../core/lib.sh
source "$ROOT/scripts/core/lib.sh"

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
PY=(python3 "$ROOT/scripts/replication/continuous.py")
EXTRA=()
[[ -n "$HOLDER" ]] && EXTRA+=(--holder "$HOLDER")

fluid_log_session_start "continuous-sync.sh" "$CMD" ${STACK:+"$STACK"}
fluid_log_install_exit_trap
fluid_log_step "continuous-sync cmd=${CMD} identity=${IDENTITY} stack=${STACK:-all}"

case "$CMD" in
  list)
    "${PY[@]}" list
    ;;
  render)
    if [[ -n "${FLUID_SYNCTHING_CONFIG:-}" ]]; then
      out="$FLUID_SYNCTHING_CONFIG"
    else
      out="$(python3 -c '
import json, os, re, sys
from pathlib import Path
root = Path(sys.argv[1])
text = re.sub(r"(?m)^[ \t]*//.*\n", "", (root / "assets" / "fluid.jsonc").read_text())
c = (json.loads(text).get("continuous") or {})
d = c.get("config_dir")
if not d:
    raise SystemExit("FAIL: continuous.config_dir missing in fluid.jsonc")
print(os.path.expandvars(os.path.expanduser(str(d))) + "/config.xml")
' "$ROOT")"
    fi
    mkdir -p "$(dirname "$out")"
    "${PY[@]}" render --identity "$IDENTITY" "${EXTRA[@]}" --output "$out"
    ;;
  apply)
    "${PY[@]}" apply --identity "$IDENTITY" "${EXTRA[@]}"
    # Config only — daemon install is fluid setup's job (sole installer).
    if systemctl --user is-active syncthing.service >/dev/null 2>&1; then
      systemctl --user restart syncthing.service 2>/dev/null || true
    elif docker ps --format '{{.Names}}' 2>/dev/null | grep -qx fluid-syncthing; then
      docker restart fluid-syncthing >/dev/null 2>&1 || true
    else
      fluid_log_warning "no Syncthing daemon running — run: fluid.sh setup"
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
