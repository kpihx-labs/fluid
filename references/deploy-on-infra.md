# Deploy Fluid on a carrier infra (canonical playbook)

**Do not run on pve-debian until KπX says go.** LXC dockerhost stays up until cutover is proven.

Carriers: only what each stack lists in `stacks.jsonc` (`carriers`). List order = P2P upstream chain.  
Discovery: `assets/infra.json` (MagicDNS / Tailscale IPs). Timings: `assets/fluid.jsonc`.

Skill: `$HOME/.agents/skills/fluid`  
CLI: `scripts/fluid.sh` (`status|check|carry|release|peers|watch|ready`)  
Priority: `assets/stacks.jsonc` → `order` (first = highest). First stack = **`fluid`** (P2P API + UI).

---

## 0. Verify before install (Tailscale detectability)

A node is deployable only if peers can reach its Fluid API over Tailscale.

```bash
# Identity
hostname -s
tailscale status
tailscale status --json | python3 -c 'import json,sys; s=json.load(sys.stdin)["Self"]; print(s.get("DNSName"), s.get("TailscaleIPs"))'
# Kernel
test -d "$HOME/.agents/skills/fluid" || {
  cd "$HOME/.agents" && git pull && git submodule update --init skills/fluid
}
bash "$HOME/.agents/skills/fluid/scripts/fluid.sh" ready
bash "$HOME/.agents/skills/fluid/scripts/fluid.sh" status
# Disk / free space (PG + Nextcloud + images)
df -h /
```

Checklist:

- [ ] Tailscale up; MagicDNS resolves this host
- [ ] This infra exists in `assets/infra.json` (name + MagicDNS + IPs match `tailscale status`)
- [ ] Port **7676** will be published (Fluid API) — open on Tailscale / no host firewall block
- [ ] Skill submodule present @ expected tip
- [ ] Enough disk (≥40G free recommended before data restore)
- [ ] rclone + Telegram notify available if you want cloud backups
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

Optional host tools for backups: `sqlite3`, `gpg`, `rclone`.

---

## 2. Pull images / transfer built apps from LXC

Infra stacks pull from registries. **Portal / assets / stock-api / sentinel** are local builds today:

```bash
# On dockerhost (root):
docker save kpihx-labs-web assets-assets stock-ai-api sentinel-sentinel \
  | gzip > /tmp/fluid-app-images.tgz
# On carrier:
gunzip -c fluid-app-images.tgz | docker load
```

Or rebuild from Labs repos (`kpihx-labs/`, assets, stock-ai, sentinel) with their own compose `build:`.

---

## 3. Fill `.env` for every stack that has `.env.example`

```bash
F="$HOME/.agents/skills/fluid/assets/compose"
for s in traefik cloudflared vaultwarden postgres nextcloud n8n portal assets stock-api sentinel; do
  if [[ -f "$F/$s/.env.example" && ! -f "$F/$s/.env" ]]; then
    cp "$F/$s/.env.example" "$F/$s/.env"
    echo "EDIT $F/$s/.env"
  fi
done
```

| Stack | Keys to fill |
|-------|----------------|
| traefik | `CF_DNS_API_TOKEN`, `TRAEFIK_BASICAUTH_USERS`, `ACME_EMAIL` |
| cloudflared | `CF_TUNNEL_TOKEN` (same as LXC `stack.env`) |
| vaultwarden | `DOMAIN=https://vault.kpihx-labs.com`, `SIGNUPS_ALLOWED` |
| postgres | `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB=fluid` |
| nextcloud | same PG user/pass, `POSTGRES_DB=nextcloud` |
| n8n | PG creds, `N8N_HOST=n8n.kpihx-labs.com`, `N8N_EDITOR_BASE_URL=https://n8n.kpihx-labs.com`, `WEBHOOK_URL=https://ops-hooks.kpihx-labs.com`, `N8N_ENCRYPTION_KEY` (must match live) |
| kpihx-labs / stock-api / sentinel | app secrets from live LXC `.env` |

Never commit `.env`.

---

## 4. Restore data BEFORE public cutover (dual-run OK)

```bash
# Vault volume
docker volume create vaultwarden_data   # name may be project-prefixed — align with compose
# copy from LXC backup / docker run --volumes-from pattern — see migration notes

# Postgres: start empty PG17 then:
gunzip -c pg_dumpall_….sql.gz | docker exec -i postgres psql -U fluid

# n8n_data volume tar extract into volume mount
# AdGuard: copy conf/ + work/ into assets/compose/adguard/
# Traefik: copy acme.json into assets/compose/traefik/letsencrypt/ (chmod 600)
```

