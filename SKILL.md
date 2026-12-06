---
name: fluid
description: >
  Fluid — meta placement des services critiques et stacks conservées (Vaultwarden,
  AdGuard, Postgres 17, Traefik, cloudflared, Nextcloud, n8n, Portainer inspect-only).
  Bash-first docker compose. Exception naming: skill WITHOUT k- prefix. Carrier cible:
  node-a. Pas de Swarm. Homelab/dockerhost LXC n'est PAS un carrier Fluid.
license: private
metadata:
  author: KpihX
  scope: infrastructure
  naming: fluid-no-k-prefix
---

# Fluid

> **Related:** `k-pve-debian` (carrier VM 101) · `k-ubuntu` · `k-phones` (kpihx-s25 observer) ·
> `k-tailscale` · `k-infras` · `k-cloudflare`
> **NOT a carrier:** `kpihx-dockerhost` / homelab LXC — legacy only, to be decommissioned after cutover.

## Contract

- Tailscale underlay only.
- Stacks ordered in `assets/stacks.jsonc` — **first = highest priority**.
- `description` field = sole human note (no separate notes).
- Lifecycle: `scripts/fluid.sh` (`status|check|carry|release`).
- Portainer = visual inspection only, never deploy path.
- Option A: no systemd entries in `assets/services.jsonc` for stacks (compose + `unless-stopped`).

## Commands

```bash
~/.agents/skills/fluid/scripts/fluid.sh status
~/.agents/skills/fluid/scripts/fluid.sh check vaultwarden
~/.agents/skills/fluid/scripts/fluid.sh carry vaultwarden
~/.agents/skills/fluid/scripts/fluid.sh release vaultwarden
```

## Carriers

| Infra | Role |
|-------|------|
| `node-a` | Preferred carrier (all critical stacks) |
| `node-b` | Standby / vote / light |
| `kpihx-s25` | Observer / truth lite (no heavy DB) |

## Portainer → Fluid map

| Live source | Fluid stack |
|-------------|-------------|
| `/data/compose/1` traefik | `traefik` |
| `/data/compose/6` cloudflared | `cloudflared` |
| `/root/dns` AdGuard | `adguard` |
| `/data/compose/10` vaultwarden | `vaultwarden` |
| `/data/compose/3` postgres16 | `postgres` (→17 + adminer) |
| new | `nextcloud` (replaces polytask) |
| `/root/n8n` | `n8n` |
| bare `portainer` container | `portainer` (inspect-only) |
| `/data/compose/4` watchtower | `watchtower` |
| new | `fluid-board` |
| `/data/compose/2` whoami | **out** (test) |
| `/data/compose/7` ollama | **out** (not Fluid critical) |

## Insights Discipline (mandatory)

- Read `$HOME/.agents/skills/fluid/references/insights.md` before non-trivial work in this skill domain.
- Update `$HOME/.agents/skills/fluid/references/insights.md` at the end of the task with durable lessons (mistakes to avoid, validated fixes, and anti-repeat guidance).
- Keep insights autonomous and evolutionary: add/refine/restructure entries proactively to prevent repeated errors.

## Deploy later

See `references/deploy-pve-debian.md`. Do **not** auto-deploy on pve-debian until explicit green light.
