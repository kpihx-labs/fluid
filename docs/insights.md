# Fluid — insights

- **Naming:** skill is `fluid` (no `k-` prefix) — deliberate exception; only `explore` shares that pattern.
- **P2P:** each peer runs stack `fluid` (API :7676, `network_mode: host`). Heartbeat 15s → **K successors** (`successor_window_k`, default 1); TTL 45s; epoch fencing. Stale returning holder → soft-reject + **grace step-down** (`release --force` + `continuous apply`) when auto_adopt/auto_enabled; hard 409 only for foreign hostile hold. Config: `fluid.jsonc` + `infras.json`.
- **K-window:** first living peer in the holder’s window relays; farther peers wait (`closer_successor_alive`). Logic: `src/fluid/ops/window.py` + `tests/test_k_window.py`.
- **Replication:** `snapshot` | `native` | `continuous` (Syncthing sendonly→receiveonly on `data_path`). Intervals/keep from `fluid.jsonc` / stack blocks — no invented script defaults. `continuous apply` idempotently ensures `.stfolder` markers in every `data_path` and generates/persists a non-empty Syncthing GUI `apikey`; `continuous/<stack>.json` and `fluid continuous status` come from `/rest/db/status?folder=fluid-<stack>` (`state`, `error`, `global_bytes`, `local_bytes`, `need_bytes`, `healthy`, `status=OK|DEGRADED|ERROR|UNKNOWN`, real `completion_pct`, exit 1 on unhealthy — never a fake 100%). Snapshot SQLite resolves the DB-bearing Docker volume generically from the live DB path (`sqlite_live_path`/`sqlite_db`) via `docker inspect`, tolerating extra volumes, and cleans `*.partial` in `try/finally`. `backup.keep = 2` and `snapshot.keep = 2` everywhere: 2-copy retention cap per backup across local backup dir + colocated mount trash (`.Trash-*`/`.rclone-trash`/configured `backup_dir`) + remote rclone live/trashed union, with direct permanent deletion (`Path.unlink`, `rclone deletefile ... --drive-use-trash=false`, `rclone delete --drive-trashed-only --drive-use-trash=false --include "<backup_prefix>/**"`) — never emptying general user trash; frequencies unchanged (watch 15 s, snapshot 300 s, continuous 30 s / timer 3600 s, backup 86400 s). Timers: `fluid-snapshot@.timer`, `fluid-continuous.timer`, **`fluid-watch.timer`**, `fluid-backup.timer`. **Sole installer:** `fluid setup` (`src/fluid/ops/setup.py`); `place fluid` / `deploy` / `backup schedule` call it once. API: `GET /continuous/{stack}`.
- **Setup sync rule (2026-12-12):** commands ↔ timers ↔ JSONC/static units must match (`AGENTS.md`). Removed duplicate ensure-syncthing from `install-timers`, `continuous apply`, `fluid_install_timers` double-call; `install-timers.py` deleted; `backup schedule` → `src/fluid/ops/setup.py`.
- **Source subpackages (2026-12-12):** `cli/` `core/` `api/` `replication/` `backup/` `ops/` `validate/` under `src/fluid/`. API moved from `assets/compose/fluid/server/` → `src/fluid/api/`; duplicate `server/window.py` removed.
- **Continuous choices:** one Syncthing home per peer; holder sendonly / window receiveonly; nextcloud is the live example; generic `files` template in stacks.jsonc comments.
- **Hot reload:** mtime poll (`reload_poll_sec`) reloads stacks/infra/fluid.jsonc in-process; chains `__config__` signal to fluid K-window. No container restart.
- **Deploy:** `fluid deploy` = git push remotes + `POST /deploy` to peers; target refuses if `auto_enabled=false`. Mounts `~/.agents` for git pull inside API.
- **Manual-first CLI:** git-style groups, **zero aliases** — `place` / `release` / `status` / `watch` / `auto` / `deploy` / … HITL only on real holder conflict (`fluid_hitl_confirm`). `watch` self-heals elapsed `--user` timers (`reset-failed` + `restart`; no `Persistent=true` on `OnUnitInactiveSec` timers, `Restart=on-failure` / `RestartSec=5s` on `assets/systemd/fluid-*.service`), sweeps zombies twice/cycle, prunes stale `*.partial` dirs (`2 * snapshot.interval_sec`) + `place --force --yes` on auto_adopt.
- **CLI compaction (2026-12-12):** removed carry/migrate/force-carry/up/force-release/down/unhold/check/sync/peers/leases as top-level names; `status` absorbs check/peers/leases; `place adopt|hold|all` absorb adopt/hold/place-all.
- **Replication fix (2026-12-12):** snapshot-push crashed under `set -e` because `df` ran on missing `snapshot.root` before `mkdir` — timers looped exit 1. Also skip android successors for volume rsync. Syncthing: `ensure-syncthing.py` + compose `fluid-syncthing`; nextcloud data is host bind matching `data_path`.
- **Snapshot transport (2026-12-22):** SSH/rsync + `id_ed25519_fluid` replaced by HTTP streaming tar.zst to `POST /api/v1/snapshot/upload`, authenticated with `Authorization: Bearer <FLUID_DEPLOY_TOKEN>`; the API image carries restic and commits uploads with keep-N retention. Notification feed mirrors Telegram events in the board UI with throttled successes.
- **UI:** `fluid.kpihx-labs.com` on by default (`ui.enabled: true`); detach by removing `fluid-ui` service.
- **placement:** `single-writer` vs `replicated` in `stacks.jsonc`. **traefik** + cloudflared + gitlab-runner = replicated (public edge); postgres/vault/n8n = single-writer.
- **Public edge (2026-12-12):** Traefik → replicated; watch `fluid_ensure_edge_replicas`; zombie never stops edge replicas; CF multi-connector failover. **Live origin = `https://traefik:443`** (verified API) — never invent `:80`. AGENTS: never purge compose/jsonc lines without knowing their role.
- **GitLab Runner × Fluid CI (2026-12-12, purge auto-register 2026-12-12):** one tag per carrier = `infras.json` key. Register = **manual** (UI Create group runner → `gitlab-runner register --non-interactive`). No `FLUID_GITLAB_RUNNER_TOKEN` / no `runner-register.py`. Template `assets/ci-templates/docker-compose.yml` (`$CI_RUNNER_TAG` + job `fluid`). `fluid ci validate|list|render`. stacks.jsonc `ci{}` on stock-api/sapient.
- **Carriers:** list order = P2P chain (`stacks.jsonc`); from-zero deploy on any listed infra.
- **Identity:** Fluid-only — `FLUID_IDENTITY` or match `assets/infras.json` (never `k-infras` / other skills).
- **Postgres:** single `postgres:17-alpine` (+ adminer). `stock_ai` / `n8n` / `nextcloud` / `portal` via initdb — no `stock-postgres` stack.
- **Sapient:** stack `sapient` (`assets/compose/sapient/`) — mongo+api+wa-bridge+frontend; carriers pve-debian+ubuntu; backup mongo volume.
- **Portainer:** inspect-only.
- **Secrets:** never commit `.env`.
- **Logging:** `src/fluid/core/logging.py` (Python CLI, syslog/journal; no bash logging shim) → syslog tag `fluid` (journalctl -t fluid). Secrets redacted. systemd units: StandardOutput/Error=journal + SyslogIdentifier fluid-backup|fluid-snapshot|fluid-continuous|fluid-watch, `Restart=on-failure` / `RestartSec=5s`. See `docs/logging.md`.
- **Zombie guarantee:** `fluid_sweep_zombies` every `watch` cycle — single-writer compose down if not active local holder (`src/fluid/ops/zombie_guard.py` + `tests/test_zombie_guard.py`). AGENTS.md INVIOLABLE.
- **Tests:** all unit tests live under `tests/` (not `src/fluid/`); `make check` / `make test` run them.
- **Remotes:** GitHub `kpihx-labs/fluid` + GitLab `kpihx-labs/skills/fluid`; archaeology on branch `old`.
- **Stack names:** `kpihx-labs` (compose dir `portal/`).
- **n8n host:** `n8n.kpihx-labs.com` ; webhooks `ops-hooks.kpihx-labs.com`.

