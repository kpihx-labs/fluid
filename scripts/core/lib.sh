#!/usr/bin/env bash
# fluid/scripts/core/lib.sh — P2P + full manual control plane
set -euo pipefail

export FLUID_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
STACKS_FILE="${FLUID_ROOT}/assets/stacks.jsonc"
EXTERNAL_STACKS_FILE="${FLUID_EXTERNAL_STACKS:-${HOME}/.config/fluid/external-stacks.jsonc}"
INFRA_FILE="${FLUID_ROOT}/assets/infras.json"
CONFIG_FILE="${FLUID_ROOT}/assets/fluid.jsonc"
FLUID_ENV_FILE="${FLUID_ROOT}/.env"
FLUID_ENV_EXAMPLE="${FLUID_ROOT}/.env.example"
P2P_PY="${FLUID_ROOT}/scripts/ops/p2p.py"

# Shared syslog logging (Ubuntu `logger` → journald). Idempotent.
# shellcheck source=logging.sh
source "${FLUID_ROOT}/scripts/core/logging.sh"

# ── primitives ──────────────────────────────────────────────────────────────

fluid_jsonc_strip() {
  sed -E '/^[[:space:]]*\/\//d' "$1" | tr -d '\r'
}

# Load assets/.env into the environment (does not override existing exports)
fluid_load_env() {
  local f="${1:-$FLUID_ENV_FILE}"
  if [[ ! -f "$f" ]]; then
    echo "WARN: missing $f — secrets not loaded (fluid_ensure_secrets may recreate from .env.example)" >&2
    fluid_log_warning "config: missing env file $f — secrets not loaded"
    return 0
  fi
  fluid_log_debug "config: loading env file $f (values never logged)"
  local line key val
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ -z "$line" || "$line" =~ ^[[:space:]]*# ]] && continue
    [[ "$line" == *=* ]] || continue
    key="${line%%=*}"
    val="${line#*=}"
    key="$(echo "$key" | sed -E 's/^[[:space:]]+|[[:space:]]+$//g')"
    val="$(echo "$val" | sed -E 's/^[[:space:]]+|[[:space:]]+$//g; s/^["'\'']//; s/["'\'']$//')"
    [[ -n "$key" ]] || continue
    if [[ -z "${!key+x}" ]]; then
      export "$key=$val"
    elif [[ -z "${!key}" && -n "$val" ]]; then
      export "$key=$val"
    fi
  done <"$f"
}

# Ensure .env exists; interactively set FLUID_VAULT_PASSPHRASE if empty
fluid_ensure_secrets() {
  local prompt="${1:-0}"
  if [[ ! -f "$FLUID_ENV_EXAMPLE" ]]; then
    echo "FAIL: missing $FLUID_ENV_EXAMPLE" >&2
    return 1
  fi
  if [[ ! -f "$FLUID_ENV_FILE" ]]; then
    cp "$FLUID_ENV_EXAMPLE" "$FLUID_ENV_FILE"
    chmod 600 "$FLUID_ENV_FILE" 2>/dev/null || true
    echo "Created $FLUID_ENV_FILE from .env.example — edit secrets before production use"
  fi
  fluid_load_env
  # FLUID_DEPLOY_TOKEN: assets/.env only — never fluid.jsonc.
  # Empty → mutations unsecured (peer API skips X-Fluid-Token check).
  if [[ "$prompt" == "1" && -z "${FLUID_DEPLOY_TOKEN:-}" ]]; then
    echo "WARN: FLUID_DEPLOY_TOKEN empty in assets/.env — deploy/mutation auth DISABLED (unsecured)" >&2
  fi
  if [[ "$prompt" == "1" && -z "${FLUID_VAULT_PASSPHRASE:-}" ]]; then
    local pass1 pass2
    echo "FLUID_VAULT_PASSPHRASE is empty in assets/.env"
    if [[ -t 0 ]]; then
      read -r -s -p "Create vault GPG passphrase: " pass1
      echo
      read -r -s -p "Confirm passphrase: " pass2
      echo
      if [[ -z "$pass1" || "$pass1" != "$pass2" ]]; then
        echo "FAIL: passphrase empty or mismatch" >&2
        return 1
      fi
      FLUID_VAULT_PASSPHRASE="$pass1" FLUID_ENV_FILE="$FLUID_ENV_FILE" python3 - <<'PY'
import os
from pathlib import Path
path = Path(os.environ["FLUID_ENV_FILE"])
val = os.environ["FLUID_VAULT_PASSPHRASE"]
lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
out, seen = [], False
for line in lines:
    if line.startswith("FLUID_VAULT_PASSPHRASE="):
        out.append("FLUID_VAULT_PASSPHRASE=" + val)
        seen = True
    else:
        out.append(line)
if not seen:
    out.append("FLUID_VAULT_PASSPHRASE=" + val)
path.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
      export FLUID_VAULT_PASSPHRASE="$pass1"
      echo "Wrote FLUID_VAULT_PASSPHRASE to assets/.env"
    else
      echo "WARN: non-interactive shell — set FLUID_VAULT_PASSPHRASE in assets/.env manually" >&2
    fi
  fi
}

fluid_ensure_secrets 0
fluid_load_env

fluid_stacks_json() {
  python3 -c '
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "scripts" / "core"))
from paths import load_all_stacks
import json
print(json.dumps(load_all_stacks(Path(sys.argv[2]), Path(sys.argv[3]))))
' "$FLUID_ROOT" "$STACKS_FILE" "$EXTERNAL_STACKS_FILE"
}

fluid_order() {
  fluid_jsonc_strip "$STACKS_FILE" | python3 -c 'import json,sys; d=json.load(sys.stdin); print("\n".join(d.get("order",[])))'
}

fluid_stack_field() {
  local stack="$1" field="$2"
  fluid_stacks_json | python3 -c '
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
  local port url hdrs=(-H 'Content-Type: application/json') rc
  port="$(fluid_api_port)"
  url="http://127.0.0.1:${port}${path}"
  fluid_log_step "api ${method} ${path}"
  if [[ -n "${FLUID_DEPLOY_TOKEN:-}" ]]; then
    hdrs+=(-H "X-Fluid-Token: ${FLUID_DEPLOY_TOKEN}")
  fi
  if [[ -z "$body" ]]; then
    body='{}'
  fi
  set +e
  if [[ "$method" == "GET" ]]; then
    curl -fsS --max-time 3 "$url"
    rc=$?
  else
    curl -fsS --max-time 3 -X POST "${hdrs[@]}" -d "$body" "$url"
    rc=$?
  fi
  set -e
  if [[ "$rc" -ne 0 ]]; then
    fluid_log_fail "api ${method} ${path} failed" "$rc"
    return "$rc"
  fi
  fluid_log_debug "api ${method} ${path} ok"
  return 0
}

