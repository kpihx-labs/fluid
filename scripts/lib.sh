#!/usr/bin/env bash
# fluid/scripts/lib.sh — shared helpers
set -euo pipefail

FLUID_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STACKS_FILE="${FLUID_ROOT}/assets/stacks.jsonc"
AGENTS_DIR="${AGENTS_DIR:-$HOME/.agents}"

fluid_jsonc_strip() {
  # JSONC → JSON: drop full-line // comments only (never touch http:// inside strings)
  sed -E '/^[[:space:]]*\/\//d' "$1" | tr -d '\r'
}

fluid_order() {
  fluid_jsonc_strip "$STACKS_FILE" | python3 -c 'import json,sys; d=json.load(sys.stdin); print("\n".join(d.get("order",[])))'
}

fluid_stack_field() {
  local stack="$1" field="$2"
  fluid_jsonc_strip "$STACKS_FILE" | python3 -c '
import json,sys,os
stack,field=sys.argv[1],sys.argv[2]
d=json.load(sys.stdin)["stacks"][stack]
v=d.get(field,"")
if isinstance(v,list):
  print(" ".join(v))
else:
  print(os.path.expandvars(str(v)))
' "$stack" "$field"
}

fluid_current_infra() {
  if [[ -x "$AGENTS_DIR/skills/k-infras/scripts/current_infra.sh" ]]; then
    bash "$AGENTS_DIR/skills/k-infras/scripts/current_infra.sh" 2>/dev/null || true
  fi
  # fallback: hostname heuristics
  local h; h="$(hostname -s 2>/dev/null || hostname)"
  case "$h" in
    *pve-debian*|pve-debian) echo node-a ;;
    *ubuntu*|node-b) echo node-b ;;
    *s25*) echo kpihx-s25 ;;
    *) echo "${h}" ;;
  esac
}

fluid_status() {
  echo "Fluid root: $FLUID_ROOT"
  echo "Infra: $(fluid_current_infra | tail -1)"
  echo "Order (priority high→low):"
  local s
  while IFS= read -r s; do
    [[ -z "$s" ]] && continue
    local desc carriers
    desc="$(fluid_stack_field "$s" description)"
    carriers="$(fluid_stack_field "$s" carriers)"
    printf '  %-14s carriers=[%s]\n    %s\n' "$s" "$carriers" "$desc"
  done < <(fluid_order)
}

fluid_check() {
  local stack="$1"
  local cname
  cname="$(fluid_jsonc_strip "$STACKS_FILE" | python3 -c '
import json,sys
s=sys.argv[1]; d=json.load(sys.stdin)["stacks"][s]
h=d.get("health") or {}
print(h.get("container") or s)
' "$stack")"
  if command -v docker >/dev/null 2>&1; then
    docker ps --format '{{.Names}}\t{{.Status}}' | grep -E "^${cname}[[:space:]]" || {
      echo "FAIL: container '$cname' not running"
      return 1
    }
    echo "OK: $cname running"
  else
    echo "docker not available on this host"
    return 1
  fi
}

fluid_carry() {
  local stack="$1"
  local dir file proj
  dir="$(fluid_stack_field "$stack" compose_dir)"
  file="$(fluid_stack_field "$stack" compose_file)"
  proj="$(fluid_stack_field "$stack" project_name)"
  [[ -d "$dir" ]] || { echo "missing compose_dir: $dir"; return 1; }
  # ensure external proxy network
  docker network inspect proxy >/dev/null 2>&1 || docker network create proxy
  ( cd "$dir" && docker compose -p "$proj" -f "$file" up -d )
  fluid_check "$stack" || true
}

fluid_release() {
  local stack="$1"
  local dir file proj
  dir="$(fluid_stack_field "$stack" compose_dir)"
  file="$(fluid_stack_field "$stack" compose_file)"
  proj="$(fluid_stack_field "$stack" project_name)"
  ( cd "$dir" && docker compose -p "$proj" -f "$file" down )
}
