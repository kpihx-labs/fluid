# Fluid — agent doctrine

Skill without `k-` prefix. P2P placement of critical stacks; carriers never include
`kpihx-dockerhost`.

## K successors + replication

- Default window: **`sync.successor_window_k = 1`** in `assets/fluid.jsonc`
  (override env `FLUID_SUCCESSOR_WINDOW_K`).
- Holder heartbeats to the next **K** peers in `carriers` order.
- On silence: **first living peer in the window** takes over; farther peers wait.
- Each relay bumps **epoch**.
- Per-stack `replication.mode`:
  | mode | Role |
  |------|------|
  | `snapshot` (default if absent) | periodic rsync to K successors; keep 3; 300s |
  | `native` | service-owned HA (streaming / raft / …) |
  | `continuous` | Syncthing on `data_path` → K successors; resync default **30s** |

### Continuous (Syncthing)

- Process stays **single-writer** + classic P2P failover.
- Holder folder = **sendonly**; window peers = **receiveonly**.
- One shared Syncthing home (`continuous.config_dir`); reconcile via
  `scripts/continuous-sync.sh` / `fluid.sh continuous apply`.
- Window membership is reconciled on each apply (add/remove devices+shares).
- API: `GET /continuous/{stack}` → latency / completion per successor
  (status files under `continuous.status_dir`).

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
| `continuous.resync_interval_sec` | `30` |
| stack `replication.mode` | `snapshot` (if field absent) |

## Manual-first

CLI always works with `auto off`. Prefer `migrate` / `force-carry` over guessing.
Do **not** deploy to pve-debian until explicit green light.
