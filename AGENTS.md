# Fluid — agent doctrine

Skill without `k-` prefix. P2P placement of critical stacks; carriers never include
`kpihx-dockerhost`.

## K successors + replication

- Default window: **`sync.successor_window_k = 1`** (`FLUID_SUCCESSOR_WINDOW_K`).
- Holder heartbeats to the next **K** peers; first living in window may relay.
- **Fencing:** acquire via `GET /leases/{stack}` then hold with `epoch > server`;
  server **409** on stale epoch. Signals with lower epoch rejected.
- **`sync.auto_adopt`** default **false** — when true, `watch` → `fluid_carry` on take.
- **`deploy.token`** mandatory non-empty shared secret on all mutations.
- Replication: `snapshot` | `native` | `continuous` (Syncthing sendonly→receiveonly).

Full protocol: `references/multi-node-failover.md`.

## Defaults (shipped)

| Knob | Default |
|------|---------|
| `sync.successor_window_k` | `1` |
| `sync.auto_adopt` | `false` |
| `sync.heartbeat_sec` | `15` |
| `sync.ttl_sec` | `45` |
| `sync.auto_enabled` | `true` |
| `snapshot.interval_sec` / `keep` | `300` / `3` |
| `continuous.resync_interval_sec` | `30` |
| `deploy.token` | non-empty sample — **rotate** |

## Manual-first

Prefer `migrate` / `force-carry` with `auto_adopt=false`. Do **not** deploy to
pve-debian until explicit green light.
