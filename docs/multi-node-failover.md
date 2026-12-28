# Fluid multi-device — P2P sync (K-successor window)

## Model

Every peer runs its own **`fluid`** HTTP API (Tailscale). No central board.
Stack name is **`fluid`**. Human UI at `fluid.kpihx-labs.com` is **on by default**
(`assets/fluid.jsonc` → `ui.enabled`).

Source of truth:

| File | Role |
|------|------|
| `assets/stacks.jsonc` | `order`, per-stack `carriers`, `placement`, `replication`, `backup` bool |
| `assets/infras.json` | Tailscale MagicDNS / IPs per infra |
| `assets/fluid.jsonc` | timings, **`sync.successor_window_k`**, snapshot + continuous + backup schedule (no secrets) |
| `assets/.env` | secrets only — see `AGENTS.md` / `docs/deploy-on-infra.md` (not repeated here) |

Underlay = **Tailscale**. Cloudflare = public edge only.

## Placement

- `placement: single-writer` — one holder (postgres, vaultwarden, n8n, …)
- `placement: replicated` — parallel members (**traefik**, **cloudflared**, gitlab-runner, fluid, watchtower)

`carriers` list order = P2P chain (upstream preference).

## Public edge (Traefik + cloudflared) — GRAVÉ

Path (verified live Cloudflare tunnel `kpihx-labs`, API GET configurations +
`k-cloudflare` → `references/tunnel-ingress-traefik.md`):

**browser → Cloudflare Tunnel → `cloudflared` (réseau Docker `proxy`) → `https://traefik:443` (`noTLSVerify: true`) → routers Traefik → apps.**

**SOT:** `https://traefik:443` + `noTLSVerify`. An older Fluid note saying `HTTP → traefik:80` was a **historical error** (contradicted live ingress) — corrected; do not reintroduce it.

| Stack | Placement | Carriers | Role |
|-------|-----------|----------|------|
| `traefik` | **replicated** | `node-a`, `node-b`, `node-c` | Reverse proxy per carrier; stack health TCP **443** |
| `cloudflared` | **replicated** | same + Termux OK on android | Same `CF_TUNNEL_TOKEN`; Cloudflare multi-connector |

Rules:

1. A connector is useful **only** if Traefik answers on the **same** Docker `proxy` as that connector (origin `https://traefik:443`).
2. Zombie sweep **never** stops replicated Traefik/cloudflared.
3. `fluid watch` runs **`fluid_ensure_edge_replicas`**: compose up Traefik/cloudflared if down locally (no HITL). It also self-heals wedged `fluid-*.service` units (`ActiveState=failed` with `Result=start-limit-hit` or repeated restarts / timer-owned failure → `reset-failed`) and elapsed `fluid-*.timer` units (`reset-failed` + `restart`, generic and bounded; no `Persistent=true` on monotonic `OnUnitInactiveSec` timers) while `assets/systemd/fluid-*.service` carry `Restart=on-failure` / `RestartSec=5s`, and prunes stale snapshot `*.partial` dirs older than `2 * snapshot.interval_sec` (snapshot failures clean their own `.partial` in `try/finally`).
4. `place` for `placement=replicated` = compose up only (no fencing).
5. When one Traefik replica dies, Cloudflare fails over to another healthy connector with local Traefik.
6. Compose Traefik keeps historical `command:` / `wildcard-certs` / HTTPS redirect / ACME resolvers — **additive** healthcheck only; never purge unknown lines (see AGENTS « Never delete config lines »).

## K-successor window

`sync.successor_window_k` (default **1**, env `FLUID_SUCCESSOR_WINDOW_K`) is how many
peers **after** the holder receive heartbeats and may take over.

| K | Heartbeat targets | Who may relay on silence |
|---|-------------------|--------------------------|
| 1 | next carrier only | successor #1 only (classic) |
| 2 | next two carriers | #1 if alive; else #2 |
| 3 | next three | first living peer in the window |

Rules:

1. Holder **pushes** `POST /signal` every `heartbeat_sec` to **all K** successors
   (`recipients` list on the payload; optional `fanout: true` on local API).
2. **TTL** `ttl_sec`: if the window stops receiving fresh signals, peers probe.
3. **Closest living successor wins** — a farther peer waits while a closer one in
   the window is alive (`closer_successor_alive`).
4. Each take-over **bumps epoch** (fencing). Server persists `max_epoch[stack]`
   (never decreases). Client probes mesh + `GET /leases/{stack}` then
   `POST /hold` with **`epoch > max_epoch`** (normally `max+1`). Stale self
   heartbeat/hold → soft-reject + grace step-down; foreign stale hold → **409**.
   `place --force` soft-quorum refuses another `source=local` unless
   `FLUID_FORCE_UNSAFE=1`. Pull probes **all** carriers.
5. Peers **outside** the holder’s K window never auto-take (use `place` / `place --force`).

