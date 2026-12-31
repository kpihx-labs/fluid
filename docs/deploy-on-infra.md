# Deploy Fluid on a carrier infra (canonical playbook)

**Single source of truth for bringing up any Fluid carrier infra from zero.**
Host addenda (OS packages + identity gates): [`deploy-pve-debian.md`](deploy-pve-debian.md).
Failover doctrine: [`multi-node-failover.md`](multi-node-failover.md).

- **Repo**: `$HOME/Labs/KpihX-Labs/fluid` (autonomous git repo; `fluid-board/` is a decoupled submodule).
- **CLI**: `fluid` (100% Python, installed via `make install` / `uv tool install --force --reinstall .`).
- **Control Plane**: Unified `fluid.ops` registry (`CLI ⇄ /api/v1 ⇄ fluid-board UI`).
- **Config (non-secret)**: `assets/infras.json`, `assets/fluid.jsonc`, `assets/stacks.jsonc`, `~/.config/fluid/external-stacks.jsonc`.
- **Secrets (XDG, gitignored)**: `~/.config/fluid/.env` (fleet) and `assets/compose/<stack>/.env` (per-stack).
- **Priority order**: `stacks.jsonc` → `order` (always **`fluid`** first).

---

## 0. Prerequisites & Network/Boot Readiness

A carrier node must have Tailscale up, working DNS, and clean boot ordering before Docker starts.

```bash
hostname -s
tailscale status
tailscale status --json | python3 -c 'import json,sys; s=json.load(sys.stdin)["Self"]; print(s.get("DNSName"), s.get("TailscaleIPs"))'
df -h /
```

