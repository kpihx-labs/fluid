# AI Gateway (`fluid` stack)

Agnostic, security-hardened reverse-proxy gateway exposing local/tailnet AI services under a single HTTPS endpoint with prefix routing (`/openvino/v1/...`, `/colibri/v1/...`, `/ollaya/...`, `/hex/...`, `/qmd/...`).

## Security features
- **Scoped Bearer tokens (SHA-256 hashed)** in `.env` (`AI_GATEWAY_TOKENS=name:sha256:scopes`), compared in constant time (`hmac.compare_digest`). Fail-closed if unconfigured.
- **Dual rate limiting**: Traefik edge middleware + in-app token-bucket per token (`60 req/min`, burst `20`) and per IP (`30 req/min`, burst `15`).
- **Concurrency & payload caps**: per-backend semaphore (`8` default) and `max_body_bytes` (`10 MiB` default).
- **Container hardening**: non-root UID `10001`, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, strict security headers.
- **Zero-buffering SSE streaming**: full support for OpenAI-compatible streaming responses (`600s` read timeout).

## Setup & Deployment Procedure

### 1. Expose a backend on its host via Tailscale Serve (HTTPS tailnet-only)
Keep the backend bound strictly to `127.0.0.1` (zero LAN exposure). On the host running OpenVINO (`127.0.0.1:11437`):
```bash
tailscale serve --bg --https=11437 http://127.0.0.1:11437
tailscale serve status
```
This exposes `https://<host>.<tailnet>.ts.net:11437` over encrypted Tailscale HTTPS with a valid Let's Encrypt certificate.

### 2. Provision `.env` & API token (on each carrier)
```bash
cp .env.example .env && chmod 600 .env
TOK="sk-ai-$(openssl rand -hex 24)"
HASH="$(printf '%s' "$TOK" | sha256sum | awk '{print $1}')"
echo "Save this plaintext token in your vault: $TOK"
echo "Put this in AI_GATEWAY_TOKENS: opencode:${HASH}:*"
```
Set `AI_GATEWAY_HOST`, `AI_GATEWAY_TOKENS`, and `OPENVINO_UPSTREAM_URL` in `.env`.

### 3. Deploy via Fluid
```bash
fluid place ai-gateway
```

### 4. Verify
```bash
# Health (unauthenticated)
curl -fsS https://<AI_GATEWAY_HOST>/health

# Unauthenticated API call -> 401
curl -i https://<AI_GATEWAY_HOST>/openvino/v1/models

# Authenticated API call -> 200
curl -fsS -H "Authorization: Bearer $TOK" https://<AI_GATEWAY_HOST>/openvino/v1/models
```

## Adding a new AI backend
1. Expose the backend on its host via `tailscale serve --bg --https=<port> http://127.0.0.1:<port>`.
2. Add or enable the backend block in `config.yaml` and set `<BACKEND>_ENABLED=true` + `<BACKEND>_UPSTREAM_URL=https://<host>.<tailnet>.ts.net:<port>` in `.env`.
3. Redeploy with `fluid place ai-gateway --force` (or restart container) and test `https://<AI_GATEWAY_HOST>/<backend>/...`.
