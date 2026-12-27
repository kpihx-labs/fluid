# AI Gateway v2.5 (`fluid` stack)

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

### 4b. Interactive Studio ("Doc par l'expérience")
- **Admin Dashboard → Studio tab**: uses the Admin session cookie + `X-CSRF-Token` via `POST /api/admin/studio/execute`, supporting JSON, multipart uploads and zero-buffering SSE passthrough (`X-Studio-Upstream`, `X-Studio-Latency-Ms`, upstream status & headers).
- **Standalone `/studio`**: any active Bearer token may enter (or paste an `sk-ai-…` token in the top bar). The token is stored **only in sessionStorage** — never localStorage — for Token Simulation Mode, sending requests directly to `/<backend>/...` with `Authorization: Bearer <token>` to test real scopes, `allowed_models` and rate limits. No Admin Users/Tokens/Audit tabs are exposed.
- Capability rail: Chat & Reasoning, System-1 Decisions, Shazam Audio ID (live mic / tab audio / upload with Canvas waveform), Voice TTS & STT, Images & Vision, PDF & Video (async job polling), AI Detectors, Web Research and Knowledge Base QMD.
- Synced Dev Inspector: live request preview, 4 copyable snippets (`with-env curls -p k-ai`, `curl`, Python httpx, JS fetch), bidirectional Raw Editor (Ctrl+Enter) and Live Response Inspector.

### 5. Backup & replication
`stacks.jsonc` configures snapshot replication (300 s, keep 3) plus encrypted `sqlite-volume` backup of `fluid-ai-gateway_ai_gateway_data` / `ai_gateway.db` (matching the Vaultwarden pattern). SQLite WAL is checkpointed by `sqlite3` backup APIs in the Fluid backup harness.

## Public endpoints
- `GET /health` — liveness (`{"status":"ok"}`)
- `GET /ready` — readiness (admin configured + backends configured)
- `GET /services` — authenticated list of backends allowed for the presented token
- `GET /studio` — standalone Studio UI (any active Bearer token; token-gated in browser via sessionStorage)
- `GET /studio/capabilities` — agnostic capability map (9 capabilities)
- `POST /api/admin/studio/execute` — Admin session + CSRF protected Studio execution (JSON, multipart, SSE)
- `GET /v1/models` — aggregated OpenAI model catalog across enabled, in-scope OpenAI-compatible backends (`openvino`, `colibri`, `ollaya`), filtered by token scopes and `allowed_models`- `GET /v1/model/info` — aggregated LiteLLM `/v1/model/info` from backends exposing it, filtered by token permissions
- `POST /v1/chat/completions`, `POST /v1/completions`, `POST /v1/embeddings` — auto-route by the `model` field to the enabled backend owning that model
- `<backend>/...` — explicit per-backend proxy routes remain intact
