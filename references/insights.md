# Fluid — insights

- **Naming:** skill is `fluid` (no `k-` prefix) — deliberate exception; only `explore` shares that pattern.
- **P2P:** each peer runs stack `fluid` (API :7676, `network_mode: host` for Tailscale). Pull upstream before carry; push 15s to direct successor; TTL 45s + one confirm pull; epoch on take-over. Config: `assets/fluid.jsonc`. Peers: `assets/infra.json`.
- **Manual-first CLI:** `migrate` / `force-carry` / `force-release` / `auto on|off` / `where` / `leases` — auto orphan-take is optional and killable without losing control.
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
