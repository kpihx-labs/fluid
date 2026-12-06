#!/usr/bin/env bash
# fluid/scripts/lib.sh — P2P + full manual control plane
set -euo pipefail

FLUID_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STACKS_FILE="${FLUID_ROOT}/assets/stacks.jsonc"
INFRA_FILE="${FLUID_ROOT}/assets/infra.json"
CONFIG_FILE="${FLUID_ROOT}/assets/fluid.jsonc"
AGENTS_DIR="${AGENTS_DIR:-$HOME/.agents}"
P2P_PY="${FLUID_ROOT}/scripts/p2p.py"

# ── primitives ──────────────────────────────────────────────────────────────

fluid_jsonc_strip() {
  sed -E '/^[[:space:]]*\/\//d' "$1" | tr -d '\r'
}

# Shared API token for mutations (env wins; else fluid.jsonc deploy.token)
if [[ -z "${FLUID_DEPLOY_TOKEN:-}" ]]; then
  FLUID_DEPLOY_TOKEN="$(fluid_jsonc_strip "$CONFIG_FILE" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("deploy",{}).get("token") or "")' 2>/dev/null || true)"
  export FLUID_DEPLOY_TOKEN
fi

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

fluid_api_port() {
  fluid_config_get api.listen_port
}

fluid_api() {
  # fluid_api GET|POST path [json-body]
  local method="$1" path="$2" body="${3-}"
  local port url hdrs=(-H 'Content-Type: application/json')
  port="$(fluid_api_port)"
  url="http://127.0.0.1:${port}${path}"
  if [[ -n "${FLUID_DEPLOY_TOKEN:-}" ]]; then
    hdrs+=(-H "X-Fluid-Token: ${FLUID_DEPLOY_TOKEN}")
  fi
  if [[ -z "$body" ]]; then
    body='{}'
  fi
  if [[ "$method" == "GET" ]]; then
    curl -fsS --max-time 3 "$url"
  else
    curl -fsS --max-time 3 -X POST "${hdrs[@]}" -d "$body" "$url"
  fi
}

fluid_current_infra() {
  if [[ -x "$AGENTS_DIR/skills/k-infras/scripts/current_infra.sh" ]]; then
    local out
    out="$(bash "$AGENTS_DIR/skills/k-infras/scripts/current_infra.sh" 2>/dev/null || true)"
    if [[ -n "${out}" ]]; then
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

fluid_require_carrier() {
  local stack="$1" infra="$2"
  local carriers
  carriers="$(fluid_stack_field "$stack" carriers)"
  case " $carriers " in
    *" $infra "*) return 0 ;;
    *)
      echo "refuse: infra '$infra' not in carriers for '$stack' (carriers: $carriers)" >&2
      return 1
      ;;
  esac
}

fluid_ensure_api() {
  if fluid_check fluid >/dev/null 2>&1; then
    return 0
  fi
  echo "fluid API down — starting local fluid stack"
  fluid_compose_up fluid
  local i
  for i in 1 2 3 4 5 6 7 8; do
    sleep 0.5
    fluid_check fluid >/dev/null 2>&1 && return 0
  done
  echo "FAIL: fluid API still down on :$(fluid_api_port)" >&2
  return 1
}

# ── readiness / status ──────────────────────────────────────────────────────

fluid_tailscale_ready() {
  if ! command -v tailscale >/dev/null 2>&1; then
    echo "FAIL: tailscale CLI missing"; return 1
  fi
  if ! tailscale status >/dev/null 2>&1; then
    echo "FAIL: tailscale not up"; return 1
  fi
  local infra magic
  infra="$(fluid_current_infra | tail -1)"
  magic="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print((d.get("infras") or {}).get(sys.argv[2],{}).get("magicdns",""))' "$INFRA_FILE" "$infra")"
  if [[ -z "$magic" ]]; then
    echo "FAIL: infra '$infra' missing from assets/infra.json"; return 1
  fi
  echo "OK: tailscale up; identity=$infra magicdns=$magic"
}

