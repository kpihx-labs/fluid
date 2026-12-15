# Deploy Fluid on a carrier infra (canonical playbook)

**Single source of truth for deploy steps.** Clean **from-zero** on any infra that
will be a Fluid carrier. Host addenda (tools + identity gates only):
[`deploy-pve-debian.md`](deploy-pve-debian.md). Failover doctrine:
[`multi-node-failover.md`](multi-node-failover.md).

Carriers: only what each stack lists in `stacks.jsonc` (`carriers`). List order = P2P upstream chain.  
Discovery: `assets/infras.json`. Timings + backup schedule: `assets/fluid.jsonc` (no secrets).  
Skill: `$HOME/.agents/skills/fluid` · CLI: `scripts/cli/fluid.sh` (`--help`, `help <cmd>`, `<cmd> -h`)  
Priority: `stacks.jsonc` → `order` (first = **`fluid`** P2P API + UI).

---

## First-time setup (any infra) — summary

1. Clone / update the skill under `$HOME/.agents` (submodule `skills/fluid`).
2. Edit `assets/infras.json` (this host’s MagicDNS / Tailscale IPs) and `assets/fluid.jsonc` if needed.
3. Copy `assets/.env.example` → `assets/.env`; set secrets (or leave deploy token empty = unsecured).
4. Install Docker + compose; `docker network create proxy`.
5. Fill each stack `assets/compose/<stack>/.env` from its `.env.example`.
6. `fluid.sh ready` then `fluid.sh place` stacks in `order` — images come from **`docker compose pull`** / registry (or local `build:` when declared). No manual image export/import.

---

## 0. Verify before install (Tailscale detectability)

A node is deployable only if peers can reach its Fluid API over Tailscale.

```bash
hostname -s
tailscale status
tailscale status --json | python3 -c 'import json,sys; s=json.load(sys.stdin)["Self"]; print(s.get("DNSName"), s.get("TailscaleIPs"))'
test -d "$HOME/.agents/skills/fluid" || {
  cd "$HOME/.agents" && git pull && git submodule update --init skills/fluid
}
bash "$HOME/.agents/skills/fluid/scripts/cli/fluid.sh" ready
bash "$HOME/.agents/skills/fluid/scripts/cli/fluid.sh" status
df -h /
```

Checklist:

- [ ] Tailscale up; MagicDNS resolves this host
- [ ] This infra exists in `assets/infras.json` (name + MagicDNS + IPs match `tailscale status`)
- [ ] Port **7676** will be published (Fluid API) — open on Tailscale / no host firewall block
- [ ] Skill submodule present @ expected tip
- [ ] Enough disk (≥40G free recommended before data restore)
- [ ] Host tools ready (see carrier addendum, e.g. `deploy-pve-debian.md` prerequisites)
- [ ] `assets/.env` created (next section)

---

## 0b. Secrets (`assets/.env`)

General secrets live **only** in `assets/.env` (never `fluid.jsonc`, never `.vault_secret`).

```bash
F="$HOME/.agents/skills/fluid"
test -f "$F/assets/.env" || cp "$F/assets/.env.example" "$F/assets/.env"
chmod 600 "$F/assets/.env"
```

| Variable | Behavior |
|----------|----------|
| `FLUID_DEPLOY_TOKEN` | Shared fleet secret for `X-Fluid-Token` on mutations. **Optional:** if absent/empty → mutation auth **disabled**, comms **unsecured by design**, warning at API start / deploy. Same non-empty value on every carrier when used. |
| `FLUID_VAULT_PASSPHRASE` | GPG symmetric passphrase for backups. Leave empty to be **prompted interactively** on first `fluid.sh deploy` (`fluid_ensure_secrets`); or set now. |

```bash
bash "$F/scripts/cli/fluid.sh" deploy
# → ensures .env exists; prompts vault passphrase if empty; git push + POST /deploy
```

Stack-specific secrets remain under `assets/compose/<stack>/.env` (from each `.env.example`).

---

## 1. Install Docker (if absent)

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

Also install backup tools if missing (`gpg`, `sqlite3`, `rclone`) — roles listed in the host addendum prerequisites.

---

## 2. Images — registry pull (normal bring-up)

Stacks use images declared in `assets/compose/<stack>/compose.yaml`. On first
`fluid.sh place --soft <stack>` (or equivalent `docker compose pull` + `up`), Docker
pulls from the configured registries. Local `build:` contexts rebuild on the
carrier when an image is not published yet — that is still **on this infra**,
not an import from another host.

```bash
# Optional explicit pull before place (example: fluid API stack)
cd "$HOME/.agents/skills/fluid/assets/compose/fluid"
docker compose pull
# Prefer: fluid.sh place --soft <stack>  (compose up pulls/builds as needed)
```

