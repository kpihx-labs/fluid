# Fluid — insights

- **Naming:** skill is `fluid` (no `k-` prefix) — deliberate exception; only `explore` shares that pattern.
- **Carriers:** `node-a` preferred; `node-b` standby; `kpihx-s25` observer. Never `kpihx-dockerhost` (LXC legacy).
- **Source of truth:** Portainer `/data/compose/{1,3,4,6,10}` + `/root/{dns,n8n,traefik}`. Stacks 2 (whoami) and 7 (ollama/imhotep) are not Fluid critical — left out.
- **Postgres:** live was 16-alpine (+ separate stock-postgres 17); Fluid consolidates to single `postgres:17-alpine` with initdb for n8n/stock_ai/nextcloud.
- **Purge on cutover:** k-ai, wa-bot, polytask (→ Nextcloud at cloud.kpihx-labs.com), MCP bots, sentinel/portal/stock as non-Fluid unless re-declared.
- **Portainer:** inspect-only; never deploy path. Live Portainer was a bare container, not a stack.
- **Secrets:** never commit `stack.env` / `.env`; only `.env.example` with keys.
- **GitHub collision:** Labs project `kpihx-labs/fluid` (Swarm archaeology) already occupies the flat GitHub name — skill GitHub remote is `kpihx-labs/fluid-skill`; GitLab stays `kpihx-labs/skills/fluid`.