fluid_status() {
  local infra auto_line
  infra="$(fluid_current_infra | tail -1)"
  echo "Fluid root: $FLUID_ROOT"
  echo "Infra: $infra"
  echo "Config: heartbeat=$(fluid_config_get sync.heartbeat_sec)s ttl=$(fluid_config_get sync.ttl_sec)s K=$(fluid_config_get sync.successor_window_k) port=$(fluid_api_port)"
  if fluid_check fluid >/dev/null 2>&1; then
    auto_line="$(fluid_api GET /sync 2>/dev/null || true)"
    if [[ -n "$auto_line" ]]; then
      echo "Sync: $auto_line"
    fi
  else
    echo "Sync: API down (config default auto_enabled=$(fluid_config_get sync.auto_enabled))"
  fi
  echo "Order (priority high→low):"
  local s
  while IFS= read -r s; do
    [[ -z "$s" ]] && continue
    printf '  %-18s placement=%-13s carriers=[%s]\n    %s\n' \
      "$s" "$(fluid_stack_field "$s" placement)" "$(fluid_stack_field "$s" carriers)" "$(fluid_stack_field "$s" description)"
  done < <(fluid_order)
}

fluid_help() {
  cat <<'EOF'
fluid.sh — Fluid control plane (manual-first, auto optional)

Identity / mesh
  ready                         Tailscale + infra.json check
  status                        Local overview (order, placement, sync)
  peers                         Mesh peers from local API
  leases                        Local held + received signals
  where <stack>                 Probe every peer for stack holder
  sync | auto                   Show auto_enabled + timings
  auto on|off|status            Enable/disable auto orphan-take (runtime)

Lifecycle (respects P2P pull for single-writer unless forced)
  carry <stack>                 Start if allowed (skip if upstream holds)
  release <stack>               Stop local compose + release lease
  force-carry <stack>           Bypass upstream pull — start here now
  force-release <stack>         Stop local + force-clear lease
  migrate <stack> [from]        Ask holder to release, then force-carry here
  adopt <stack>                 Take orphan (TTL confirm) then force-carry
  hold <stack>                  Announce lease only (no compose)
  unhold <stack>                Drop local lease only (no compose down)

Bulk
  carry-all                     carry each stack in order (skips held upstream)
  release-all                   release every non-fluid stack locally
  check <stack>                 Health (tcp|docker)
  check-all                     check every stack in order
  watch                         One-shot K-window TTL scan (no-op if auto off)
  snapshot <stack>              rsync volume snapshot to K successors
  continuous apply|status|list  Syncthing reconcile for continuous stacks
  reload                        Force API config reload + notify K successors
  deploy [stacks]               git push skill + POST /deploy to peers (auto guard)
  up <stack>                    alias force-carry
  down <stack>                  alias force-release

Config files
  assets/stacks.jsonc   order + carriers + placement + replication
  assets/infra.json     Tailscale MagicDNS / IPs
  assets/fluid.jsonc    heartbeat, ttl, successor_window_k (default 1), snapshot.*, continuous.*
EOF
}

fluid_snapshot() {
  local stack="$1"
  [[ -n "$stack" ]] || { echo "usage: fluid.sh snapshot <stack>" >&2; return 2; }
  bash "$FLUID_ROOT/scripts/snapshot-push.sh" "$stack"
}

fluid_continuous() {
  local sub="${1:-status}"
  shift || true
  bash "$FLUID_ROOT/scripts/continuous-sync.sh" "$sub" "$@"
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
        echo "OK: $stack tcp/$hport"; return 0
      fi
      echo "FAIL: $stack tcp/$hport closed"; return 1
      ;;
    docker|*)
      cname="$(fluid_jsonc_strip "$STACKS_FILE" | python3 -c '
import json,sys
s=sys.argv[1]; d=json.load(sys.stdin)["stacks"][s]
h=d.get("health") or {}
print(h.get("container") or s)
' "$stack")"
      if ! command -v docker >/dev/null 2>&1; then
        echo "docker not available on this host"; return 1
      fi
      docker ps --format '{{.Names}}\t{{.Status}}' | grep -E "^${cname}[[:space:]]" || {
        echo "FAIL: container '$cname' not running"; return 1
      }
      echo "OK: $cname running"
      ;;
  esac
}

