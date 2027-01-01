# Fluid — agent doctrine

Skill without `k-` prefix. P2P placement of critical stacks on declared carriers only
(`stacks.jsonc` → `carriers`).

## Delegation to H4 Flash sub-agents — GRAVÉ (2026-12-12, standing rule)

**Explicit instruction for the agent:** for **every task**, always delegate the
work to one or more sub-agents running the **`hy4-flash`** model. Do not execute
the substance of a task directly in the parent agent. Parallelise as many
`hy4-flash` sub-agents as the task needs — split independent investigations,
edits, verifications and deployments across concurrent sub-agents whenever
possible, rather than running them sequentially. This applies to **all future
work**, not only this session or this file: any agent operating under this
skill must fan out to `hy4-flash` sub-agents by default, and parallelise them
aggressively.

Scope note: this doctrine governs **how** work is delegated, not **what** is
done — all other Fluid invariants (ACID cleanliness, HITL, fail-closed, no
workarounds) remain fully in force inside the delegated sub-agents.

## Never delete config lines without understanding — GRAVÉ (INVIOLABLE)

Applies to **every** edit of Fluid assets (compose, systemd, jsonc, labels, Traefik
`command:` / routers, cloudflared, env examples) and scripts that encode operational
contracts.

1. **Chaque ligne a (eu) une raison.** Redirects HTTPS, resolvers DNS (MagicDNS `100.100.100.100` — allowed hardcoded; hosting-network values are examples only),
   labels `wildcard-certs`, ports publiés (`8080`), carriers (`node-c`), backup
   specs, health ports — **ne pas supprimer** parce qu’un agent « préfère » un autre
   modèle (ex. inventer `HTTP → traefik:80` alors que le tunnel live pointe ailleurs).
2. **Si tu ne connais pas le rôle d’une ligne : ne la touche pas.** Lis le contexte
   (skill voisin `k-cloudflare`, compose historique, commentaire local), ou **demande**.
   Ignorance ≠ licence de purge.
3. **Changement hors scope = interdiction.** Pour une bascule Traefik replicated, seuls
   les ajouts strictement nécessaires (ex. `placement`, healthcheck compose **en plus**,
   ensure edge) sont autorisés. Pas de rewrite du `command:` / labels « pour faire
   propre ».
4. **Vérifier le monde réel avant d’écrire une doc de routage.** Ingress Cloudflare :
   lire la config live (API tunnel / `k-cloudflare` → `references/tunnel-ingress-traefik.md`)
   — **ne jamais** recopier une phrase de `deploy-on-infra.md` si elle contredit le live.
5. **Aucun `git revert` comme excuse pour reconstruire à l’aveugle.** Remettre
   explicitement ce qui a été retiré à tort, ligne par ligne, sans écraser le travail
   strictement nécessaire à la feature en cours.

## Absolute cleanliness (ACID-inspired) — GRAVÉ

Applies to **every** Fluid command without exception (git-style groups, zero aliases):
`ready`, `status`, `where`, `place` (`--soft`/`--force`/`adopt`/`hold`/`all`),
`release` (`--force`/`all`), `watch`, `auto`, `deploy`, `setup`, `ci`, `reload`,
`snapshot`, `continuous`, `backup`.

Inspired by database ACID. Zero bricolage, zero bypass, zero « on s’en fout des
anciennes infra » — every peer in `carriers` stays synchronized and respected.

1. **No debris (Durability of cleanliness)**  
   No command may leave leftovers: no dual-node running compose for a
   `single-writer` stack, no orphan leases, no orphan volumes, no abandoned
   temp/partial files: snapshot `*.partial` dirs are cleaned in `try/finally`
   on failure and stale `*.partial` dirs are pruned by `fluid watch`
   (`2 * snapshot.interval_sec`), so failure paths never promote or leave debris.

2. **Transactional / atomic (Atomicity)**  
   Any placement or destructive action is all-or-nothing. Either the whole
   sequence succeeds, or everything already done locally is **rolled back**
   (`fluid_rollback_local`: compose down + force-clear lease).

3. **Prerequisites fail-closed (Consistency)**  
   No destructive or placement step starts if a prior step failed: remote
   step-down/release, hold, git sync, peer verification, pull-upstream soft
   quorum. Example: `place` never acquires locally if remote `/step-down` failed
   without HITL (or aborts when HITL refuses).

