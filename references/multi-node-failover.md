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
| `assets/fluid.jsonc` | timings, **`sync.successor_window_k`**, snapshot defaults |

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
4. Each take-over **bumps epoch**. Returning nodes must not overwrite a higher epoch.
5. Peers **outside** the holder’s K window never auto-take (use `migrate` / `force-carry`).

Example carriers `[pve-debian, ubuntu, s25]` with **K=2**:

- Holder = pve-debian → signals ubuntu **and** s25.
- Kill pve-debian only → ubuntu takes; s25 waits.
- Kill pve-debian **and** ubuntu → s25 takes.

## Replication (per stack)

Absent `replication` ⇒ **`snapshot`**, interval **300s**, keep **3**.

```jsonc
"replication": {
  "mode": "snapshot",   // or "native"
  "interval_sec": 300,
  "keep": 3
}
```

| mode | Meaning |
|------|---------|
| `snapshot` | Holder timer runs `scripts/snapshot-push.sh` → rsync volumes to K successors over Tailscale; rotate keep N |
| `native` | Service-owned HA (Postgres streaming, etc.) — Fluid does not push rsync |

Systemd templates: `assets/systemd/fluid-snapshot@.service` + `.timer`
(`systemctl enable --user fluid-snapshot@postgres.timer`).

CLI: `fluid.sh snapshot <stack>`.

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
| `snapshot <stack>` | Push volumes to K successors |
| `reload` | Config reload + notify K successors |
| `deploy [stacks]` | git + `POST /deploy` (auto guard) |

```bash
fluid.sh ready
fluid.sh where postgres
fluid.sh snapshot vaultwarden
fluid.sh migrate postgres
```

## Out of scope

- Swarm / etcd / Redis bus
- Auto data restore beyond snapshot presence (still verify before orphan start)