### Auto-adopt (opt-in)

`sync.auto_adopt` default **`false`**. When **`true`** (and `auto_enabled`):
`fluid watch` runs `watch-successor`; on `"action":"take"` the local peer
(the first eligible living carrier in the K-window decision) calls `fluid_place --soft`
with epoch++. Keep **false** until fencing + token are trusted in the fleet.

### API auth (doctrine)

Mutations (`/hold`, `/release`, `/signal`, `/sync`, `/reload`, `/deploy`) use
`FLUID_DEPLOY_TOKEN` → header `X-Fluid-Token`. Set → enforce (wrong/missing = **401**).
Unset/empty → auth disabled (unsecured + warning). Secrets setup is **not** documented
here — see `docs/deploy-on-infra.md` §0b.

Example carriers `[pve-debian, ubuntu, android]` with **K=2**:

- Holder = pve-debian → signals ubuntu **and** android.
- Kill pve-debian only → ubuntu takes; android waits.
- Kill pve-debian **and** ubuntu → android takes.

## Replication (per stack)

Absent `replication` ⇒ **`snapshot`**, interval **300s**, keep **2** (`backup.keep = 2` too everywhere). A **2-copy retention cap per backup, per destination** applies independently to each declared local dir or rclone destination, including its colocated mount trash (`.Trash-*` / `.rclone-trash` / configured `backup_dir`) and remote live/trashed copies, using direct permanent deletion (`Path.unlink` + `.trashinfo`, `rclone deletefile ... --drive-use-trash=false [--drive-trashed-only]`, `rclone delete --drive-trashed-only --drive-use-trash=false --include "<backup_prefix>/**"`); general user trash is never emptied. All frequencies unchanged (`watch` 15 s, `snapshot` 300 s, `continuous` 30 s / timer 3600 s, `backup` 86400 s).
`fluid backup all` enforces a **per-destination 2-copy cap** (no global-union budget) on every destination declared in `backup.destinations`, plus permanent purge of matching copies in each destination's colocated trash and remote trash; the 2 newest valid archives are unified across destinations on both pre-pass and post-archive, including on non-holder hosts with zero new local backups.

```jsonc
"replication": {
  "mode": "snapshot",   // | "native" | "continuous"
  "interval_sec": 300,
  "keep": 2
}
```

| mode | Meaning |
|------|---------|
| `snapshot` | Holder timer runs `fluid snapshot <stack>` → streams tar.zst over authenticated HTTP (`POST /api/v1/snapshot/upload`) to K successors; rotate keep 2 (2-copy retention cap per backup across local + colocated mount trash + remote live/trashed with direct `--drive-use-trash=false` deletion, never empty general trash) and commit to Restic when available; SQLite snapshots resolve the DB-bearing Docker volume generically from the live DB path (`sqlite_live_path`/`sqlite_db`) via `docker inspect`, tolerating extra volumes; `.partial` staging dir cleaned in `try/finally` on failure and stale `*.partial` pruned by `fluid watch` (`2 * snapshot.interval_sec`) |
| `native` | Service-owned HA (Postgres streaming, Vault raft, …) — Fluid does not push snapshots |
| `continuous` | Syncthing: holder **sendonly**, K successors **receiveonly**, on `data_path`; default resync **30s**; `continuous apply` idempotently ensures `.stfolder` markers in every `data_path` and generates/persists a non-empty Syncthing GUI `apikey`, then `continuous/<stack>.json` + `fluid continuous status` reflect `/rest/db/status?folder=fluid-<stack>` (`state`, `error`, `global_bytes`, `local_bytes`, `need_bytes`, `healthy`, `status=OK|DEGRADED|ERROR|UNKNOWN`, real `completion_pct`, exit 1 on unhealthy — no false 100%) |

The live SQLite helper archive timeout is configurable via `snapshot.sqlite_timeout_sec` in `fluid.jsonc` (validated `int > 0`); both `subprocess.run` and the helper's internal deadline derive from it. Tar volume/dir snapshots (`_tar_volume`, `_tar_dir`) capture tar/compressor/helper stderr and verify the produced archive (full decompression + tar listing) before failing: a benign `tar` exit 1 (`file changed as we read it` on live files) with a verified archive logs `snapshot volume tar warning ... — archive verified OK` and continues, while a genuine failure logs `snapshot volume tar failed ... rc_tar rc_comp err`, removes the corrupt archive and fails the snapshot; the helper container name carries a short UUID suffix and its image is overridable via `FLUID_TAR_HELPER_IMAGE`.

### Continuous mode (Syncthing)

Still **single-writer** for the app process. Failover stays P2P (heartbeat / epoch).
Only the **declared data path** is mirrored continuously so a successor can start warm.

