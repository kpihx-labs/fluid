# AI Gateway v2.5 · Studio v4 (`fluid` stack)

Agnostic, security-hardened AI gateway with a SQLite-backed **Admin Control Plane**, a flagship interactive **Studio** (`/studio` and the Admin Dashboard's *Studio* tab), an authenticated zero-buffering streaming reverse proxy (`/openvino/...`, `/colibri/...`, `/ollaya/...`, `/k-ais/...`, `/hex/...`, `/qmd/...`, `/web/...`, or any backend named in `config.yaml`), and a unified OpenAI-compatible `/v1/*` router.

All state lives in `/data/ai_gateway.db` (SQLite WAL on named volume `ai_gateway_data`). **Zero default usage tokens**: the gateway boots with no API credentials until an administrator creates users and tokens in the dashboard.

## Security features
- **Admin auth**: `AI_GATEWAY_ADMIN_PASSWORD_HASH` (PBKDF2-SHA256 / scrypt, constant-time verify) + `AI_GATEWAY_SESSION_SECRET` (HMAC-SHA256 signed `HttpOnly; Secure; SameSite=Strict` cookie) + `X-CSRF-Token` double-submit verification + per-IP login lockout (5 failures → 5 min). Login fails closed if either env var is unset.
- **Hashed scoped tokens**: generated in the dashboard, plaintext returned **once**, stored only as SHA-256 hash + 12-char prefix. Backend scopes (`*` or named backends) and optional model allowlists enforced per request.
- **Quotas**: per-IP, per-token, per-user token buckets + global defaults, per-backend and per-user concurrency semaphores, `max_body_bytes` cap, configurable via dashboard (live).
- **Audit & live telemetry**: every proxy attempt logged to `audit_logs` and broadcast over `/api/admin/stream` (SSE) to the dashboard's KPI strip, in-flight table and live request feed.
- **Zero-buffering SSE**: `httpx` streaming + `aiter_raw()` with `X-Accel-Buffering: no` and 600 s read timeout.
- **Container hardening**: non-root UID `10001` owning `/data`, `read_only: true`, `tmpfs: /tmp`, `cap_drop: [ALL]`, `no-new-privileges:true`, strict security headers.

## Setup & Deployment Procedure

### 1. Generate admin credentials
From this directory:
```bash
cp .env.example .env && chmod 600 .env
python -m app.hash_password 'choose-a-strong-admin-password'
# Paste result into AI_GATEWAY_ADMIN_PASSWORD_HASH in .env
openssl rand -hex 32
# Paste result into AI_GATEWAY_SESSION_SECRET in .env
```
`python -m app.hash_password --stdin` reads from stdin; `python -m app.hash_password` prompts securely. Supported hash formats: `pbkdf2_sha256$<iterations>$<salt_hex>$<hash_hex>` and `scrypt$<n>$<r>$<p>$<salt_hex>$<hash_hex>`.

### 2. Configure backends (100% agnostic)
Expose each backend on an encrypted internal origin (e.g. `tailscale serve --bg --https=<port> http://127.0.0.1:<port>`), then set `AI_GATEWAY_HOST`, `<BACKEND>_ENABLED=true` and `<BACKEND>_UPSTREAM_URL` in `.env`. No hostnames or IPs are hardcoded in code or defaults.

Optional per-backend keys in `config.yaml`:
- `host_header`: override the HTTP `Host` header sent in health probes, catalog discovery and proxied requests (e.g. `localhost` for origins that reject FQDN `Host` headers with 403).
- `openai_compatible`: include the backend in the unified `/v1/*` router (default: `true` when `discovery_path` is `/v1/models`).
- `models`: optional static model ID list used for auto-routing before dynamic `/v1/models` discovery.
- `health_path`: per-backend health probe path (default `/health`; `ollaya` uses `/v1/models` because `/health` returns 404, `web` uses `/health`).
- `scope`: token scope required for the backend (default: backend name; `web` uses `web`).
- `rate_limit_rpm` / `rate_limit_burst`: optional per-backend token-bucket rate limit (`web`: 60 rpm / burst 30); returns `429` with `Retry-After` when exceeded.
- `discovery_path` / `test_path`: catalog discovery path and path used by the Dashboard's Quick Test.

Health probes are strict: **only HTTP 2xx** marks an upstream UP; 3xx/403/404/5xx mark it DOWN.

### 3. Deploy via Fluid
```bash
fluid place ai-gateway
```

### 4. Admin setup & token lifecycle
1. Open `https://<AI_GATEWAY_HOST>/` and sign in with the admin password.
2. **Users & Tokens** → create a user (optional per-user RPM/burst/concurrency caps), then **+ New Token** with:
   - label, backend scopes (`*` or e.g. `openvino`),
   - optional comma-separated `allowed_models`,
   - optional `rpm_override` / `burst_override` / expiry.
3. Copy the plaintext token from the **one-time reveal** modal and store it in your vault. It is never shown again; SQLite holds only `sha256(token)` and a short `prefix`.
4. Use the token as `Authorization: Bearer <token>` or `X-API-Key: <token>`:
   ```bash
   curl -fsS -H "Authorization: Bearer $TOK" https://<AI_GATEWAY_HOST>/<backend>/v1/models
   ```
5. Block, unblock, revoke or delete tokens/users at any time — enforcement is immediate on the next request. Blocking a user invalidates all of their tokens until unblocked; revoking a token is permanent.
6. **Backends & Settings** toggles live backend enablement and global limits (IP RPM/burst, default token RPM/burst, `max_body_bytes`, per-backend concurrency, stream timeout).
7. **Audit Logs** / **Overview** show live requests, status codes, latency, models and errors.

### 4b. Interactive Studio v4 ("Doc par l'expérience" — 100% live-discovered)
- **Live catalog**: `GET /studio/schema` introspects all enabled backends in parallel (`asyncio.gather` with per-backend timeout/graceful fallback), cached 30 s (`?refresh=true` forces a fresh discovery). Admin session sees every backend; an authenticated Bearer token sees only its in-scope backends and `allowed_models`. Credential-like response keys are stripped and payload sizes bounded.
  - `openvino`: `/v1/models` + `/v1/model/info` → model IDs, `context_length`, `max_output_tokens`, modalities, device
  - `colibri`: `/v1/models` → models, descriptions, context length, capabilities
  - `ollaya`: `/v1/models` → decision models + descriptions (auto-selects the live default model)
  - `k-ais`: `/capabilities` → full `schema`/`options` (STT engines/models/26 languages, 309 edge-tts voices + locales/popular voices, OCR languages/combos, image checkpoints/sizes/steps, detector backends, PDF modes, video ASR models/sampling modes, nobg devices)
  - `web`: `/capabilities` → 26 search categories, active engine counts, languages, time ranges, audio modes, exact map actions (`search`/`query`/`route`)
  - `qmd`: MCP `initialize` + `tools/list` → live tools and JSON input schemas
- **Auto-first defaults + Simple by default + Advanced Parameters accordion** on every capability — bring only your intent, never guess a backend/model/voice/category, and never force CPU:
  - **Chat & Reasoning**: cascading Provider (`Auto /v1`, live OpenVINO, live Colibri) → Model `<select>` strictly filtered to that provider's live models with context-length/modalities badges; Advanced: system prompt, temperature, max_tokens, stream.
  - **System-1 Decisions (Ollaya)**: live model picker defaulting to `auto / first live model` (resolving the live default model), 1-click intent presets (Refund Triage, Urgency/Spam, Intent), visual `noul`/`bool`/`choice` question builder.
  - **Shazam Audio ID**: 3 capture modes (live mic + waveform, tab/system audio, upload/drop/paste) + dynamic mode `<select>` from `web.options.audio.modes`; Advanced: offset/duration.
  - **Voice TTS & STT**: `auto` backend/voice by default, searchable grouped Language → Voice picker over all live edge-tts voices (popular FR/EN first) with Advanced rate/pitch; STT with 3 capture modes + `auto` Engine, Model and Language (auto-detect) selects from `k-ais.schema.stt`.
  - **Images & Vision**: live Model/Checkpoint (`auto`), Size and Steps (`k-ais.schema.image`), nobg `auto` Backend + `auto` Device (lets hardware acceleration pick XPU/CUDA — CPU is never forced) + Before/After slider, OCR `auto` Backend + live Language select.
  - **PDF & Video**: live PDF mode chips (`fast`/`ocr`/`rich`) + Advanced pages; Video Digest with live Whisper ASR Model & Sampling Mode selects + live job progress poller.
  - **AI Detectors**: live detector chips with `auto` default and purpose/latency hints.
  - **Web Research**: live Category (26), Language (`All languages (auto)`), Time Range (`Any time (auto)`) selects + Advanced pages/limit/engines; Map action switcher matching exact `web.options.map.actions` (`search`: query/limit, `query`: Overpass QL, `route`: vertices + profile).
  - **Knowledge Base QMD**: live tool/action picker with dynamically generated argument fields from MCP `inputSchema`.
- **Real-time Stop / Cancel**: while any sync request is running, prominent red `⏹ Stop` buttons (hero + topbar) immediately `AbortController.abort()` the fetch/SSE stream, show a clean `CANCELLED` badge (no error crash) and re-enable `▶ Execute`. Switching capability aborts the in-flight request. Async Video Digest jobs display `⏹ Cancel Job` in the progress card (also wired to topbar `⏹ Stop`), POST `"/k-ais/jobs/{jobId}/cancel"` via the Studio fetch envelope (Admin Execute and Bearer Token modes), halt polling immediately and render `CANCELLED`. Upstream requests/streams are watched for ASGI `is_disconnected()` / `asyncio.CancelledError` and closed at once so k-ais/OpenVINO/Colibri kills its subprocess cleanly.
- **Refresh Catalog** button in the Studio topbar calls `/studio/schema?refresh=true` and live-updates every dropdown without a page reload.
- **Admin Dashboard → Studio tab**: uses the Admin session cookie + `X-CSRF-Token` via `POST /api/admin/studio/execute`, supporting JSON, multipart uploads and zero-buffering SSE passthrough (`X-Studio-Upstream`, `X-Studio-Latency-Ms`, upstream status & headers).
- **Standalone `/studio`**: any active Bearer token may enter (or paste an `sk-ai-…` token in the top bar). The token is stored **only in sessionStorage** — never localStorage — for Token Simulation Mode, sending requests directly to `/<backend>/...` with `Authorization: Bearer <token>` to test real scopes, `allowed_models` and rate limits. No Admin Users/Tokens/Audit tabs are exposed.
- **Synced Dev Inspector**: live request preview, 4 copyable snippets (`with-env curls -p k-ai`, `curl`, Python httpx, JS fetch), bidirectional Raw Editor (Ctrl+Enter) and Live Response Inspector — updated in real time on every form edit.

### 5. Backup & replication
`stacks.jsonc` configures snapshot replication (300 s, keep 2) plus encrypted `sqlite-volume` backup of `fluid-ai-gateway_ai_gateway_data` / `ai_gateway.db` (matching the Vaultwarden pattern). The SQLite DB-bearing volume is selected generically from the live DB path (`sqlite_live_path`/`sqlite_db`) via `docker inspect`, tolerating extra volumes instead of failing on cardinality mismatch. Retention caps every backup at 2 copies across the local backup dir + colocated `.Trash-*`/`.rclone-trash`/configured `backup_dir` + remote live/trashed with direct permanent deletion (`Path.unlink`, `rclone deletefile ... --drive-use-trash=false`, `rclone delete --drive-trashed-only --drive-use-trash=false --include "<backup_prefix>/**"`) — never emptying general user trash; frequencies unchanged. SQLite WAL is checkpointed by `sqlite3` backup APIs in the Fluid backup harness.

## Public endpoints
- `GET /health` — liveness (`{"status":"ok"}`)
- `GET /ready` — readiness (admin configured + backends configured)
- `GET /services` — authenticated list of backends allowed for the presented token
- `GET /studio` — standalone Studio UI (any active Bearer token; token-gated in browser via sessionStorage)
- `GET /studio/capabilities` — agnostic capability map (9 capabilities)
- `GET /studio/schema` — Studio v4 live-discovered schema (Admin session or Bearer token; `?refresh=true` bypasses 30 s cache; Bearer responses filtered to token scopes/allowed models)
- `POST /api/admin/studio/execute` — Admin session + CSRF protected Studio execution (JSON, multipart, SSE)
- `GET /v1/models` — aggregated OpenAI model catalog across enabled, in-scope OpenAI-compatible backends (`openvino`, `colibri`, `ollaya`), filtered by token scopes and `allowed_models`- `GET /v1/model/info` — aggregated LiteLLM `/v1/model/info` from backends exposing it, filtered by token permissions
- `POST /v1/chat/completions`, `POST /v1/completions`, `POST /v1/embeddings` — auto-route by the `model` field to the enabled backend owning that model
- `<backend>/...` — explicit per-backend proxy routes remain intact
