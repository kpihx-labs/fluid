#!/usr/bin/env bash
# Push stack volume snapshots to the K successor window via Tailscale/rsync.
# Writes to $ts.partial/ then renames only on full success (no false COMPLETE).
# Usage: snapshot-push.sh <stack> [--dry-run]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=../core/lib.sh
source "$ROOT/scripts/core/lib.sh"

STACK="${1:-}"
DRY=0
[[ "${2:-}" == "--dry-run" ]] && DRY=1
[[ -n "$STACK" ]] || { echo "usage: snapshot-push.sh <stack> [--dry-run]" >&2; exit 2; }

fluid_log_session_start "snapshot-push.sh" "$@"
fluid_log_install_exit_trap
fluid_log_step "snapshot-push stack=${STACK} dry=${DRY}"

IDENTITY="${FLUID_IDENTITY:-$(fluid_current_infra | tail -1)}"
CFG_K="$(fluid_config_get sync.successor_window_k)" || {
  echo "FAIL: sync.successor_window_k missing in fluid.jsonc" >&2
  exit 1
}
K="${FLUID_SUCCESSOR_WINDOW_K:-$CFG_K}"
if [[ -n "${FLUID_SNAPSHOT_ROOT:-}" ]]; then
  SNAP_ROOT="$FLUID_SNAPSHOT_ROOT"
else
  SNAP_ROOT_TPL="$(fluid_config_get snapshot.root)" || {
    echo "FAIL: snapshot.root missing in fluid.jsonc" >&2
    exit 1
  }
  SNAP_ROOT="$(eval echo "$SNAP_ROOT_TPL")"
fi

# Create root BEFORE any df/preflight — missing dir made `df` fail under set -e/pipefail
# and aborted every fluid-snapshot@*.timer tick with no useful message.
mkdir -p "$SNAP_ROOT"

placement="$(fluid_stack_field "$STACK" placement || echo single-writer)"
if [[ "$placement" == "replicated" ]]; then
  echo "skip $STACK: replicated (no snapshot push)"
  fluid_log_info "snapshot skip stack=${STACK}: replicated"
  exit 0
fi

read -r MODE INTERVAL KEEP DEST_JSON < <(python3 - "$ROOT" "$STACK" "$IDENTITY" "$K" <<'PY'
import json, re, sys
from pathlib import Path

root, stack, identity, k = Path(sys.argv[1]), sys.argv[2], sys.argv[3], int(sys.argv[4])
sys.path.insert(0, str(root / "scripts" / "ops"))
from window import replication_of, successors_of

def load_jsonc(p):
    t = re.sub(r"(?m)^[ \t]*//.*\n", "", Path(p).read_text(encoding="utf-8"))
    return json.loads(t)

data = load_jsonc(root / "assets" / "stacks.jsonc")
cfg = load_jsonc(root / "assets" / "fluid.jsonc")
st = (data.get("stacks") or {}).get(stack) or {}
rep = replication_of(st, cfg)
carriers = list(st.get("carriers") or [])
dests = successors_of(carriers, identity, k)
keep = rep.get("keep")
if keep is None:
    raise SystemExit("FAIL: snapshot.keep missing (stack + fluid.jsonc)")
print(rep["mode"], rep["interval_sec"], keep, json.dumps(dests))
PY
)

if [[ "$MODE" == "native" ]]; then
  echo "skip $STACK: replication.mode=native"
  fluid_log_info "snapshot skip stack=${STACK}: native"
  exit 0
fi
if [[ "$MODE" == "continuous" ]]; then
  echo "skip $STACK: replication.mode=continuous"
  fluid_log_info "snapshot skip stack=${STACK}: continuous"
  exit 0
fi

mapfile -t DEST_ARR < <(python3 -c 'import json,sys; print("\n".join(json.loads(sys.argv[1])))' "$DEST_JSON")

