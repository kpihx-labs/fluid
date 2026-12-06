# Fluid multi-node failover — design (no compose changes yet)

Status: **conception only** (2026-12-06). Do not implement dual-active compose until this doc is validated and cutover from LXC is done.

## 0. Goals and reality check

**Goal:** Fluid workloads survive the loss of `node-a` by failing over to `node-b` (and stay observable from `kpihx-s25`). Permanent sync of *truth* (config + data that must not diverge). Public URLs (`*.kpihx-labs.com`) keep answering.

**Underlay:** Tailscale only between nodes. Cloudflare Tunnel = public edge. LAN DNS = AdGuard (sticky to the active DNS carrier).

**Hard limits (do not paper over):**

| System | Limit |
|--------|--------|
| **GitLab Runner** | Not a floating VIP. GitLab schedules jobs to **registered runners**. Failover = **N independent runners** (one per host), all online; jobs land on whoever is free. No “move the same runner”. |
| **Cloudflare Tunnel** | One **connector process per host**. Same tunnel can have **multiple connectors** (Cloudflare load-balances / fails over among healthy connectors). Do **not** run two connectors with conflicting local ingress to different Traefiks without a clear primary. |
| **Postgres / Vaultwarden / n8n / Nextcloud** | Single-writer data. True HA needs replication or shared storage — not “start the same volume on two hosts”. |
| **Windows / phone** | Not full Docker carriers for heavy stacks. Phone (`kpihx-s25`) = observer / fluid-board truth-lite. Windows = optional light standby later (WSL2 Docker) — same patterns as Ubuntu, not designed here as primary DB host. |

**Nodes:**

| Node | Role |
|------|------|
| `node-a` | **Primary** carrier (all critical stacks when healthy) |
| `node-b` | **Secondary** / hot standby (auto take-over when primary dead) |
| `kpihx-s25` | Observer + fluid-board client; no PG/Vault/n8n data plane |
| `kpihx-dockerhost` | **Not** a Fluid carrier (legacy → gone after cutover) |

---

## 1. Control plane (how “automatic” works)

Avoid Swarm/KEDA (old Fluid archaeology). Prefer a thin **Fluid supervisor** later (fluid-board API + agents):

```
┌─────────────┐     Tailscale      ┌─────────────┐
│ pve-debian  │◄──────────────────►│   ubuntu    │
│ primary     │   heartbeat / SSH  │  secondary  │
│ stacks+data │                    │ standby or  │
└──────┬──────┘                    │ active edge │
       │                           └──────┬──────┘
       │         ┌─────────────┐          │
       └────────►│ fluid-board │◄─────────┘
                 │ + supervisor│
                 └──────┬──────┘
                        │ observe
                 ┌──────▼──────┐
                 │  kpihx-s25  │
                 └─────────────┘
```

**Leader / primary election (proposed):**

- File or small record in a **quorum-safe place**: prefer Cloudflare KV / a tiny Tailscale-reachable lease on **both** nodes via `fluid-lease` (implementation later), **or** manual `stacks.jsonc` + supervisor that promotes ubuntu when primary fails N healthchecks.
- V0 practical: **healthd** on ubuntu polls primary every 15s (`tailscale ping` + HTTP to `https://traefik…` via tunnel **and** Tailscale IP:443). After **3 failures (~45s)**: ubuntu `carry` edge stacks (traefik+cloudflared) if not already dual-connector; promote data services only if replication says secondary is fresh (else **read-only degrade** / alert — never split-brain PG).

**Detection signals (ordered):**

1. Tailscale peer online (`node-a` missing)
2. Docker API / `fluid.sh check <stack>` on primary (via SSH Tailscale)
3. External: Cloudflare connector status + HTTP synthetic check on `vault.` / `n8n.` / apex

---

## 2. Per-service design

### 2.1 Cloudflare Tunnel (`cloudflared`)

```
                    Cloudflare edge
                           │
            ┌──────────────┼──────────────┐
            ▼                             ▼
     connector A                    connector B
     (pve-debian)                   (ubuntu)
            │                             │
            ▼                             ▼
        Traefik A                      Traefik B
        (primary)                   (standby or active)
```

