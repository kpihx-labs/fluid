---
name: fluid
description: >
  Fluid — P2P meta placement of critical stacks (Traefik, cloudflared, AdGuard,
  Vaultwarden, Postgres 17, Nextcloud, n8n, kpihx-labs/assets, stock-api, sentinel,
  Portainer inspect-only, gitlab-runner, watchtower, sapient) plus peer API `fluid` and UI
  fluid.kpihx-labs.com. Bash-first compose. Skill WITHOUT k- prefix. Clean from-zero
  deploy on any carrier infra.
license: private
metadata:
  author: KpihX
  scope: infrastructure
  naming: fluid-no-k-prefix
---

# Fluid

> **Self-contained:** identity from `FLUID_IDENTITY` or `assets/infras.json` only — no other skills.
> Host context docs (optional reading): pve-debian · ubuntu · phones/s25 · tailscale · cloudflare.

## Contract

- Tailscale underlay for P2P; Cloudflare = public edge only.
- `assets/stacks.jsonc` — `order`, `carriers`, `placement`, **`replication`**, optional **`ci`**.
- `assets/infras.json` — MagicDNS / Tailscale IPs (peer discovery) **and GitLab runner tags**.
- `assets/fluid.jsonc` — API, timings, **`successor_window_k`**, **`auto_adopt`**, snapshot + continuous + backup + **`setup.*`** (no secrets).
- `assets/.env` — **secrets only** (`FLUID_DEPLOY_TOKEN`, `FLUID_VAULT_PASSPHRASE`); copy from `assets/.env.example` (gitignored).
- Lifecycle: `scripts/cli/fluid.sh` — **14 groups, git-style, zero aliases**. Doctrine: `AGENTS.md`.
- Scripts layout: `cli/` · `core/` · `api/` · `replication/` · `backup/` · `ops/` · `validate/` (see `AGENTS.md`).
- Peer API stack name: **`fluid`** (replicated). UI on by default at `fluid.kpihx-labs.com`.
- Failover: heartbeat to **K** successors; first living peer in the window relays (epoch bump).
- Continuous: Syncthing sendonly→receiveonly on `data_path` (`GET /continuous/{stack}`).
- **Setup:** `fluid.sh setup` is the **sole** installer for systemd timers + Syncthing (one pass).
- **CI:** `assets/ci-templates/docker-compose.yml` + `fluid.sh ci validate` — tag = infra key via `CI_RUNNER_TAG`. Runner register = **manual** (GitLab UI + `gitlab-runner register`).
- Portainer = visual inspection only.
- Deploy (canonical): `references/deploy-on-infra.md` · host addendum: `references/deploy-pve-debian.md`.
- P2P doctrine: `references/multi-node-failover.md` · proof: `references/scenario-proof.md` · `AGENTS.md`.

## Commands (14 groups)

```bash
F=~/.agents/skills/fluid/scripts/cli/fluid.sh
$F --help                    # groups
$F place --help              # place actions/flags
$F status --help
$F ready
$F status                    # overview
$F status peers | leases | auto | all | <stack>
$F where postgres
$F auto off                  # manual-only (blocks remote deploy)
$F place fluid               # compose up + setup + continuous apply
$F place postgres --from node-a
$F place --force vaultwarden
$F place adopt postgres
$F place all --soft
$F release postgres [--force]
$F release all [--force]
$F watch
$F snapshot vaultwarden
$F continuous apply          # config only — daemon from setup
$F backup all | schedule     # schedule → setup
$F deploy                    # .env / vault → git push → POST /deploy → setup
$F setup                     # SOLE installer: timers + Syncthing
$F setup status
$F setup --dry-run
$F ci validate [stack]       # CI contract vs stacks.jsonc + template
$F ci list
$F ci render stock-api
$F reload
```

| # | Group | Role |
|---|-------|------|
| 1 | `ready` | Tailscale + identity |
| 2 | `status` | Overview / peers / leases / auto / health |
| 3 | `where` | Who holds a stack |
| 4 | `place` | Place / adopt / hold / all |
| 5 | `release` | Release stack or all |
| 6 | `watch` | Orphan scan + zombie sweep (timer body) |
| 7 | `auto` | Orphan-take / remote deploy guard |
| 8 | `deploy` | Secrets + git push + broadcast + **setup** |
| 9 | `setup` | Sole installer (timers + Syncthing) |
| 10 | `ci` | Validate / list / render GitLab CI contracts |
| 11 | `reload` | Reload API + notify K successors |
| 12 | `snapshot` | rsync volume snapshot |
| 13 | `continuous` | Syncthing reconcile (apply\|status\|list) |
| 14 | `backup` | Backup stacks (`schedule` → setup) |

## GitLab CI chain (GRAVÉ)

```text
git push → GitLab pipeline → runner tag = infra name / infras.json key (CI_RUNNER_TAG)
         → docker compose build/test/deploy → job `fluid` (fluid.sh place)
```

- **One runner per infra** — never a shared pool tag. The legacy group runner tagged `legacy-shared-runner` must be **replaced**: delete or stop using it, and create one dedicated group runner per carrier (e.g. `pve-debian`, `node-b`, `kpihx-s25`), with name and tags equal to that infra’s identity (`assets/infras.json` key).
- **Template:** `assets/ci-templates/docker-compose.yml` — jobs use `$CI_RUNNER_TAG` (never a hard-coded pool tag).
- **Stack CI meta:** `stacks.jsonc` → `ci.fluid_stack` / `ci.default_infra` / `ci.template` (stock-api, sapient).
- **Validate:** `fluid.sh ci validate`. App repos **include** the template; Fluid skill does not edit Pro/ repos.