---

## 3. Fill `.env` for every stack that has `.env.example`

```bash
F="$HOME/.agents/skills/fluid/assets/compose"
for s in traefik cloudflared postgres nextcloud n8n portal assets stock-api sapient sentinel; do
  if [[ -f "$F/$s/.env.example" && ! -f "$F/$s/.env" ]]; then
    cp "$F/$s/.env.example" "$F/$s/.env"
    echo "EDIT $F/$s/.env"
  fi
done
```

| Stack | Keys to fill |
|-------|----------------|
| traefik | `CF_DNS_API_TOKEN`, `TRAEFIK_BASICAUTH_USERS`, `ACME_EMAIL` |
| cloudflared | `CF_TUNNEL_TOKEN` |
| vaultwarden | **no `.env`** — non-secret `DOMAIN`/`SIGNUPS_ALLOWED` are inlined in `compose.yaml` |
| postgres | `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB=fluid` (also creates `stock_ai` via initdb) |
| nextcloud | same PG user/pass, `POSTGRES_DB=nextcloud` |
| n8n | PG creds, `N8N_HOST=n8n.kpihx-labs.com`, `N8N_EDITOR_BASE_URL=https://n8n.kpihx-labs.com`, `WEBHOOK_URL=https://ops-hooks.kpihx-labs.com`, `N8N_ENCRYPTION_KEY` |
| stock-api | same PG user/pass as postgres, `POSTGRES_DB=stock_ai` — **no** separate `stock-postgres` |
| sapient | `SAPIENT_*`, `JWT_SECRET`, `MONGODB_*`, optional Google/NVIDIA — see `compose/sapient/.env.example` |
| portal / sentinel | app secrets + image tags from vault / CI |

Never commit `.env`.

---

## 4. Data restore (optional, before public exposure)

If migrating existing data onto this carrier, restore volumes/dumps **on this
host** before cutover (PG dump/restore, volume tar, bind copies). PG major
upgrades: **always dump/restore**, never copy the data directory.

```bash
# Examples — adapt paths/creds to this infra
docker volume create vaultwarden_data
gunzip -c pg_dumpall.sql.gz | docker exec -i postgres psql -U fluid
# AdGuard: place conf/ + work/ under assets/compose/adguard/
# Traefik: place acme.json under assets/compose/traefik/letsencrypt/ (chmod 600)
```

---

## 5. Carry stacks (priority order)

Always place **`fluid` first** (P2P API on :7676 + UI `fluid.kpihx-labs.com`).  
`single-writer` stacks pull upstream peers before `compose up` (skip if held elsewhere).

```bash
F="$HOME/.agents/skills/fluid/scripts/cli/fluid.sh"
$F ready
$F place fluid              # API :7676 + UI + fluid setup (timers + Syncthing)
$F peers
$F place --soft traefik
$F place --soft cloudflared        # replicated — OK parallel
$F place --soft adguard
$F place --soft vaultwarden
$F place --soft postgres
$F place --soft nextcloud
$F place --soft n8n
$F place --soft kpihx-labs         # compose dir: portal/
$F place --soft kpihx-labs-assets  # compose dir: assets/
$F place --soft stock-api            # after postgres; DB=stock_ai on shared PG
$F place --soft sapient              # mongo+api+wa+frontend (carriers: pve-debian + ubuntu)
$F place --soft sentinel
$F place --soft portainer
$F place --soft gitlab-runner      # replicated — then register (see §6)
$F place --soft watchtower
$F status
```

---

## 6. Integrate gitlab-runner

### Policy — one runner per infra (replace `legacy-shared-runner`)

GitLab routes a job to the carrier whose runner **tag** matches the job `tags:` / `$CI_RUNNER_TAG`. Fluid `place` / leases remain the control plane for **which** stack runs where after deploy.

Use **exactly one group runner per infra**, with **name and tags equal to that infra’s identity** (the `assets/infras.json` key, e.g. `node-a`, or a short host label you keep consistent such as `pve-debian`). Never invent a shared pool tag.

The historical group runner tagged **`legacy-shared-runner`** is obsolete for Fluid CI: it must be **replaced**. Stop registering new hosts against it, unregister/remove it once each infra has its own runner, and point every pipeline at the per-infra tag only.

| Infra identity (`infras.json` / tag) | Role |
|--------------------------------------|------|
| `node-a` (example short form: `pve-debian`) | PVE Debian carrier |
| `node-b` | Ubuntu workstation |
| `kpihx-s25` | Phone / Termux |

No runner authentication token belongs in Fluid `assets/.env`. Create and register once per carrier with the two-part procedure below.

### Part 1 — Browser (GitLab group `kpihx-labs`)

