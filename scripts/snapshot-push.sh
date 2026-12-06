#!/usr/bin/env bash
# Push stack volume snapshots to the K successor window via Tailscale/rsync.
# Usage: snapshot-push.sh <stack> [--dry-run]
# Env: FLUID_IDENTITY, FLUID_SNAPSHOT_ROOT, FLUID_SUCCESSOR_WINDOW_K
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=lib.sh
source "$ROOT/scripts/lib.sh"

STACK="${1:-}"
DRY=0
[[ "${2:-}" == "--dry-run" ]] && DRY=1
[[ -n "$STACK" ]] || { echo "usage: snapshot-push.sh <stack> [--dry-run]" >&2; exit 2; }

IDENTITY="${FLUID_IDENTITY:-$(fluid_current_infra | tail -1)}"
CFG_K="$(fluid_config_get sync.successor_window_k 2>/dev/null || echo 1)"
K="${FLUID_SUCCESSOR_WINDOW_K:-$CFG_K}"
SNAP_ROOT_TPL="$(fluid_config_get snapshot.root 2>/dev/null || echo '$HOME/.local/share/fluid/snapshots')"
SNAP_ROOT="${FLUID_SNAPSHOT_ROOT:-$(eval echo "$SNAP_ROOT_TPL")}"

placement="$(fluid_stack_field "$STACK" placement || echo single-writer)"
if [[ "$placement" == "replicated" ]]; then
  echo "skip $STACK: replicated (no snapshot push)"
  exit 0
fi

read -r MODE INTERVAL KEEP DEST_JSON < <(python3 - "$ROOT" "$STACK" "$IDENTITY" "$K" <<'PY'
import json, re, sys
from pathlib import Path

root, stack, identity, k = Path(sys.argv[1]), sys.argv[2], sys.argv[3], int(sys.argv[4])
sys.path.insert(0, str(root / "scripts"))
from window import replication_of, successors_of

text = (root / "assets" / "stacks.jsonc").read_text(encoding="utf-8")
lines = [ln for ln in text.splitlines() if not re.match(r"^[ \t]*//", ln)]
data = json.loads("\n".join(lines))
st = (data.get("stacks") or {}).get(stack) or {}
rep = replication_of(st)
carriers = list(st.get("carriers") or [])
dests = successors_of(carriers, identity, k)
print(rep["mode"], rep["interval_sec"], rep["keep"], json.dumps(dests))
PY
)

if [[ "$MODE" == "native" ]]; then
  echo "skip $STACK: replication.mode=native (service-owned streaming/HA)"
  exit 0
fi
if [[ "$MODE" == "continuous" ]]; then
  echo "skip $STACK: replication.mode=continuous (use continuous-sync.sh / Syncthing)"
  exit 0
fi

mapfile -t DEST_ARR < <(python3 -c 'import json,sys; print("\n".join(json.loads(sys.argv[1])))' "$DEST_JSON")
if ((${#DEST_ARR[@]} == 0)); then
  echo "skip $STACK: no successors in window K=$K for $IDENTITY"
  exit 0
fi

project="$(fluid_stack_field "$STACK" project_name || echo "fluid-$STACK")"
ts="$(date -u +%Y%m%dT%H%M%SZ)"
src_dir="$SNAP_ROOT/$STACK/$IDENTITY/$ts"
mkdir -p "$src_dir"

echo "snapshot $STACK@$IDENTITY → [${DEST_ARR[*]}] keep=$KEEP interval=${INTERVAL}s"

if command -v docker >/dev/null 2>&1; then
  mapfile -t vols < <(docker volume ls -q --filter "label=com.docker.compose.project=$project" 2>/dev/null || true)
  if ((${#vols[@]} == 0)); then
    mapfile -t vols < <(docker volume ls -q | grep -E "^${project}_" || true)
  fi
  for v in "${vols[@]:-}"; do
    [[ -z "$v" ]] && continue
    mount="$(docker volume inspect -f '{{.Mountpoint}}' "$v" 2>/dev/null || true)"
    [[ -n "$mount" && -d "$mount" ]] || continue
    mkdir -p "$src_dir/$v"
    if [[ "$DRY" -eq 1 ]]; then
      echo "dry-run: would copy $mount → $src_dir/$v"
    else
      tar -C "$mount" -cf - . | tar -C "$src_dir/$v" -xf -
    fi
  done
else
  echo "warn: docker not available — marker only"
  echo "$ts" >"$src_dir/.marker"
fi

{
  echo "stack=$STACK"
  echo "holder=$IDENTITY"
  echo "k=$K"
  echo "interval_sec=$INTERVAL"
  echo "created=$ts"
} >"$src_dir/MANIFEST.txt"

for peer in "${DEST_ARR[@]}"; do
  host="$(python3 - "$ROOT" "$peer" <<'PY'
import json, sys
from pathlib import Path
root, peer = Path(sys.argv[1]), sys.argv[2]
infra = json.loads((root / "assets" / "infra.json").read_text(encoding="utf-8"))
meta = (infra.get("infras") or {}).get(peer) or {}
print(meta.get("magicdns") or ((meta.get("tailscale_ips") or [""])[0]))
PY
)"
  [[ -n "$host" ]] || { echo "warn: no host for $peer"; continue; }
  remote="$SNAP_ROOT/$STACK/from-$IDENTITY/$ts/"
  if [[ "$DRY" -eq 1 ]]; then
    echo "dry-run: rsync $src_dir/ → $host:$remote"
  else
    ssh -o BatchMode=yes -o ConnectTimeout=5 "$host" "mkdir -p '$SNAP_ROOT/$STACK/from-$IDENTITY/$ts'" 2>/dev/null || true
    rsync -az -e "ssh -o BatchMode=yes -o ConnectTimeout=5" \
      "$src_dir/" "$host:$remote" || echo "warn: rsync to $peer failed" >&2
  fi
done

keep_dir="$SNAP_ROOT/$STACK/$IDENTITY"
if [[ -d "$keep_dir" && "$DRY" -eq 0 ]]; then
  mapfile -t snaps < <(ls -1 "$keep_dir" | sort -r)
  i=0
  for s in "${snaps[@]}"; do
    i=$((i + 1))
    if ((i > KEEP)); then
      rm -rf "$keep_dir/$s"
    fi
  done
fi

echo "done snapshot $STACK ts=$ts dests=${DEST_ARR[*]}"