| | |
|--|--|
| **Primary / secondary** | Primary connector on pve-debian; **secondary connector always registered** on ubuntu (same tunnel token / tunnel ID). |
| **Failover** | Cloudflare stops routing to dead connector automatically when heartbeats fail. No DNS change. |
| **Sync** | Identical ingress config (HTTP → `traefik:80` on local `proxy` network). Token in each host `.env` (same secret). |
| **Limit** | Both connectors may be “healthy” while only one Traefik holds certs/ACME — run Traefik active-standby (below) or accept dual Traefik with shared ACME store. Prefer **one active Traefik** behind **two connectors** only if both point to the **same** Traefik VIP (hard on two hosts) → better: **each connector → local Traefik**, only one Traefik “active” for ACME; standby Traefik up but without obtaining certs until promoted. |

**Recommendation:** Dual cloudflared (always on). Traefik active on primary; on failover ubuntu Traefik becomes active (carry/promote) + connector B already up → public heal in ~1 minute.

---

### 2.2 Traefik

| | |
|--|--|
| **Primary / secondary** | Active Traefik on pve-debian; warm image+compose on ubuntu; process started on promote. |
| **Failover** | Supervisor: primary dead → `fluid.sh carry traefik` on ubuntu (or unpause). |
| **Sync** | Compose + `traefik-dynamic/*.yml` from skill git (already sync). **`acme.json`**: replicate primary → secondary every N minutes (`rclone`/Tailscale `rsync`) **or** DNS-01 only so standby can re-issue (rate-limit risk). Prefer **rsync acme.json** after each obtain. |
| **Limit** | Two Traefiks both doing ACME = fight. Only active writes ACME. |

---

### 2.3 AdGuard (LAN DNS)

| | |
|--|--|
| **Primary / secondary** | Primary DNS listener on pve-debian `:53`; secondary on ubuntu ready. |
| **Failover** | LAN clients use **both** DNS IPs (router DHCP: primary + secondary) **or** keep VIP/`10.10.10.53` moved via script (more fragile). Prefer **dual DNS IPs** in DHCP. |
| **Sync** | Replicate `conf/` + allowlist periodically (rsync Tailscale). |
| **Limit** | Two AdGuards answering is fine if config synced; stats diverge. |

---

### 2.4 Vaultwarden

| | |
|--|--|
| **Primary / secondary** | Single active on pve-debian. Ubuntu has volume replica **cold** or streaming backup. |
| **Failover** | Promote only from **last consistent backup** or sqlite replica; stop primary volume writers first. |
| **Sync** | `backup-critical.sh vault` → rclone + pull to ubuntu volume hourly; optional litestream-style sqlite replicate later. |
| **Limit** | No dual-active Vaultwarden on two SQLite files. |

---

### 2.5 Postgres 17 (shared: n8n, stock_ai, nextcloud, portal, …)

| | |
|--|--|
| **Primary / secondary** | Primary writer on pve-debian. Ubuntu = **streaming replica** (async) **or** nightly restore standby. |
| **Failover** | Promote replica (`pg_ctl promote`) + repoint apps (or DNS name `postgres.fluid` via Tailscale MagicDNS / AdGuard CNAME to active host). |
| **Sync** | Native Postgres replication (WAL) preferred over dump loops for RPO minutes. |
| **Limit** | Apps must use a **stable hostname** (`pg.fluid` / Tailscale) not `postgres` docker DNS across hosts. Cross-host: publish PG on Tailscale IP only, not LAN 5432 public. |

---

### 2.6 n8n (`n8n.kpihx-labs.com` + `ops-hooks`)

| | |
|--|--|
| **Primary / secondary** | Active on primary; standby compose on ubuntu. |
| **Failover** | After PG promote (or shared PG still reachable), start n8n on ubuntu with **same** `N8N_ENCRYPTION_KEY` + restored `n8n_data` (or NFS/rsync of encryption + DB-only mode). |
| **Sync** | DB in Postgres (replicated); file volume `n8n_data` rsynced or minimized (DB-backed). |
| **Limit** | Two n8n with same encryption key against same DB = danger. **Never dual-active.** |

---

### 2.7 Nextcloud (`cloud.kpihx-labs.com`)

| | |
|--|--|
| **Primary / secondary** | Active primary; standby ubuntu. |
| **Failover** | Start after PG+files available on secondary. |
| **Sync** | DB via PG replica; **files** via Nextcloud primary+SMB/S3 later or `rclone sync` data dir (conflict-prone). Short term: rsync data dir when primary healthy (cold standby). |
| **Limit** | File sync is the hard part; accept RPO=last rsync until object storage. |

---