# Identity: Fluid-only — FLUID_IDENTITY env, else match assets/infras.json (never external skills).
fluid_current_infra() {
  if [[ -n "${FLUID_IDENTITY:-}" ]]; then
    echo "$FLUID_IDENTITY"
    return 0
  fi
  local h
  h="$(hostname -s 2>/dev/null || hostname)"
  python3 -c '
import json, sys
h = sys.argv[1].lower().replace("_", "-")
path = sys.argv[2]
try:
    infra = json.load(open(path, encoding="utf-8"))
except OSError:
    print(h)
    raise SystemExit(0)
items = list((infra.get("infras") or {}).items())
for name, meta in items:
    hn = str(meta.get("hostname") or name).lower().replace("_", "-")
    if h == hn or h == name.lower() or name.lower() in h or hn in h:
        print(name)
        raise SystemExit(0)
# Soft heuristics only against keys already declared in infras.json
for name, _meta in items:
    n = name.lower()
    if "pve-debian" in h and "pve-debian" in n:
        print(name); raise SystemExit(0)
    if "ubuntu" in h and "ubuntu" in n:
        print(name); raise SystemExit(0)
    if "s25" in h and "s25" in n:
        print(name); raise SystemExit(0)
print(h)
' "$h" "$INFRA_FILE"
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
  fluid_log_warning "api: fluid stack down — compose up fluid"
  fluid_compose_up fluid
  local i
  for i in 1 2 3 4 5 6 7 8; do
    sleep 0.5
    fluid_check fluid >/dev/null 2>&1 && return 0
  done
  echo "FAIL: fluid API still down on :$(fluid_api_port)" >&2
  fluid_log_fail "fluid API still down on :$(fluid_api_port)" 1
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
    echo "FAIL: infra '$infra' missing from assets/infras.json"; return 1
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
Fluid — P2P stack control plane (git-style groups, zero aliases)

Usage:
  fluid.sh [--help]
  fluid.sh help <group> [action]
  fluid.sh <group> [--help]
  fluid.sh <group> <action> [--help]

Groups:
  ready                 Tailscale + identity (infras.json MagicDNS)
  status                Overview / peers / leases / auto / health
  where                 Who holds a stack across carriers
  place                 Place / adopt / hold / place all
  release               Release stack or all (--force)
  watch                 One-shot orphan scan + zombie sweep
  auto                  Orphan-take + remote deploy guard (on|off|status)
  deploy                Secrets, git push, POST /deploy, then setup
  setup                 Sole installer: timers + Syncthing + runner register
  ci                    Validate / list / render GitLab CI contracts
  reload                Reload API config + notify K successors
  snapshot              rsync volume snapshot to K successors
  continuous            Syncthing reconcile (apply|status|list)
  backup                Backup stacks (all|<stack>|schedule→setup)

Config: assets/stacks.jsonc · infras.json · fluid.jsonc · .env · ci-templates/
Docs: references/deploy-on-infra.md · multi-node-failover.md · AGENTS.md
EOF
}

# Per-group help — fluid.sh help <group> [action] | fluid.sh <group> --help
fluid_cmd_help() {
  local group="${1:-}" action="${2:-}"
  case "$group" in
    ready)
      cat <<'EOF'
Usage: fluid.sh ready

Checks (in order):
  1. tailscale CLI present
  2. tailscale status succeeds (daemon up)
  3. local identity: FLUID_IDENTITY or match assets/infras.json
  4. that identity has magicdns in assets/infras.json

Does not start Docker or the Fluid API.
EOF
      ;;
    status)
      case "$action" in
        peers)
          cat <<'EOF'
Usage: fluid.sh status peers

Mesh peer view from local Fluid API (:7676). Starts fluid stack if needed.
EOF
          ;;
        leases)
          cat <<'EOF'
Usage: fluid.sh status leases

Local held leases + received signals (API :7676).
EOF
          ;;
        auto)
          cat <<'EOF'
Usage: fluid.sh status auto

Show GET /sync (auto_enabled + timings). Same data as: fluid.sh auto status
EOF
          ;;
        all|"")
          cat <<'EOF'
Usage: fluid.sh status
       fluid.sh status overview
       fluid.sh status peers
       fluid.sh status leases
       fluid.sh status auto
       fluid.sh status all
       fluid.sh status <stack>

  (default/overview)  Local root, infra, heartbeat/ttl/K/port, sync, stack order
  peers               Mesh peers (API)
  leases              Local leases + signals
  auto                GET /sync timings
  all                 Health-check every stack in order
  <stack>             Health-check one stack (tcp|docker from stacks.jsonc)
EOF
          ;;
        *)
          cat <<'EOF'
Usage: fluid.sh status <stack>

Health from stacks.jsonc health.type:
  tcp     — open 127.0.0.1:port
  docker  — container name running (default)
EOF
          ;;
      esac
      ;;
    where)
      cat <<'EOF'
Usage: fluid.sh where <stack>

Probes every carrier for who currently holds <stack>.
EOF
      ;;
    place)
      case "$action" in
        all)
          cat <<'EOF'
Usage: fluid.sh place all [--soft|--force]

Place each stack in stacks.jsonc order.
EOF
          ;;
        adopt)
          cat <<'EOF'
Usage: fluid.sh place adopt <stack>

Confirm orphan via watch-successor (TTL), then place --force --yes.
No HITL: orphan confirmation is the safety gate.
EOF
          ;;
        hold)
          cat <<'EOF'
Usage: fluid.sh place hold <stack>

Announce lease only (no compose up). Mesh-align required; misalign rolls back lease.
EOF
          ;;
        *)
          cat <<'EOF'
Usage: fluid.sh place <stack> [--soft|--force] [--from <peer>] [--yes]
       fluid.sh place all [--soft|--force]
       fluid.sh place adopt <stack>
       fluid.sh place hold <stack>

Transactional place (ACID):
  1. Probe peers / optional --from holder
  2. Remote POST /step-down on remote holder (lease + compose)
  3. Verify peer clean; retry once if dirty
  4. hold starting → compose up → hold running (epoch fencing)
  5. mesh-align --scope local expect=self (this host only; remotes never block place)

Flags:
  --soft   If upstream holder alive, skip (no steal)
  --force  Fencing take; HITL if live remote holder still conflicts
  --yes    Non-interactive yes for HITL (watch/automation only)
  --from   Explicit remote peer to step down

HITL only on real holder conflict / dual-writer risk.
EOF
          ;;
      esac
      ;;
    release)
      case "$action" in
        all)
          cat <<'EOF'
Usage: fluid.sh release all [--force]

Release every local non-fluid stack.
EOF
          ;;
        *)
          cat <<'EOF'
Usage: fluid.sh release <stack> [--force]
       fluid.sh release all [--force]

Compose down + clear lease.
  --force  compose down best-effort + force-clear lease; still verifies
           local source=local is gone (no debris).
EOF
          ;;
      esac
      ;;
    watch)
      cat <<'EOF'
Usage: fluid.sh watch

One-shot orphan scan (K-window). Body of fluid-watch.timer (sync.watch_sec).

  1. fluid_sweep_zombies (always)
  2. orphan take/wait (if auto_enabled; place --force --yes if auto_adopt)
  3. fluid_sweep_zombies again (always)

  auto_enabled=false → zombie sweep only (orphan-take no-op)
  auto_adopt=true    → place --force --yes on confirmed take (no HITL)
  auto_adopt=false   → print/log decisions only (no compose)
EOF
      ;;
    auto)
      cat <<'EOF'
Usage: fluid.sh auto [status|on|off]

  status (default)  Show GET /sync (auto_enabled + timings)
  on                Enable auto orphan-take / allow remote deploy
  off               Manual-only: place / place --force / place adopt

When auto is off, POST /deploy on peers is refused (auto_enabled=false).
EOF
      ;;
    deploy)
      cat <<'EOF'