## AdGuard split-DNS overhaul (2026-12-31)

Both carriers (`node-a` + `node-b`) ran a blunt
`*.kpihx-labs.com → <local-node-tailnet-ip>` rewrite plus
`upstream_dns: [100.100.100.100]`. After the Cloudflare Pages migration
(apex + `ui`, `science`, `tech`, `homelab.kpihx-labs.com`, `stock-ai`, `sapient-ai`),
that wildcard hijacked the Pages hostnames to the local Traefik (HTTP 404), and
removing it exposed a DNS loop: `100.100.100.100` (Tailscale MagicDNS) forwarded
non-tailnet queries back into the local AdGuard / split-DNS path (timeouts on
`dig @100.64.0.2`, `@100.64.0.1`, `@1.1.1.1`, `@8.8.8.8`, `@9.9.9.9` while
egress DNS was firewalled; DoH `https://1.1.1.1/dns-query` resolved
`tech.kpihx-labs.com → 188.114.97.2`).

**Fix applied live on both carriers:**

1. **Removed** `*.kpihx-labs.com` wildcard rewrite; **installed 15 explicit**
   self-hosted Fluid service rewrites → `100.64.0.1` (live active carrier
   `node-a`; inject via `ADGUARD_REWRITE_TARGET` / `assets/infras.json`
   on redeploy, never hardcode a hosting-network resolver):
   `adminer`, `ai`, `cloud`, `cursor-go`, `dns`, `find`, `fluid`, `mongo`,
   `n8n`, `n8n-hooks`, `portainer`, `sapient-api`, `stock-api`, `traefik`,
   `vault` (each `<svc>.kpihx-labs.com`) **+ `*.homelab` → `100.64.0.1`**.