fluid_check_all() {
  local s rc=0
  while IFS= read -r s; do
    [[ -z "$s" ]] && continue
    fluid_check "$s" || rc=1
  done < <(fluid_order)
  return "$rc"
}

# ── compose ─────────────────────────────────────────────────────────────────

fluid_compose_up() {
  local stack="$1"
  local dir file proj infra
  dir="$(fluid_stack_field "$stack" compose_dir)"
  file="$(fluid_stack_field "$stack" compose_file)"
  proj="$(fluid_stack_field "$stack" project_name)"
  [[ -d "$dir" ]] || { echo "missing compose_dir: $dir"; return 1; }
  if ! command -v docker >/dev/null 2>&1; then
    echo "docker not available — Termux: see deploy-on-infra.md"; return 1
  fi
  docker network inspect proxy >/dev/null 2>&1 || docker network create proxy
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

fluid_compose_down() {
  local stack="$1"
  local dir file proj
  dir="$(fluid_stack_field "$stack" compose_dir)"
  file="$(fluid_stack_field "$stack" compose_file)"
  proj="$(fluid_stack_field "$stack" project_name)"
  [[ -d "$dir" ]] || return 0
  command -v docker >/dev/null 2>&1 || return 0
  ( cd "$dir" && docker compose -p "$proj" -f "$file" down )
}

# ── auto / sync ─────────────────────────────────────────────────────────────

fluid_sync_show() {
  fluid_ensure_api
  fluid_api GET /sync | python3 -m json.tool
}

fluid_auto() {
  local mode="${1:-status}"
  fluid_ensure_api
  case "$mode" in
    status|"")
      fluid_sync_show
      ;;
    on|enable|true|1)
      fluid_api POST /sync '{"auto_enabled":true}' | python3 -m json.tool
      echo "auto orphan-take ENABLED (heartbeats still always on for held stacks)"
      ;;
    off|disable|false|0)
      fluid_api POST /sync '{"auto_enabled":false}' | python3 -m json.tool
      echo "auto orphan-take DISABLED — use migrate / force-carry / adopt manually"
      ;;
    *)
      echo "usage: fluid.sh auto on|off|status" >&2
      return 2
      ;;
  esac
}

fluid_auto_is_on() {
  fluid_ensure_api >/dev/null 2>&1 || return 1
  fluid_api GET /sync 2>/dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("auto_enabled") else 1)'
}

# ── leases / where ──────────────────────────────────────────────────────────

fluid_leases() {
  fluid_ensure_api
  fluid_api GET /leases | python3 -m json.tool
}

fluid_peers() {
  fluid_ensure_api
  fluid_api GET /peers | python3 -m json.tool
}

fluid_where() {
  local stack="$1"
  [[ -n "$stack" ]] || { echo "usage: fluid.sh where <stack>" >&2; return 2; }
  local infra
  infra="$(fluid_current_infra | tail -1)"
  python3 "$P2P_PY" where --service "$stack" --identity "$infra"
}

# ── carry / release (gated) ─────────────────────────────────────────────────

fluid_carry() {
  local stack="$1"
  local infra placement decision rc
  infra="$(fluid_current_infra | tail -1)"
  fluid_require_carrier "$stack" "$infra"
  placement="$(fluid_stack_field "$stack" placement)"

  if [[ "$stack" == "fluid" ]]; then
    fluid_compose_up fluid
    fluid_check fluid || true
    return 0
  fi

  set +e
  decision="$(python3 "$P2P_PY" pull-upstream --service "$stack" --identity "$infra" 2>/dev/null)"
  rc=$?
  set -e
  echo "p2p: $decision"
  if [[ "$rc" -eq 10 ]]; then
    echo "skip: upstream holder alive — use force-carry or migrate to override"
    return 10
  fi
  [[ "$rc" -eq 2 ]] && return 1
  if [[ "$rc" -ne 0 ]]; then
    echo "p2p pull failed (rc=$rc) — refusing (fail-closed); use force-carry" >&2
    return 1
  fi

  fluid_ensure_api
  python3 "$P2P_PY" hold --service "$stack" --identity "$infra" --status starting >/dev/null
  fluid_compose_up "$stack"
  fluid_check "$stack" || true
  python3 "$P2P_PY" hold --service "$stack" --identity "$infra" --status running
  echo "carried $stack on $infra (placement=$placement)"
}