Usage: fluid.sh deploy [stack,stack,...]

1. fluid_ensure_secrets (create .env; prompt vault passphrase if empty)
2. git push gitlab + github (current branch)
3. POST /deploy broadcast to peers (peers with auto_enabled=false refuse)
4. fluid.sh setup (sole installer: all timers + Syncthing once)

Optional comma-separated stacks (default: fluid.jsonc deploy.default_stacks).
FLUID_DEPLOY_TOKEN in assets/.env (empty = unsecured mutations).
EOF
      ;;
    setup)
      cat <<'EOF'
Usage: fluid.sh setup
       fluid.sh setup install
       fluid.sh setup status
       fluid.sh setup --dry-run

SOLE installer for systemd --user units + Syncthing (one pass, no double ensure).
GitLab runner register is manual — see references/deploy-on-infra.md §6.

Reads as source of truth (fail-closed if a key is missing):
  assets/fluid.jsonc   sync.* continuous.* snapshot.* backup.* setup.*
  assets/stacks.jsonc  order / placement / replication
  assets/infras.json   peer map (= runner tag = infra key)
  assets/.env          required present (FLUID_DEPLOY_TOKEN, FLUID_VAULT_PASSPHRASE)

Installs:
  fluid-watch.timer         sync.watch_sec
  fluid-continuous.timer    continuous.resync_interval_sec
  fluid-snapshot@*.timer    snapshot stacks
  fluid-backup.timer        backup.interval_sec
  ensure-syncthing.py once  if any continuous stack

Flags: --skip-syncthing | --skip-backup
Called by: fluid.sh place fluid | fluid.sh deploy | fluid.sh backup schedule
EOF
      ;;
    ci)
      cat <<'EOF'
Usage: fluid.sh ci validate [stack]
       fluid.sh ci list
       fluid.sh ci render <stack> [--infra KEY]

Validate stacks.jsonc ci{} against assets/ci-templates/ and infras.json.
  validate   template exists, CI_RUNNER_TAG contract, default_infra ∈ carriers,
             compose deploy path present
  list       all stacks with ci{}
  render     print include + variables snippet for an app .gitlab-ci.yml

Chain: push → pipeline → runner tag=infra → docker compose → fluid place
EOF
      ;;
    reload)
      cat <<'EOF'
Usage: fluid.sh reload

Force Fluid API config reload from disk + notify K successors.
EOF
      ;;
    snapshot)
      cat <<'EOF'
Usage: fluid.sh snapshot <stack>

rsync volume snapshot to K successors (replication.mode=snapshot).
EOF
      ;;
    continuous)
      cat <<'EOF'
Usage: fluid.sh continuous apply
       fluid.sh continuous status [stack]
       fluid.sh continuous list

Syncthing reconcile for stacks with replication.mode=continuous.
EOF
      ;;
    backup)
      cat <<'EOF'
Usage: fluid.sh backup [all|<stack>|schedule]

Only stacks with backup=true in stacks.jsonc.
  all (default)  Run backup for every selected stack
  <stack>        One stack
  schedule       Alias path → fluid.sh setup (sole installer)

GPG: FLUID_VAULT_PASSPHRASE in assets/.env when backup.gpg.enabled.
rclone: optional when backup.rclone.enabled.
EOF
      ;;
    ""|help)
      fluid_help
      ;;
    *)
      echo "No help for group '$group'." >&2
      fluid_help >&2
      return 2
      ;;
  esac
}

fluid_backup() {
  # fluid_backup [all|stack|schedule|force] — fail closed; no silent success on error
  local sub="${1:-all}"
  shift || true
  fluid_log_step "backup sub=${sub}"
  python3 "$FLUID_ROOT/scripts/backup/backup.py" "$sub" "$@" || {
    fluid_log_fail "backup failed sub=${sub}"
    return 1
  }
}

fluid_snapshot() {
  # snapshot-push leaves *.partial on failure and does not promote — no false COMPLETE
  local stack="$1"
  [[ -n "$stack" ]] || { echo "usage: fluid.sh snapshot <stack>" >&2; return 2; }
  fluid_log_step "snapshot stack=${stack}"
  bash "$FLUID_ROOT/scripts/replication/snapshot-push.sh" "$stack" || {
    fluid_log_fail "snapshot failed stack=${stack} (partial not promoted if any)"
    return 1
  }
}

fluid_continuous() {
  local sub="${1:-status}"
  shift || true
  fluid_log_step "continuous sub=${sub}"
  bash "$FLUID_ROOT/scripts/replication/continuous-sync.sh" "$sub" "$@" || {
    fluid_log_fail "continuous failed sub=${sub}"
    return 1
  }
}

fluid_check() {
  local stack="$1"
  local htype hport cname
  htype="$(fluid_stacks_json | python3 -c '
import json,sys
s=sys.argv[1]; h=json.load(sys.stdin)["stacks"][s].get("health") or {}
print(h.get("type") or "docker")
' "$stack")"
  case "$htype" in
    tcp)
      hport="$(fluid_stacks_json | python3 -c '
import json,sys
s=sys.argv[1]; h=json.load(sys.stdin)["stacks"][s].get("health") or {}
print(h.get("port") or "")
' "$stack")"
      [[ -n "$hport" ]] || { echo "FAIL: health.port missing for $stack"; return 1; }
      local probe_host="127.0.0.1"
      if (echo >/dev/tcp/127.0.0.1/"$hport") >/dev/null 2>&1; then
        echo "OK: $stack tcp/$hport"; return 0
      fi
      local tip="${TAILNET_IP:-$(tailscale ip -4 2>/dev/null | head -n1 || true)}"
      if [[ -n "$tip" ]] && (echo >/dev/tcp/"$tip"/"$hport") >/dev/null 2>&1; then
        echo "OK: $stack tcp/$hport ($tip)"; return 0
      fi
      echo "FAIL: $stack tcp/$hport closed"; return 1
      ;;
    docker|*)
      cname="$(fluid_stacks_json | python3 -c '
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