1. Open the **kpihx-labs** group on GitLab.com.
2. Go to **Settings → CI/CD → Runners** (equivalently **Build → Runners** on the group).
3. Click **Create group runner**.
4. Fill **Runner description** (name) with the infra name (example: `pve-debian`).
5. Fill **Tags** with the **same** infra name (example: `pve-debian`). Separate multiple tags with commas only if you intentionally need more than one; Fluid CI expects the infra identity as the primary tag.
6. Leave **Run untagged jobs** unchecked unless you deliberately want this runner to pick untagged jobs.
7. Click **Create runner**.
8. **Copy the authentication token** shown once (`glrt-…`). It cannot be retrieved again from the UI in full; store it only long enough to run Part 2 on the matching host.

### Part 2 — Local (on that infra)

1. Ensure the **gitlab-runner** binary is installed from the official repository (Debian/Ubuntu):

```bash
curl -L https://packages.gitlab.com/install/repositories/runner/gitlab-runner/script.deb.sh | sudo bash
sudo apt-get install -y gitlab-runner
gitlab-runner --version
```

Alternatively you may `fluid.sh place --soft gitlab-runner` (compose) instead of the host package. Prefer **one** of the two install styles on a given host, not both.

2. Register the runner non-interactively with the GitLab URL, the token from Part 1, Docker executor, and the same infra name as description (tags were already set in the UI at create time):

```bash
sudo gitlab-runner register --non-interactive \
  --url https://gitlab.com \
  --token 'glrt-…' \
  --executor docker \
  --docker-image docker:24 \
  --description 'pve-debian'
```

3. Confirm with `sudo gitlab-runner list` and `sudo gitlab-runner verify`. The runner should appear online for the group and only pick jobs tagged with that infra name.

Example notes: `assets/compose/gitlab-runner/register.example.sh`.

**On kpihx-s25 (Termux):** if Docker is unavailable, install the host `gitlab-runner` binary with executor `shell`, still using tag = that infra’s identity (`kpihx-s25`).

### CI template (skill-side; app repos include later)

Single template: `assets/ci-templates/docker-compose.yml`  
Validate: `fluid.sh ci validate stock-api` · `fluid.sh ci render sapient`

```yaml
# App repo .gitlab-ci.yml — include only (do not hardcode tags in the template)
include:
  - project: 'kpihx-labs/skills/fluid'
    file: '/assets/ci-templates/docker-compose.yml'

variables:
  CI_RUNNER_TAG: "node-a"   # infras.json key
  FLUID_STACK: "stock-api"
  COMPOSE_PROJECT: "fluid-stock-api"
```

Chain: **push → pipeline → runner `$CI_RUNNER_TAG` → docker compose → job `fluid`**.  
App repos (Stockline / Sapient) are **not** modified by Fluid skill work until an explicit migration.

---

## 7. Public edge (Traefik replicated + cloudflared)

Traefik is **`placement: replicated`** (`node-a`, `node-b`, `kpihx-s25`).  
cloudflared stays **replicated** (same tunnel token on every connector).

**Live tunnel origin (do not invent):** Cloudflare Tunnel ingress → **`https://traefik:443`** with `noTLSVerify: true`  
(source: live API GET `…/cfd_tunnel/…/configurations` + `k-cloudflare/references/tunnel-ingress-traefik.md`).

1. Put Traefik secrets in `compose/traefik/.env` (`CF_DNS_API_TOKEN`, `TRAEFIK_BASICAUTH_USERS`, `ACME_EMAIL`).
2. Put `CF_TUNNEL_TOKEN` in `compose/cloudflared/.env`.
3. On each edge carrier that should serve public HTTP:
   ```bash
   $F place traefik      # compose up only (replicated — no fencing)
   $F place cloudflared
   ```
4. Confirm **multiple connectors** healthy in Zero Trust → smoke `*.kpihx-labs.com`.
5. Failover check: stop Traefik on one host — public must survive via another connector with local Traefik on `:443`.

**Watch heal:** `fluid_ensure_edge_replicas` on every `watch` (even if `auto_enabled=false`).

**On kpihx-s25:** carriers list keeps s25; runtime may use Termux `cloudflared` and/or Docker when available — do not drop the carrier from jsonc without an explicit ops decision.

**Do not** publish Tailscale `100.x` IPs in public DNS.

---

## 8. Volumes & backup

| Volume / bind | Method |
|---------------|--------|
| `vaultwarden_data` | volume tar, or restore from `fluid.sh backup vaultwarden` GPG archive |
| PG | `pg_dumpall` → `psql` into Fluid Postgres |
| `n8n_data` | tar volume ↔ volume |
| AdGuard `conf`/`work` | rsync binds into `assets/compose/adguard/` |
| Traefik `letsencrypt/` / `acme.json` | per-replica local dir; `fluid.sh backup traefik` when backup=true |
| `portainer_data` | optional; can re-init empty |
| portal static/media | named volumes / restore from backup |