4. **Post-action verification (Isolation of truth)**  
   After every command that mutates a stack’s placement/lease, confirm
   **compose↔lease alignment** across concerned peers (`src/fluid/ops/p2p.py mesh-align`).
   Misalignment → fail + rollback (or last-resort remote step-down, then fail).

5. **Place vs mesh probing**  
   **`fluid place`** post-checks **`--scope local` only** (this host’s API on
   `127.0.0.1`): lease expect=self, ports via `fluid_check`. Unreachable remote
   carriers **never** roll back a place (warn only if `--scope mesh` is used).
   Inter-infra probing is for **failover / takeover** (`mesh-align --scope mesh`):
   dual-writer still fails; unreachable peers are warnings, not dirty.
   **Peer URL resolution:** MagicDNS first, then Tailscale IPs
   (`src/fluid/core/peer_url.py` + `try_get_peer`). No `FLUID_MESH_ALLOW_UNREACHABLE`
   escape hatch — place does not depend on other infras being online.
   `fluid_verify_peer_clean` still uses three outcomes for a **named** peer
   (0 clean / 1 dirty / 2 unknown) during migrate step-down verification.

6. **No workarounds**  
   No skipping **local** post-place checks, no carrying over a live remote writer
   without an explicit successful remote step-down (`place`) or documented
   HITL / `FLUID_HITL_YES=1` / `FLUID_FORCE_UNSAFE=1` path that still gets
   local post-verified (`place` mesh-aligns locally; local misalign → rollback).

Helpers: `fluid_place`, `fluid_hitl_confirm`, `fluid_rollback_local`,
`fluid_acquire_transactional`, `fluid_mesh_align`, `fluid_verify_peer_clean`,
`fluid_sweep_zombies` in `src/fluid/core/compose.py`; peer actuation via `POST /step-down`.
Decision logic: `src/fluid/ops/zombie_guard.py` (tested).

## Selective human confirmation (HITL) — GRAVÉ

Applies to **all** Fluid commands (including `place` and every group), not only
placement.

1. **Interactive confirmation ONLY in critical cases**  
   Typically: another node is detected taking or already holding the stack
   (holder conflict during execution), or any situation that risks a
   **double writer**. Show a clear summary (stack, peers, epochs, intended
   compose/lease actions) and require an explicit operator yes before
   continuing.

2. **No confirmation when automatic or conflict-free**  
   Timers, `watch` auto-adopt, deploy broadcast, routine place/release without
   conflicting remote holder: **execute directly**. Log every step transparently
   (syslog + stdout). Never block automation for a noop confirm.

3. **Never silent on conflict**  
   If a conflict appears mid-flight, stop the silent path, surface the cause,
   ask HITL (or fail closed in non-TTY / non-interactive contexts unless the
   operator explicitly opted into an unsafe override documented in code).

## Zombie compose guarantee — INVIOLABLE

**No resource waste.** A `single-writer` stack whose lease is not active on this
node (other holder, signal-only view, expired, or absent) **must** have its
compose stopped here — no exception, no waiting for manual `release --force`.

- Enforced every `fluid watch` cycle (timer `fluid-watch` ≈ `sync.watch_sec`):
  0. **Self-heal + debris prune** at the start of each cycle, **before** zombie
     sweep: generic bounded `reset-failed` for `fluid-*.service` units stuck in
     `Result=start-limit-hit` and `reset-failed` + `restart` for elapsed `fluid-*.timer`
     units (monotonic `OnUnitInactiveSec` timers no longer set `Persistent=true`;
     `assets/systemd/fluid-*.service` carry `Restart=on-failure` /
     `RestartSec=5s` and `StartLimitBurst` derived from their configured timer
     interval), and prune stale snapshot `*.partial` dirs older than
     `2 * snapshot.interval_sec`.
  1. `fluid_sweep_zombies` **before** take/wait
  2. orphan take/wait as configured
  3. `fluid_sweep_zombies` **again** after decisions
- Stop path: `compose down` + force-clear any ghost local lease; logged as
  `ZOMBIE GUARANTEE`.
- Grace step-down (`run_step_down` / `POST /step-down`) already runs
  `release --force` (compose + lease) when a returning old holder is fenced —
  the watch sweep covers leftovers if that path was missed.