fluid_ensure_postgres_db() {
  local stack="$1" dir="$2"
  [[ "$stack" == "postgres" ]] && return 0
  local env_file="$dir/.env"
  [[ -f "$env_file" ]] || return 0
  local app_user app_pass app_db app_dbs
  app_user="$(grep -E '^POSTGRES_USER=' "$env_file" | head -n1 | cut -d= -f2- | tr -d '\r"'\''')"
  app_pass="$(grep -E '^POSTGRES_PASSWORD=' "$env_file" | head -n1 | cut -d= -f2- | tr -d '\r"'\''')"
  app_db="$(grep -E '^POSTGRES_DB=' "$env_file" | head -n1 | cut -d= -f2- | tr -d '\r"'\''')"
  app_dbs="$(grep -E '^POSTGRES_DBS=' "$env_file" | head -n1 | cut -d= -f2- | tr -d '\r"'\''')"
  [[ -n "$app_user" && -n "$app_pass" ]] || return 0
  [[ -n "$app_db" || -n "$app_dbs" ]] || return 0
  docker ps --format '{{.Names}}' 2>/dev/null | grep -qx 'postgres' || return 0

  local pg_env="$FLUID_ROOT/assets/compose/postgres/.env"
  local pg_admin="kpihx"
  if [[ -f "$pg_env" ]]; then
    local parsed_admin
    parsed_admin="$(grep -E '^POSTGRES_USER=' "$pg_env" | head -n1 | cut -d= -f2- | tr -d '\r"'\''')"
    [[ -n "$parsed_admin" ]] && pg_admin="$parsed_admin"
  fi

  local esc_pass="${app_pass//\'/\'\'}"
  local esc_user="${app_user//\"/\"\"}"
  local sql="DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${app_user//\'/\'\'}') THEN
    CREATE ROLE \"${esc_user}\" WITH LOGIN PASSWORD '${esc_pass}' NOSUPERUSER NOCREATEDB NOCREATEROLE;
  ELSE
    ALTER ROLE \"${esc_user}\" WITH PASSWORD '${esc_pass}';
  END IF;
END \$\$;"

  docker exec -i postgres psql -v ON_ERROR_STOP=1 -U "$pg_admin" -d postgres <<<"$sql" >/dev/null || return 1

  local dbs_list="${app_dbs:-$app_db}"
  local db
  IFS=',' read -ra _dbs <<<"$dbs_list"
  for db in "${_dbs[@]}"; do
    db="${db// /}"
    [[ -n "$db" ]] || continue
    local exists
    exists="$(docker exec -i postgres psql -U "$pg_admin" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='${db//\'/\'\'}'")"
    if [[ "$exists" != "1" ]]; then
      docker exec -i postgres psql -v ON_ERROR_STOP=1 -U "$pg_admin" -d postgres -c "CREATE DATABASE \"${db//\"/\"\"}\" OWNER \"${esc_user}\";" >/dev/null || return 1
    else
      docker exec -i postgres psql -v ON_ERROR_STOP=1 -U "$pg_admin" -d postgres -c "ALTER DATABASE \"${db//\"/\"\"}\" OWNER TO \"${esc_user}\";" >/dev/null || return 1
    fi
    docker exec -i postgres psql -v ON_ERROR_STOP=1 -U "$pg_admin" -d "$db" -c "GRANT ALL ON SCHEMA public TO \"${esc_user}\";" >/dev/null || return 1
  done
  fluid_log_info "postgres provisioned stack=${stack} user=${app_user} dbs=${dbs_list}"
}

fluid_ensure_mongo_db() {
  local stack="$1" dir="$2"
  [[ "$stack" == "mongo" ]] && return 0
  local env_file="$dir/.env"
  [[ -f "$env_file" ]] || return 0
  local app_user app_pass app_db
  app_user="$(grep -E '^MONGODB_USER=' "$env_file" | head -n1 | cut -d= -f2- | tr -d '\r"'\''')"
  app_pass="$(grep -E '^MONGODB_PASSWORD=' "$env_file" | head -n1 | cut -d= -f2- | tr -d '\r"'\''')"
  app_db="$(grep -E '^MONGODB_DATABASE=' "$env_file" | head -n1 | cut -d= -f2- | tr -d '\r"'\''')"
  [[ -n "$app_user" && -n "$app_pass" && -n "$app_db" ]] || return 0
  docker ps --format '{{.Names}}' 2>/dev/null | grep -qx 'mongo' || return 0

  local mongo_env="$FLUID_ROOT/assets/compose/mongo/.env"
  [[ -f "$mongo_env" ]] || return 0
  local root_user root_pass
  root_user="$(grep -E '^MONGO_INITDB_ROOT_USERNAME=' "$mongo_env" | head -n1 | cut -d= -f2- | tr -d '\r"'\''')"
  root_pass="$(grep -E '^MONGO_INITDB_ROOT_PASSWORD=' "$mongo_env" | head -n1 | cut -d= -f2- | tr -d '\r"'\''')"
  [[ -n "$root_user" && -n "$root_pass" ]] || return 0

  docker exec -i -e ROOT_USER="$root_user" -e ROOT_PASS="$root_pass" -e APP_USER="$app_user" -e APP_PASS="$app_pass" -e APP_DB="$app_db" mongo \
    mongosh --quiet --tls --tlsAllowInvalidCertificates --authenticationDatabase admin -u "$root_user" -p "$root_pass" --eval '
      const dbApp = db.getSiblingDB(process.env.APP_DB);
      const u = dbApp.getUser(process.env.APP_USER);
      if (!u) {
        dbApp.createUser({ user: process.env.APP_USER, pwd: process.env.APP_PASS, roles: [{ role: "readWrite", db: process.env.APP_DB }] });
      } else {
        dbApp.updateUser(process.env.APP_USER, { pwd: process.env.APP_PASS, roles: [{ role: "readWrite", db: process.env.APP_DB }] });
      }
    ' >/dev/null || return 1
  fluid_log_info "mongo provisioned stack=${stack} user=${app_user} db=${app_db}"
}

fluid_compose_up() {
  local stack="$1"
  local dir file proj infra rc
  dir="$(fluid_stack_field "$stack" compose_dir)"
  file="$(fluid_stack_field "$stack" compose_file)"
  proj="$(fluid_stack_field "$stack" project_name)"
  fluid_log_step "compose up stack=${stack} project=${proj}"
  [[ -d "$dir" ]] || { echo "missing compose_dir: $dir"; fluid_log_fail "missing compose_dir: $dir"; return 1; }
  if ! command -v docker >/dev/null 2>&1; then
    echo "docker not available — Termux: see deploy-on-infra.md"; fluid_log_fail "docker not available"; return 1
  fi
  docker network inspect proxy >/dev/null 2>&1 || docker network create proxy
  infra="$(fluid_current_infra | tail -1)"
  local tailnet_ip="${TAILNET_IP:-}"
  if [[ -z "$tailnet_ip" && -n "$infra" && -f "$INFRA_FILE" ]]; then
    tailnet_ip="$(python3 -c '
import json,sys
d=json.load(open(sys.argv[1]))
ips=d.get("infras",{}).get(sys.argv[2],{}).get("tailscale_ips",[])
print(ips[0] if ips else "")
' "$INFRA_FILE" "$infra" 2>/dev/null || true)"
  fi
  [[ -n "$tailnet_ip" ]] || tailnet_ip="$(tailscale ip -4 2>/dev/null | head -n1 || true)"
  fluid_ensure_postgres_db "$stack" "$dir" || { fluid_log_fail "postgres provisioning failed stack=${stack}"; return 1; }
  fluid_ensure_mongo_db "$stack" "$dir" || { fluid_log_fail "mongo provisioning failed stack=${stack}"; return 1; }
  set +e
  if [[ "$stack" == "fluid" ]]; then
    (
      cd "$dir" &&
      TAILNET_IP="$tailnet_ip" \
      FLUID_IDENTITY="$infra" \
      FLUID_ASSETS_DIR="$FLUID_ROOT/assets" \
      HOSTNAME="$(hostname -s 2>/dev/null || hostname)" \
      docker compose -p "$proj" -f "$file" up -d --build
    )
    rc=$?
  else
    ( cd "$dir" && TAILNET_IP="$tailnet_ip" docker compose -p "$proj" -f "$file" up -d )
    rc=$?
  fi
  set -e
  if [[ "$rc" -ne 0 ]]; then
    fluid_log_fail "compose up failed stack=${stack}" "$rc"
    return "$rc"
  fi
  fluid_log_info "compose up ok stack=${stack}"
  return 0
}

