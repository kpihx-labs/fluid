---
name: fluid
description: >
  Fluid — P2P meta placement of critical stacks (Traefik, cloudflared, AdGuard,
  Vaultwarden, Postgres 17, Nextcloud, n8n, kpihx-labs/assets, stock-api, sentinel,
  Portainer inspect-only, gitlab-runner, watchtower) plus peer API `fluid` and UI
  fluid.kpihx-labs.com. Bash-first compose. Skill WITHOUT k- prefix. Homelab LXC
  is NOT a carrier.
license: private
metadata:
  author: KpihX
  scope: infrastructure
  naming: fluid-no-k-prefix
---

# Fluid

> **Related:** `k-pve-debian` · `k-ubuntu` · `k-phones` (kpihx-s25) · `k-tailscale` ·
> `k-infras` · `k-cloudflare` · `k-dockerhost` (legacy LXC only)
> **NOT a carrier:** `kpihx-dockerhost` / homelab LXC — decommission after cutover.

## Contract

- Tailscale underlay for P2P; Cloudflare = public edge only.
- `assets/stacks.jsonc` — `order`, `carriers`, `placement`, **`replication`** (`native`|`snapshot`|`continuous`).
- `assets/infra.json` — MagicDNS / Tailscale IPs (peer discovery).
- `assets/fluid.jsonc` — API, timings, **`successor_window_k` (1)**, **`auto_adopt` (false)**, **`deploy.token` (required)**, snapshot + continuous.
- Lifecycle: `scripts/fluid.sh` — **manual-first** (`migrate`, `force-carry`, `snapshot`, `continuous`, `auto on|off`, …).
- Peer API stack name: **`fluid`** (replicated). UI on by default at `fluid.kpihx-labs.com`.
- Failover: heartbeat to **K** successors; first living peer in the window relays (epoch bump).
- Continuous: Syncthing sendonly→receiveonly on `data_path` (`GET /continuous/{stack}`).
- Portainer = visual inspection only.
- Inventory: `references/inventory-dockerhost.md`.
- Deploy: `references/deploy-on-infra.md`.
- P2P doctrine: `references/multi-node-failover.md` · `AGENTS.md`.

## Commands

```bash
F=~/.agents/skills/fluid/scripts/fluid.sh
$F help
$F ready
$F carry fluid
$F auto off                  # disable orphan auto-take + remote deploy
$F where postgres
$F migrate postgres          # pull from holder → force-carry here
$F force-carry vaultwarden   # bypass upstream skip
$F reload                    # force config reload + notify K successors
$F snapshot vaultwarden      # rsync volumes to K successors
$F continuous apply          # Syncthing reconcile for continuous stacks
$F continuous status nextcloud
$F deploy                    # git push + POST /deploy to peers (auto guard)
$F peers; $F leases; $F sync
```

## Carriers / placement

No device roles. Each stack’s `carriers` is the P2P chain. `order` ranks stacks.
`cloudflared` + `gitlab-runner` = `replicated` ; postgres/vault/traefik/n8n = `single-writer`.
Auto sync (`sync.auto_enabled`) is optional — CLI always can override.
## Insights Discipline (mandatory)

- Read `$HOME/.agents/skills/fluid/references/insights.md` before non-trivial work.
- Update it at task end with durable lessons.

## Deploy later

See `references/deploy-on-infra.md`. Do **not** auto-deploy on pve-debian until explicit green light.