### GitLab Runner — full create procedure (official, manual)

Full detail: `references/deploy-on-infra.md` §6. Summary:

**1) Browser (GitLab group `kpihx-labs`)**  
Open the group → **Settings → CI/CD → Runners** (or **Build → Runners**). Click **Create group runner**. Set the runner **name/description** and **tags** to the infra name (example: `pve-debian`). Prefer leaving “Run untagged jobs” unchecked. Click **Create runner**, then **copy the authentication token** (`glrt-…`) shown once.

**2) Local (on that infra)**  
Ensure `gitlab-runner` is installed from the official repo (`packages.gitlab.com` script, then `apt install gitlab-runner`). Register without prompts:

```bash
sudo gitlab-runner register --non-interactive \
  --url https://gitlab.com \
  --token 'glrt-…' \
  --executor docker \
  --docker-image docker:24 \
  --description 'pve-debian'
```

Use the same infra name for description/tags as in the UI so CI `tags:` / `$CI_RUNNER_TAG` match this host only.

## Carriers / placement

No device roles. Each stack’s `carriers` is the P2P chain. `order` ranks stacks.
`traefik` + `cloudflared` + `gitlab-runner` = `replicated` ; postgres/vault/n8n = `single-writer`.
Auto sync (`sync.auto_enabled`) is optional — CLI always can override.

## Logging

Syslog / journald only (Ubuntu `logger` + Python `syslog`). Tag **`fluid`**. Docs: `references/logging.md`.

```bash
journalctl -t fluid -n 100 --no-pager
journalctl -t fluid -f
journalctl -u fluid-backup.service -n 50
```

Secrets (`FLUID_DEPLOY_TOKEN`, `FLUID_VAULT_PASSPHRASE`, …) are never logged.

## Tests

Unit tests live under **`test/`** (not `scripts/`):

```bash
make check          # validate-assets + all tests
make test           # test/test_*.py only
python3 test/test_zombie_guard.py
python3 test/test_k_window.py
python3 test/test_continuous_config.py
python3 test/test_edge_resilience.py
python3 test/test_ci_tool.py
```

## Insights Discipline (mandatory)

- Read `$HOME/.agents/skills/fluid/references/insights.md` before non-trivial work.
- Update it at task end with durable lessons.

## Deploy later

Canonical: `references/deploy-on-infra.md` (from-zero: clone → edit `.env` / jsonc / infras → compose pull/up).  
pve-debian tools/gates only: `references/deploy-pve-debian.md`. Do **not** auto-deploy on pve-debian until explicit green light.

## Network agnosticism — GRAVÉ (2026-12-12, revised 2026-12-12)

**Fluid is agnostic of the hosting network, not of the public Internet.**

- **Never hardcode as authoritative config** (compose, template, config, script, secret) any hosting-network value: campus/residential DNS (`129.104.x.x`, eduroam-style resolvers), LAN ranges (`10.10.10.x`), or another node's tailnet IP (`100.x.y.z` tied to a specific infra). Inject those at deploy time via env vars or secrets; prefer the node's MagicDNS name over its IP.
- **Allowed hardcoded**: public network-independent values (`1.1.1.1`, `8.8.8.8`, `9.9.9.9`, public hostnames such as `*.kpihx-labs.com`), the MagicDNS resolver `100.100.100.100`, `127.0.0.1`, `0.0.0.0`, and tailnet suffixes (`*.tail<id>.ts.net`).
- **Markdown docs stay generic**: any hosting-network IP or hostname may appear ONLY as a clearly-labeled *example* / historical illustration (`e.g. 129.104.x.x`, `<lan-ip>`), never as the documented truth or copy-pasteable value.
- **DNS is per-infra**: each infra runs its own AdGuard; it resolves through MagicDNS and never depends on another infra's resolver. Node IP rewrites use the local node's MagicDNS name or a deploy-time variable.

## Database Security, Isolation & Internal TLS

- **PostgreSQL (`compose/postgres/compose.yaml`)**:
  - **Per-service least privilege**: never share the Postgres superuser across app stacks. `fluid_ensure_postgres_db()` in `scripts/core/lib.sh` automatically provisions a dedicated **non-superuser** role (`NOSUPERUSER NOCREATEDB NOCREATEROLE`) and dedicated database(s) (`POSTGRES_DB` or comma-separated `POSTGRES_DBS`, with `OWNER` + `GRANT ALL ON SCHEMA public`) before `docker compose up -d`.
  - **Internal TLS (`ssl=on`)**: `postgres` auto-generates a self-signed certificate (`/var/lib/postgresql/data/server.{crt,key}`) on first boot and enforces SSL. Client stacks (`nextcloud` via `PGSSLMODE=require`, `n8n` via `DB_POSTGRESDB_SSL_ENABLED=true` + `DB_POSTGRESDB_SSL_REJECT_UNAUTHORIZED=false`) encrypt all traffic to `postgres:5432`.
- **MongoDB (`compose/mongo/compose.yaml`)**:
  - **Internal TLS (`--tlsMode requireTLS`)**: `mongo` auto-generates `/data/db/mongo.pem` on first boot and requires TLS on all connections; `mongo-express` connects with `ME_CONFIG_MONGODB_SSL=true` and `ME_CONFIG_MONGODB_SSLVALIDATE=false` (protected externally by Traefik `middlewares=auth`).
