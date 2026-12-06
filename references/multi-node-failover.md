# Fluid multi-device — P2P sync (K-successor window)

## Model

Every peer runs its own **`fluid`** HTTP API (Tailscale). No central board.
Stack name is **`fluid`**. Human UI at `fluid.kpihx-labs.com` is **on by default**
(`assets/fluid.jsonc` → `ui.enabled`).

Source of truth:

| File | Role |
|------|------|
| `assets/stacks.jsonc` | `order`, per-stack `carriers`, `placement`, `replication` |
| `assets/infra.json` | Tailscale MagicDNS / IPs per infra |
| `assets/fluid.jsonc` | timings, **`sync.successor_window_k`**, snapshot + continuous defaults |

Underlay = **Tailscale**. Cloudflare = public edge only.

## Placement

- `placement: single-writer` — one holder (postgres, vaultwarden, traefik, n8n, …)
- `placement: replicated` — parallel members (cloudflared, gitlab-runner, fluid, watchtower)

`carriers` list order = P2P chain (upstream preference).

## K-successor window

`sync.successor_window_k` (default **1**, env `FLUID_SUCCESSOR_WINDOW_K`) is how many
peers **after** the holder receive heartbeats and may take over.

| K | Heartbeat targets | Who may relay on silence |
|---|-------------------|--------------------------|
| 1 | next carrier only | successor #1 only (classic) |
| 2 | next two carriers | #1 if alive; else #2 |
| 3 | next three | first living peer in the window |

Rules:

1. Holder **pushes** `POST /signal` every `heartbeat_sec` to **all K** successors
   (`recipients` list on the payload; optional `fanout: true` on local API).
2. **TTL** `ttl_sec`: if the window stops receiving fresh signals, peers probe.
3. **Closest living successor wins** — a farther peer waits while a closer one in
   the window is alive (`closer_successor_alive`).
4. Each take-over **bumps epoch** (fencing). Server persists `max_epoch[stack]`
   (never decreases). Client probes mesh + `GET /leases/{stack}` then
   `POST /hold` with **`epoch > max_epoch`** (normally `max+1`). Server **409**
   if `epoch <= max_epoch` (except same-holder refresh). `apply_signal` rejects
   `epoch < max_epoch`. `force-carry` soft-quorum refuses another `source=local`
   unless `FLUID_FORCE_UNSAFE=1`. Pull probes **all** carriers.
5. Peers **outside** the holder’s K window never auto-take (use `migrate` / `force-carry`).

### Auto-adopt (opt-in)

`sync.auto_adopt` default **`false`**. When **`true`** (and `auto_enabled`):
`fluid.sh watch` runs `watch-successor`; on `"action":"take"` the local peer
(the first eligible living carrier in the K-window decision) calls `fluid_carry`
with epoch++. Keep **false** until fencing + token are trusted in the fleet.

### API auth

All mutations (`/hold`, `/release`, `/signal`, `/sync`, `/reload`, `/deploy`)
require header `X-Fluid-Token` matching `deploy.token` / `FLUID_DEPLOY_TOKEN`
(**non-empty**, sample value in `fluid.jsonc` must be rotated). Missing/wrong → **401**.
`force` release is admin-only via the same token.

Example carriers `[pve-debian, ubuntu, s25]` with **K=2**:

- Holder = pve-debian → signals ubuntu **and** s25.
- Kill pve-debian only → ubuntu takes; s25 waits.
- Kill pve-debian **and** ubuntu → s25 takes.

## Replication (per stack)

Absent `replication` ⇒ **`snapshot`**, interval **300s**, keep **3**.

```jsonc
"replication": {
  "mode": "snapshot",   // | "native" | "continuous"
  "interval_sec": 300,
  "keep": 3
}
```

| mode | Meaning |
|------|---------|
| `snapshot` | Holder timer runs `scripts/snapshot-push.sh` → rsync volumes to K successors over Tailscale; rotate keep N |
| `native` | Service-owned HA (Postgres streaming, Vault raft, …) — Fluid does not push rsync |
| `continuous` | Syncthing: holder **sendonly**, K successors **receiveonly**, on `data_path`; default resync **30s** |

### Continuous mode (Syncthing)

Still **single-writer** for the app process. Failover stays P2P (heartbeat / epoch).
Only the **declared data path** is mirrored continuously so a successor can start warm.

```jsonc
"replication": {
  "mode": "continuous",
  "data_path": "$HOME/.local/share/fluid/data/nextcloud",
  "data_volume": "fluid-nextcloud_nextcloud_data",  // optional docker volume fallback
  "interval_sec": 30
}
```

- Live example: **`nextcloud`** in `stacks.jsonc`.
- Generic template (commented in `stacks.jsonc` header): a `files` stack with only
  `data_path` + `interval_sec`.
- Good fits: Nextcloud data, Gitea/GitLab repos, n8n file assets, MinIO datadir.
- Prefer **native** (+ optional snapshot backup) for Postgres / Vaultwarden DB.

CLI / systemd:

```bash
fluid.sh continuous apply
fluid.sh continuous status nextcloud
# assets/systemd/fluid-continuous.timer  (30s reconcile)
```

`continuous-sync.sh` / `continuous.py`:

1. Scan stacks with `mode=continuous`.
2. Render/update one Syncthing `config.xml` (shared home).
3. Share each folder with the current holder’s **K window** (add/remove peers automatically).
4. Write status JSON → API `GET /continuous/{stack}` (latency / completion per successor).

**Choice locked:** one Syncthing instance per peer (not per stack); folder types flip on
failover when the new holder re-runs `continuous apply`.

## Protocol (summary)

1. **Pull** before `compose up` (`fluid_carry`): query upstream; skip if held.
2. **Push** heartbeat to **K successors**.
3. **Watch** (`watch-successor` / `fluid.sh watch`): decide relay via window logic.
4. **Manual** always available (`migrate`, `force-carry`, `auto off`, …).

Hot reload: API polls mtime; on change signals `__config__` to the fluid stack’s K window.

## Manual control

| Command | Effect |
|---------|--------|
| `migrate <stack> [from]` | Remote force-release → `force-carry` |
| `force-carry` / `up` | Bypass upstream pull |
| `adopt <stack>` | Confirm orphan in K-window then force-carry |
| `snapshot <stack>` | Push volumes to K successors (snapshot mode) |
| `continuous apply\|status` | Syncthing reconcile / latency view |
| `reload` | Config reload + notify K successors |
| `deploy [stacks]` | git + `POST /deploy` (auto guard) |

```bash
fluid.sh ready
fluid.sh where postgres
fluid.sh continuous status nextcloud
fluid.sh snapshot vaultwarden
fluid.sh migrate postgres
```

## Out of scope

- Swarm / etcd / Redis bus
- Auto data restore beyond snapshot/continuous presence (still verify before orphan start)