```jsonc
"replication": {
  "mode": "continuous",
  "data_path": "$HOME/.local/share/fluid/data/nextcloud",
  "data_volume": "fluid-nextcloud_nextcloud_data",  // optional docker volume fallback
  "interval_sec": 30
}
```

- Live example: **`nextcloud`** in `stacks.jsonc`.
- Generic template (commented in `stacks.jsonc` header): a `files` stack with only
  `data_path` + `interval_sec`.
- Good fits: Nextcloud data, Gitea/GitLab repos, n8n file assets, MinIO datadir.
- Prefer **native** (+ optional snapshot backup) for Postgres / Vaultwarden DB.

CLI / systemd:

```bash
fluid continuous apply
fluid continuous status nextcloud
fluid setup       # sole installer: fluid-watch / continuous / snapshot@ / backup + Syncthing
# assets/systemd/fluid-continuous.timer  (resync_interval_sec)
# assets/systemd/fluid-watch.timer       (sync.watch_sec → fluid watch)
```

`src/fluid/replication/continuous.py` + `src/fluid/ops/syncthing.py`:

1. Scan stacks with `mode=continuous`.
2. Idempotently ensure `.stfolder` markers in every `data_path` (direct host write → declared container → generic helper container running as the directory's uid/gid via `FLUID_MARKER_HELPER_IMAGE`) and generate/persist a non-empty Syncthing GUI `apikey`. A marker alone is not enough: `fluid setup` / `ensure-syncthing.py` derives the Docker daemon's `PUID` from the declared `data_path` owner (all local paths must share one UID; conflicting owners fail closed), keeps `PGID` = host group with `UMASK=0002`, repairs only the Fluid-owned Syncthing home (and `data_path` root mode if needed) through a minimal helper container, and realigns an already-running daemon whose UID differs. `fluid continuous apply` fails closed on identity mismatch instead of reporting success on a stalled folder. Syncthing re-secures its `config/` directory to `0700` on startup (Fluid never chmod's it): all host-side `config.xml` writes (`continuous apply`, `ensure_apikey`) stage the XML outside `config/` and copy it in as root through the generic helper container (`--label fluid.helper=true`, daemon UID derived from the config directory owner, host GID), preserving the existing `apikey` and failing closed if the helper cannot write.
   `continuous apply` also derives the daemon uid/gid generically from `desired_syncthing_identity()`, scans each local `data_path` read-only (bounded) and regenerates a delimited `# >>> fluid-generated: unwritable paths` … `# <<< fluid-generated` block in `.stignore` for entries the daemon provably cannot chmod/write (merged idempotently with user patterns and declarative `replication.ignore` / `continuous.ignore`, written via the generic root helper on EACCES with a config-driven `continuous.helper_timeout_sec`, then rescan via `POST /rest/db/scan?folder=<folder_id>`), so genuine pull errors still surface in `folder_health`.
3. Render/update one Syncthing `config.xml` (shared home).
4. Share each folder with the current holder’s **K window** (add/remove peers automatically).
5. Probe `/rest/db/status?folder=fluid-<stack>` (`state`, `error`, `pullErrors`, `watchError`, `invalid`, `global_bytes`, `local_bytes`, `need_bytes`, `healthy`, `status=OK|DEGRADED|ERROR|UNKNOWN`, real `completion_pct`, exit 1 on unhealthy — no false 100%); pull/watch errors are reported explicitly as `ERROR` even when `state=idle` and `error=""`; write status JSON → `continuous/<stack>.json` / API `GET /continuous/{stack}` (latency / real DB completion per successor).

**Choice locked:** one Syncthing instance per peer (not per stack); folder types flip on
failover when the new holder re-runs `continuous apply`.

## Protocol (summary)

1. **Pull** before `compose up` (`fluid_place --soft`): query upstream; skip if held.
2. **Push** heartbeat to **K successors**.
3. **Watch** (`watch-successor` / `fluid watch`): decide relay via window logic.
4. **Manual** always available (`place`, `place --force`, `auto off`, …).

Hot reload: API polls mtime; on change signals `__config__` to the fluid stack’s K window.

## Manual control

| Command | Effect |
|---------|--------|
| `place <stack> [--from]` | Remote step-down → local place |
| `place --force` / `up` | Bypass upstream pull |
| `place adopt <stack>` | Confirm orphan in K-window then place --force --yes |
| `snapshot <stack>` | Push volumes to K successors (snapshot mode) |
| `continuous apply\|status` | Syncthing reconcile / latency view |
| `reload` | Config reload + notify K successors |
| `deploy [stacks]` | git + `POST /deploy` (auto guard) — procedure in `docs/deploy-on-infra.md` |

Failover CLI smoke (not a deploy playbook):

```bash
fluid where postgres
fluid continuous status nextcloud
fluid snapshot vaultwarden
fluid place postgres
```

## Out of scope

- Swarm / etcd / Redis bus
- Auto data restore beyond snapshot/continuous presence (still verify before orphan start)
