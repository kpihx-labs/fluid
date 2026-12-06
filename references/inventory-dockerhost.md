# Dockerhost (LXC 100) — full container inventory vs Fluid

Source of purge/keep decisions: `~/Labs/KpihX-Labs/fluid/AGENTS.md` §2–§4 (2026-12-06).  
Live check: `homelab` 2026-12-06.

## Legend

| Tag | Meaning |
|-----|---------|
| **IN Fluid** | Already a stack in `assets/stacks.jsonc` |
| **ADD** | Must be added (forgotten; not on purge list) |
| **PURGE** | Explicitly not reconduit (`AGENTS.md` §4.2) |
| **MERGE** | Absorbed into another Fluid stack |
| **HOST** | Not a compose stack — host service on the carrier |

## Full table (every container on dockerhost)

| Container | Image | URL(s) | Fate | Fluid status |
|-----------|-------|--------|------|--------------|
| `traefik` | traefik | `traefik.kpihx-labs.com` | KEEP | **IN** |
| `cloudflared` | cloudflared | (tunnel) | KEEP | **IN** |
| `adguard` | adguardhome | `dns.kpihx-labs.com` | KEEP | **IN** |
| `vaultwarden` | vaultwarden/server:1.37.2 | `vault.kpihx-labs.com` | KEEP | **IN** |
| `postgres` | postgres:16-alpine | (internal) + adminer `db.kpihx-labs.com` | KEEP → PG17 | **IN** (`postgres` + adminer) |
| `stock-postgres` | postgres:17-alpine | (internal) | MERGE into PG17 | **MERGE** — not a separate stack |
| `adminer` | adminer:4 | `db.kpihx-labs.com` | KEEP | **IN** (inside `postgres` stack) |
| `n8n` | n8nio/n8n | **`n8n.kpihx-labs.com`** + webhooks `ops-hooks.kpihx-labs.com` | KEEP | **IN** |
| `portainer` | portainer-ce | `portainer.kpihx-labs.com` | KEEP inspect-only | **IN** |
| `watchtower` | watchtower | — | KEEP (revisit risk) | **IN** |
| `kpihx-portal` | kpihx-labs-web | **`kpihx-labs.com` / `www.`** | KEEP | **IN** (`kpihx-labs`) |
| `kpihx-labs-assets` | assets-assets | `assets.kpihx-labs.com` | KEEP with portal | **IN** (`kpihx-labs-assets`) |
| `stock-api` | stock-ai-api | `stock-api.kpihx-labs.com` | KEEP; point at shared PG17 | **IN** |
| `sentinel` | sentinel-sentinel | `sentinel.kpihx-labs.com` | KEEP | **IN** |
| `k-ai` | kpihx/k-ai | `ai.kpihx-labs.com` | **PURGE** | out |
| `linkedin-mcp` | linkedin-mcp | `linkedin.kpihx-labs.com` | **PURGE** | out |
| `tick-mcp` | tick-mcp | `tick.kpihx-labs.com` | **PURGE** | out |
| `wa-bot` | wa-bot | — | **PURGE** | out |
| `polytask` | polytask | `task.kpihx-labs.com` | **PURGE** → Nextcloud `cloud.kpihx-labs.com` | out (+ **IN** nextcloud) |
| *(host)* `gitlab-runner` | binary+systemd **active** | — | KEEP on carrier | **IN** (`gitlab-runner`; Termux OK on s25) |
| *(new)* `fluid` (+ `fluid-ui`) | fluid-api | API :7676 TS + `fluid.kpihx-labs.com` | NEW | **IN** (`fluid`, replicated) |
| *(new)* `nextcloud` | — | `cloud.kpihx-labs.com` | NEW | **IN** |

## Counts

- Live containers: **19** (+ gitlab-runner host)
- Explicit PURGE: **5** (k-ai, linkedin-mcp, tick-mcp, wa-bot, polytask)
- MERGE: **1** (stock-postgres → fluid postgres)
- Must be on Fluid after rectification: infra stacks + portal + assets + stock-api + sentinel + nextcloud + fluid + runner
