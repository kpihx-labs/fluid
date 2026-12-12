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
- `assets/.env` — **secrets only** (`FLUID_DEPLOY_TOKEN`, `FLUID_VAULT_PASSPHRASE`, `FLUID_GITLAB_RUNNER_TOKEN`); copy from `assets/.env.example` (gitignored).
- Lifecycle: `scripts/cli/fluid.sh` — **14 groups, git-style, zero aliases**. Doctrine: `AGENTS.md`.
- Scripts layout: `cli/` · `core/` · `api/` · `replication/` · `backup/` · `ops/` · `validate/` (see `AGENTS.md`).
- Peer API stack name: **`fluid`** (replicated). UI on by default at `fluid.kpihx-labs.com`.
- Failover: heartbeat to **K** successors; first living peer in the window relays (epoch bump).
- Continuous: Syncthing sendonly→receiveonly on `data_path` (`GET /continuous/{stack}`).
- **Setup:** `fluid.sh setup` is the **sole** installer for systemd timers + Syncthing + GitLab runner register (one pass).
- **CI:** `assets/ci-templates/docker-compose.yml` + `fluid.sh ci validate` — tag = infra key via `CI_RUNNER_TAG`.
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
$F setup                     # SOLE installer: timers + Syncthing + runner register
$F setup status
$F setup runner [--dry-run]  # GitLab runner register only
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
| 9 | `setup` | Sole installer (timers + Syncthing + runner register) |
| 10 | `ci` | Validate / list / render GitLab CI contracts |
| 11 | `reload` | Reload API + notify K successors |
| 12 | `snapshot` | rsync volume snapshot |
| 13 | `continuous` | Syncthing reconcile (apply\|status\|list) |
| 14 | `backup` | Backup stacks (`schedule` → setup) |

## GitLab CI chain (GRAVÉ)

```text
git push → GitLab pipeline → runner tag = infras.json key (CI_RUNNER_TAG)
         → docker compose build/test/deploy → job `fluid` (fluid.sh place)
```

- **One tag per host** = `assets/infras.json` key (`node-a` | `node-b` | `kpihx-s25`).
- **Register:** `fluid.sh setup` → `scripts/ops/runner-register.py` (`FLUID_GITLAB_RUNNER_TOKEN` in `.env`).
- **Template:** `assets/ci-templates/docker-compose.yml` — jobs use `$CI_RUNNER_TAG` (never a hard-coded pool tag).
- **Stack CI meta:** `stacks.jsonc` → `ci.fluid_stack` / `ci.default_infra` / `ci.template` (stock-api, sapient).
- **Validate:** `fluid.sh ci validate`. App repos **include** the template; Fluid skill does not edit Pro/ repos.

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

Secrets (`FLUID_DEPLOY_TOKEN`, `FLUID_VAULT_PASSPHRASE`, `FLUID_GITLAB_RUNNER_TOKEN`, …) are never logged.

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