# Docker volume rsync needs Linux SSH peers. Prefer K-window; if empty after
# filtering android/ios, fall back to other linux carriers (warm standby).
mapfile -t DEST_ARR < <(python3 - "$ROOT" "$STACK" "$IDENTITY" "$DEST_JSON" <<'PY'
import json, re, sys
from pathlib import Path

root, stack, identity, dest_json = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
infra = json.loads((root / "assets" / "infras.json").read_text(encoding="utf-8"))
items = infra.get("infras") or {}
text = (root / "assets" / "stacks.jsonc").read_text(encoding="utf-8")
lines = [ln for ln in text.splitlines() if not re.match(r"^[ \t]*//", ln)]
carriers = list(((json.loads("\n".join(lines)).get("stacks") or {}).get(stack) or {}).get("carriers") or [])

def is_linux(peer: str) -> bool:
    osname = str((items.get(peer) or {}).get("os") or "linux").lower()
    return osname not in ("android", "ios", "termux")

window = json.loads(dest_json)
linux_window = []
for p in window:
    if not is_linux(p):
        print(f"skip peer {p}: non-linux (no snapshot SSH target)", file=sys.stderr)
        continue
    linux_window.append(p)
if linux_window:
    for p in linux_window:
        print(p)
    raise SystemExit(0)
# Fallback: other linux carriers (excluding self)
fallback = [c for c in carriers if c != identity and is_linux(c)]
if fallback:
    print(
        f"warn: no linux K-window peer — fallback carriers {fallback}",
        file=sys.stderr,
    )
    for p in fallback:
        print(p)
PY
)