2. **Broke the upstream loop** with domain-routed MagicDNS + DoH + fallback
   (`bootstrap_dns: [100.100.100.100]` unchanged):

   ```yaml
   upstream_dns:
     - '[/ts.net/]100.100.100.100'
     - https://1.1.1.1/dns-query
     - https://dns.quad9.net/dns-query
     - https://dns.google/dns-query
     - e.g. <campus-fallback-dns>   # deploy-time hosting-network resolver
   ```

   `'[/ts.net/]100.100.100.100'` sends only tailnet names to MagicDNS; every other
   name goes to DoH (or the injected fallback), so deleting the wildcard can never
   loop back into Tailscale DNS. Live order on 2026-12-31 had
   `https://dns.google/dns-query` before `https://dns.quad9.net/dns-query`;
   the versioned template puts the verified `https://1.1.1.1/dns-query` first
   and retains `dns.google` as the third DoH upstream.

**Validation (live HTTP 200):** Cloudflare Pages domains resolved to Edge
`188.114.96.2` / `188.114.97.2` — `kpihx-labs.com`, `ui`, `science`, `tech`,
`homelab.kpihx-labs.com`, `stock-ai`, `sapient-ai` — while self-hosted
`cloud` (`302`), `ai`, `fluid` resolved to `100.64.0.1`.

**Persisted for redeployments:** `assets/compose/adguard/AdGuardHome.yaml.template`
+ `assets/compose/adguard/sync-adguard-config.py` converge only `upstream_dns`,
`bootstrap_dns`, `rewrites` in the root:0600 live `AdGuardHome.yaml` (preserving
bcrypt `users:`, filters, querylog, TLS), back up `.bak-sync`, and fail closed on
wildcard / bare-MagicDNS drift. Guarded by `tests/test_adguard_config.py` and
`src/fluid/validate/assets.py`.
