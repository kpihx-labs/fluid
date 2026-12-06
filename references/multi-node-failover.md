# Fluid multi-device — simple rule

## Rule (only rule)

1. **Every device is the same kind of carrier** — `node-a`, `node-b`, `kpihx-s25` (Termux). No “observer”, no “data plane forbidden on phone”.
2. **A stack may run on a device if and only if that device appears in `carriers` for that stack** in `assets/stacks.jsonc`.
3. **Order inside `carriers`** = preference only (try first, then next). Not a caste system.
4. **Order of stacks** in `stacks.jsonc` `order` = deploy/carry priority (first = highest). Nothing else ranks services.
5. **Never** `kpihx-dockerhost` / homelab LXC as a Fluid carrier.

That is the whole placement model. Failover = carry the stack on the next listed carrier that is alive.

## Devices

| Device | How stacks run |
|--------|----------------|
| `node-a` | Docker + compose (usual) |
| `node-b` | Docker + compose (usual) |
| `kpihx-s25` | Termux (and/or Docker where available) — **same carrier rights** as listed in `carriers` |

## What `carriers` says today (summary)

Read `assets/stacks.jsonc` as source of truth. Intent:

| Stack | Carriers (preference →) |
|-------|-------------------------|
| traefik, cloudflared, adguard, vaultwarden, postgres, nextcloud, n8n, watchtower, fluid-board, **gitlab-runner** | pve-debian → ubuntu → **s25** |
| kpihx-labs, kpihx-labs-assets, stock-api, sentinel, portainer | pve-debian → ubuntu |

**cloudflared** and **gitlab-runner** on s25 = Termux connectors/runners — key for survival when PCs/VM are down.

## When a preferred device dies

1. Detect: Tailscale peer gone + `fluid.sh check` fails on that host.
2. On the next carrier in the stack’s `carriers` list: `fluid.sh carry <stack>` (after `.env` + data available there).
3. Only **one writer** at a time for stateful data (Vault SQLite, Postgres, n8n encryption, Nextcloud files). Moving = stop on old host, start on new — not two actives.
4. **cloudflared**: one connector process per device is fine; Cloudflare uses healthy connectors. Register tunnel on each carrier that lists it.
5. **gitlab-runner**: one registered runner **per device**; GitLab picks any online runner. Termux runner on s25 is a normal runner, not a second-class one.

## Sync (minimal)

| What | How |
|------|-----|
| Compose / stacks | git skill `fluid` |
| Secrets | vault / `.env` per device (not git) |
| Data (PG, vault, n8n, nextcloud) | backup/restore or replicate **before** carry on another device — see `scripts/backup/backup-critical.sh` |

## Out of scope here

- No Swarm / KEDA
- No inventing extra roles beyond `carriers`
- Compose runtime paths for Termux (exact packages) = later, when implementing carry on s25

## Pointers

- Inventory LXC: `references/inventory-dockerhost.md`
- Deploy steps: `references/deploy-on-infra.md`
