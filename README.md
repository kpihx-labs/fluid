# Fluid

P2P meta-placement orchestrator for Docker Compose stacks across Tailscale nodes.

## Layout
- `assets/stacks.jsonc` — Fundamental internal stacks (ordered).
- `assets/fluid.jsonc` — Global runtime, sync, backup, and timer settings.
- `assets/infras.json` — Carrier node inventory.
- `assets/ci-templates/docker-compose.yml` — Shared GitLab CI template for external app stacks.
- `fluid-board/` — Git submodule for the Fluid P2P dashboard UI.
- `src/fluid/` — CLI (`fluid` / `src/fluid/cli.py`), P2P API (`src/fluid/api/`), replication, backup, and ops helpers.
- `docs/` — Architecture, failover, and deployment guides.
- `tests/` — Unit and contract test suite (`make check`).

## Runtime State (outside git)
- `~/.config/fluid/external-stacks.jsonc` — External app stacks auto-registered by CI/CD.
- `~/.config/fluid/apps/<stack>/` — External app `docker-compose.yml` and `.env`.
- `~/.local/share/fluid/` — Snapshots, encrypted backups, continuous data, and Syncthing home.

## Quickstart
```bash
cp .env.example .env   # fill FLUID_DEPLOY_TOKEN and FLUID_VAULT_PASSPHRASE
make install           # installs `fluid` CLI via uv tool (non-editable)
fluid --version
fluid status
fluid place <stack>
```

## AI Gateway (`ai.example.com`) — Static Map

Fluid stack `ai-gateway` (`assets/compose/ai-gateway/`, **single-writer**, `fluid-ai-gateway`, container `:8080` on `proxy`, SQLite WAL `/data/ai_gateway.db` on named volume `ai_gateway_data`). Gateway v2.2 = FastAPI admin dashboard + authenticated zero-buffering streaming reverse proxy + ordered-upstream failover; **zero default usage tokens** (created in Dashboard, stored as SHA-256 hash + 12-char prefix only).

**Edge path:** Tailscale Split DNS `example.com` → Ubuntu AdGuard/Traefik `100.64.0.2` (`mesh-fallback` priority 5 → `https://100.64.0.1:443` with `X-Fluid-Mesh-Hop: 1`) → PVE Debian Traefik router `Host(ai.example.com)` → `ai-gateway:8080`. Public path: Cloudflare Tunnel `fluid-org` (`db6721cb-…`) ingress `ai.example.com` → `https://traefik:443`, gated by Cloudflare Access app `AI` (`a780fa9e-…`, `Admins`, 24h SSO).

**Live Tailscale Serve origins (tailnet-only HTTPS, verified 2026-12-27):**

| Infra | Serve ports → proxy target | Service | Gateway backend |
|---|---|---|---|
| `node-b` (`100.64.0.2`) | `:8000 → 127.0.0.1:8000` | Colibri (on-demand `:18000`, `bonsai-4b`) | `colibri` ✅ |
| | `:11435 → 127.0.0.1:11435` | Ollaya (`largha:latest`, `/v1/systemone`) | `ollaya` ✅ |
| | `:11437 → 127.0.0.1:11437` | OpenVINO GenAI (OpenAI-compatible) | `openvino` ✅ |
| | `:11440 → 127.0.0.1:11440` | k-ais (full profile: hex/edge-tts/tesseract/nobg/uncanny/confyui) | `k-ais` ✅ upstream #1 |
| | `:1443 → 127.0.0.1:30011` | K-Opencode UI | — |
| | `:2443 → 100.64.0.2:9119` | Hermes Agent UI | — |
| | `:8181 → 127.0.0.1:8181` | QMD HTTP MCP (`/mcp`, `/health`) | `qmd` ⛔ disabled |
| `node-a` (`100.64.0.1`) | `:11440 → 127.0.0.1:11440` | k-ais (lightweight: `edge-tts` only) | `k-ais` ✅ upstream #2 failover |
| | `:1443 → 127.0.0.1:30011` | K-Opencode UI | — |

`hex` and `qmd` backends are declared in `config.yaml` but disabled. Discovery: `/v1/models` for `openvino`/`colibri`/`ollaya`, `/capabilities` for `k-ais`. Live defaults: `ip_rpm=30`, `token_rpm=60`, `max_body_bytes=10 MiB`, concurrency 8, stream timeout 600 s.

**Studio v4 — 100% live-discovered dynamic UI (`/studio` + Dashboard → Studio tab):** zero-build ES module (`www/studio.js`, `www/studio.css`) fed by `GET /studio/schema` (parallel introspection of all enabled backends with 30 s TTL cache, `?refresh=true` force refresh, Admin session or Bearer token filtered to scopes/`allowed_models`). Zero hardcoded model/voice/language/category/detector options: Simple by default + collapsible **Advanced Parameters** accordion on every capability, with a topbar **Refresh Catalog** button that live-updates all dropdowns. 9 capabilities across 6 groups — Chat & Reasoning (cascading Provider → live Model with context badges), System-1 Decisions (live Ollaya models + 1-click intent presets + noul/bool/choice builder), Shazam Audio ID (mic/tab/upload + live web modes), Voice TTS & STT (searchable 309-voice picker + live Hex engine/model/26 languages), Images & Vision (live checkpoints/sizes/steps, nobg devices, OCR languages), PDF & Video (live mode chips + Whisper ASR/sampling + job polling), AI Detectors (live chips), Web Research (26 categories + exact map actions), Knowledge Base QMD (live MCP tools/argument schemas). Bidirectional **Human ↔ Dev Inspector** sync: every form input live-updates Preview, 4 copy-ready snippets (`with-env curls`, `curl`, `Python (httpx)`, `JS (fetch)`, `$K_AI_API_KEY` via env), and Raw Editor; Raw edits feed back into Human controls and execute via `/api/admin/studio/execute` (admin session + CSRF) or direct Bearer calls (Token Simulation). Response Inspector shows HTTP status, latency, upstream node, headers and JSON/binary/SSE. Standalone `/studio` is a Bearer token-gate shell with **zero Admin tabs**; responsive drawers on tablet/mobile.