fluid_compose_down() {
  local stack="$1"
  local dir file proj rc
  dir="$(fluid_stack_field "$stack" compose_dir)"
  file="$(fluid_stack_field "$stack" compose_file)"
  proj="$(fluid_stack_field "$stack" project_name)"
  fluid_log_step "compose down stack=${stack} project=${proj}"
  [[ -d "$dir" ]] || return 0
  command -v docker >/dev/null 2>&1 || return 0
  set +e
  ( cd "$dir" && docker compose -p "$proj" -f "$file" down )
  rc=$?
  set -e
  if [[ "$rc" -ne 0 ]]; then
    fluid_log_fail "compose down failed stack=${stack}" "$rc"
    return "$rc"
  fi
  fluid_log_info "compose down ok stack=${stack}"
  return 0
}

fluid_compose_is_up() {
  # True if any container for this stack's compose project is running.
  local stack="$1" proj
  command -v docker >/dev/null 2>&1 || return 1
  proj="$(fluid_stack_field "$stack" project_name)"
  [[ -n "$proj" ]] || return 1
  [[ -n "$(docker ps -q --filter "label=com.docker.compose.project=${proj}" 2>/dev/null)" ]]
}

fluid_local_lease_json() {
  local stack="$1" infra="$2"
  python3 "$P2P_PY" status --service "$stack" --identity "$infra" --local 2>/dev/null || echo '{}'
}

fluid_sweep_zombies() {
  # INVIOLABLE: single-writer compose must not run unless we are active local holder.
  # Called every fluid.sh watch cycle (fluid-watch.timer ≈ sync.watch_sec).
  local infra s placement lease_json stop
  infra="$(fluid_current_infra | tail -1)"
  fluid_log_step "zombie sweep identity=${infra}"
  while IFS= read -r s; do
    [[ -z "$s" || "$s" == "fluid" ]] && continue
    placement="$(fluid_stack_field "$s" placement)"
    [[ "$placement" == "single-writer" ]] || continue
    fluid_compose_is_up "$s" || continue
    lease_json="$(fluid_local_lease_json "$s" "$infra")"
    stop="$(python3 "$FLUID_ROOT/scripts/ops/zombie_guard.py" decide "$infra" "$placement" "$lease_json")"
    if [[ "$stop" != "1" ]]; then
      continue
    fi
    echo "ZOMBIE GUARANTEE: $s compose up without active local lease on $infra — compose down"
    fluid_log_warning "zombie guarantee: stopping compose stack=${s} identity=${infra}"
    fluid_compose_down "$s" || fluid_log_fail "zombie compose down failed stack=${s}"
    # Clear any ghost local lease so we do not keep heartbeating as writer
    python3 "$P2P_PY" release --service "$s" --identity "$infra" --force 2>/dev/null || \
      fluid_api POST /release "{\"service\":\"$s\",\"force\":true}" >/dev/null 2>&1 || true
  done < <(fluid_order)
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
      echo "auto orphan-take DISABLED — use place / place --force / place adopt manually"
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

# ── setup (sole installer: timers + Syncthing + runner register) ────────────

fluid_setup() {
  # Sole installer: watch / continuous / snapshot@ / backup + ensure-syncthing.
  # Source of truth: fluid.jsonc + stacks.jsonc + infras.json + .env (fail-closed).
  # Soft-skip inside containers when systemctl --user unavailable (setup.py handles it).
  # GitLab runner: manual UI + gitlab-runner register (deploy-on-infra.md §6).
  local sub="${1:-install}"
  shift || true
  fluid_log_step "setup ${sub}"
  case "$sub" in
    install|"")
      python3 "$FLUID_ROOT/scripts/ops/setup.py" install "$@" || {
        fluid_log_fail "setup install failed"
        return 1
      }
      ;;
    status)
      python3 "$FLUID_ROOT/scripts/ops/setup.py" status "$@" || {
        fluid_log_fail "setup status failed"
        return 1
      }
      ;;
    *)
      echo "usage: fluid.sh setup [install|status] [--dry-run] [--skip-syncthing] [--skip-backup]" >&2
      return 2
      ;;
  esac
}

# ── ci (GitLab CI contracts — skill templates + stacks.jsonc ci{}) ──────────

fluid_ci() {
  local sub="${1:-validate}"
  shift || true
  fluid_log_step "ci ${sub}"
  case "$sub" in
    validate|list|render)
      python3 "$FLUID_ROOT/scripts/ops/ci_tool.py" "$sub" "$@" || {
        fluid_log_fail "ci ${sub} failed"
        return 1
      }
      ;;
    *)
      echo "usage: fluid.sh ci [validate|list|render] … — see: fluid.sh ci --help" >&2
      return 2
      ;;
  esac
}

# ── cleanliness / transactional helpers ─────────────────────────────────────
# Doctrine: never leave dual-writer compose, ghost leases, or half-applied state.
# Fail closed on prerequisite failure; rollback local compose+lease on mid-flight errors.

fluid_rollback_local() {
  # Undo a partial carry: compose down + force-clear local lease.
  local stack="$1"
  local why="${2:-rollback}"
  fluid_log_warning "rollback local stack=${stack} reason=${why}"
  fluid_compose_down "$stack" 2>/dev/null || true
  if [[ "$stack" != "fluid" ]]; then
    python3 "$P2P_PY" release --service "$stack" --identity "$(fluid_current_infra | tail -1)" --force 2>/dev/null || \
      fluid_api POST /release "{\"service\":\"$stack\",\"force\":true}" >/dev/null 2>&1 || true
  fi
}

fluid_mesh_align() {
  # fluid_mesh_align <stack> <expect|none> [scope=local|mesh]
  # place / release / hold-only → scope=local (this host only; remotes never block).
  # failover tooling may pass mesh to probe carriers (unreachable = warn only).
  local stack="$1" expect="$2" scope="${3:-local}"
  local infra
  infra="$(fluid_current_infra | tail -1)"
  python3 "$P2P_PY" mesh-align --service "$stack" --identity "$infra" --expect "$expect" --scope "$scope"
}

fluid_verify_peer_clean() {
  # Return 0 if peer has no source=local hold for stack.
  # Unreachable peer → fail (cannot prove clean).
  local stack="$1" peer="$2"
  local infra st rc
  infra="$(fluid_current_infra | tail -1)"
  set +e
  st="$(python3 "$P2P_PY" status --service "$stack" --identity "$infra" --peer "$peer" 2>/dev/null)"
  echo "$st" | python3 -c '
import json,sys
d=json.load(sys.stdin)
if d.get("error") or d.get("reachable") is False:
    sys.exit(2)
if d.get("source")=="local" and d.get("status") in ("running","starting") and d.get("holder"):
    sys.exit(1)
sys.exit(0)
' 2>/dev/null
  rc=$?
  set -e
  if [[ "$rc" -eq 0 ]]; then
    return 0
  fi
  fluid_log_warning "peer not clean stack=${stack} peer=${peer} rc=${rc} status=${st}"
  return 1
}

