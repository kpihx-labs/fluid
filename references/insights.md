# Fluid — insights

- **Naming:** skill is `fluid` (no `k-` prefix) — deliberate exception; only `explore` shares that pattern.
- **P2P:** each peer runs stack `fluid` (API :7676, `network_mode: host`). Heartbeat 15s → **K successors** (`successor_window_k`, default 1); TTL 45s; epoch fencing. Config: `fluid.jsonc` + `infra.json`.
- **K-window:** first living peer in the holder’s window relays; farther peers wait (`closer_successor_alive`). Logic: `scripts/window.py` + `test_k_window.py`.
- **Replication:** per-stack `replication.mode` = `snapshot` (default, rsync to K successors, keep 3, 5 min) or `native`. Timer: `assets/systemd/fluid-snapshot@.timer`.
- **Hot reload:** mtime poll (`reload_poll_sec`) reloads stacks/infra/fluid.jsonc in-process; chains `__config__` signal to fluid K-window. No container restart.
- **Deploy:** `fluid.sh deploy` = git push remotes + `POST /deploy` to peers; target refuses if `auto_enabled=false`. Mounts `~/.agents` for git pull inside API.
- **Manual-first CLI:** `migrate` / `force-carry` / `auto on|off` / `reload` / `where` / `leases`.
- **UI:** `fluid.kpihx-labs.com` on by default (`ui.enabled: true`); detach by removing `fluid-ui` service.
- **placement:** `single-writer` vs `replicated` in `stacks.jsonc`. cloudflared + gitlab-runner = replicated; postgres/vault/traefik/n8n = single-writer.
- **Carriers:** list order = P2P chain. Never `kpihx-dockerhost`.
- **Source of truth (LXC archaeology):** Portainer `/data/compose/{1,3,4,6,10}` + `/root/{dns,n8n,traefik}`.
- **Postgres:** consolidate to single `postgres:17-alpine`.
- **Purge on cutover:** k-ai, linkedin-mcp, tick-mcp, wa-bot, polytask (→ Nextcloud).
- **Portainer:** inspect-only.
- **Secrets:** never commit `.env`.
- **Remotes:** GitHub `kpihx-labs/fluid` + GitLab `kpihx-labs/skills/fluid`; archaeology on branch `old`.
- **Stack names:** `kpihx-labs` / `kpihx-labs-assets` (compose dirs `portal/` / `assets/`).
- **n8n host:** `n8n.kpihx-labs.com` ; webhooks `ops-hooks.kpihx-labs.com`.