fluid_force_carry() {
  local stack="$1"
  local infra decision rc
  infra="$(fluid_current_infra | tail -1)"
  fluid_require_carrier "$stack" "$infra"
  if [[ "$stack" == "fluid" ]]; then
    fluid_compose_up fluid
    fluid_check fluid || true
    return 0
  fi
  # Soft quorum: refuse if another carrier already holds locally (unless UNSAFE)
  if [[ "${FLUID_FORCE_UNSAFE:-0}" != "1" ]]; then
    set +e
    decision="$(python3 "$P2P_PY" pull-upstream --service "$stack" --identity "$infra" 2>/dev/null)"
    rc=$?
    set -e
    if [[ "$rc" -eq 10 ]]; then
      echo "force-carry refused: $decision (set FLUID_FORCE_UNSAFE=1 to override)" >&2
      return 10
    fi
  fi
  fluid_ensure_api
  echo "force-carry $stack on $infra (fencing hold max_epoch+1)"
  python3 "$P2P_PY" hold --service "$stack" --identity "$infra" --status starting >/dev/null
  fluid_compose_up "$stack"
  fluid_check "$stack" || true
  python3 "$P2P_PY" hold --service "$stack" --identity "$infra" --status running
  echo "force-carried $stack on $infra"
}

fluid_release() {
  local stack="$1"
  local infra
  infra="$(fluid_current_infra | tail -1)"
  fluid_compose_down "$stack"
  if [[ "$stack" != "fluid" ]]; then
    python3 "$P2P_PY" release --service "$stack" --identity "$infra" 2>/dev/null || true
  fi
  echo "released $stack on $infra"
}

fluid_force_release() {
  local stack="$1"
  local infra
  infra="$(fluid_current_infra | tail -1)"
  fluid_compose_down "$stack"
  if [[ "$stack" != "fluid" ]] && fluid_check fluid >/dev/null 2>&1; then
    python3 "$P2P_PY" release --service "$stack" --identity "$infra" --force 2>/dev/null || \
      fluid_api POST /release "{\"service\":\"$stack\",\"holder\":\"$infra\",\"force\":true}" >/dev/null || true
  fi
  echo "force-released $stack on $infra"
}

fluid_hold_only() {
  local stack="$1"
  local infra
  infra="$(fluid_current_infra | tail -1)"
  fluid_require_carrier "$stack" "$infra"
  fluid_ensure_api
  python3 "$P2P_PY" hold --service "$stack" --identity "$infra" --status running
}

fluid_unhold_only() {
  local stack="$1"
  local infra
  infra="$(fluid_current_infra | tail -1)"
  fluid_ensure_api
  python3 "$P2P_PY" release --service "$stack" --identity "$infra" --force
}

# ── migrate / adopt ─────────────────────────────────────────────────────────

fluid_migrate() {
  # migrate <stack> [from-infra]
  local stack="$1"
  local from="${2:-}"
  local infra holder
  infra="$(fluid_current_infra | tail -1)"
  fluid_require_carrier "$stack" "$infra"
  fluid_ensure_api

  if [[ -z "$from" ]]; then
    holder="$(python3 "$P2P_PY" where --service "$stack" --identity "$infra" --holder-only 2>/dev/null || true)"
  else
    holder="$from"
  fi

  if [[ -n "$holder" && "$holder" != "$infra" && "$holder" != "none" ]]; then
    echo "migrate: asking $holder to release $stack"
    python3 "$P2P_PY" remote-release --service "$stack" --peer "$holder" --identity "$infra" || \
      echo "warn: remote release failed — forcing carry (operator must ensure old node stopped)" >&2
  else
    echo "migrate: no remote holder detected (or already local)"
  fi
  # Intentional takeover after (attempted) remote release
  FLUID_FORCE_UNSAFE=1 fluid_force_carry "$stack"
}