fluid_acquire_transactional() {
  # hold starting → compose up → hold running; rollback on any failure.
  local stack="$1" infra="$2"
  fluid_log_step "acquire transactional stack=${stack}"
  set +e
  python3 "$P2P_PY" hold --service "$stack" --identity "$infra" --status starting >/dev/null
  local rc=$?
  set -e
  if [[ "$rc" -ne 0 ]]; then
    fluid_log_fail "hold starting failed stack=${stack}" "$rc"
    return "$rc"
  fi
  set +e
  fluid_compose_up "$stack"
  rc=$?
  set -e
  if [[ "$rc" -ne 0 ]]; then
    fluid_rollback_local "$stack" "compose_up_failed"
    return "$rc"
  fi
  set +e
  fluid_check "$stack"
  # health soft-fail: still try hold running; operator sees check output
  set -e
  set +e
  python3 "$P2P_PY" hold --service "$stack" --identity "$infra" --status running
  rc=$?
  set -e
  if [[ "$rc" -ne 0 ]]; then
    fluid_rollback_local "$stack" "hold_running_failed"
    return "$rc"
  fi
  return 0
}

# ── HITL (selective) + place / release ──────────────────────────────────────

fluid_hitl_confirm() {
  # Interactive confirm ONLY for real holder conflict / dual-writer risk.
  # Auto/conflict-free paths must never call this.
  # Env: FLUID_HITL_YES=1 or FLUID_FORCE_UNSAFE=1 → auto-yes; non-TTY → fail-closed.
  local summary="$*"
  fluid_log_warning "HITL conflict: ${summary}"
  echo "════════════════════════════════════════════════════" >&2
  echo "FLUID HITL — holder conflict / dual-writer risk" >&2
  echo "$summary" >&2
  echo "════════════════════════════════════════════════════" >&2
  if [[ "${FLUID_HITL_YES:-0}" == "1" || "${FLUID_FORCE_UNSAFE:-0}" == "1" ]]; then
    echo "HITL auto-yes (FLUID_HITL_YES or FLUID_FORCE_UNSAFE)" >&2
    fluid_log_notice "HITL auto-yes"
    return 0
  fi
  if [[ ! -t 0 ]]; then
    echo "FAIL: conflict requires HITL but stdin is non-TTY (set FLUID_HITL_YES=1)" >&2
    fluid_log_fail "HITL required but non-TTY" 1
    return 1
  fi
  local ans
  read -r -p "Continue despite dual-writer risk? [y/N] " ans || true
  case "${ans:-}" in
    y|Y|yes|YES) fluid_log_notice "HITL operator yes"; return 0 ;;
    *)
      echo "aborted by operator" >&2
      fluid_log_notice "HITL operator abort"
      return 1
      ;;
  esac
}

fluid_remote_step_down() {
  # Ask peer to stop compose + clear lease. Retry once if still dirty.
  # Returns 0 if peer clean, 1 if still dirty/unreachable after retry.
  local stack="$1" holder="$2" infra="$3"
  local rc
  fluid_log_step "remote step-down stack=${stack} peer=${holder}"
  set +e
  python3 "$P2P_PY" remote-release --service "$stack" --peer "$holder" --identity "$infra"
  rc=$?
  set -e
  if [[ "$rc" -ne 0 ]]; then
    fluid_log_warning "remote-release failed stack=${stack} peer=${holder} rc=${rc}"
    return 1
  fi
  if fluid_verify_peer_clean "$stack" "$holder"; then
    return 0
  fi
  fluid_log_warning "peer dirty after step-down — retry once stack=${stack} peer=${holder}"
  set +e
  python3 "$P2P_PY" remote-release --service "$stack" --peer "$holder" --identity "$infra"
  rc=$?
  set -e
  if [[ "$rc" -ne 0 ]] || ! fluid_verify_peer_clean "$stack" "$holder"; then
    return 1
  fi
  return 0
}

fluid_place() {
  # Canonical placement: peer verify → remote step-down → hold epoch++ → compose up → mesh-align.
  # Flags: --soft (skip if upstream) | --force (fencing) | --from <peer> | --yes (HITL auto)
  local stack="" force=0 soft=0 yes=0 from="" placement decision rc holder infra
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --force|-f) force=1; shift ;;
      --soft) soft=1; shift ;;
      --yes|-y) yes=1; shift ;;
      --from)
        from="${2:-}"
        [[ -n "$from" ]] || { echo "usage: place --from <peer>" >&2; return 2; }
        shift 2
        ;;
      -*)
        echo "unknown place flag: $1" >&2
        return 2
        ;;
      *)
        if [[ -n "$stack" ]]; then
          echo "usage: fluid.sh place <stack> [--soft|--force] [--from <peer>] [--yes]" >&2
          return 2
        fi
        stack="$1"
        shift
        ;;
    esac
  done
  [[ -n "$stack" ]] || { echo "usage: fluid.sh place <stack> [--soft|--force] [--from <peer>] [--yes]" >&2; return 2; }
  [[ "$force" -eq 1 && "$soft" -eq 1 ]] && {
    echo "place: --soft and --force are mutually exclusive" >&2
    return 2
  }
  [[ "$yes" -eq 1 ]] && export FLUID_HITL_YES=1

  infra="$(fluid_current_infra | tail -1)"
  fluid_log_step "place stack=${stack} infra=${infra} soft=${soft} force=${force} from=${from:-auto}"
  fluid_require_carrier "$stack" "$infra"
  placement="$(fluid_stack_field "$stack" placement)"

  if [[ "$stack" == "fluid" ]]; then
    fluid_compose_up fluid || return $?
    fluid_check fluid || true
    # Sole installer (timers + Syncthing once) — no duplicate ensure elsewhere
    fluid_setup install || return $?
    # Render continuous config only (daemon already from setup)
    fluid_continuous apply || fluid_log_warning "continuous apply after place fluid failed"
    fluid_log_notice "place ok stack=fluid infra=${infra}"
    return 0
  fi

  # Replicated stacks (traefik, cloudflared, …): parallel OK — compose up only, no fencing
  if [[ "$placement" == "replicated" ]]; then
    fluid_compose_up "$stack" || return $?
    fluid_check "$stack" || true
    fluid_log_notice "place ok stack=${stack} infra=${infra} placement=replicated"
    return 0
  fi

  fluid_ensure_api || return 1

  # Resolve remote holder
  if [[ -n "$from" ]]; then
    holder="$from"
  else
    holder="$(python3 "$P2P_PY" where --service "$stack" --identity "$infra" --holder-only 2>/dev/null || true)"
  fi
  [[ "$holder" == "none" ]] && holder=""

  # Soft path: old carry — skip steal if upstream alive; never remote step-down
  if [[ "$soft" -eq 1 ]]; then
    set +e
    decision="$(python3 "$P2P_PY" pull-upstream --service "$stack" --identity "$infra" 2>/dev/null)"
    rc=$?
    set -e
    echo "p2p: $decision"
    fluid_log_info "place --soft pull-upstream stack=${stack} rc=${rc}"
    if [[ "$rc" -eq 10 ]]; then
      echo "skip: upstream holder alive (place --soft)"
      fluid_log_notice "place soft-skip stack=${stack}: upstream holder alive"
      return 10
    fi
    [[ "$rc" -eq 2 ]] && { fluid_log_fail "place pull-upstream bad args stack=${stack}" 2; return 1; }
    if [[ "$rc" -ne 0 ]]; then
      echo "p2p pull failed (rc=$rc) — refuse (fail-closed); use place or place --force" >&2
      fluid_log_fail "place soft pull fail-closed stack=${stack}" "$rc"
      return 1
    fi
    holder="" # soft never steals; acquire locally only
  fi

  # Remote holder: request step-down before local acquire (migrate semantics)
  if [[ -n "$holder" && "$holder" != "$infra" ]]; then
    echo "place: remote step-down on $holder for $stack"
    if ! fluid_remote_step_down "$stack" "$holder" "$infra"; then
      # Real conflict — HITL before any unsafe local take
      if ! fluid_hitl_confirm \
        "stack=${stack} infra=${infra} remote_holder=${holder} still dirty after step-down; intended: fencing hold+compose here"; then
        echo "FAIL: place aborted — remote holder ${holder} unclean; no local acquire" >&2
        fluid_log_fail "place aborted HITL/conflict stack=${stack} peer=${holder}" 1
        return 1
      fi
      if [[ "$force" -ne 1 && "${FLUID_FORCE_UNSAFE:-0}" != "1" ]]; then
        # After HITL yes, treat as forced fencing path
        force=1
        export FLUID_FORCE_UNSAFE=1
      fi
      fluid_log_warning "place continuing after HITL with fencing stack=${stack}"
    else
      fluid_log_info "place: remote holder clean stack=${stack} peer=${holder}"
    fi
  elif [[ "$force" -eq 1 ]]; then
    # Force without known holder: soft-quorum probe; conflict → HITL
    set +e
    decision="$(python3 "$P2P_PY" pull-upstream --service "$stack" --identity "$infra" 2>/dev/null)"
    rc=$?
    set -e
    if [[ "$rc" -eq 10 ]]; then
      if ! fluid_hitl_confirm \
        "stack=${stack} infra=${infra} pull-upstream conflict: ${decision}; intended: place --force fencing take"; then
        fluid_log_fail "place --force aborted HITL stack=${stack}" 1
        return 1
      fi
      export FLUID_FORCE_UNSAFE=1
    fi
  fi

  echo "place $stack on $infra (fencing hold max_epoch+1, placement=$placement)"
  # After successful remote step-down (or HITL), allow acquire past soft quorum
  FLUID_FORCE_UNSAFE="${FLUID_FORCE_UNSAFE:-0}"
  if [[ -n "$holder" && "$holder" != "$infra" ]] || [[ "$force" -eq 1 ]]; then
    FLUID_FORCE_UNSAFE=1
  fi
  export FLUID_FORCE_UNSAFE
  fluid_acquire_transactional "$stack" "$infra" || {
    rc=$?
    echo "FAIL: place acquire failed (rc=$rc) — rolled back if partial" >&2
    return "$rc"
  }

  set +e
  fluid_mesh_align "$stack" "$infra"
  rc=$?
  set -e
  if [[ "$rc" -ne 0 ]]; then
    echo "FAIL: mesh not aligned after place — last-resort remote step-down + rollback" >&2
    fluid_log_fail "place post mesh-align failed stack=${stack}" "$rc"
    if [[ -n "${holder:-}" && "$holder" != "$infra" ]]; then
      python3 "$P2P_PY" remote-release --service "$stack" --peer "$holder" --identity "$infra" 2>/dev/null || true
    fi
    fluid_rollback_local "$stack" "post_place_mesh_misaligned"
    return 1
  fi

  if [[ -n "${holder:-}" && "$holder" != "$infra" ]]; then
    if ! fluid_verify_peer_clean "$stack" "$holder"; then
      echo "place: last-resort remote step-down on $holder" >&2
      fluid_log_warning "place last-resort remote-release stack=${stack} peer=${holder}"
      python3 "$P2P_PY" remote-release --service "$stack" --peer "$holder" --identity "$infra" || true
      if ! fluid_verify_peer_clean "$stack" "$holder"; then
        echo "FAIL: old node $holder still dirty after place — rolled back local" >&2
        fluid_rollback_local "$stack" "old_peer_still_dirty"
        return 1
      fi
    fi
  fi

  echo "placed $stack → $infra (clean)"
  fluid_log_notice "place done stack=${stack} infra=${infra} placement=${placement}"
}