### Backup model

- **Per-stack flag:** `assets/stacks.jsonc` → `"backup": true|false`. Only `true` stacks are selected by `fluid.sh backup`.
- **Retention:** `assets/fluid.jsonc` → `backup.keep` default **`1`**.
- **Schedule:** `backup.interval_sec` via `fluid.sh setup` (or `backup schedule` → setup).
- **Encrypt:** GPG via `FLUID_VAULT_PASSPHRASE` in `assets/.env`.
- **Cloud upload:** when `backup.rclone.enabled=true`, upload `.gpg` to `backup.rclone.remote`.

```bash
bash ~/.agents/skills/fluid/scripts/cli/fluid.sh backup all
bash ~/.agents/skills/fluid/scripts/cli/fluid.sh setup             # sole installer (timers + Syncthing)
# fluid.sh backup schedule  →  redirects to setup
```

### Systemd timers (user)

**Sole installer:** `fluid.sh setup` (`scripts/ops/setup.py`). Also invoked by `place fluid` and `deploy`
(once each — no double Syncthing ensure). Units under `assets/systemd/`; intervals and
OnBoot/Accuracy from `fluid.jsonc` (`sync.*` / `continuous.*` / `snapshot.*` / `backup.*` / `setup.*`).

| Timer | Body | Interval key | Behavior |
|-------|------|--------------|----------|
| `fluid-watch.timer` | `fluid.sh watch` | `sync.watch_sec` | Orphan no-op if `auto_enabled=false`; `place --force --yes` if `auto_adopt=true` |
| `fluid-continuous.timer` | `continuous-sync.sh apply` | `continuous.resync_interval_sec` | Render Syncthing config; restart daemon if already up |
| `fluid-snapshot@<stack>.timer` | `snapshot-push.sh <stack>` | `snapshot.interval_sec` | Enabled per stack with `replication.mode=snapshot` |
| `fluid-backup.timer` | `fluid.sh backup all` | `backup.interval_sec` | Stacks with `backup=true` |

### Syncthing (continuous stacks)

Required when any stack has `replication.mode=continuous` (live: **nextcloud**).

- Config: `continuous.py` → `continuous.config_dir` / `config.xml`
- Data path: must be a **host bind** under `continuous.data_root` (see nextcloud compose + `replication.data_path`)
- Daemon: `scripts/ops/ensure-syncthing.py` — called **only** by `fluid.sh setup` (not by `continuous apply`)
  1. Host `syncthing.service` (user) if already installed
  2. Else Docker Compose sidecar `assets/compose/fluid/syncthing` → container `fluid-syncthing` (`network_mode: host`)

Optional OS package: `syncthing` + `systemctl --user enable --now syncthing` — otherwise Docker is enough.

```bash
bash ~/.agents/skills/fluid/scripts/cli/fluid.sh setup
bash ~/.agents/skills/fluid/scripts/cli/fluid.sh setup status
systemctl --user list-timers 'fluid-*'
journalctl --user -t fluid-watch -n 50
journalctl --user -t fluid-snapshot -n 50
docker ps --filter name=fluid-syncthing
bash ~/.agents/skills/fluid/scripts/cli/fluid.sh continuous status
```

---

## 9. Go-live checklist

1. Tailscale smoke: peers see this host; `fluid.sh status peers` / leases OK.
2. Cloudflare tunnel healthy; public URLs respond.
3. DNS: this carrier runs its own AdGuard; Tailscale Split DNS for its domains points at its local resolver.
4. CI green on the new gitlab-runner (if carried here).
5. `fluid.sh backup all` once after data is in place.
6. `systemctl --user is-active fluid-watch.timer` (and continuous/backup as needed).

---

## 10. URLs after success

| Service | URL |
|---------|-----|
| Site | https://kpihx-labs.com |
| Assets | https://assets.kpihx-labs.com |
| Vault | https://vault.kpihx-labs.com |
| DNS admin | https://dns.kpihx-labs.com |
| DB UI | https://db.kpihx-labs.com |
| n8n | https://n8n.kpihx-labs.com |
| Webhooks | https://ops-hooks.kpihx-labs.com |
| Nextcloud | https://cloud.kpihx-labs.com |
| Stock | https://stock-api.kpihx-labs.com |
| Sapient UI | https://sapient-ai.kpihx-labs.com |
| Sapient API | https://sapient-api.kpihx-labs.com |
| Sentinel | https://sentinel.kpihx-labs.com |
| Portainer | https://portainer.kpihx-labs.com |
| Fluid board | https://fluid.kpihx-labs.com |
| Proxmox (file provider) | https://proxmox.kpihx-labs.com |
