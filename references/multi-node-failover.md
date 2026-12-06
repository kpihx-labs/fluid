# Fluid multi-device — P2P sync

## Model

Every peer runs its own **`fluid`** HTTP API (Tailscale). No central board.
Stack name is **`fluid`** (former `fluid-board` removed). Human UI at
`fluid.kpihx-labs.com` is **on by default** (`assets/fluid.jsonc` → `ui.enabled`)
and detachable (drop `fluid-ui` service).

Source of truth:

| File | Role |
|------|------|
| `assets/stacks.jsonc` | `order`, per-stack `carriers`, `placement` |
| `assets/infra.json` | Tailscale MagicDNS / IPs per infra |
| `assets/fluid.jsonc` | timings & API bind (`heartbeat_sec`, `ttl_sec`, …) |

Underlay = **Tailscale**. Cloudflare = public edge only.

## Placement

- `placement: single-writer` — one holder (postgres, vaultwarden, traefik, n8n, …)
- `placement: replicated` — parallel members (cloudflared, gitlab-runner, fluid, watchtower)

`carriers` list order = P2P chain (upstream preference).

## Protocol

1. **Pull** before `compose up` (`fluid_carry`): query upstream carriers’
   `GET /status/{service}` ; if one holds → **skip** ; if none → **start**.
2. **Push** every `sync.heartbeat_sec` (default **15s**) from holder to **direct
   successor only** (`POST /signal`).
3. **TTL** `sync.ttl_sec` (default **45s**): silence ⇒ **one** confirm pull, then relay.
4. **Epoch** increments on each take-over ; returning node must not overwrite a higher epoch.

Stack `fluid` itself is always started locally (mesh bootstrap) — replicated.

## Manual control (always available)

Auto orphan-take is **optional** (`fluid.jsonc` → `sync.auto_enabled`, runtime `fluid.sh auto on|off`).
When auto is off (or broken), the CLI still does everything:

| Command | Effect |
|---------|--------|
| `migrate <stack> [from]` | Remote force-release holder → `force-carry` here |
| `force-carry` / `up` | Bypass upstream pull; start here now |
| `force-release` / `down` | Stop local + clear lease |
| `adopt <stack>` | Confirm orphan then force-carry |
| `hold` / `unhold` | Lease only (no compose) |
| `reload` | Force in-process config reload + notify successor |
| `deploy [stacks]` | git push + `POST /deploy` peers (refused if auto off) |
| `carry-all` / `release-all` | Bulk |
| `where` / `leases` / `peers` / `sync` | Observability |

Hot reload: API polls mtime of `stacks.jsonc` / `infra.json` / `fluid.jsonc` (`reload_poll_sec`); on change reloads in-process and signals `__config__` down the `fluid` carrier chain.

```bash
fluid.sh help
fluid.sh ready
fluid.sh carry fluid
fluid.sh auto off
fluid.sh where postgres
fluid.sh migrate postgres
fluid.sh force-carry vaultwarden
fluid.sh deploy
```

## Out of scope

- Swarm / etcd / Redis bus
- Auto data restore (still backup runbook before orphan start)