fluid_release() {
  # fluid_release <stack> [--force]
  local stack="" force=0 infra rc
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --force|-f) force=1; shift ;;
      -*)
        echo "unknown release flag: $1" >&2
        return 2
        ;;
      *)
        stack="$1"
        shift
        ;;
    esac
  done
  [[ -n "$stack" ]] || { echo "usage: fluid.sh release <stack> [--force]" >&2; return 2; }
  infra="$(fluid_current_infra | tail -1)"
  fluid_log_step "release stack=${stack} infra=${infra} force=${force}"

  if [[ "$force" -eq 1 ]]; then
    fluid_compose_down "$stack" || true
  else
    fluid_compose_down "$stack" || {
      fluid_log_fail "compose down failed stack=${stack} — refusing to claim release"
      return 1
    }
  fi

  if [[ "$stack" != "fluid" ]]; then
    set +e
    if [[ "$force" -eq 1 ]]; then
      if fluid_check fluid >/dev/null 2>&1; then
        python3 "$P2P_PY" release --service "$stack" --identity "$infra" --force 2>/dev/null || \
          fluid_api POST /release "{\"service\":\"$stack\",\"holder\":\"$infra\",\"force\":true}" >/dev/null
        rc=$?
      else
        rc=0
        fluid_log_warning "release --force: fluid API down — compose down only"
      fi
    else
      python3 "$P2P_PY" release --service "$stack" --identity "$infra"
      rc=$?
    fi
    set -e
    if [[ "$rc" -ne 0 ]]; then
      fluid_log_fail "lease release failed stack=${stack}" "$rc"
      return 1
    fi
  fi

  if ! fluid_verify_peer_clean "$stack" "$infra"; then
    echo "FAIL: local source=local still set after release" >&2
    fluid_log_fail "release local still dirty stack=${stack}" 1
    return 1
  fi
  set +e
  fluid_mesh_align "$stack" "none"
  rc=$?
  set -e
  if [[ "$rc" -ne 0 ]]; then
    fluid_log_info "release: other peers may still hold (expected if not place-migrate)"
  fi
  echo "released $stack on $infra"
  fluid_log_notice "release done stack=${stack} infra=${infra} force=${force}"
}

fluid_hold_only() {
  local stack="$1"
  local infra
  infra="$(fluid_current_infra | tail -1)"
  fluid_require_carrier "$stack" "$infra"
  fluid_ensure_api || return 1
  fluid_log_step "hold-only stack=${stack} infra=${infra}"
  python3 "$P2P_PY" hold --service "$stack" --identity "$infra" --status running || return $?
  fluid_mesh_align "$stack" "$infra" || {
    echo "FAIL: mesh-align after hold-only — lease set but dual-writer risk — rolling back lease" >&2
    fluid_log_warning "hold-only mesh misaligned stack=${stack}"
    python3 "$P2P_PY" release --service "$stack" --identity "$infra" --force 2>/dev/null || true
    return 1
  }
}

fluid_adopt() {
  local stack="$1"
  local infra out
  infra="$(fluid_current_infra | tail -1)"
  fluid_log_step "place adopt stack=${stack} infra=${infra}"
  fluid_require_carrier "$stack" "$infra"
  set +e
  out="$(python3 "$P2P_PY" watch-successor --service "$stack" --identity "$infra" 2>/dev/null)"
  set -e
  echo "adopt probe: $out"
  if echo "$out" | grep -q '"action": "take"\|"orphan": true'; then
    # Orphan confirmed → automatic path (no HITL)
    fluid_place --force --yes "$stack" || return $?
    fluid_log_notice "place adopt took stack=${stack}"
  else
    echo "not adopting — upstream still alive or not successor; use place / place --force" >&2
    fluid_log_info "place adopt skipped stack=${stack}: not orphan"
    return 1
  fi
}