### 2.8 Portal (`kpihx-labs.com`) + Assets (`assets.kpihx-labs.com`)

| | |
|--|--|
| **Primary / secondary** | Active portal+assets on primary; images preloaded on ubuntu. |
| **Failover** | Carry both on ubuntu; Traefik/tunnel already failing over. |
| **Sync** | Image digests from registry/save; media/static volumes rsync; DB `portal` via PG. |
| **Limit** | Stateless-ish if media on synced volume; apex Host rules must exist on whichever Traefik is active. |

---

### 2.9 stock-api (`stock-api.kpihx-labs.com`)

| | |
|--|--|
| **Primary / secondary** | Active primary; standby ubuntu. |
| **Failover** | Start after `stock_ai` DB reachable on promoted PG. |
| **Sync** | DB only (no stock-postgres). Config in `.env` from skill/vault. |
| **Limit** | UDP ports 40000+ if used — must be opened on active host / not via Cloudflare (Tailscale or LAN). |

---

### 2.10 sentinel (`sentinel.kpihx-labs.com`)

| | |
|--|--|
| **Primary / secondary** | Can run **on both** (each watches local docker pid:host) **or** only on active carrier. |
| **Failover** | Prefer **one UI** behind Traefik; secondary optional without Traefik. |
| **Sync** | Config `.env` only; state is ephemeral. |
| **Limit** | `pid: host` is per-machine — multi-node means multi-sentinel, not one floating container. |

---

### 2.11 Portainer

| | |
|--|--|
| **Primary / secondary** | One per Docker host (inspect that host). |
| **Failover** | N/A as cluster — open `portainer` on the host you care about. |
| **Sync** | None required (inspect-only). |
| **Limit** | Not a HA control plane. |

---

### 2.12 GitLab Runner

```
GitLab.com scheduler
       │
       ├──── runner "fluid-pve"    (pve-debian)    ── always registered
       └──── runner "fluid-ubuntu" (ubuntu)        ── always registered
```

| | |
|--|--|
| **Primary / secondary** | **No primary.** Both runners registered, `docker` executor, tagged e.g. `fluid`, `docker`. |
| **Failover** | If pve dies, GitLab simply schedules on ubuntu runner. Automatic at GitLab side. |
| **Sync** | Same `config.toml` template in skill (tokens **per runner** differ). Cache optional per host. |
| **Limit** | Cannot “move” a runner mid-job. Jobs on dead host fail; retry on live runner. Register **before** LXC shutdown. |

---

### 2.13 watchtower / fluid-board

| Stack | Primary/secondary | Failover | Sync | Limit |
|-------|-------------------|----------|------|-------|
| watchtower | Only on active heavy carrier (pve, then ubuntu) | Start on promote | none | Dual watchtower = double restarts — run **one** |
| fluid-board | Can run on ubuntu **and** s25 (UI); API prefers quorum | UI always on surviving node | reads stacks.jsonc + probes | Board is control UX, not source of truth for data |

---

## 3. Sync matrix (summary)

| State | Mechanism |
|-------|-----------|
| Compose / stacks.jsonc / dynamic Traefik | **Git** skill `fluid` (gitlab+github) — permanent |
| Secrets `.env` | Bitwarden / vault export per host (not git) |
| ACME | rsync `acme.json` primary→standby |
| Postgres | streaming replica (target) / dump standby (V0) |
| Vaultwarden SQLite | `backup-critical.sh` + pull to standby |
| n8n / Nextcloud files | DB replica + volume rsync |
| Tunnel | dual connectors, same tunnel |
| Runners | dual registration |

---

## 4. Phased delivery (implementation later)

1. **V0 (after LXC cutover):** single primary pve-debian; ubuntu has images+compose+`.env` ready; **manual** `carry` on outage; dual **gitlab-runner**; dual **cloudflared** with single active Traefik.
2. **V1:** health supervisor + auto Traefik/cloudflared promote; ACME rsync; PG dump standby.
3. **V2:** PG streaming replica + auto promote; Vault/n8n/Nextcloud promote runbooks encoded in fluid-board.
4. **V3:** Windows WSL carrier as tertiary for edge-only; s25 board always.

---

## 5. What this doc deliberately does **not** change yet

- No compose dual-replica services
- No systemd for stacks (Option A kept)
- No Swarm
- No automatic LXC gift / destroy

Next implementation step (when approved): encode `role: primary|standby` + `failover:` blocks into `stacks.jsonc` schema — still design-only until then.