if ((${#DEST_ARR[@]} == 0)); then
  echo "skip $STACK: no Linux snapshot targets for $IDENTITY (K=$K)"
  fluid_log_notice "snapshot skip stack=${STACK}: no linux targets identity=${IDENTITY}"
  exit 0
fi

# Preflight free space (1 GiB soft warn) — never fail-closed on df
if command -v df >/dev/null 2>&1; then
  avail_kb="$(df -Pk "$SNAP_ROOT" 2>/dev/null | awk 'NR==2{print $4}' || true)"
  if [[ -n "${avail_kb:-}" && "$avail_kb" =~ ^[0-9]+$ && "$avail_kb" -lt 1048576 ]]; then
    echo "warn: less than 1GiB free under $SNAP_ROOT (${avail_kb}K)" >&2
    fluid_log_warning "snapshot low disk stack=${STACK} avail_kb=${avail_kb}"
  fi
fi

project="$(fluid_stack_field "$STACK" project_name || echo "fluid-$STACK")"
ts="$(date -u +%Y%m%dT%H%M%SZ)"
partial_dir="$SNAP_ROOT/$STACK/$IDENTITY/${ts}.partial"
final_dir="$SNAP_ROOT/$STACK/$IDENTITY/$ts"
mkdir -p "$partial_dir"

echo "snapshot $STACK@$IDENTITY → [${DEST_ARR[*]}] keep=$KEEP (partial→final)"
fluid_log_step "snapshot begin stack=${STACK} dests=${DEST_ARR[*]} keep=${KEEP}"

if command -v docker >/dev/null 2>&1; then
  mapfile -t vols < <(docker volume ls -q --filter "label=com.docker.compose.project=$project" 2>/dev/null || true)
  if ((${#vols[@]} == 0)); then
    mapfile -t vols < <(docker volume ls -q | grep -E "^${project}_" || true)
  fi
  # Explicit volume names from backup_spec / replication.volumes if compose labels missing
  if ((${#vols[@]} == 0)); then
    mapfile -t vols < <(python3 - "$ROOT" "$STACK" <<'PY'
import json, re, sys
from pathlib import Path
root, stack = Path(sys.argv[1]), sys.argv[2]
text = (root / "assets" / "stacks.jsonc").read_text(encoding="utf-8")
lines = [ln for ln in text.splitlines() if not re.match(r"^[ \t]*//", ln)]
st = (json.loads("\n".join(lines)).get("stacks") or {}).get(stack) or {}
names = []
rep = st.get("replication") or {}
for key in ("volumes", "volume_names", "data_volumes"):
    v = rep.get(key)
    if isinstance(v, list):
        names.extend(str(x) for x in v)
bs = st.get("backup_spec") or {}
if bs.get("method") == "docker-volume":
    names.extend(str(x) for x in (bs.get("volume_names") or []))
for n in names:
    print(n)
PY
)
  fi
  for v in "${vols[@]:-}"; do
    [[ -z "$v" ]] && continue
    mount="$(docker volume inspect -f '{{.Mountpoint}}' "$v" 2>/dev/null || true)"
    [[ -n "$mount" && -d "$mount" ]] || {
      echo "warn: volume $v has no mountpoint — skip" >&2
      fluid_log_warning "snapshot volume missing mount stack=${STACK} volume=${v}"
      continue
    }
    mkdir -p "$partial_dir/$v"
    if [[ "$DRY" -eq 1 ]]; then
      echo "dry-run: would copy $mount → $partial_dir/$v"
    else
      tar -C "$mount" -cf - . | tar -C "$partial_dir/$v" -xf -
    fi
  done
else
  echo "warn: docker not available — marker only"
  echo "$ts" >"$partial_dir/.marker"
fi

{
  echo "stack=$STACK"
  echo "holder=$IDENTITY"
  echo "k=$K"
  echo "interval_sec=$INTERVAL"
  echo "created=$ts"
  echo "status=partial"
} >"$partial_dir/MANIFEST.txt"

failed=0
pushed=0
for peer in "${DEST_ARR[@]}"; do
  host="$(python3 - "$ROOT" "$peer" <<'PY'
import json, sys
from pathlib import Path
root, peer = Path(sys.argv[1]), sys.argv[2]
infra = json.loads((root / "assets" / "infras.json").read_text(encoding="utf-8"))
meta = (infra.get("infras") or {}).get(peer) or {}
print(meta.get("magicdns") or ((meta.get("tailscale_ips") or [""])[0]))
PY
)"
  if [[ -z "$host" ]]; then
    echo "warn: no host for $peer" >&2
    fluid_log_warning "snapshot no host peer=${peer} stack=${STACK}"
    failed=1
    continue
  fi
  remote="$SNAP_ROOT/$STACK/from-$IDENTITY/${ts}.partial/"
  if [[ "$DRY" -eq 1 ]]; then
    echo "dry-run: rsync $partial_dir/ → $host:$remote"
    pushed=1
    continue
  fi
  ssh_opts=(-o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new)
  if ! ssh "${ssh_opts[@]}" "$host" "mkdir -p '$SNAP_ROOT/$STACK/from-$IDENTITY/${ts}.partial'"; then
    echo "warn: ssh mkdir failed for $peer ($host) — check Tailscale SSH / keys" >&2
    fluid_log_warning "snapshot ssh mkdir failed peer=${peer} host=${host} stack=${STACK}"
    failed=1
    continue
  fi
  if ! rsync -az -e "ssh ${ssh_opts[*]}" \
    "$partial_dir/" "$host:$remote"; then
    echo "warn: rsync to $peer ($host) failed" >&2
    fluid_log_warning "snapshot rsync failed peer=${peer} host=${host} stack=${STACK}"
    failed=1
    continue
  fi
  if ! ssh "${ssh_opts[@]}" "$host" \
    "mv '$SNAP_ROOT/$STACK/from-$IDENTITY/${ts}.partial' '$SNAP_ROOT/$STACK/from-$IDENTITY/$ts' && echo status=complete >> '$SNAP_ROOT/$STACK/from-$IDENTITY/$ts/MANIFEST.txt'"; then
    echo "warn: remote promote failed for $peer ($host)" >&2
    fluid_log_warning "snapshot remote promote failed peer=${peer} host=${host} stack=${STACK}"
    failed=1
    continue
  fi
  pushed=1
  fluid_log_info "snapshot pushed stack=${STACK} peer=${peer} host=${host}"
done

if [[ "$DRY" -eq 0 && "$failed" -ne 0 && "$pushed" -eq 0 ]]; then
  echo "snapshot FAILED for $STACK — all peers unreachable; leaving ${ts}.partial (not promoted)" >&2
  fluid_log_fail "snapshot FAILED stack=${STACK} ts=${ts} (all peers failed)" 1
  exit 1
fi

if [[ "$DRY" -eq 0 && "$failed" -ne 0 && "$pushed" -ne 0 ]]; then
  echo "snapshot PARTIAL for $STACK — some peers failed; promoting local copy" >&2
  fluid_log_warning "snapshot partial stack=${STACK} ts=${ts} (some peers failed)"
fi

if [[ "$DRY" -eq 0 ]]; then
  sed -i 's/status=partial/status=complete/' "$partial_dir/MANIFEST.txt" 2>/dev/null || \
    echo "status=complete" >>"$partial_dir/MANIFEST.txt"
  rm -rf "$final_dir"
  mv "$partial_dir" "$final_dir"
fi

keep_dir="$SNAP_ROOT/$STACK/$IDENTITY"
if [[ -d "$keep_dir" && "$DRY" -eq 0 ]]; then
  mapfile -t snaps < <(ls -1 "$keep_dir" | grep -v '\.partial$' | sort -r)
  i=0
  for s in "${snaps[@]}"; do
    i=$((i + 1))
    if ((i > KEEP)); then
      rm -rf "$keep_dir/$s"
    fi
  done
  for p in "$keep_dir"/*.partial; do
    [[ -e "$p" ]] || continue
    rm -rf "$p"
  done
fi

echo "done snapshot $STACK ts=$ts dests=${DEST_ARR[*]} COMPLETE"
fluid_log_notice "snapshot COMPLETE stack=${STACK} ts=${ts} dests=${DEST_ARR[*]} pushed=${pushed} failed_peers=${failed}"