PG16→17: **always dump/restore**, never copy data directory.

---

## 5. Carry stacks (priority order)

Always carry **`fluid` first** (P2P API on :7676 + UI `fluid.kpihx-labs.com`).  
`single-writer` stacks pull upstream peers before `compose up` (skip if held elsewhere).

```bash
F="$HOME/.agents/skills/fluid/scripts/fluid.sh"
$F ready
$F carry fluid              # API :7676 + UI (assets/fluid.jsonc ui.enabled=true)
$F peers
$F carry traefik
$F carry cloudflared        # replicated — OK parallel
$F carry adguard
$F carry vaultwarden
$F carry postgres
$F carry nextcloud
$F carry n8n
$F carry kpihx-labs         # compose dir: portal/
$F carry kpihx-labs-assets  # compose dir: assets/
$F carry stock-api
$F carry sentinel
$F carry portainer
$F carry gitlab-runner      # replicated — then register (see §6)
$F carry watchtower
$F status
```

---

## 6. Integrate gitlab-runner (concrete)

**Preferred (Fluid stack):** after `carry gitlab-runner`:

```bash
docker exec -it gitlab-runner gitlab-runner register \
  --non-interactive \
  --url "https://gitlab.com/" \
  --token "<RUNNER_AUTH_TOKEN>" \
  --executor docker \
  --docker-image docker:24 \
  --docker-network-mode proxy \
  --description "$(hostname -s)"
```

Disable/stop LXC host runner only after a green pipeline on the new runner:

```bash
# on LXC
sudo systemctl disable --now gitlab-runner
```

**On kpihx-s25 (Termux):** if Docker is unavailable, install/register the GitLab runner binary under Termux instead of the compose stack — still the same stack name in `carriers`. Same token/url; executor may be `shell` on Termux.

**Alternative on Linux hosts:** `apt install gitlab-runner` (no compose) — same register flags; then do not `carry` the compose project on that host.

---

## 7. Integrate cloudflared (concrete)

1. Copy `CF_TUNNEL_TOKEN` from LXC Portainer stack.env / compose `6` into `compose/cloudflared/.env`.
2. `fluid.sh carry cloudflared` on carrier (tunnel dials Cloudflare; no public IP needed).
3. Cutover: `docker stop cloudflared` on LXC → confirm tunnel connector shows healthy in Cloudflare Zero Trust → smoke `*.kpihx-labs.com`.
4. Rollback: start cloudflared on LXC again if needed.

**On kpihx-s25 (Termux):** run `cloudflared tunnel run --token "$CF_TUNNEL_TOKEN"` (pkg/binary under Termux) when that device is carrying `cloudflared`. Multiple connectors for the same tunnel are fine; Cloudflare uses healthy ones.

Ingress rules stay “HTTP → traefik:80” (or whatever is configured today); as long as tunnel and Traefik share Docker network `proxy` on a Docker carrier, no Cloudflare dashboard change.

---

## 8. Volumes — concrete move

| Volume / bind | Method |
|---------------|--------|
| `vaultwarden_data` | stop VW → `docker run --rm -v src -v dst alpine tar` or restore from Fluid `backup-critical.sh vault` GPG archive |
| PG | `pg_dumpall` on LXC16 → `psql` into Fluid17 |
| `n8n_data` | tar volume ↔ volume |
| AdGuard `conf`/`work` | rsync binds into `assets/compose/adguard/` |
| Traefik `acme.json` | copy file, `chmod 600` |
| `portainer_data` | optional; can re-init empty |
| portal static/media | tar named volumes from LXC |

Backup on carrier after cutover:

```bash
sudo bash ~/.agents/skills/fluid/scripts/backup/backup-critical.sh all
# schedule: systemd timer or cron Sunday 02:00 (same spirit as k-dockerhost vault timer)
```

Reuses: rclone remote layout under `Backups/PVE/Fluid/`, optional GPG via `$HOME/.vault_secret`, notifier from `libs/notif` when sourced.

---

## 9. Cutover + decommission LXC

1. Dual-run validated (Tailscale smoke).
2. Move cloudflared (§7).
3. Point LAN DNS to AdGuard on carrier IP.
4. Stop PURGE apps on LXC (already unused for Fluid).
5. Stop KEEP apps on LXC; keep volumes 48–72h.
6. Confirm CI on new runner.
7. Only then ask KπX for LXC resource gift / destroy.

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
| Sentinel | https://sentinel.kpihx-labs.com |
| Portainer | https://portainer.kpihx-labs.com |
| Fluid board | https://fluid.kpihx-labs.com |
| Proxmox (file provider) | https://proxmox.kpihx-labs.com |