# ── bulk ────────────────────────────────────────────────────────────────────

fluid_place_all() {
  local soft=0 force=0 s rc=0 c flags=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --soft) soft=1; shift ;;
      --force|-f) force=1; shift ;;
      *) shift ;;
    esac
  done
  [[ "$soft" -eq 1 ]] && flags+=(--soft)
  [[ "$force" -eq 1 ]] && flags+=(--force)
  while IFS= read -r s; do
    [[ -z "$s" ]] && continue
    echo "── place $s ${flags[*]:-} ──"
    set +e
    fluid_place "${flags[@]}" "$s"
    c=$?
    set -e
    if [[ "$c" -ne 0 && "$c" -ne 10 ]]; then rc=1; fi
  done < <(fluid_order)
  return "$rc"
}

fluid_release_all() {
  local force=0 s rc=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --force|-f) force=1; shift ;;
      *) shift ;;
    esac
  done
  while IFS= read -r s; do
    [[ -z "$s" || "$s" == "fluid" ]] && continue
    echo "── release $s ──"
    if [[ "$force" -eq 1 ]]; then
      fluid_release --force "$s" || rc=1
    else
      fluid_release "$s" || rc=1
    fi
  done < <(fluid_order)
  return "$rc"
}

fluid_auto_adopt_is_on() {
  local v
  v="$(fluid_config_get sync.auto_adopt 2>/dev/null || echo false)"
  [[ "${FLUID_AUTO_ADOPT:-$v}" =~ ^(1|true|True|yes|on)$ ]]
}

fluid_ensure_edge_replicas() {
  # Public edge (traefik + cloudflared): keep compose up on every Docker carrier.
  # Conflict-free — no HITL (selective HITL doctrine). Replicated → no fencing.
  local infra s placement
  infra="$(fluid_current_infra | tail -1)"
  fluid_log_step "edge ensure identity=${infra}"
  for s in traefik cloudflared adguard; do
    placement="$(fluid_stack_field "$s" placement 2>/dev/null || true)"
    [[ "$placement" == "replicated" ]] || continue
    fluid_require_carrier "$s" "$infra" 2>/dev/null || continue
    if fluid_compose_is_up "$s"; then
      continue
    fi
    echo "EDGE ENSURE: $s not up on $infra — compose up (replicated public edge)"
    fluid_log_warning "edge ensure: compose up stack=${s} identity=${infra}"
    fluid_compose_up "$s" || fluid_log_fail "edge ensure compose up failed stack=${s}"
  done
}

fluid_watch() {
  # Zombie guarantee BEFORE and AFTER every cycle (even if auto_enabled=false).
  fluid_sweep_zombies
  # Public edge heal (traefik/cloudflared replicated) — independent of auto_enabled
  fluid_ensure_edge_replicas

  local infra s out adopt from_holder
  infra="$(fluid_current_infra | tail -1)"

  if fluid_check fluid >/dev/null 2>&1 && ! fluid_auto_is_on; then
    echo "auto disabled — watch: orphan-take no-op; zombie+edge still enforced"
    fluid_log_info "watch orphan-take no-op: auto_enabled=false (zombies+edge still enforced)"
    fluid_sweep_zombies
    fluid_ensure_edge_replicas
    return 0
  fi

  adopt=0
  fluid_auto_adopt_is_on && adopt=1
  fluid_log_step "watch infra=${infra} auto_adopt=${adopt}"
  while IFS= read -r s; do
    [[ -z "$s" || "$s" == "fluid" ]] && continue
    [[ "$(fluid_stack_field "$s" placement)" == "single-writer" ]] || continue
    set +e
    out="$(python3 "$P2P_PY" watch-successor --service "$s" --identity "$infra" 2>/dev/null)"
    set -e
    echo "$s: $out"
    if [[ "$adopt" -eq 1 ]] && echo "$out" | grep -q '"action": "take"'; then
      # Orphan confirmed → automatic place (no HITL); place does step-down + mesh-align
      echo "auto_adopt: place --force --yes orphan $s on $infra (epoch++)"
      fluid_log_warning "watch auto_adopt: place orphan stack=${s}"
      from_holder="$(echo "$out" | python3 -c 'import json,sys
try:
 d=json.load(sys.stdin); print(d.get("from") or "")
except Exception:
 print("")' 2>/dev/null || true)"
      if [[ -n "$from_holder" && "$from_holder" != "$infra" ]]; then
        if ! fluid_place --force --yes --from "$from_holder" "$s"; then
          echo "auto_adopt: place FAILED for $s" >&2
          fluid_log_fail "watch auto_adopt place FAILED stack=${s}"
        fi
      else
        if ! fluid_place --force --yes "$s"; then
          echo "auto_adopt: place FAILED for $s" >&2
          fluid_log_fail "watch auto_adopt place FAILED stack=${s}"
        fi
      fi
    elif [[ "$adopt" -eq 0 ]] && echo "$out" | grep -q '"action": "take"'; then
      fluid_log_warning "watch orphan detected stack=${s} (auto_adopt=false — stdout only)"
    fi
  done < <(fluid_order)

  fluid_sweep_zombies
  fluid_ensure_edge_replicas
}

fluid_reload() {
  fluid_ensure_api
  fluid_log_step "reload config"
  python3 "$P2P_PY" reload
}

fluid_deploy() {
  # fluid_deploy [comma-separated-stacks]  — default from fluid.jsonc deploy.default_stacks
  # Transactional: both git remotes must succeed before broadcast; broadcast failure is fatal.
  local stacks="${1:-}"
  local infra root branch rc
  fluid_log_step "deploy stacks=${stacks:-default}"
  fluid_ensure_secrets 1
  infra="$(fluid_current_infra | tail -1)"
  root="$FLUID_ROOT"
  branch="$(git -C "$root" branch --show-current 2>/dev/null || echo main)"

  echo "── git push ($branch) → gitlab + github ──"
  fluid_log_step "deploy git push branch=${branch}"
  git -C "$root" push gitlab "$branch" || {
    fluid_log_fail "deploy: git push gitlab failed — abort (no broadcast)"
    return 1
  }
  git -C "$root" push github "$branch" || {
    fluid_log_fail "deploy: git push github failed — abort (no broadcast)"
    return 1
  }

  fluid_ensure_api || return 1
  echo "── broadcast POST /deploy (peers with auto_enabled only succeed) ──"
  local args=(deploy-broadcast --identity "$infra")
  [[ -n "$stacks" ]] && args+=(--stacks "$stacks")
  fluid_log_step "deploy broadcast identity=${infra}"
  set +e
  python3 "$P2P_PY" "${args[@]}"
  rc=$?
  set -e
  if [[ "$rc" -ne 0 ]]; then
    echo "FAIL: deploy broadcast failed (rc=$rc) — peers may be partial; inspect results JSON" >&2
    fluid_log_fail "deploy broadcast failed" "$rc"
    return "$rc"
  fi
  echo "── fluid setup (sole installer: timers + Syncthing) ──"
  fluid_setup install || return $?
  fluid_log_notice "deploy done identity=${infra}"
}
