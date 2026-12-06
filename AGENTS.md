# Fluid — agent doctrine

Skill without `k-` prefix. P2P placement of critical stacks; carriers never include
`kpihx-dockerhost`.

## K successors + replication

- Default window: **`sync.successor_window_k = 1`** in `assets/fluid.jsonc`
  (override env `FLUID_SUCCESSOR_WINDOW_K`).
- Holder heartbeats to the next **K** peers in `carriers` order.
- On silence: **first living peer in the window** takes over; farther peers wait.
- Each relay bumps **epoch**.
- Per-stack `replication`: `native` | `snapshot` (default if absent). Snapshot:
  interval **300s**, keep **3**, destination = K successors via Tailscale rsync
  (`scripts/snapshot-push.sh`, systemd `fluid-snapshot@.timer`).

Full protocol: `references/multi-node-failover.md`.

## Defaults (shipped)

| Knob | Default |
|------|---------|
| `sync.successor_window_k` | `1` |
| `sync.heartbeat_sec` | `15` |
| `sync.ttl_sec` | `45` |
| `sync.auto_enabled` | `true` |
| `snapshot.interval_sec` | `300` |
| `snapshot.keep` | `3` |
| stack `replication.mode` | `snapshot` (if field absent) |

## Manual-first

CLI always works with `auto off`. Prefer `migrate` / `force-carry` over guessing.
Do **not** deploy to pve-debian until explicit green light.