- `replicated` stacks (e.g. `fluid`, **`traefik`**, `cloudflared`) are never auto-stopped by the sweep.
- Public edge heal: every `watch` also runs `fluid_ensure_edge_replicas` (compose up Traefik/cloudflared/adguard if down on this carrier) — even when `auto_enabled=false`.
- Tests: `tests/test_zombie_guard.py` (scenario A loses → B takes → A returns),
  `tests/test_edge_resilience.py`, `tests/test_timer_selfheal.py`,
  `tests/test_snapshot_partial.py`.

## K successors + replication

- Default window: **`sync.successor_window_k = 1`** (`FLUID_SUCCESSOR_WINDOW_K`).
- Holder heartbeats to the next **K** peers; first living in window may relay.
- **Fencing:** acquire via `GET /leases/{stack}` then hold with `epoch > server`;
  soft-reject + grace step-down on stale self; **409** on foreign hostile hold.
- **`sync.auto_enabled`** (default `true`) — master switch for automatic orphan adoption (`watch` → transactional `place --force --yes` on take) and failback. Per-stack `auto_adopt: false` is strictly an explicit opt-out.
- **`FLUID_DEPLOY_TOKEN`** in `assets/.env` only (never `fluid.jsonc`). When set: required on all mutations via `X-Fluid-Token`. When absent/empty: auth **disabled**, comms unsecured (warning logged).
- **2-axis architecture & stateless-first doctrine (GRAVÉ):**
  - `placement: "replicated"` is reserved for the **infra mesh layer** (`fluid`, `traefik`, `cloudflared`, `adguard`, `watchtower`).
  - `placement: "single-writer"` is used for **all application workloads** (0 RAM/CPU on standby carriers).
  - `replication.mode`: `none` (stateless — 0 snapshot timer, 0 I/O; bundle + image pre-pull only) | `snapshot` (stateful periodic 5-min push, timers auto-reconciled by `watch`) | `continuous` (Syncthing) | `native` (replicated mesh).
  - **Stateless-first app rule:** new external apps MUST use shared Fluid DBs (`postgres` / `mongo`) instead of local volumes so they stay stateless (`none` auto-inferred by CI template). Local volumes are reserved for unavoidable session/file state (`wa_session`, etc.).
  - **Minimal-override / zero-redundancy rule (GRAVÉ):** NEVER redeclare a parameter or option in `stacks.jsonc`, `fluid.jsonc`, or `.gitlab-ci.yml` when it equals the default (e.g. omit `interval_sec`/`keep` when matching `fluid.jsonc`, omit `FLUID_PLACEMENT`/`FLUID_REPLICATION_MODE`/`CI_RUNNER_TAG` in app CI files).
  - **8-group orthogonal CLI rule (GRAVÉ):** `status` · `place` (`adopt`/`hold`/`release`/`failback`) · `sync` (`snapshot`/`continuous`/`bundle`/`prepull`/`prune-volumes`) · `backup` · `watch` · `config` (`auto`/`reload`/`ci`/`notify`) · `setup` · `deploy`. NEVER bolt on ad-hoc top-level commands; every operation MUST live in `ops/registry.py` with 100% CLI ↔ `/api/v1/ops/*` parity (`tests/test_parity.py`). `fluid sync prune-volumes [--dry-run|-n]` ↔ `/api/v1/ops/sync.prune_volumes` (`dry_run` boolean) removes unmounted orphan `fluid-*_*` Docker volumes belonging to deleted stacks, skips volumes still referenced by a container, and `--dry-run|-n` reports `would_remove` without deleting.
  - **Zero `CI_RUNNER_TAG` rule:** fleet GitLab runners share the `fluid` tag; `deploy` probes `FLUID_CARRIERS` in priority order and deploys via Fluid HTTP API to the first online carrier.
  `continuous apply` idempotently ensures `.stfolder` markers in every `data_path`
  (direct host write → declared container → generic helper container running as
  the directory's uid/gid from `FLUID_MARKER_HELPER_IMAGE`) and generates/persists
  a non-empty Syncthing GUI `apikey`;
  `continuous/<stack>.json` and `fluid continuous status` are computed from
  `/rest/db/status?folder=fluid-<stack>` (`state`, `error`, `global_bytes`,
  `local_bytes`, `need_bytes`, `healthy`, `status=OK|DEGRADED|ERROR|UNKNOWN`,
  real `completion_pct`, exit 1 on unhealthy — no false 100%).

Full protocol: `docs/multi-node-failover.md`.
Deploy steps: `docs/deploy-on-infra.md` (canonical from-zero) · `docs/deploy-pve-debian.md` (host addendum only).
Proof scenarios: `docs/scenario-proof.md`.

## Defaults (shipped)

| Knob | Default |
|------|---------|
| `sync.successor_window_k` | `1` |
| `sync.auto_enabled` | `true` (per-stack `auto_adopt: false` opt-out only) |
| `sync.heartbeat_sec` | `15` |
| `sync.ttl_sec` | `45` |
| `snapshot.interval_sec` / `keep` | `300` / `2` |
| `backup.keep` | `2` |
| `continuous.resync_interval_sec` | (see `assets/fluid.jsonc`) |
| `setup.*` OnBoot/Accuracy | (see `assets/fluid.jsonc` — no hardcoded timer boot values in scripts) |
| `assets/.env` → `FLUID_DEPLOY_TOKEN` / `FLUID_VAULT_PASSPHRASE` | secrets only — empty deploy token = unsecured auth |

Retention cap = **2 copies per backup** across local backup dir + colocated mount
trash (`.Trash-*` / `.rclone-trash` / configured `backup_dir`) + remote rclone
live/trashed union, via direct permanent deletion (`Path.unlink`,
`rclone deletefile ... --drive-use-trash=false`,
`rclone delete --drive-trashed-only --drive-use-trash=false --include "<backup_prefix>/**"`);
never empties general user trash (`~/.local/share/Trash` untouched). All
frequencies unchanged: `watch` 15 s, `snapshot` 300 s, `continuous` 30 s /
timer 3600 s, `backup` 86400 s.

## Source layout (`src/fluid/`)

| Dir | Role |
|-----|------|
| `src/fluid/cli.py` | Canonical `fluid` CLI entry |
| `src/fluid/core/` | `compose.py`, `logging.py`, `paths.py`, `peer_url.py`, `notify.py`, `db_provision.py` |
| `src/fluid/api/` | `app.py`, `v1.py`, `metrics.py` — unified `/api/v1` API + metrics; Docker build copies into the fluid image |
| `src/fluid/replication/` | `snapshot.py`, `continuous.py`, `bundle.py`, `restore.py`, `sqlite_archive.py` |
| `src/fluid/backup/` | `backup.py` |
| `src/fluid/ops/` | `placement.py`, `zombie_guard.py`, `edge_resilience.py`, `p2p.py`, `setup.py`, `syncthing.py`, `window.py`, `ci_tool.py`, `registry.py` |
| `src/fluid/validate/` | `assets.py` |
| `assets/ci-templates/` | Shared GitLab CI includes (`docker-compose.yml`) |

Python modules bootstrap via `src/fluid/core/paths.py` (`ensure_import_path`).

## Sync rule (commands ↔ timers ↔ static files) — GRAVÉ

What **CLI commands** do, what **systemd --user timers** run automatically, and what
**static manifests** declare (`fluid.jsonc` / `stacks.jsonc` / `infras.json` /
`assets/systemd/*` / `.env`) **must always match**.

1. **Sole installer:** `fluid setup` (`src/fluid/ops/setup.py`) is the **only** path that
   installs timers + Syncthing. `place fluid`, `deploy`, and `backup schedule` call it
   once — no second `ensure-syncthing`, no parallel writers. GitLab runner register is
   **manual** (not part of setup) — see § GitLab Runner below.
2. **JSONC is the source of truth:** intervals, paths, OnBootSec/AccuracySec live in
   `fluid.jsonc` (`sync.*`, `continuous.*`, `snapshot.*`, `backup.*`, `setup.*`). Scripts
   **read** them; they **must not invent defaults**. Missing key → fail with a clear
   message. Runner **tag** = `infras.json` key (never invented in scripts).
3. **Timer bodies = CLI bodies:** e.g. `fluid-watch.timer` → `fluid watch`;
   `fluid-continuous.timer` → continuous reconcile; `fluid-snapshot@NAME` →
   `fluid snapshot NAME`; `fluid-backup.timer` → `fluid backup all`. Changing
   behavior in a script without updating the unit (or vice versa) is a bug.
4. **Stacks drive enablement:** which `fluid-snapshot@*` instances and whether Syncthing
   is required come from `stacks.jsonc` (`replication.mode`), not from hardcoded lists
   in shell. CI contracts come from `stacks.jsonc` `ci{}` + `assets/ci-templates/`.

## GitLab Runner × Fluid CI — GRAVÉ

```text
git push → GitLab pipeline → job tags: [$CI_RUNNER_TAG]
        → runner registered with tag = infras.json key
        → docker compose build / test / deploy
        → job `fluid` → fluid place --force --yes $FLUID_STACK
```

| Layer | Source of truth |
|-------|-----------------|
| Runner tag | `assets/infras.json` key (= local identity) |
| Register | **Manual:** group Runners → Create group runner → `gitlab-runner register --non-interactive` (`docs/deploy-on-infra.md` §6) |
| CI template | `assets/ci-templates/docker-compose.yml` (variable tag only) |
| Stack CI meta | `stacks.jsonc` → `ci.fluid_stack` / `default_infra` / `template` |
| Validate | `fluid ci validate` |

Do **not** hardcode shared pool tags. Do **not** edit Pro/ app `.gitlab-ci.yml` from this skill until an explicit migration pass.

## Manual-first

Prefer `place` / `place --force` under the ACID rules above. Do **not** deploy to
pve-debian until explicit green light (see `docs/deploy-pve-debian.md`).

## Tests

All unit tests live in **`tests/`** at the skill root (`tests/test_*.py`). Run via
`make test` or `make check` (validate-assets + tests). Do not put tests under
`src/fluid/`.

## Command map (canonical — zero aliases)

| Intent | Command |
|--------|---------|
| Place stack here | `place <stack>` |
| Soft place (skip if upstream) | `place --soft <stack>` |
| Fencing place | `place --force <stack>` |
| Place all / adopt / hold | `place all` · `place adopt` · `place hold` |
| Release | `release <stack> [--force]` · `release all` |
| Orphan take (auto) | `watch` + `auto_adopt` |
| Status / health | `status` · `status <stack\|all>` · `status peers\|leases\|auto` |
| Mesh / auto / fleet | `where` · `auto` · `deploy` · `setup` · `reload` |
| CI contracts | `ci validate` · `ci list` · `ci render` |
| Data | `snapshot` · `continuous` · `backup` |

## Network agnosticism — GRAVÉ (2026-12-12, revised 2026-12-12)

**Fluid is agnostic of the hosting network, not of the public Internet.**

- **Never hardcode as authoritative config** (compose, template, config, script, secret) any hosting-network value: campus/residential DNS (`129.104.x.x`, eduroam-style resolvers), LAN ranges (`192.0.2.x`), or another node's tailnet IP (`100.x.y.z` tied to a specific infra). Inject those at deploy time via env vars or secrets; prefer the node's MagicDNS name over its IP.
- **Allowed hardcoded**: public network-independent values (`1.1.1.1`, `8.8.8.8`, `9.9.9.9`, public hostnames such as `*.example.com`), the MagicDNS resolver `100.100.100.100`, `127.0.0.1`, `0.0.0.0`, and tailnet suffixes (`*.tail<id>.ts.net`).
- **Markdown docs stay generic**: any hosting-network IP or hostname may appear ONLY as a clearly-labeled *example* / historical illustration (`e.g. 129.104.x.x`, `<lan-ip>`), never as the documented truth or copy-pasteable value.
- **DNS is per-infra**: each infra runs its own AdGuard; it resolves through MagicDNS and never depends on another infra's resolver. Node IP rewrites use the local node's MagicDNS name or a deploy-time variable.

## Agnostic `assets/` vs Deployed `~/.config/fluid/` — GRAVÉ (2027-01-01)

- **Public repo `~k/fluid` stays 100 % agnostic**: `assets/` ships only generic templates and `*.example.jsonc` (`assets/routing-matrix.example.jsonc`, `assets/stacks.example.jsonc`, etc.) with zero personal domains, IPs, or fleet-specific service names.
- **Deployed configs live in `~/.config/fluid/`** (symlinked from the operator's private config store, e.g. `k-fluid/assets/config/`): `fluid.jsonc`, `stacks.jsonc`, `infras.json`, `routing-matrix.jsonc`, `.env`, and runtime `external-stacks.jsonc`.
- **Dynamic registration & 6-scenario verification**:
  - Core infra services (`pages`, `public-tunnel`, `tailscale-only`) are declared in `~/.config/fluid/routing-matrix.jsonc`.
  - CI-deployed apps auto-register via `POST /api/v1/external-stacks/register` (storing `exposure` and `verify_path` in `~/.config/fluid/external-stacks.jsonc`), and `tests/test_network_matrix.py --live` merges both dynamically — zero manual matrix edits when deploying a new app.
  - `make check` (wired to pre-commit) blocks hardcoded campus/LAN IPs, wildcard AdGuard rewrites, Pages hijacks, and `FLUID_DOMAIN` blanking in `compose.yaml`.
  - `assets/ci-templates/docker-compose.yml` enforces a blocking post-deploy `verify` stage: endpoint auto-inferred from the Traefik `Host(...)` label (optional `FLUID_VERIFY_URL` / `FLUID_VERIFY_PATH` override) plus the fleet-wide `tests/test_network_matrix.py --live` 6-scenario check inside the `fluid` container.

## Fluid CI/CD pipeline & 6-scenario routing doctrine (STRICT, ZERO BYPASS, GRAVÉ 2027-01-01)

Single centralized pipeline for every Fluid-managed application. This section is
normative: no app repo, runner, or agent may reimplement, shorten, or skip it.

### Mandatory 5-stage centralized CI/CD anatomy

The only source of truth is `assets/ci-templates/docker-compose.yml`. Every
CI-managed app includes that file; the pipeline always executes these five
stages in order (`build -> test -> deploy -> place -> verify`):

| # | Stage | Branch | Contract (central template) |
|---|-------|--------|-----------------------------|
| 1 | `build` | default branch + MR | `docker compose -p "${COMPOSE_PROJECT}" -f "${COMPOSE_FILE}" build`; pushes images to the CI registry on the default branch; tags `$FLUID_RUNNER_TAG` (template default `fluid`). |
| 2 | `test` | default branch + MR | `needs: [build]`; runs `make test` when the app Makefile declares `test:`, otherwise `docker compose config` validation. |
| 3 | `deploy` | default branch only | `needs: [test]`; probes `FLUID_CARRIERS` in priority order (`/health` on `:7676`) and selects the first online carrier; auto-infers `replication.mode` from compose (`none` for 0 named volumes, `snapshot` for named volumes, `native` for `placement: replicated`); auto-infers the primary Traefik `Host(...)` from the compose labels; uploads the app bundle via `/api/v1/app-bundle/upload` and registers `host`, `exposure`, `verify_path` via `POST /api/v1/external-stacks/register` (persisted in `~/.config/fluid/external-stacks.jsonc`); exports `.fluid-target.env` as dotenv artifacts. |
| 4 | `place` | default branch only | `needs: [deploy]` artifacts; `fluid config reload` then `fluid place --force --yes "${FLUID_STACK}"` on the local carrier, or `POST /api/v1/ops/place` with `FLUID_DEPLOY_TOKEN` on the remote carrier. ACID + HITL + post-place checks stay in force. |
| 5 | `verify` | default branch only, ALWAYS | `needs: [deploy, fluid]`; blocking endpoint probe of `https://${FLUID_INFERRED_HOST}${FLUID_VERIFY_PATH:-/}` (or `FLUID_VERIFY_URL` if set), 4 attempts, accepting HTTP `200|301|302|308|401`; then fleet-wide 6-scenario `tests/test_network_matrix.py --live` via `docker exec fluid` with `FLUID_CARRIER_IPS` from `/config/infras.json`. Red verify = red pipeline. |

The 6-scenario live matrix simulates all 6 combinations of (on Tailscale /
off Tailscale) x (default DNS / public DoH / carrier DNS) across the three
exposure tiers declared in `~/.config/fluid/routing-matrix.jsonc` and merged
with auto-registered external stacks:

| Tier | Off-Tailscale DNS | On-Tailscale path |
|------|-------------------|-------------------|
| `pages` | NOERROR, Cloudflare Edge, HTTP 200 | NOERROR, no AdGuard rewrite, HTTP 200 |
| `public-tunnel` | NOERROR, proxied CNAME to Cloudflare Tunnel, HTTP 200/302 | AdGuard explicit rewrite to local Traefik, symmetric `mesh-fallback`, HTTP 200/302 |
| `tailscale-only` | NXDOMAIN (status 3), no public CNAME | AdGuard explicit rewrite to local Traefik, HTTP 200/302/401 |

### Strict centralization vs optional per-app override

- **Centralization is mandatory.** An app `.gitlab-ci.yml` carries only the
  `include:` of `kpihx-labs/fluid` `/assets/ci-templates/docker-compose.yml`
  plus the irreducible variables: `FLUID_STACK`, `FLUID_CARRIERS`,
  `COMPOSE_PROJECT`, `FLUID_HEALTH_CONTAINER` (and `FLUID_DOMAIN` when the
  compose `Host(...)` label uses it). Apps MUST NOT duplicate CI stages, MUST
  NOT declare a mandatory `FLUID_VERIFY_URL`, MUST NOT add custom `verify`
  jobs, and MUST NOT set `CI_RUNNER_TAG`, `FLUID_PLACEMENT`, or
  `FLUID_REPLICATION_MODE` when they match template defaults.
- **Auto-inference, zero manual routing edits.** `deploy` infers the primary
  Traefik `Host(...)` directly from `docker-compose.yml` and registers
  `host`, `exposure`, `verify_path` through
  `POST /api/v1/external-stacks/register`. `tests/test_network_matrix.py --live`
  merges `routing-matrix.jsonc` and `external-stacks.jsonc` dynamically, so a
  new app never requires a manual matrix or AdGuard edit.
- **Only two permitted overrides, strictly when needed:**
  - `FLUID_VERIFY_PATH` (for example `/health` for API-only apps whose root
    path does not answer with an allowed status).
  - `FLUID_EXPOSURE: "tailscale-only"` for internal apps with no public
    Cloudflare Tunnel hostname (default is `public-tunnel`).
  Anything else that changes stage order, skips `verify`, or hardcodes URLs
  is a doctrine violation.

### CI error interpretation runbook

| Observed error | Root cause | Required action |
|----------------|------------|-----------------|
| `HTTP 400 unknown stack` on `/api/v1/ops/place` | `deploy` stage did not register the stack on the target carrier | Trigger the full centralized pipeline; NEVER run manual `docker compose up`. |
| `RemoteDisconnected` / `ConnectionRefused` on `:7676` | `fluid` container restarting or missing `FLUID_IDENTITY` / `FLUID_DEPLOY_TOKEN` | Check `fluid` container health and `FLUID_IDENTITY` / `FLUID_DEPLOY_TOKEN` provisioning; NEVER put blanking `${VAR:-}` overrides in `compose.yaml` `environment:` over `env_file`. |
| `HTTP 404` via peer Traefik | `/etc/traefik/dynamic/mesh-fallback.yml` stale or missing `FLUID_DOMAIN` propagation | Check `mesh-fallback.yml` for `FLUID_DOMAIN` propagation and single-file bind mount inode refresh on Traefik restart. |
| `HTTP 530` / `NXDOMAIN` off-Tailscale | Missing Cloudflare Tunnel proxied CNAME or missing Tunnel Ingress hostname rule | Reconcile DNS CNAME (`proxied: true`) and Tunnel Ingress hostname rule; re-run the live 6-scenario matrix. |
| `HTTP 302` off-Tailscale on Zero Trust apps | Expected Cloudflare Access login redirect | Expected behavior; `[200, 302]` is the accepted verify status, no change required. |
| `git fetch gitlab.com:443 timeout` | Transient runner network flake | Retry the job cleanly; do not alter pipeline definitions to work around it. |

### Absolute prohibitions (NEVER)

- NEVER run manual `docker compose up` for a CI-managed app.
- NEVER bypass CI/CD or pre-commit `make check` (`--no-verify`, skipped stages,
  ad-hoc host edits).
- NEVER hardcode campus/LAN IPs or personal domains in `~k/fluid`.
- NEVER put blanking `${VAR:-}` in `compose.yaml` `environment:` over `env_file`.
- NEVER leave a failing pipeline uninvestigated.

### Mandatory tests (even if redundant)

- `make check` (offline invariants + YAML validation of
  `assets/ci-templates/docker-compose.yml` + unit tests) before **every**
  commit in `~k/fluid`.
- `tests/test_network_matrix.py --live` (full 6-scenario matrix) after **every**
  infra or routing change, and automatically in the centralized CI `verify`
  stage on the default branch.
