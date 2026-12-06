#!/usr/bin/env bash
# fluid/scripts/lib.sh — shared helpers + P2P carry/release
set -euo pipefail

FLUID_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STACKS_FILE="${FLUID_ROOT}/assets/stacks.jsonc"
INFRA_FILE="${FLUID_ROOT}/assets/infra.json"
CONFIG_FILE="${FLUID_ROOT}/assets/fluid.jsonc"
AGENTS_DIR="${AGENTS_DIR:-$HOME/.agents}"
P2P_PY="${FLUID_ROOT}/scripts/p2p.py"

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

fluid_config_get() {
  # fluid_config_get sync.heartbeat_sec
  local dotted="$1"
  fluid_jsonc_strip "$CONFIG_FILE" | python3 -c '
import json,sys
d=json.load(sys.stdin)
cur=d
for part in sys.argv[1].split("."):
  cur=cur[part]
print(cur)
' "$dotted"
}

fluid_current_infra() {
  if [[ -x "$AGENTS_DIR/skills/k-infras/scripts/current_infra.sh" ]]; then
    local out
    out="$(bash "$AGENTS_DIR/skills/k-infras/scripts/current_infra.sh" 2>/dev/null || true)"
    if [[ -n "${out}" ]]; then
      # last non-empty line
      echo "$out" | awk 'NF{line=$0} END{print line}'
      return 0
    fi
  fi
  local h; h="$(hostname -s 2>/dev/null || hostname)"
  case "$h" in
    *pve-debian*|pve-debian) echo node-a ;;
    *ubuntu*|node-b) echo node-b ;;
    *s25*) echo kpihx-s25 ;;
    *)
      # match infra.json hostnames
      python3 -c '
import json,sys
h=sys.argv[1].lower()
infra=json.load(open(sys.argv[2]))
for name,meta in (infra.get("infras") or {}).items():
  hn=str(meta.get("hostname") or name).lower()
  if h==hn or name in h:
    print(name); sys.exit(0)
print(h)
' "$h" "$INFRA_FILE"
      ;;
  esac
}

fluid_tailscale_ready() {
  if ! command -v tailscale >/dev/null 2>&1; then
    echo "FAIL: tailscale CLI missing"
    return 1
  fi
  if ! tailscale status >/dev/null 2>&1; then
    echo "FAIL: tailscale not up"
    return 1
  fi
  local infra magic
  infra="$(fluid_current_infra | tail -1)"
  magic="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print((d.get("infras") or {}).get(sys.argv[2],{}).get("magicdns",""))' "$INFRA_FILE" "$infra")"
  if [[ -z "$magic" ]]; then
    echo "FAIL: infra '$infra' missing from assets/infra.json"
    return 1
  fi
  echo "OK: tailscale up; identity=$infra magicdns=$magic"
}

fluid_status() {
  echo "Fluid root: $FLUID_ROOT"
  echo "Infra: $(fluid_current_infra | tail -1)"
  echo "Config: heartbeat=$(fluid_config_get sync.heartbeat_sec)s ttl=$(fluid_config_get sync.ttl_sec)s port=$(fluid_config_get api.listen_port)"
  echo "Order (priority high→low):"
  local s
  while IFS= read -r s; do
    [[ -z "$s" ]] && continue
    local desc carriers placement
    desc="$(fluid_stack_field "$s" description)"
    carriers="$(fluid_stack_field "$s" carriers)"
    placement="$(fluid_stack_field "$s" placement)"
    printf '  %-18s placement=%-13s carriers=[%s]\n    %s\n' "$s" "$placement" "$carriers" "$desc"
  done < <(fluid_order)
}

fluid_check() {
  local stack="$1"
  local htype hport cname
  htype="$(fluid_jsonc_strip "$STACKS_FILE" | python3 -c '
import json,sys
s=sys.argv[1]; h=json.load(sys.stdin)["stacks"][s].get("health") or {}
print(h.get("type") or "docker")
' "$stack")"
  case "$htype" in
    tcp)
      hport="$(fluid_jsonc_strip "$STACKS_FILE" | python3 -c '
import json,sys
s=sys.argv[1]; h=json.load(sys.stdin)["stacks"][s].get("health") or {}
print(h.get("port") or "")
' "$stack")"
      [[ -n "$hport" ]] || { echo "FAIL: health.port missing for $stack"; return 1; }
      if (echo >/dev/tcp/127.0.0.1/"$hport") >/dev/null 2>&1; then
        echo "OK: $stack tcp/$hport"
        return 0
      fi
      echo "FAIL: $stack tcp/$hport closed"
      return 1
      ;;
    docker|*)
      cname="$(fluid_jsonc_strip "$STACKS_FILE" | python3 -c '