fluid_adopt() {
  local stack="$1"
  local infra pred
  infra="$(fluid_current_infra | tail -1)"
  fluid_require_carrier "$stack" "$infra"
  set +e
  local out
  out="$(python3 "$P2P_PY" watch-successor --service "$stack" --identity "$infra" 2>/dev/null)"
  set -e
  echo "adopt probe: $out"
  if echo "$out" | grep -q '"action": "take"\|"orphan": true'; then
    fluid_force_carry "$stack"
  else
    echo "not adopting — upstream still alive or not successor; use migrate/force-carry" >&2
    return 1
  fi
}

# ── bulk ────────────────────────────────────────────────────────────────────

fluid_carry_all() {
  local s rc=0
  while IFS= read -r s; do
    [[ -z "$s" ]] && continue
    echo "── carry $s ──"
    set +e
    fluid_carry "$s"
    local c=$?
    set -e
    # 10 = skip upstream is OK
    if [[ "$c" -ne 0 && "$c" -ne 10 ]]; then rc=1; fi
  done < <(fluid_order)
  return "$rc"
}

fluid_release_all() {
  local s
  while IFS= read -r s; do
    [[ -z "$s" || "$s" == "fluid" ]] && continue
    echo "── release $s ──"
    fluid_release "$s" || true
  done < <(fluid_order)
}

fluid_auto_adopt_is_on() {
  local v
  v="$(fluid_config_get sync.auto_adopt 2>/dev/null || echo false)"
  [[ "${FLUID_AUTO_ADOPT:-$v}" =~ ^(1|true|True|yes|on)$ ]]
}

fluid_watch() {
  if fluid_check fluid >/dev/null 2>&1 && ! fluid_auto_is_on; then
    echo "auto disabled — watch is a no-op (enable with: fluid.sh auto on)"
    return 0
  fi
  local infra s out adopt
  infra="$(fluid_current_infra | tail -1)"
  adopt=0
  fluid_auto_adopt_is_on && adopt=1
  while IFS= read -r s; do
    [[ -z "$s" || "$s" == "fluid" ]] && continue
    [[ "$(fluid_stack_field "$s" placement)" == "single-writer" ]] || continue
    set +e
    out="$(python3 "$P2P_PY" watch-successor --service "$s" --identity "$infra" 2>/dev/null)"
    set -e
    echo "$s: $out"
    if [[ "$adopt" -eq 1 ]] && echo "$out" | grep -q '"action": "take"'; then
      # Orphan confirmed by watch → real force-carry (hold with max_epoch+1)
      echo "auto_adopt: force-carry orphan $s on $infra (epoch++)"
      if ! fluid_force_carry "$s"; then
        echo "auto_adopt: force-carry FAILED for $s" >&2
      fi
    fi
  done < <(fluid_order)
}

fluid_reload() {
  fluid_ensure_api
  python3 "$P2P_PY" reload
}

fluid_deploy() {
  # fluid_deploy [comma-separated-stacks]  — default from fluid.jsonc deploy.default_stacks
  local stacks="${1:-}"
  local infra root branch
  infra="$(fluid_current_infra | tail -1)"
  root="$FLUID_ROOT"
  branch="$(git -C "$root" branch --show-current 2>/dev/null || echo main)"

  echo "── git push ($branch) → gitlab + github ──"
  git -C "$root" push gitlab "$branch"
  git -C "$root" push github "$branch"

  fluid_ensure_api
  echo "── broadcast POST /deploy (peers with auto_enabled only succeed) ──"
  local args=(deploy-broadcast --identity "$infra")
  [[ -n "$stacks" ]] && args+=(--stacks "$stacks")
  python3 "$P2P_PY" "${args[@]}"
}
