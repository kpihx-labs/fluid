"""Agnostic, security-hardened AI Gateway reverse proxy with streaming SSE support."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import yaml
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(message)s",
)
log = logging.getLogger("ai-gateway")

ENV_PATTERN = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")

HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "authorization",
    "x-api-key",
    "content-length",
}

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def _expand_env(value: Any) -> Any:
    if isinstance(value, str):
        def repl(m: re.Match[str]) -> str:
            key, default = m.group(1), m.group(2)
            return os.getenv(key, default if default is not None else "")
        return ENV_PATTERN.sub(repl, value)
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    return value


@dataclass(frozen=True)
class TokenRecord:
    name: str
    sha256_hex: str
    scopes: frozenset[str]


class TokenBucket:
    def __init__(self, rate_per_min: int, burst: int) -> None:
        self.rate_per_sec = max(rate_per_min, 1) / 60.0
        self.capacity = float(max(burst, 1))
        self._buckets: dict[str, tuple[float, float]] = {}

    def allow(self, key: str) -> tuple[bool, float]:
        now = time.monotonic()
        tokens, last = self._buckets.get(key, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - last) * self.rate_per_sec)
        if tokens >= 1.0:
            self._buckets[key] = (tokens - 1.0, now)
            return True, 0.0
        self._buckets[key] = (tokens, now)
        retry_after = (1.0 - tokens) / self.rate_per_sec
        return False, max(retry_after, 1.0)


def _load_config() -> dict[str, Any]:
    cfg_path = Path(os.getenv("AI_GATEWAY_CONFIG", "/app/config.yaml"))
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    return _expand_env(raw)


def _load_tokens() -> list[TokenRecord]:
    """Parse AI_GATEWAY_TOKENS='name:sha256hex:scope1,scope2;...'."""
    raw = os.getenv("AI_GATEWAY_TOKENS", "").strip()
    records: list[TokenRecord] = []
    if not raw:
        return records
    for entry in raw.split(";"):
        entry = entry.strip()
        if not entry:
            continue
        parts = entry.split(":")
        if len(parts) < 2:
            continue
        name = parts[0].strip()
        digest = parts[1].strip().lower()
        scopes_str = parts[2].strip() if len(parts) >= 3 else "*"
        scopes = frozenset(s.strip() for s in scopes_str.split(",") if s.strip())
        if name and len(digest) == 64:
            records.append(TokenRecord(name=name, sha256_hex=digest, scopes=scopes))
    return records


CONFIG = _load_config()
TOKENS = _load_tokens()
LIMITS = CONFIG.get("limits", {})
MAX_BODY_BYTES = int(LIMITS.get("max_body_bytes", 10 * 1024 * 1024))
STREAM_TIMEOUT_SEC = float(LIMITS.get("stream_timeout_sec", 600))
DEFAULT_CONCURRENCY = int(LIMITS.get("max_concurrency_per_backend", 8))

TOKEN_LIMITER = TokenBucket(
    rate_per_min=int(LIMITS.get("token_rpm", 60)),
    burst=int(LIMITS.get("token_burst", 20)),
)
IP_LIMITER = TokenBucket(
    rate_per_min=int(LIMITS.get("ip_rpm", 30)),
    burst=int(LIMITS.get("ip_burst", 15)),
)

BACKENDS: dict[str, dict[str, Any]] = {}
SEMAPHORES: dict[str, asyncio.Semaphore] = {}

for b_name, b_cfg in (CONFIG.get("backends") or {}).items():
    url = (b_cfg.get("upstream_url") or "").strip().rstrip("/")
    if not b_cfg.get("enabled", True) or not url:
        continue
    BACKENDS[b_name] = {
        "upstream_url": url,
        "verify_tls": bool(b_cfg.get("verify_tls", True)),
        "timeout_sec": float(b_cfg.get("timeout_sec", STREAM_TIMEOUT_SEC)),
        "strip_prefix": bool(b_cfg.get("strip_prefix", True)),
        "upstream_api_key": (b_cfg.get("upstream_api_key") or "").strip(),
    }
    SEMAPHORES[b_name] = asyncio.Semaphore(int(b_cfg.get("max_concurrency", DEFAULT_CONCURRENCY)))

app = FastAPI(title="AI Gateway", docs_url=None, redoc_url=None, openapi_url=None)
HTTP_CLIENTS: dict[str, httpx.AsyncClient] = {}


@app.on_event("startup")
async def _startup() -> None:
    for b_name, b_cfg in BACKENDS.items():
        HTTP_CLIENTS[b_name] = httpx.AsyncClient(
            base_url=b_cfg["upstream_url"],
            verify=b_cfg["verify_tls"],
            timeout=httpx.Timeout(connect=10.0, read=b_cfg["timeout_sec"], write=30.0, pool=10.0),
            follow_redirects=False,
        )
    log.info(json.dumps({
        "event": "startup",
        "backends": sorted(BACKENDS.keys()),
        "tokens_loaded": len(TOKENS),
    }))


@app.on_event("shutdown")
async def _shutdown() -> None:
    for client in HTTP_CLIENTS.values():
        await client.aclose()


def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _authenticate(request: Request) -> TokenRecord:
    if not TOKENS:
        raise HTTPException(status_code=503, detail="Gateway authentication not configured")
    auth = request.headers.get("authorization", "")
    raw_token = ""
    if auth.lower().startswith("bearer "):
        raw_token = auth[7:].strip()
    elif request.headers.get("x-api-key"):
        raw_token = request.headers.get("x-api-key", "").strip()
    if not raw_token:
        raise HTTPException(status_code=401, detail="Missing API token")
    digest = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    for rec in TOKENS:
        if hmac.compare_digest(digest, rec.sha256_hex):
            return rec
    raise HTTPException(status_code=401, detail="Invalid API token")


def _apply_sec_headers(resp: Response) -> Response:
    for k, v in SECURITY_HEADERS.items():
        resp.headers.setdefault(k, v)
    return resp


@app.get("/health")
async def health() -> JSONResponse:
    return _apply_sec_headers(JSONResponse({"status": "ok"}))


@app.get("/ready")
async def ready() -> JSONResponse:
    return _apply_sec_headers(JSONResponse({
        "status": "ready" if TOKENS and BACKENDS else "degraded",
        "backends_count": len(BACKENDS),
        "auth_configured": bool(TOKENS),
    }))


@app.get("/services")
async def list_services(request: Request) -> JSONResponse:
    tok = _authenticate(request)
    allowed = [
        b for b in sorted(BACKENDS.keys())
        if "*" in tok.scopes or b in tok.scopes
    ]
    return _apply_sec_headers(JSONResponse({"services": allowed, "token": tok.name}))


@app.api_route("/{backend}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
async def proxy(backend: str, path: str, request: Request) -> Response:
    t0 = time.monotonic()
    ip = _client_ip(request)

    ok_ip, retry_ip = IP_LIMITER.allow(ip)
    if not ok_ip:
        return _apply_sec_headers(
            JSONResponse({"detail": "IP rate limit exceeded"}, status_code=429, headers={"Retry-After": str(int(retry_ip))})
        )

    try:
        tok = _authenticate(request)
    except HTTPException as exc:
        log.info(json.dumps({"event": "auth_fail", "ip": ip, "backend": backend, "status": exc.status_code}))
        return _apply_sec_headers(JSONResponse({"detail": exc.detail}, status_code=exc.status_code))

    ok_tok, retry_tok = TOKEN_LIMITER.allow(tok.name)
    if not ok_tok:
        return _apply_sec_headers(
            JSONResponse({"detail": "Token rate limit exceeded"}, status_code=429, headers={"Retry-After": str(int(retry_tok))})
        )

    if backend not in BACKENDS:
        return _apply_sec_headers(JSONResponse({"detail": f"Unknown backend '{backend}'"}, status_code=404))

    if "*" not in tok.scopes and backend not in tok.scopes:
        log.info(json.dumps({"event": "scope_denied", "ip": ip, "token": tok.name, "backend": backend}))
        return _apply_sec_headers(JSONResponse({"detail": "Token lacks scope for this backend"}, status_code=403))

    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > MAX_BODY_BYTES:
        return _apply_sec_headers(JSONResponse({"detail": "Payload too large"}, status_code=413))

    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        return _apply_sec_headers(JSONResponse({"detail": "Payload too large"}, status_code=413))

    sem = SEMAPHORES[backend]
    if sem.locked():
        try:
            await asyncio.wait_for(sem.acquire(), timeout=2.0)
        except asyncio.TimeoutError:
            return _apply_sec_headers(JSONResponse({"detail": "Backend concurrency limit reached"}, status_code=429))
    else:
        await sem.acquire()

    b_cfg = BACKENDS[backend]
    client = HTTP_CLIENTS[backend]
    fwd_headers = {
        k: v for k, v in request.headers.items()
        if k.lower() not in HOP_BY_HOP_HEADERS
    }
    if b_cfg["upstream_api_key"]:
        fwd_headers["Authorization"] = f"Bearer {b_cfg['upstream_api_key']}"

    target_path = f"/{path}" if b_cfg["strip_prefix"] else f"/{backend}/{path}"
    if request.url.query:
        target_path = f"{target_path}?{request.url.query}"

    try:
        req = client.build_request(
            method=request.method,
            url=target_path,
            headers=fwd_headers,
            content=body if body else None,
        )
        upstream_resp = await client.send(req, stream=True)
    except httpx.TimeoutException:
        sem.release()
        log.info(json.dumps({"event": "upstream_timeout", "token": tok.name, "backend": backend, "path": path}))
        return _apply_sec_headers(JSONResponse({"detail": "Upstream timeout"}, status_code=504))
    except httpx.HTTPError as exc:
        sem.release()
        log.info(json.dumps({"event": "upstream_error", "token": tok.name, "backend": backend, "error": type(exc).__name__}))
        return _apply_sec_headers(JSONResponse({"detail": "Upstream unreachable"}, status_code=502))

    resp_headers = {
        k: v for k, v in upstream_resp.headers.items()
        if k.lower() not in HOP_BY_HOP_HEADERS
    }
    resp_headers.update(SECURITY_HEADERS)

    async def _stream_body():
        try:
            async for chunk in upstream_resp.aiter_bytes():
                yield chunk
        finally:
            await upstream_resp.aclose()
            sem.release()
            log.info(json.dumps({
                "event": "proxy",
                "ip": ip,
                "token": tok.name,
                "backend": backend,
                "method": request.method,
                "path": path,
                "status": upstream_resp.status_code,
                "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            }))

    return StreamingResponse(
        _stream_body(),
        status_code=upstream_resp.status_code,
        headers=resp_headers,
        media_type=upstream_resp.headers.get("content-type"),
    )
