# Fluid — insights

- **Naming:** skill is `fluid` (no `k-` prefix) — deliberate exception; only `explore` shares that pattern.
- **Carriers:** all devices equal; only `stacks.jsonc` `carriers` lists who may run a stack (preference order only). Never `kpihx-dockerhost`. s25 = Termux carrier (incl. cloudflared + gitlab-runner).
- **Source of truth:** Portainer `/data/compose/{1,3,4,6,10}` + `/root/{dns,n8n,traefik}`. Stacks 2 (whoami) and 7 (ollama/imhotep) are not Fluid critical — left out.
- **Postgres:** live was 16-alpine (+ separate stock-postgres 17); Fluid consolidates to single `postgres:17-alpine` with initdb for n8n/stock_ai/nextcloud.
- **Purge on cutover:** k-ai, wa-bot, polytask (→ Nextcloud at cloud.kpihx-labs.com), MCP bots, sentinel/portal/stock as non-Fluid unless re-declared.
- **Portainer:** inspect-only; never deploy path. Live Portainer was a bare container, not a stack.
- **Secrets:** never commit `stack.env` / `.env`; only `.env.example` with keys.
- **Remotes (2026-12-06):** GitHub `kpihx-labs/fluid` + GitLab `kpihx-labs/skills/fluid`. Archaeology Swarm history lives on branch `old` (both remotes). Root GitLab `kpihx-labs/fluid` and interim `fluid-skill` removed.

- **Stack names:** public site = `kpihx-labs` (compose dir still `portal/`); assets = `kpihx-labs-assets`. Carry those names, not `portal`/`assets`.
- **Apps in Fluid:** kpihx-labs, kpihx-labs-assets, stock-api, sentinel, gitlab-runner — inventory all **IN**. PURGE only: k-ai, linkedin-mcp, tick-mcp, wa-bot, polytask.
- **carry guard:** `fluid.sh carry` refuses if current infra ∉ that stack’s `carriers`.
- **n8n public host:** always `n8n.kpihx-labs.com` (webhooks remain `ops-hooks.kpihx-labs.com`).
- **Backup:** `scripts/backup/backup-critical.sh` adapts k-dockerhost vault pattern (sqlite/GPG/rclone) for Fluid volumes.
- **Deploy playbook:** `references/deploy-on-infra.md`.
- **Multi-node:** `references/multi-node-failover.md` — no device roles; each stack’s `carriers` list is the only placement rule; one writer for stateful data when moving; no Swarm.