import json,sys
s=sys.argv[1]; d=json.load(sys.stdin)["stacks"][s]
h=d.get("health") or {}
print(h.get("container") or s)
' "$stack")"
      if ! command -v docker >/dev/null 2>&1; then
        echo "docker not available on this host"
        return 1
      fi
      docker ps --format '{{.Names}}\t{{.Status}}' | grep -E "^${cname}[[:space:]]" || {
        echo "FAIL: container '$cname' not running"
        return 1
      }
      echo "OK: $cname running"
      ;;
  esac
}

fluid_compose_up() {
  local stack="$1"
  local dir file proj
  dir="$(fluid_stack_field "$stack" compose_dir)"
  file="$(fluid_stack_field "$stack" compose_file)"
  proj="$(fluid_stack_field "$stack" project_name)"
  [[ -d "$dir" ]] || { echo "missing compose_dir: $dir"; return 1; }
  if ! command -v docker >/dev/null 2>&1; then
    echo "docker not available — Termux: run fluid API / binaries per deploy-on-infra.md"
    return 1
  fi
  docker network inspect proxy >/dev/null 2>&1 || docker network create proxy
  local infra
  infra="$(fluid_current_infra | tail -1)"
  if [[ "$stack" == "fluid" ]]; then
    (
      cd "$dir" &&
      FLUID_IDENTITY="$infra" \
      FLUID_ASSETS_DIR="$FLUID_ROOT/assets" \
      HOSTNAME="$(hostname -s 2>/dev/null || hostname)" \
      docker compose -p "$proj" -f "$file" up -d --build
    )
  else
    ( cd "$dir" && docker compose -p "$proj" -f "$file" up -d )
  fi
}

fluid_carry() {
  local stack="$1"
  local infra carriers placement decision rc
  infra="$(fluid_current_infra | tail -1)"
  carriers="$(fluid_stack_field "$stack" carriers)"
  placement="$(fluid_stack_field "$stack" placement)"
  case " $carriers " in
    *" $infra "*) ;;
    *)
      echo "refuse: infra '$infra' not in carriers for '$stack' (carriers: $carriers)"
      return 1
      ;;
  esac

  # Stack "fluid" (API) always starts locally — mesh bootstrap
  if [[ "$stack" == "fluid" ]]; then
    fluid_compose_up fluid
    fluid_check fluid || true
    return 0
  fi

  # P2P pull on upstream carriers (single-writer)
  set +e
  decision="$(python3 "$P2P_PY" pull-upstream --service "$stack" --identity "$infra" 2>/dev/null)"
  rc=$?
  set -e
  echo "p2p: $decision"
  if [[ "$rc" -eq 10 ]]; then
    echo "skip: upstream holder alive"
    return 10
  fi
  if [[ "$rc" -eq 2 ]]; then
    echo "refuse: not in carriers"
    return 1
  fi
  if [[ "$rc" -ne 0 ]]; then
    echo "p2p pull failed (rc=$rc) — refusing start (fail-closed)"
    return 1
  fi

  # Announce hold (epoch++) on local API — require fluid API up
  if ! fluid_check fluid >/dev/null 2>&1; then
    echo "fluid API not up — carrying fluid first"
    fluid_compose_up fluid
    sleep 1
  fi
  python3 "$P2P_PY" hold --service "$stack" --identity "$infra" --status starting >/dev/null

  fluid_compose_up "$stack"
  fluid_check "$stack" || true
  python3 "$P2P_PY" hold --service "$stack" --identity "$infra" --status running
  echo "carried $stack on $infra (placement=$placement); push loop is inside fluid API → successor"
}

fluid_release() {
  local stack="$1"
  local dir file proj infra
  infra="$(fluid_current_infra | tail -1)"
  dir="$(fluid_stack_field "$stack" compose_dir)"
  file="$(fluid_stack_field "$stack" compose_file)"
  proj="$(fluid_stack_field "$stack" project_name)"
  if command -v docker >/dev/null 2>&1 && [[ -d "$dir" ]]; then
    ( cd "$dir" && docker compose -p "$proj" -f "$file" down )
  fi
  if [[ "$stack" != "fluid" ]]; then
    python3 "$P2P_PY" release --service "$stack" --identity "$infra" 2>/dev/null || true
  fi
}

fluid_peers() {
  local port
  port="$(fluid_config_get api.listen_port)"
  curl -fsS "http://127.0.0.1:${port}/peers" | python3 -m json.tool
}

fluid_watch() {
  # One-shot: for each single-writer stack where we are successor, TTL+confirm logic
  local infra s
  infra="$(fluid_current_infra | tail -1)"
  while IFS= read -r s; do
    [[ -z "$s" || "$s" == "fluid" ]] && continue
    local placement
    placement="$(fluid_stack_field "$s" placement)"
    [[ "$placement" == "single-writer" ]] || continue
    python3 "$P2P_PY" watch-successor --service "$s" --identity "$infra" || true
  done < <(fluid_order)
}
