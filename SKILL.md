---
name: fluid
description: >
  Fluid — meta placement des services critiques et apps conservées (Traefik,
  cloudflared, AdGuard, Vaultwarden, Postgres 17, Nextcloud, n8n, portal/assets,
  stock-api, sentinel, Portainer inspect-only, gitlab-runner, watchtower, fluid-board).
  Bash-first docker compose. Exception naming: skill WITHOUT k- prefix. Placement =
  per-stack carriers in stacks.jsonc (no device roles). Pas de Swarm. Homelab/dockerhost
  LXC n'est PAS un carrier Fluid.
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

- Tailscale underlay only.
- `assets/stacks.jsonc` order = priority (first = highest).
- `description` = sole human field (no separate notes).
- Lifecycle: `scripts/fluid.sh` (`status|check|carry|release`).
- Portainer = visual inspection only.
- Option A: no systemd entries for stacks (compose + `unless-stopped`).
- Inventory vs LXC: `references/inventory-dockerhost.md`.
- Deploy playbook: `references/deploy-on-infra.md`.
- Multi-node failover design: `references/multi-node-failover.md` (no dual compose yet).

## Commands

```bash
~/.agents/skills/fluid/scripts/fluid.sh status
~/.agents/skills/fluid/scripts/fluid.sh carry vaultwarden
~/.agents/skills/fluid/scripts/backup/backup-critical.sh all
```

## Carriers

No device roles. Each stack defines its own `carriers` in `stacks.jsonc` (list order = try order). `order` ranks stacks, not devices.

## Insights Discipline (mandatory)

- Read `$HOME/.agents/skills/fluid/references/insights.md` before non-trivial work.
- Update it at task end with durable lessons.
- Keep insights autonomous and evolutionary.

## Deploy later

See `references/deploy-on-infra.md`. Do **not** auto-deploy on pve-debian until explicit green light.