Checklist:
- [ ] Tailscale running (`tailscale ip -4` returns this node's `100.x` IP; MagicDNS enabled).
- [ ] Node declared in `assets/infras.json` (key, MagicDNS, `tailscale_ips`).
- [ ] Port **7676** reachable over Tailscale (Fluid P2P API `/api/v1`).
- [ ] Host DNS is agnostic and persistent across reboots:
  - On VMs behind Proxmox (`node-a`): host DNS points to the `kpihx-pve` `dnsmasq` relay (`10.10.10.1`), `cloud-init` network override is disabled (`/etc/cloud/cloud-init.disabled`), and Docker waits for network/DNS (`wait-network-dns.conf` systemd drop-in).
  - On workstations (`node-b`): `systemd-resolved` + Tailscale MagicDNS active.
- [ ] Enough free disk (≥40 GB recommended if carrying stateful stacks).

---

## 1. Clone Fluid & Install CLI

```bash
mkdir -p "$HOME/Labs/KpihX-Labs"
cd "$HOME/Labs/KpihX-Labs"
git clone git@gitlab.com:kpihx-labs/fluid.git
cd fluid
git remote add github git@github.com:kpihx-labs/fluid.git 2>/dev/null || true
make check
make install
fluid --version
fluid ready
```

---

## 2. Fleet Secrets (`~/.config/fluid/.env`)

General fleet secrets live **only** in `~/.config/fluid/.env` (mode `600`, never inside git or `fluid.jsonc`).

```bash
mkdir -p "$HOME/.config/fluid"
cp "$HOME/Labs/KpihX-Labs/fluid/.env.example" "$HOME/.config/fluid/.env"
chmod 600 "$HOME/.config/fluid/.env"
```

| Variable | Role |
|---|---|
| `FLUID_DEPLOY_TOKEN` | Shared fleet secret (`X-Fluid-Token`) for all P2P `/api/v1` mutations. **Same non-empty value on every carrier.** |
| `FLUID_VAULT_PASSPHRASE` | Symmetric GPG passphrase for encrypted backups (`fluid backup`). |
| `TELEGRAM_FLUID_TOKEN` | Centralized Telegram bot token for Fluid alerts (`fluid notify test`, job failures, `zombie_guard` stops). |
| `TELEGRAM_CHAT_ID` | Target Telegram chat ID for Fluid notifications. |

---

## 3. Install Docker & Create `proxy` Network

```bash
if ! command -v docker >/dev/null; then
  sudo apt-get update
  sudo apt-get install -y docker.io docker-compose-plugin
fi
sudo usermod -aG docker "$USER"
# re-login or: newgrp docker
docker version
docker compose version
docker network create proxy 2>/dev/null || true
```

Also ensure backup/sync tools are installed (`gpg`, `sqlite3`, `rclone`, `uv`).

---

## 4. Per-Stack `.env` Files

Copy each `.env.example` to `.env` (`chmod 600`) for the stacks this carrier will run:

```bash
F="$HOME/Labs/KpihX-Labs/fluid/assets/compose"
for s in traefik cloudflared postgres mongo nextcloud n8n; do
  if [[ -f "$F/$s/.env.example" && ! -f "$F/$s/.env" ]]; then
    cp "$F/$s/.env.example" "$F/$s/.env"
    chmod 600 "$F/$s/.env"
    echo "EDIT $F/$s/.env"
  fi
done
```

| Stack | Keys to fill |
|---|---|
| `traefik` | `CLOUDFLARE_DNS_API_TOKEN` (Zone Read + DNS Edit), `TRAEFIK_BASICAUTH_USERS` (`htpasswd -nB`, `$` doubled as `$$`), `ACME_EMAIL` |
| `cloudflared` | `CF_TUNNEL_TOKEN` (shared Zero Trust tunnel `fluid` connector token) |
| `adguard` | Converge `conf/AdGuardHome.yaml` via `assets/compose/adguard/sync-adguard-config.py` (`AdGuardHome.yaml.template`: `'[/ts.net/]100.100.100.100'` + DoH + fallback; **15 explicit** self-hosted Fluid rewrites + `*.homelab`, **no** `*.kpihx-labs.com` wildcard) |
| `vaultwarden` | No `.env` required (`DOMAIN`/`SIGNUPS_ALLOWED` in `compose.yaml`) |
| `postgres` | `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB=fluid` (TLS enabled; apps use their own DBs: `kpihx_labs`, `stockline`, `n8n`, `nextcloud`) |
| `mongo` | `MONGO_INITDB_ROOT_USERNAME`, `MONGO_INITDB_ROOT_PASSWORD` (TLS + CA) |
| `nextcloud` | `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB=nextcloud` (also used by `nextcloud-sftp` sidecar on `:2224`, or set `NEXTCLOUD_SFTP_PASSWORD`) |
| `n8n` | Postgres creds, `N8N_HOST`, `N8N_EDITOR_BASE_URL`, `WEBHOOK_URL`, `N8N_ENCRYPTION_KEY` |

Never commit any `.env` file.

---

## 5. Bring Up Fluid & Core Stacks (Priority Order)

Always place **`fluid` first** (P2P API on `:7676` + Unix socket `/run/fluid/api.sock` + systemd user timers + Syncthing):

```bash
fluid ready
fluid setup              # installs systemd --user timers + Syncthing
fluid place fluid        # builds/starts fluid-api:local (:7676 + /api/v1)
fluid status peers
```

Then place the **replicated edge stacks** (safe on every carrier; `TAILNET_IP` is injected dynamically by Fluid):

```bash
fluid place traefik      # :80, :443, :8080, TCP :2223 (SFTP) on $TAILNET_IP
fluid place cloudflared  # multi-connector tunnel 'fluid' -> https://traefik:443
fluid place adguard      # local DNS :53 on $TAILNET_IP + admin :3000
```

#### AdGuard split-DNS convergence (2026-12-31, mandatory after `fluid place adguard`)

`conf/AdGuardHome.yaml` is root:0600 and holds bcrypt admin `users:` / filters — never
replace it with a bare template. Converge only `upstream_dns`, `bootstrap_dns` and
`rewrites` from the versioned `AdGuardHome.yaml.template`:

```bash
cd ~/Labs/KpihX-Labs/fluid/assets/compose/adguard
python3 sync-adguard-config.py --container adguard --restart   # live carrier (backup .bak-sync)
python3 sync-adguard-config.py --container adguard --check      # read-only drift gate
# Host-file mode when running as root:
python3 sync-adguard-config.py --file conf/AdGuardHome.yaml --target 100.64.0.1
```

`--target` defaults to the primary carrier IP from `assets/infras.json` (override with
`ADGUARD_REWRITE_TARGET` / `TAILNET_IP`); `--fallback-dns` defaults to the deploy-time
hosting-network upstream already present in the live config (`ADGUARD_FALLBACK_DNS`
overrides). The script fails closed if a `*.kpihx-labs.com` wildcard rewrite or a bare
`100.100.100.100` upstream reappears. See `docs/insights.md` for the full split-DNS map.

Then place **single-writer / stateful stacks** (only on the intended active holder; `--soft` skips if another peer already holds the lease):

```bash
fluid place --soft vaultwarden
fluid place --soft postgres
fluid place --soft mongo
fluid place --soft nextcloud    # includes nextcloud-sftp (:2224 -> Traefik TCP :2223)
fluid place --soft n8n
fluid place --soft portainer
fluid place --soft watchtower
fluid status
```

> **Zombie Guard & Auto-Adopt**: When `sync.auto_adopt=true` in `fluid.jsonc`, `fluid watch` never stops a healthy local stack whose lease is absent (`holder=None`, e.g. after a daemon restart) — it adopts it. It only stops a local stack when **another peer** holds the lease, sending a Telegram alert via `fluid.core.notify`.

---

## 6. External CI Stacks & GitLab Runner

### Policy — One Group Runner per Infra
Each carrier that runs GitLab CI deploys gets **one group runner** on `gitlab.com/groups/kpihx-labs/-/runners` with description and tag equal to its `assets/infras.json` key (e.g. `node-a`, `node-b`).

```bash
curl -L https://packages.gitlab.com/install/repositories/runner/gitlab-runner/script.deb.sh | sudo bash
sudo apt-get install -y gitlab-runner
sudo gitlab-runner register --non-interactive \
  --url https://gitlab.com \
  --token 'glrt-…' \
  --executor docker \
  --docker-image docker:24 \
  --description 'node-b'
sudo gitlab-runner verify
```

### Shared CI Template
External app repos (`fluid-board`, `kpihx-labs`, `stock-api`, `sapient-ai`, `cursor-go-proxy`) include:

```yaml
include:
  - project: 'kpihx-labs/fluid'
    file: '/assets/ci-templates/docker-compose.yml'

variables:
  FLUID_CARRIERS: "node-a,node-b"
  CI_RUNNER_TAG: "node-a"
  FLUID_STACK: "fluid-board"
  FLUID_PLACEMENT: "replicated"
  COMPOSE_PROJECT: "fluid-board"
  COMPOSE_FILE: "docker-compose.yml"
```

### `fluid-board` Control Plane CI/CD Variables
Before deploying `fluid-board`, set these project CI/CD variables on `kpihx-labs/fluid-board`:
- `FLUID_BOARD_ADMIN_USER` (e.g. `kpihx`)
- `FLUID_BOARD_ADMIN_PASSWORD` (masked)
- `FLUID_BOARD_SESSION_SECRET` (64-char random hex, masked)
- `FLUID_DEPLOY_TOKEN` is automatically inherited from `~/.config/fluid/.env` on the carrier host during the `deploy` job (`umask 077`).

---

## 7. Timers, Syncthing Replication & Backups

`fluid setup` is the sole installer for systemd `--user` timers and Syncthing (`fluid-syncthing`):

| Timer | Command | Role |
|---|---|---|
| `fluid-watch.timer` | `fluid watch` | Self-heals elapsed `fluid-*.timer` (`reset-failed` + `restart`, generic/bounded; `Restart=on-failure` / `RestartSec=5s` on `assets/systemd/fluid-*.service`, no `Persistent=true` on monotonic `OnUnitInactiveSec` timers), prunes stale snapshot `*.partial` (`2 * snapshot.interval_sec`), zombie sweep twice/cycle (respecting `auto_adopt`), edge replica heal (`traefik`, `cloudflared`, `adguard`), orphan adoption |
| `fluid-continuous.timer` | `fluid continuous apply` | Syncthing continuous replication (`nextcloud` under `~/.local/share/fluid/data/nextcloud`); idempotently ensures `.stfolder` markers in every `data_path` + generates/persists a non-empty Syncthing GUI `apikey`; `continuous/<stack>.json` and `fluid continuous status` computed from `/rest/db/status?folder=fluid-<stack>` (`state`, `error`, `global_bytes`, `local_bytes`, `need_bytes`, `healthy`, `status=OK\|DEGRADED\|ERROR\|UNKNOWN`, real `completion_pct`, exit 1 on unhealthy — no false 100%) |
| `fluid-snapshot@<stack>.timer` | `fluid snapshot <stack>` | Periodic HTTP tar.zst volume snapshot push (Bearer auth, optional Restic) to K successors (`vaultwarden`, `postgres`, `mongo`, `n8n`); keep 2; SQLite DB-bearing volume resolved generically from the live DB path (`sqlite_live_path`/`sqlite_db`) via `docker inspect` tolerating extra volumes; `*.partial` cleaned in `try/finally` + stale `*.partial` pruned by `watch` |
| `fluid-backup.timer` | `fluid backup all` | GPG-encrypted backups + optional `rclone` upload (`gdrive-x:Backups/PVE/Fluid`); `backup.keep=2`, 2-copy retention cap per backup across local + colocated `.Trash-*`/`.rclone-trash`/configured `backup_dir` + remote live/trashed with direct `--drive-use-trash=false` deletion, never emptying general user trash; frequencies unchanged (watch 15 s, snapshot 300 s, continuous 30 s / timer 3600 s, backup 86400 s); `fluid backup all` enforces this union-wide 2-copy cap across all backup destinations + colocated mount trash, including on non-holder hosts with zero new local backups |

Verification:
```bash
fluid setup status
systemctl --user list-timers 'fluid-*'
fluid continuous status
fluid notify test "Carrier online"
```

---

## 8. Go-Live Checklist & Live URLs

1. `fluid status` → API UP, peers reachable, leases clean.
2. `curl -s http://127.0.0.1:7676/api/v1/ops` → 20 operations registered.
3. Cloudflare Zero Trust → tunnel **`fluid`** connector Healthy.
4. `https://fluid.kpihx-labs.com/health` → `HTTP 200` (`auth_configured: true`).
5. `fluid backup all` once after initial data restore.
6. Cold reboot test → verify `systemd-resolved`, Tailscale, Docker and all containers recover automatically with zero manual commands.

| Service | URL |
|---|---|
| Portal | https://kpihx-labs.com |
| Fluid Board (Control Plane) | https://fluid.kpihx-labs.com |
| Vaultwarden | https://vault.kpihx-labs.com |
| AdGuard DNS | https://dns.kpihx-labs.com |
| Adminer (PostgreSQL) | https://adminer.kpihx-labs.com |
| Mongo Express | https://mongo.kpihx-labs.com |
| Nextcloud (Web + SFTP `:2223`) | https://cloud.kpihx-labs.com |
| n8n | https://n8n.kpihx-labs.com |
| n8n Webhooks | https://ops-hooks.kpihx-labs.com |
| Stockline API | https://stock-api.kpihx-labs.com |
| Sapient AI UI / API | https://sapient-ai.kpihx-labs.com · https://sapient-api.kpihx-labs.com |
| Cursor Go Proxy | https://cursor-go.kpihx-labs.com |
| Portainer | https://portainer.kpihx-labs.com |
| Proxmox VE | https://proxmox.kpihx-labs.com |
| Traefik Dashboard | https://traefik.kpihx-labs.com |
