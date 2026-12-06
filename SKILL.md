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
- `assets/stacks.jsonc` — `order`, `carriers`, `placement` (`single-writer`|`replicated`).
- `assets/infra.json` — MagicDNS / Tailscale IPs (peer discovery).
- `assets/fluid.jsonc` — API port, `heartbeat_sec` (15), `ttl_sec` (45), UI flag.
- Lifecycle: `scripts/fluid.sh` (`status|check|carry|release|peers|watch|ready`).
- Peer API stack name: **`fluid`** (replicated). UI on by default at `fluid.kpihx-labs.com`.
- Portainer = visual inspection only.
- Inventory: `references/inventory-dockerhost.md`.
- Deploy: `references/deploy-on-infra.md`.
- P2P doctrine: `references/multi-node-failover.md`.

## Commands

```bash
~/.agents/skills/fluid/scripts/fluid.sh ready
~/.agents/skills/fluid/scripts/fluid.sh carry fluid
~/.agents/skills/fluid/scripts/fluid.sh carry vaultwarden
~/.agents/skills/fluid/scripts/fluid.sh peers
~/.agents/skills/fluid/scripts/backup/backup-critical.sh all
```

## Carriers / placement

No device roles. Each stack’s `carriers` is the P2P chain. `order` ranks stacks.
`cloudflared` + `gitlab-runner` = `replicated` ; postgres/vault/traefik/n8n = `single-writer`.

## Insights Discipline (mandatory)

- Read `$HOME/.agents/skills/fluid/references/insights.md` before non-trivial work.
- Update it at task end with durable lessons.

## Deploy later

See `references/deploy-on-infra.md`. Do **not** auto-deploy on pve-debian until explicit green light.