**Repos:** `fluid-org/fluid` · `fluid-org/k-ais` · `fluid-org/colibri` · `fluid-org/openvino` · `fluid-org/confyui` (GitHub paths shown. On GitLab, the AI projects are under `fluid-org/ai`).

## AI Gateway — Dynamic Map

```bash
# 1. Engine host: expose local HTTP engines over Tailscale Serve (persistent --bg, tailnet-only)
sudo tailscale serve --bg --yes --https=11437 http://127.0.0.1:11437   # OpenVINO
sudo tailscale serve --bg --yes --https=8000  http://127.0.0.1:8000    # Colibri
sudo tailscale serve --bg --yes --https=11435 http://127.0.0.1:11435   # Ollaya
sudo tailscale serve --bg --yes --https=11440 http://127.0.0.1:11440   # k-ais

# 2. Carrier: prepare assets/compose/ai-gateway/.env (chmod 600, gitignored)
python -m app.hash_password 'choose-a-strong-admin-password'  # → AI_GATEWAY_ADMIN_PASSWORD_HASH
openssl rand -hex 32                                         # → AI_GATEWAY_SESSION_SECRET
# Set AI_GATEWAY_HOST, *_ENABLED=true, *_UPSTREAM_URL=https://<node>.<tailnet>.ts.net:<port>

# 3. Place via Fluid (single-writer; never bare docker compose)
fluid place --soft ai-gateway
curl -s https://ai.example.com/health    # {"status":"ok"}
curl -s https://ai.example.com/ready     # {"status":"ready","backends_configured":4,...}
```

- **Add a backend:** add `<NAME>` to `config.yaml` (`enabled`, `upstream_url`/`upstreams`, `discovery_path`, `test_path`, `verify_tls`, `max_concurrency`, `timeout_sec`) + `<NAME>_*` vars in `.env`, `fluid place ai-gateway`, then verify in Dashboard → Backends & Settings and scope a token.
- **Tokens:** Dashboard → Users & Tokens → create user + New Token (label, scopes `*` or backend names, optional `allowed_models`, rpm/burst overrides, expiry). Plaintext `sk-ai-…` shown **once** → store as `K_AI_API_KEY` in `$HOME/.agents/.env`; block/unblock is reversible, revoke is permanent. Call with `with-env curls -p k-ai https://ai.example.com/<backend>/...` (`POST` = tmux HITL).
- **OpenCode:** providers `openvino-kai` (`…/openvino/v1`) and `colibri-kai` (`…/colibri/v1`) in `k-opencode/assets/opencode.jsonc`; authenticate with `opencode --standalone auth login`, verify `opencode auth list` + `opencode models`.
- **Backups / replication:** `stacks.jsonc` snapshot replication (300 s, keep 2) + encrypted `sqlite-volume` backup of `fluid-ai-gateway_ai_gateway_data` / `ai_gateway.db` → `AI-Gateway`. The SQLite DB-bearing volume is resolved generically from the live DB path (`sqlite_live_path`/`sqlite_db`) via `docker inspect`, tolerating extra volumes instead of failing on cardinality mismatch. Retention caps every backup at 2 copies across the local backup dir + colocated `.Trash-*`/`.rclone-trash`/configured `backup_dir` + remote rclone live/trashed union, using direct permanent deletion (`Path.unlink`, `rclone deletefile ... --drive-use-trash=false`, `rclone delete --drive-trashed-only --drive-use-trash=false --include "<backup_prefix>/**"`) — never emptying general user trash.

Full human/agent handbook (architecture diagram, exact examples + response formats for OpenVINO, Colibri, Ollaya, k-ais TTS/STT/OCR/nobg/detect/image, QMD): **`$HOME/.agents/skills/k-ai/references/ai-gateway.md`**; gateway internals: `assets/compose/ai-gateway/README.md`.


## Operator Configuration (`~/.config/fluid/`)

Fluid ships only generic `*.example` templates in `assets/`. On any host:

```bash
mkdir -p ~/.config/fluid/traefik-dynamic ~/.config/fluid/nextcloud
cp assets/fluid.jsonc.example ~/.config/fluid/fluid.jsonc
cp assets/stacks.jsonc.example ~/.config/fluid/stacks.jsonc
cp assets/infras.json.example ~/.config/fluid/infras.json
cp assets/traefik-dynamic/proxmox-proxy.yml.example ~/.config/fluid/traefik-dynamic/proxmox-proxy.yml
cp assets/compose/nextcloud/assetlinks.json.example ~/.config/fluid/nextcloud/assetlinks.json
cp .env.example ~/.config/fluid/.env
```

Edit `~/.config/fluid/.env` (`FLUID_DOMAIN`, `ACME_EMAIL`, tokens) and your fleet manifests in `~/.config/fluid/` (or symlink them from a private ops repository). Fluid always reads `~/.config/fluid/` first and falls back to `assets/*.example` for tests.
